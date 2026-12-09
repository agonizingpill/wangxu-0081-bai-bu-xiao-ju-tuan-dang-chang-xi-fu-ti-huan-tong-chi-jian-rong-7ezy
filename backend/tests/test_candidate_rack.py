"""End-to-end domain tests on the in-memory shim using real migrations/SQL."""
import itertools

import pytest

from core.errors import DomainError
from domain import candidate_rack as rack
from domain import stage_handoff


# --------------------------------------------------------------------------
# Fixture builders
# --------------------------------------------------------------------------
def make_history(conn, n=22):
    for i in range(n):
        accepted = i < n // 2
        if accepted:
            vals = (i % 4, i % 5, 2 + i % 3, 1, 1, 1)
        else:
            vals = (11 + i % 9, 10 + i % 10, i % 2, i % 3 == 0,
                    i % 4 == 0, i % 5 == 0)
        conn.execute(
            "INSERT INTO trial_fittings(ref,chest_gap,height_gap,stretch,"
            "palette_match,silhouette_match,quick_fit,accepted) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (f"T{i:03}", *vals, accepted),
        )


def make_realistic_history(conn):
    """300 rows where accepted wear only exists at small gaps, matching a real
    troupe: large-gap spares have no close accepted wear record."""
    rows = []
    for c in range(0, 4):
        for h in range(0, 5):
            for stretch in (2, 3, 4):
                rows.append((c, h, stretch, 1, 1, 1, 1))
    for c, h, s, pm, sm, qf in itertools.product(
        range(7, 16), range(8, 18), range(0, 2),
        [1, 0], [1, 0], [1, 0],
    ):
        rows.append((c, h, s, pm, sm, qf, 0))
    for i, vals in enumerate(rows[:300]):
        conn.execute(
            "INSERT INTO trial_fittings(ref,chest_gap,height_gap,stretch,"
            "palette_match,silhouette_match,quick_fit,accepted) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (f"H{i:03}", *vals),
        )


def make_role(conn, code="ROLE1", chest=89, height=167, fast=True,
              palette="INK", silhouette="LONG"):
    conn.execute(
        "INSERT INTO dress_calls(code,production) VALUES ('CALL1','P') "
        "ON CONFLICT(code) DO NOTHING"
    )
    conn.execute(
        "INSERT INTO cast_roles(code,call,performer,palette,silhouette,chest_cm,"
        "height_cm,fast_change) VALUES (%s,'CALL1',%s,%s,%s,%s,%s,%s)",
        (code, f"PER-{code}", palette, silhouette, chest, height, fast),
    )
    # The damaged original attached to this role.
    conn.execute(
        "INSERT INTO costume_stock(code,palette,silhouette,chest_cm,height_cm,"
        "stretch,quick_release) VALUES ('ORIG-'||%s,%s,%s,%s,%s,3,1)",
        (code, palette, silhouette, chest, height),
    )
    conn.execute(
        "INSERT INTO current_wardrobe(role,outfit) VALUES (%s,'ORIG-'||%s)",
        (code, code),
    )


def make_stock(conn, code, chest, height, *, palette="INK", silhouette="LONG",
               stretch=3, quick=True):
    conn.execute(
        "INSERT INTO costume_stock(code,palette,silhouette,chest_cm,height_cm,"
        "stretch,quick_release) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (code, palette, silhouette, chest, height, stretch, quick),
    )


def make_case(conn, code="CASE1", role="ROLE1", original=None):
    if original is None:
        original = f"ORIG-{role}"
    conn.execute(
        "INSERT INTO substitution_cases(code,role,original,damage_memo,state) "
        "VALUES (%s,%s,%s,'damaged','queued')", (code, role, original),
    )


def performer_of(conn, case):
    return conn.execute(
        "SELECT performer FROM cast_roles WHERE code=%s", (case["role"],)
    ).fetchone()["performer"]


def witness_input(conn, case, outfit, ticket, passed):
    return stage_handoff.WitnessInput(
        performer=performer_of(conn, case), outfit=outfit,
        ticket=ticket, movement_passed=passed,
    )


# --------------------------------------------------------------------------
def test_edge_spare_is_held_not_qualified(conn):
    make_realistic_history(conn)
    make_role(conn, chest=90, height=170)
    # Edge spare: chest gap 8, height gap 12 (inside numeric bounds, far from
    # any accepted trial). Confident spare sits at gap 1/2.
    make_stock(conn, "EDGE", chest=98, height=182, stretch=1, quick=True)
    make_stock(conn, "GOOD", chest=91, height=172, stretch=3, quick=True)
    make_stock(conn, "RED", chest=91, height=172, palette="BRICK")
    make_case(conn)

    out = rack.rank(conn, "CASE1")
    by = {r["outfit"]: r for r in out["alternatives"]}
    assert by["GOOD"]["decision"] == "eligible"
    assert by["GOOD"]["fit_eligible"] is True
    assert by["EDGE"]["decision"] == "edge"
    assert by["EDGE"]["fit_eligible"] is False
    assert by["EDGE"]["accepted_neighbors"] == 0
    assert by["RED"]["decision"] == "ineligible"


def test_oversize_spare_is_ineligible_even_with_similar_history(conn):
    make_history(conn)
    make_role(conn, chest=90, height=170)
    # chest gap 11 exceeds the 10cm allowance.
    make_stock(conn, "BIG", chest=101, height=172)
    make_case(conn)
    out = rack.rank(conn, "CASE1")
    big = next(r for r in out["alternatives"] if r["outfit"] == "BIG")
    assert big["decision"] == "ineligible"
    assert big["fit_eligible"] is False


def test_ranking_is_idempotent_and_creates_no_duplicate(conn):
    make_history(conn)
    make_role(conn)
    make_stock(conn, "GOOD", chest=90, height=168)
    make_case(conn)
    first = rack.rank(conn, "CASE1")
    # Re-rank after interruption: same rows, no primary-key collision.
    conn.execute("UPDATE substitution_cases SET state='queued' WHERE code='CASE1'")
    second = rack.rank(conn, "CASE1")
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM backup_ranks WHERE case_code='CASE1'"
    ).fetchone()["n"]
    assert count == len(first["alternatives"]) == len(second["alternatives"])
    assert first["alternatives"] == second["alternatives"]


def test_retry_after_already_ranked_returns_stored_conclusion(conn):
    make_history(conn)
    make_role(conn)
    make_stock(conn, "GOOD", chest=90, height=168)
    make_case(conn)
    rack.rank(conn, "CASE1")
    # Case is already 'ranked'; rank() must read back, not error.
    out = rack.rank(conn, "CASE1")
    assert out["reused"] is True
    assert len(out["alternatives"]) == 1


def test_edge_spare_requires_fitting_and_is_promoted_in_place(conn):
    make_realistic_history(conn)
    make_role(conn, chest=90, height=170)
    make_stock(conn, "EDGE", chest=98, height=182, stretch=1)
    make_case(conn)
    rack.rank(conn, "CASE1")

    case = conn.execute("SELECT * FROM substitution_cases WHERE code='CASE1'").fetchone()
    with pytest.raises(DomainError):
        # An edge spare cannot be witnessed until movement actually passes; a
        # failed movement must not promote it.
        stage_handoff.witness(
            conn, case,
            witness_input(conn, case, "EDGE", "TICKET-1", False),
            "operator",
        )
    before = conn.execute(
        "SELECT * FROM backup_ranks WHERE case_code='CASE1' AND outfit='EDGE'"
    ).fetchone()
    assert before["decision"] == "edge"

    witness = stage_handoff.witness(
        conn, case,
        witness_input(conn, case, "EDGE", "TICKET-2", True),
        "operator",
    )
    assert witness["evidence_basis"] == "fitting"
    after = conn.execute(
        "SELECT * FROM backup_ranks WHERE case_code='CASE1' AND outfit='EDGE'"
    ).fetchone()
    # Same single candidate row, promoted rather than duplicated.
    assert after["decision"] == "eligible"
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM backup_ranks WHERE case_code='CASE1'"
    ).fetchone()["n"]
    assert n == 1


def test_ineligible_spare_cannot_be_witnessed(conn):
    make_history(conn)
    make_role(conn)
    make_stock(conn, "RED", chest=90, height=168, palette="BRICK")
    make_case(conn)
    rack.rank(conn, "CASE1")
    case = conn.execute("SELECT * FROM substitution_cases WHERE code='CASE1'").fetchone()
    with pytest.raises(DomainError):
        stage_handoff.witness(
            conn, case,
            witness_input(conn, case, "RED", "TICKET-1", True),
            "operator",
        )


def test_signed_handoff_row_is_preserved_on_rerank(conn):
    make_realistic_history(conn)
    make_role(conn, chest=90, height=170)
    make_stock(conn, "EDGE", chest=98, height=182, stretch=1)
    make_case(conn)
    rack.rank(conn, "CASE1")
    case = conn.execute("SELECT * FROM substitution_cases WHERE code='CASE1'").fetchone()
    stage_handoff.witness(
        conn, case,
        witness_input(conn, case, "EDGE", "TICKET-1", True),
        "operator",
    )
    promoted = conn.execute(
        "SELECT decision FROM backup_ranks WHERE case_code='CASE1' AND outfit='EDGE'"
    ).fetchone()["decision"]
    assert promoted == "eligible"

    # Re-rank: the witnessed (signed-path) row must keep its conclusion/evidence.
    conn.execute("UPDATE substitution_cases SET state='queued' WHERE code='CASE1'")
    rack.rank(conn, "CASE1")
    kept = conn.execute(
        "SELECT decision, fit_eligible FROM backup_ranks "
        "WHERE case_code='CASE1' AND outfit='EDGE'"
    ).fetchone()
    assert kept["decision"] == "eligible"
    assert kept["fit_eligible"] is True


def test_batch_ranks_many_cases_against_one_model(conn):
    make_history(conn)
    codes = []
    for i in range(6):
        role = f"ROLE{i}"
        make_role(conn, code=role, chest=90, height=170)
        make_stock(conn, f"GOOD{i}", chest=91, height=171)
        make_stock(conn, f"EDGE{i}", chest=98, height=182, stretch=1)
        make_case(conn, code=f"CASE{i}", role=role, original=f"GOOD{i}")
        codes.append(f"CASE{i}")
    result = rack.rank_open_cases(conn)
    assert sorted(result["cases"]) == sorted(codes)
    states = conn.execute(
        "SELECT code, state FROM substitution_cases ORDER BY code"
    ).fetchall()
    assert all(s["state"] == "ranked" for s in states)
    for i in range(6):
        edge = conn.execute(
            "SELECT decision FROM backup_ranks WHERE case_code=%s AND outfit=%s",
            (f"CASE{i}", f"EDGE{i}"),
        ).fetchone()
        good = conn.execute(
            "SELECT decision FROM backup_ranks WHERE case_code=%s AND outfit=%s",
            (f"CASE{i}", f"GOOD{i}"),
        ).fetchone()
        assert edge["decision"] == "edge"
        assert good["decision"] == "eligible"


def test_queue_batch_enqueues_one_job_and_marks_cases_queued(conn):
    make_history(conn)
    codes = []
    for i in range(5):
        role = f"ROLEQ{i}"
        make_role(conn, code=role)
        make_stock(conn, f"SPARE-Q{i}", chest=91, height=171)
        # New cases start in 'review', the queueable state.
        conn.execute(
            "INSERT INTO substitution_cases(code,role,original,damage_memo,state) "
            "VALUES (%s,%s,%s,'d','review')",
            (f"CASEQ{i}", role, f"ORIG-{role}"),
        )
        codes.append(f"CASEQ{i}")
    out = rack.queue_batch(conn, codes)
    assert len(out["queued"]) == 1  # a single batch job, not one job per case
    job = conn.execute("SELECT kind, status FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
    assert job["kind"] == "rank_cast_batch"
    waiting = conn.execute(
        "SELECT COUNT(*) AS n FROM substitution_cases WHERE state='queued'"
    ).fetchone()["n"]
    assert waiting == 5


def test_worker_dispatch_routes_batch_task(conn):
    from domain import tasks
    make_realistic_history(conn)
    role = "ROLEW1"
    make_role(conn, code=role, chest=90, height=170)
    make_stock(conn, "SPARE-W1", chest=91, height=171)
    make_case(conn, code="CASEW1", role=role)
    result = tasks.run(conn, "rank_cast_batch", {"codes": ["CASEW1"]})
    assert result["cases"] == ["CASEW1"]
    ranked = conn.execute(
        "SELECT decision FROM backup_ranks WHERE case_code='CASEW1'"
    ).fetchall()
    assert ranked and all(r["decision"] in {"eligible", "edge", "ineligible"} for r in ranked)


def test_witnessed_spare_is_locked_out_of_other_cases(conn):
    make_realistic_history(conn)
    # Two roles, one shared good spare.
    make_role(conn, code="ROLEA", chest=90, height=170)
    make_role(conn, code="ROLEB", chest=90, height=170)
    make_stock(conn, "SHARED", chest=91, height=171)
    make_case(conn, code="CASE-A", role="ROLEA")
    make_case(conn, code="CASE-B", role="ROLEB")
    rack.rank(conn, "CASE-A")
    case_a = conn.execute("SELECT * FROM substitution_cases WHERE code='CASE-A'").fetchone()
    stage_handoff.witness(
        conn, case_a, witness_input(conn, case_a, "SHARED", "TICKET-A", True), "operator"
    )
    # Re-ranking the second case must not offer the now-locked physical spare.
    rack.rank(conn, "CASE-B")
    offered = {
        r["outfit"]
        for r in conn.execute(
            "SELECT outfit FROM backup_ranks WHERE case_code='CASE-B'"
        ).fetchall()
    }
    assert "SHARED" not in offered
    # The first case keeps its witnessed candidate row untouched.
    kept = conn.execute(
        "SELECT decision FROM backup_ranks WHERE case_code='CASE-A' AND outfit='SHARED'"
    ).fetchone()
    assert kept["decision"] == "eligible"


def test_large_batch_completes_quickly_with_no_duplicates(conn):
    import time
    make_realistic_history(conn)
    n_cases, n_spares = 50, 40
    for i in range(n_cases):
        role = f"ROLEB{i}"
        make_role(conn, code=role, chest=90, height=170)
        for j in range(n_spares):
            make_stock(
                conn, f"B-{i}-{j}",
                chest=90 + (j % 12), height=170 + (j % 14),
                stretch=j % 4, quick=(j % 2 == 0),
            )
        make_case(conn, code=f"CASEB{i}", role=role)
    # available() is a global rack: every case ranks every unissued spare.
    total_spares = n_cases * n_spares
    start = time.perf_counter()
    result = rack.rank_open_cases(conn)
    elapsed = time.perf_counter() - start
    assert len(result["cases"]) == n_cases
    rows = conn.execute("SELECT COUNT(*) AS n FROM backup_ranks").fetchone()["n"]
    assert rows == n_cases * total_spares
    # Re-running must not add a single duplicate row.
    conn.execute("UPDATE substitution_cases SET state='queued'")
    rack.rank_open_cases(conn)
    assert conn.execute("SELECT COUNT(*) AS n FROM backup_ranks").fetchone()["n"] == rows
    assert elapsed < 20.0

