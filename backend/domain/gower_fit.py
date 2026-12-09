"""Evidence-based wardrobe fitting learned from this troupe's audited trials.

A spare is never qualified from a numeric size allowance alone.  Every positive
conclusion must be backed by *this company's own* accepted wear history.  Three
outcomes are produced:

* ``eligible``   - every hard condition holds and a close, accepted trial of the
  same kind exists with a confident weighted vote.  The spare can be worn.
* ``edge``       - the hard conditions hold but there is no sufficiently close
  accepted wear record.  It is held for a real witnessed fitting rather than
  being passed on paper.
* ``ineligible`` - a hard condition (camp palette, silhouette or quick-change)
  fails.  Physical size bounds are enforced separately by the rack layer.

The single-case :meth:`FittingModel.decide` and the bulk
:meth:`FittingModel.decide_many` share one NumPy implementation so that scoring
hundreds of damage cases stays well inside the response budget.
"""
from hashlib import sha256
import json

import numpy as np

from core.errors import DomainError

NUMERIC = ("chest_gap", "height_gap", "stretch")
CATEGORICAL = ("palette_match", "silhouette_match", "quick_fit")
NEIGHBORS = 5

# A historical accepted trial only counts as "close enough wear evidence" when
# its Gower distance to the candidate is inside this radius.  The weighted vote
# can stay high on the strength of a distant neighbour, so this radius is what
# stops an edge-size spare (large chest/height gap with no similar accepted
# wear) from being passed without an actual fitting.
EVIDENCE_RADIUS = 0.18
# Confident auto-qualification needs both a strong weighted vote and a tight
# nearest accepted match.  Anything weaker that still passes the hard rules is
# held as an edge spare for a witnessed fitting.
ELIGIBLE_VOTE = 0.75
ELIGIBLE_NEAREST = 0.12


class FittingModel:
    """Pre-computed Gower voter over a fixed, hash-stamped history snapshot."""

    def __init__(self, history, digest):
        self.digest = digest
        self.ranges = {
            key: max(row[key] for row in history) - min(row[key] for row in history)
            for key in NUMERIC
        }
        self._numeric = np.array(
            [[row[key] for key in NUMERIC] for row in history], dtype=float
        )
        self._categorical = np.array(
            [[bool(row[key]) for key in CATEGORICAL] for row in history], dtype=bool
        )
        self._accepted = np.array([bool(row["accepted"]) for row in history], dtype=bool)
        self._refs = np.array([row["ref"] for row in history])
        self._ranges_arr = np.array([self.ranges[key] for key in NUMERIC], dtype=float)

    def _distances(self, numeric, categorical):
        """Gower distance from each query row to every historical trial."""
        numeric = np.asarray(numeric, dtype=float)
        categorical = np.asarray(categorical, dtype=bool)
        with np.errstate(divide="ignore", invalid="ignore"):
            scaled = np.abs(
                numeric[:, None, :] - self._numeric[None, :, :]
            ) / np.where(self._ranges_arr > 0, self._ranges_arr, 1.0)
        scaled = np.clip(scaled, 0.0, 1.0)
        scaled[:, :, self._ranges_arr == 0] = 0.0
        mismatches = (categorical[:, None, :] != self._categorical[None, :, :]).astype(float)
        terms = np.concatenate([scaled, mismatches], axis=2)
        return terms.mean(axis=2)

    def decide_many(self, rows):
        """Return one evidence/decision record per feature dict in ``rows``."""
        if not rows:
            return []
        numeric = [[row[key] for key in NUMERIC] for row in rows]
        categorical = [[bool(row[key]) for key in CATEGORICAL] for row in rows]
        distances = self._distances(numeric, categorical)
        neighbor_count = min(NEIGHBORS, distances.shape[1])
        # Indices of the k smallest distances per row, then order those k.
        partial = np.argpartition(distances, neighbor_count - 1, axis=1)[:, :neighbor_count]
        rows_idx = np.arange(distances.shape[0])[:, None]
        order = np.argsort(distances[rows_idx, partial], axis=1)
        nearest_idx = partial[rows_idx, order]
        nearest_dist = distances[rows_idx, nearest_idx]
        nearest_accepted = self._accepted[nearest_idx]
        nearest_refs = self._refs[nearest_idx]

        weights = 1.0 / (0.05 + nearest_dist)
        votes = (weights * nearest_accepted).sum(axis=1) / weights.sum(axis=1)

        results = []
        for i, row in enumerate(rows):
            idx = nearest_idx[i]
            dist_row = nearest_dist[i]
            acc_row = nearest_accepted[i]
            ref_row = nearest_refs[i]
            accepted_positions = np.flatnonzero(
                acc_row & (dist_row <= EVIDENCE_RADIUS)
            )
            nearest_accepted_pos = np.flatnonzero(acc_row)
            hard_ok = all(bool(row[key]) for key in CATEGORICAL)
            strong = (
                hard_ok
                and votes[i] >= ELIGIBLE_VOTE
                and nearest_accepted_pos.size > 0
                and dist_row[nearest_accepted_pos[0]] <= ELIGIBLE_NEAREST
                and accepted_positions.size >= 1
            )
            if not hard_ok:
                decision = "ineligible"
            elif strong:
                decision = "eligible"
            else:
                decision = "edge"
            na = nearest_accepted_pos[0] if nearest_accepted_pos.size else None
            results.append(
                {
                    "fit_vote": round(float(votes[i]), 6),
                    "nearest_distance": round(float(dist_row[0]), 6),
                    "nearest_ref": str(ref_row[0]),
                    "nearest_accepted": bool(acc_row[0]),
                    "nearest_accepted_distance": (
                        round(float(dist_row[na]), 6) if na is not None else None
                    ),
                    "nearest_accepted_ref": str(ref_row[na]) if na is not None else None,
                    "accepted_neighbors": int(accepted_positions.size),
                    "decision": decision,
                }
            )
        return results

    def decide(self, features):
        return self.decide_many([features])[0]

    def __call__(self, features):
        return self.decide(features)


def fit(history):
    if len(history) < 12 or len({bool(row["accepted"]) for row in history}) < 2:
        raise DomainError(
            409,
            "Fit history needs at least twelve accepted and rejected wardrobe trials",
        )
    digest = sha256(
        json.dumps(
            [
                {key: row[key] for key in (*NUMERIC, *CATEGORICAL, "accepted", "ref")}
                for row in history
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    model = FittingModel(history, digest)
    return model, digest
