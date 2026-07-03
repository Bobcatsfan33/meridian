"""Outcome feedback into live scoring — closes the ROADMAP §12 learning loop.

Turns `historical_pattern_outcomes` (written nightly by predict.label) into the
`hit_rate` feature consumed by engine.scoring, so pattern confidence learns from
what actually happened instead of a fixed neutral prior.

Honesty / no-lookahead guarantees:
  - Outcomes are labeled ONLY from prices after each firing (predict.label), so
    a firing scored today can never see its own outcome.
  - A (pattern, regime) cell contributes only once it has `hit_rate_min_n`
    samples; below that we fall back to the pattern's all-regime rate, and
    below that to the configured neutral prior (0.5) — the pre-feedback
    behavior. Scores therefore change only where evidence has accumulated.
  - Deterministic given a fixed database; golden tests stay reproducible.

Config (engine.scoring in config/config.yaml):
  hit_rate_horizon: which labeled horizon feeds scoring (default "+1d")
  hit_rate_min_n:   minimum samples before a rate is trusted (default 25)
  neutral_hit_rate: the fallback prior (default 0.5)
"""
from __future__ import annotations

HitRateTable = dict[tuple[str, str | None], tuple[int, int]]


def load_hit_rates(con, horizon: str) -> HitRateTable:
    """Aggregate realized directional hit-rates from historical_pattern_outcomes.

    Returns {(pattern_id, regime_label): (hits, n)} with an all-regime rollup
    stored under (pattern_id, None).
    """
    rows = con.execute(
        "SELECT pattern_id, regime_label, COUNT(*) AS n, "
        "SUM(CASE WHEN fwd_return > 0 THEN 1 ELSE 0 END) AS hits "
        "FROM historical_pattern_outcomes WHERE horizon = ? "
        "GROUP BY pattern_id, regime_label", [horizon]).fetchall()
    table: HitRateTable = {}
    for pid, regime, n, hits in rows:
        h, cnt = int(hits or 0), int(n or 0)
        table[(pid, regime)] = (h, cnt)
        roll_h, roll_n = table.get((pid, None), (0, 0))
        table[(pid, None)] = (roll_h + h, roll_n + cnt)
    return table


def hit_rate_for(table: HitRateTable, pattern_id: str, regime_label: str | None,
                 *, min_n: int, neutral: float) -> float:
    """Hit-rate for (pattern, regime) with honest fallbacks.

    Prefer the regime-conditioned cell, then the pattern's all-regime rollup;
    any cell with fewer than `min_n` outcomes is ignored. Final fallback is the
    neutral prior (identical to pre-feedback scoring).
    """
    for key in ((pattern_id, regime_label), (pattern_id, None)):
        hits, n = table.get(key, (0, 0))
        if n >= min_n:
            return hits / n
    return float(neutral)
