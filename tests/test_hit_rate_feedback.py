"""Pin the Phase-6 hit-rate feedback loop (predict.feedback -> engine.scoring).

Guarantees: neutral prior until min_n outcomes exist; regime cell preferred over
pattern rollup; scores identical to pre-feedback behavior when hit_rate=None;
deterministic given fixed inputs.
"""
import duckdb
import pytest

from meridian.engine.scoring import DriverInput, score
from meridian.predict.feedback import hit_rate_for, load_hit_rates

CFG = {
    "weights": {"completeness": 0.40, "abnormality": 0.25, "corroboration": 0.15,
                "lead_lag": 0.10, "hit_rate": 0.10},
    "neutral_hit_rate": 0.50,
    "min_residual": 0.05,
    "tier_high": 0.70, "tier_medium": 0.45, "tier_low": 0.20,
}


# ---------------------------------------------------------------- hit_rate_for
def test_regime_cell_preferred_when_sampled():
    table = {("gamma_squeeze", "low_vol_uptrend"): (20, 25),   # 0.80
             ("gamma_squeeze", None): (30, 100)}               # 0.30 rollup
    assert hit_rate_for(table, "gamma_squeeze", "low_vol_uptrend",
                        min_n=25, neutral=0.5) == pytest.approx(0.80)


def test_falls_back_to_pattern_rollup_below_min_n():
    table = {("gamma_squeeze", "low_vol_uptrend"): (5, 6),     # only 6 samples
             ("gamma_squeeze", None): (40, 100)}               # 0.40 rollup, n=100
    assert hit_rate_for(table, "gamma_squeeze", "low_vol_uptrend",
                        min_n=25, neutral=0.5) == pytest.approx(0.40)


def test_falls_back_to_neutral_when_nothing_sampled():
    assert hit_rate_for({}, "price_before_news", "mid_vol_range",
                        min_n=25, neutral=0.5) == 0.5
    table = {("price_before_news", None): (3, 4)}              # n < min_n everywhere
    assert hit_rate_for(table, "price_before_news", None,
                        min_n=25, neutral=0.5) == 0.5


# --------------------------------------------------------------- load_hit_rates
def test_load_hit_rates_aggregates_and_rolls_up():
    con = duckdb.connect(":memory:")
    con.execute("""CREATE TABLE historical_pattern_outcomes (
        firing_id VARCHAR, pattern_id VARCHAR, regime_label VARCHAR,
        horizon VARCHAR, fwd_return DOUBLE, mfe DOUBLE, mae DOUBLE)""")
    rows = (
        [("f%d" % i, "gamma_squeeze", "low_vol_uptrend", "+1d", 0.02, 0.03, -0.01)
         for i in range(3)] +                                   # 3 hits
        [("g%d" % i, "gamma_squeeze", "low_vol_uptrend", "+1d", -0.02, 0.01, -0.03)
         for i in range(1)] +                                   # 1 miss
        [("h%d" % i, "gamma_squeeze", "mid_vol_range", "+1d", 0.01, 0.02, -0.01)
         for i in range(2)] +                                   # 2 hits, other regime
        [("j0", "gamma_squeeze", "low_vol_uptrend", "+3d", 0.10, 0.12, -0.02)]
    )                                                           # other horizon: excluded
    con.executemany("INSERT INTO historical_pattern_outcomes VALUES (?,?,?,?,?,?,?)", rows)

    table = load_hit_rates(con, "+1d")
    assert table[("gamma_squeeze", "low_vol_uptrend")] == (3, 4)
    assert table[("gamma_squeeze", "mid_vol_range")] == (2, 2)
    assert table[("gamma_squeeze", None)] == (5, 6)             # rollup
    con.close()


# -------------------------------------------------------------- score() wiring
def _score(hit_rate):
    return score(completeness=0.8, drivers=[DriverInput("options_flow", 0.6)],
                 corroboration_count=2, lead_lag_strength=0.5,
                 cfg_scoring=CFG, hit_rate=hit_rate)


def test_none_hit_rate_reproduces_neutral_scoring():
    assert _score(None).confidence == _score(0.5).confidence


def test_realized_hit_rate_moves_confidence_by_its_weight():
    lo, hi = _score(0.0), _score(1.0)
    # hit_rate weight is 0.10 of a renormalized 1.0 total -> exactly 0.10 swing
    assert hi.confidence - lo.confidence == pytest.approx(0.10, abs=1e-6)
    assert _score(0.9).confidence > _score(None).confidence > _score(0.1).confidence


def test_hit_rate_is_clamped_and_recorded_in_driver_inputs():
    sr = _score(1.7)   # out-of-range input must clamp to 1.0
    assert sr.drivers[0].inputs["historical_hit_rate"] == 1.0
    sr2 = _score(-3.0)
    assert sr2.drivers[0].inputs["historical_hit_rate"] == 0.0


def test_residual_invariant_holds_with_feedback():
    sr = _score(0.85)
    total = sum(d.weight for d in sr.drivers) + sr.residual
    assert total == pytest.approx(1.0, abs=1e-6)
