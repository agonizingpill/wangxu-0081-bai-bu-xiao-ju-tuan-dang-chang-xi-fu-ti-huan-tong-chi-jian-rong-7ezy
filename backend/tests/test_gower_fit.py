"""Evidence-based decision tests using the real Gower model on synthetic trials."""
import itertools

import pytest

from core.errors import DomainError
from domain import gower_fit as gf


def _history():
    """300 rows: accepted trials cluster on small gaps + matching categorical;
    rejected trials sit at large gaps or categorical mismatches."""
    rows = []
    for c in range(0, 4):
        for h in range(0, 5):
            for stretch in (2, 3, 4):
                rows.append(
                    dict(
                        ref=f"A{len(rows)}", chest_gap=c, height_gap=h,
                        stretch=stretch, palette_match=True, silhouette_match=True,
                        quick_fit=True, accepted=True,
                    )
                )
    for c, h, s, pm, sm, qf in itertools.product(
        range(7, 16), range(8, 18), range(0, 2),
        [True, False], [True, False], [True, False],
    ):
        rows.append(
            dict(
                ref=f"R{len(rows)}", chest_gap=c, height_gap=h, stretch=s,
                palette_match=pm, silhouette_match=sm, quick_fit=qf, accepted=False,
            )
        )
    return rows[:300]


@pytest.fixture()
def model():
    fitted, digest = gf.fit(_history())
    return fitted


def base(**over):
    feat = dict(
        chest_gap=1, height_gap=2, stretch=3,
        palette_match=True, silhouette_match=True, quick_fit=True,
    )
    feat.update(over)
    return feat


def test_fit_requires_enough_mixed_history():
    with pytest.raises(DomainError):
        gf.fit([dict(ref="x", chest_gap=0, height_gap=0, stretch=1,
                     palette_match=True, silhouette_match=True, quick_fit=True,
                     accepted=True)])


def test_edge_size_with_no_close_accepted_wear_is_held(model):
    # chest gap 8, height gap 12, no similar accepted wear record.
    out = model(base(chest_gap=8, height_gap=12, stretch=2))
    assert out["decision"] == "edge"
    assert out["accepted_neighbors"] == 0
    assert out["nearest_accepted"] is False


def test_confident_near_match_is_eligible(model):
    out = model(base(chest_gap=1, height_gap=2))
    assert out["decision"] == "eligible"
    assert out["accepted_neighbors"] >= 1
    assert out["fit_vote"] >= gf.ELIGIBLE_VOTE


def test_wrong_camp_palette_is_ineligible_despite_high_vote(model):
    out = model(base(palette_match=False))
    assert out["decision"] == "ineligible"
    # The vote can still be high; the hard camp-colour rule must override it.
    assert out["fit_vote"] >= 0.9


def test_silhouette_and_quick_change_failures_are_ineligible(model):
    assert model(base(silhouette_match=False))["decision"] == "ineligible"
    assert model(base(quick_fit=False))["decision"] == "ineligible"


def test_single_and_bulk_paths_agree(model):
    feats = [
        base(chest_gap=8, height_gap=12, stretch=2),
        base(chest_gap=1, height_gap=2),
        base(palette_match=False),
        base(chest_gap=15, height_gap=17, stretch=1),
    ]
    bulk = model.decide_many(feats)
    singles = [model(f) for f in feats]
    assert [b["decision"] for b in bulk] == [s["decision"] for s in singles]
    assert [b["fit_vote"] for b in bulk] == pytest.approx(
        [s["fit_vote"] for s in singles]
    )


def test_digest_stable_for_same_history():
    _, d1 = gf.fit(_history())
    _, d2 = gf.fit(_history())
    assert d1 == d2 and len(d1) == 64


def test_decide_many_empty_input(model):
    assert model.decide_many([]) == []


def test_bulk_throughput_budget():
    # 300 historical trials, 200 cases x 40 spares = 8,000 scorings.
    fitted, _ = gf.fit(_history())
    rows = [base(chest_gap=(i % 12), height_gap=(i % 14)) for i in range(8000)]
    import time
    start = time.perf_counter()
    out = fitted.decide_many(rows)
    elapsed = time.perf_counter() - start
    assert len(out) == 8000
    assert elapsed < 20.0
