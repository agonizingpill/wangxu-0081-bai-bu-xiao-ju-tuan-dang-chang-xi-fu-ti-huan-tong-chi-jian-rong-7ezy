"""Rank physically available wardrobe alternatives from the troupe's own trials.

Ranking is idempotent: re-running a case after an interruption reads the same
history snapshot and replaces its rows via upsert, so a retry never creates a
second candidate for the same spare and a spare already used on a signed stage
card is left untouched.  Conclusions are evidence-based: an edge-size spare
with no close accepted wear record is held for a witnessed fitting rather than
passed on paper.
"""
from core.errors import DomainError
from core.jobs import enqueue
from domain import gower_fit, incident_book, wardrobe_register as reg

# Physical size allowance.  A spare outside these bounds is never wearable,
# regardless of how similar historical trials look.
MAX_CHEST_GAP = 10
MAX_HEIGHT_GAP = 12


def queue(conn, row):
    conn.execute(
        "UPDATE substitution_cases SET state='queued' WHERE code=%s", (row["code"],)
    )
    return enqueue(conn, "rank_cast_alternative", {"code": row["code"]})


def queue_batch(conn, codes):
    if not codes:
        return {"queued": []}
    conn.execute(
        "UPDATE substitution_cases SET state='queued' WHERE code = ANY(%s) AND state='review'",
        (codes,),
    )
    # One batch job drains every queued case against a single learned snapshot,
    # which is what keeps a 200-report batch inside the time budget.
    job = enqueue(conn, "rank_cast_batch", {"codes": list(codes)})
    return {"queued": [job["id"]]}


def available(conn):
    return conn.execute(
        "SELECT s.* FROM costume_stock s WHERE NOT EXISTS("
        "SELECT 1 FROM current_wardrobe w WHERE w.outfit=s.code) "
        "AND NOT EXISTS(SELECT 1 FROM temporary_custody c WHERE c.original=s.code) "
        "ORDER BY s.code"
    ).fetchall()


def rankable(conn, case_code):
    """Free stock a given case may still rank.

    A spare already taken by a witnessed fitting on *another* open case is
    physically locked to that role and must not be offered again.  The case's
    own witnessed spare stays visible so its handoff availability check works.
    """
    return conn.execute(
        "SELECT s.* FROM costume_stock s WHERE NOT EXISTS("
        "SELECT 1 FROM current_wardrobe w WHERE w.outfit=s.code) "
        "AND NOT EXISTS(SELECT 1 FROM temporary_custody c WHERE c.original=s.code) "
        "AND NOT EXISTS(SELECT 1 FROM performer_witnesses pw "
        "WHERE pw.outfit=s.code AND pw.case_code<>%s) "
        "ORDER BY s.code",
        (case_code,),
    ).fetchall()


def _features(role, far):
    return {
        "chest_gap": abs(role["chest_cm"] - far["chest_cm"]),
        "height_gap": abs(role["height_cm"] - far["height_cm"]),
        "stretch": far["stretch"],
        "palette_match": role["palette"] == far["palette"],
        "silhouette_match": role["silhouette"] == far["silhouette"],
        "quick_fit": (not role["fast_change"]) or far["quick_release"],
    }


def _decision(features, evidence):
    """Apply hard rules on top of the learned evidence decision."""
    within_bounds = (
        features["chest_gap"] <= MAX_CHEST_GAP
        and features["height_gap"] <= MAX_HEIGHT_GAP
    )
    if not within_bounds or evidence["decision"] == "ineligible":
        return "ineligible"
    return evidence["decision"]


def _load_model(conn):
    history = conn.execute(
        "SELECT * FROM trial_fittings ORDER BY ref LIMIT 300"
    ).fetchall()
    return gower_fit.fit(history)


def _persist(conn, code, far, features, evidence, digest):
    decision = _decision(features, evidence)
    # Do not overwrite a spare that already backs a witnessed/signed handoff:
    # an issued stage card keeps its original conclusion and evidence.
    conn.execute(
        """
        INSERT INTO backup_ranks(
            case_code, outfit, fit_vote, gower_distance, palette_match,
            fit_eligible, reference_hash, decision, nearest_accepted_ref,
            accepted_neighbors
        )
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (case_code, outfit) DO UPDATE SET
            fit_vote = EXCLUDED.fit_vote,
            gower_distance = EXCLUDED.gower_distance,
            palette_match = EXCLUDED.palette_match,
            fit_eligible = EXCLUDED.fit_eligible,
            reference_hash = EXCLUDED.reference_hash,
            decision = EXCLUDED.decision,
            nearest_accepted_ref = EXCLUDED.nearest_accepted_ref,
            accepted_neighbors = EXCLUDED.accepted_neighbors
        WHERE NOT EXISTS (
            SELECT 1 FROM performer_witnesses w
            WHERE w.case_code = backup_ranks.case_code
              AND w.outfit = backup_ranks.outfit
        )
        """,
        (
            code,
            far["code"],
            evidence["fit_vote"],
            evidence["nearest_distance"],
            features["palette_match"],
            decision == "eligible",
            digest,
            decision,
            evidence["nearest_accepted_ref"],
            evidence["accepted_neighbors"],
        ),
    )


def rank(conn, code):
    """(Re)rank one case.  Safe to retry; never inserts a duplicate spare row.

    If the case was already ranked (for example a batch job drained it first),
    the stored conclusion and its evidence are returned unchanged so retrying
    the job never raises or produces a second candidate set.
    """
    row = incident_book.find(conn, code, lock=True)
    if row["state"] != "queued":
        return {"case": code, "alternatives": results(conn, code), "reused": True}
    return rank_case(conn, row)


def rank_case(conn, row):
    code = row["code"]
    role = reg.cast_role(conn, row["role"])
    model, digest = _load_model(conn)
    spares = rankable(conn, code)
    features = [_features(role, far) for far in spares]
    for far, feat, evidence in zip(spares, features, model.decide_many(features), strict=True):
        _persist(conn, code, far, feat, evidence, digest)
    conn.execute(
        "UPDATE substitution_cases SET state='ranked' WHERE code=%s", (code,)
    )
    return {"case": code, "alternatives": results(conn, code)}


def rank_open_cases(conn):
    """Bulk path: rank every queued case against one learned model snapshot."""
    rows = conn.execute(
        "SELECT * FROM substitution_cases WHERE state='queued' ORDER BY code FOR UPDATE SKIP LOCKED"
    ).fetchall()
    if not rows:
        return {"cases": []}
    model, digest = _load_model(conn)
    ranked = []
    for row in rows:
        role = reg.cast_role(conn, row["role"])
        spares = rankable(conn, row["code"])
        features = [_features(role, far) for far in spares]
        for far, feat, evidence in zip(
            spares, features, model.decide_many(features), strict=True
        ):
            _persist(conn, row["code"], far, feat, evidence, digest)
        conn.execute(
            "UPDATE substitution_cases SET state='ranked' WHERE code=%s",
            (row["code"],),
        )
        ranked.append(row["code"])
    return {"cases": ranked}


def results(conn, code):
    return conn.execute(
        "SELECT * FROM backup_ranks WHERE case_code=%s "
        "ORDER BY fit_eligible DESC, fit_vote DESC, gower_distance, outfit",
        (code,),
    ).fetchall()


def verify_fit(conn, code, outfit):
    """Gate the witnessed fitting: eligible spares pass directly; edge spares
    must be promoted by an actual witnessed movement trial."""
    row = conn.execute(
        "SELECT * FROM backup_ranks WHERE case_code=%s AND outfit=%s",
        (code, outfit),
    ).fetchone()
    if row is None:
        raise DomainError(409, "Spare was not ranked for this substitution case")
    if row["decision"] == "ineligible":
        raise DomainError(
            409,
            "Spare fails a hard fit requirement (camp palette, shape, quick-change or size)",
        )
    return row


def promote_after_fitting(conn, code, outfit, passed):
    """Promote an edge spare once the named performer actually passes movement.

    Reuses the existing candidate row instead of inserting a second one.
    """
    row = verify_fit(conn, code, outfit)
    if not passed:
        raise DomainError(409, "The named performer did not pass the witnessed movement trial")
    if row["decision"] == "edge":
        conn.execute(
            "UPDATE backup_ranks SET decision='eligible', fit_eligible=true "
            "WHERE case_code=%s AND outfit=%s",
            (code, outfit),
        )
    return results(conn, code)
