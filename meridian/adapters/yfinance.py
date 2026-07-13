"""yfinance adapter: daily OHLCV bars for stocks, sector/index ETFs, and macro indices.

One `DailyBar`/`ETFBar`/`MacroQuote` event per symbol per trade date. NO derived
signals (PriceMove, GapUp, RelVolumeSpike, ...) and NO thresholds — those are
Layer-1 featurization (Phase 2). We only record the objective bar.

Family mapping:
  - universe stocks         -> price_volume   (DailyBar)
  - ETFs role index/sector/theme -> sector_peer (ETFBar)
  - ETFs/indices role macro -> macro          (MacroQuote)
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any
from zoneinfo import ZoneInfo

from .base import Adapter, IngestContext, RawEvent, NormalizedEvent
from ..ingest.clock import market_close_utc, to_utc

_CHUNK = 100  # symbols per yfinance batch request
_INTERVAL_MINUTES = {"1m": 1, "2m": 2, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "1h": 60, "90m": 90}
_YAHOO_CHART_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
_LOG = logging.getLogger("meridian.yfinance")


def interval_minutes(interval: str) -> int:
    return _INTERVAL_MINUTES.get(interval, 5)


_YF_CONFIGURED = False


def configure_yfinance() -> None:
    """Pin yfinance's tz cache to a stable location so it isn't reopened/recreated per call
    (the 'unable to open database file' symptom under fd pressure). Idempotent, best-effort."""
    global _YF_CONFIGURED
    if _YF_CONFIGURED:
        return
    _YF_CONFIGURED = True
    try:
        import pathlib

        import yfinance as yf

        cache = pathlib.Path.home() / ".cache" / "meridian" / "yf_tz"
        cache.mkdir(parents=True, exist_ok=True)
        yf.set_tz_cache_location(str(cache))
    except Exception:
        pass


def _role_to_family(role: str) -> str:
    return "macro" if role == "macro" else "sector_peer"


def _role_to_event_type(role: str) -> str:
    return "MacroQuote" if role == "macro" else "ETFBar"


class YFinanceAdapter(Adapter):
    name = "yfinance"
    source = "yfinance"
    default_family = "price_volume"
    reliability = 0.95
    expected_latency_seconds = 0.0  # EOD bars: event_time is the session close
    priority = 1

    def fetch(self, ctx: IngestContext) -> list[RawEvent]:
        # Targets: stocks (role=stock) + configured ETFs/indices (role from csv).
        targets: dict[str, str] = {s: "stock" for s in ctx.universe_symbols}
        for row in ctx.etfs:
            targets[row["symbol"]] = row.get("role", "sector")

        bars = self._download(list(targets), ctx.trade_date)
        out: list[RawEvent] = []
        for symbol, bar in bars.items():
            payload = {**bar, "role": targets.get(symbol, "stock"), "trade_date": ctx.trade_date.isoformat()}
            out.append(RawEvent(self.source, ctx.now, symbol, payload))
        return out

    def normalize(self, raw: RawEvent, ctx: IngestContext) -> list[NormalizedEvent]:
        role = raw.payload.get("role", "stock")
        trade_date = dt.date.fromisoformat(raw.payload["trade_date"])
        event_time = market_close_utc(trade_date)  # bar settles at the session close
        if role == "stock":
            family, event_type, sector = "price_volume", "DailyBar", ctx.sector_of(raw.ticker)
        else:
            family, event_type, sector = _role_to_family(role), _role_to_event_type(role), None
        payload = {k: raw.payload[k] for k in ("open", "high", "low", "close", "volume") if k in raw.payload}
        payload["role"] = role
        payload["data_source"] = "yfinance"   # provenance (precedence: massive > yfinance)
        return [
            self._event(
                event_type=event_type,
                event_time=event_time,
                ingest_time=raw.ingest_time,
                ticker=raw.ticker,
                family=family,
                sector=sector,
                payload=payload,
            )
        ]

    # --- network ---------------------------------------------------------------
    def _download(self, symbols: list[str], trade_date: dt.date) -> dict[str, dict[str, Any]]:
        """Return {symbol: {open,high,low,close,volume}} for `trade_date`. Resilient
        to per-symbol gaps and feed errors (returns whatever resolved).

        auto_adjust=True: bars are split/dividend-adjusted. Unadjusted closes turn
        splits/spinoffs into fabricated 'abnormal moves' (e.g. a 1:2 split reads as
        -50%), which poisons every downstream return."""
        import yfinance as yf

        start = trade_date
        end = trade_date + dt.timedelta(days=1)
        result: dict[str, dict[str, Any]] = {}
        for i in range(0, len(symbols), _CHUNK):
            chunk = symbols[i : i + _CHUNK]
            try:
                df = yf.download(
                    chunk,
                    start=start.isoformat(),
                    end=end.isoformat(),
                    auto_adjust=True,
                    progress=False,
                    threads=True,
                    group_by="ticker",
                )
            except Exception:
                continue
            result.update(self._extract(df, chunk, trade_date))
        return result

    @staticmethod
    def _extract(df, chunk: list[str], trade_date: dt.date) -> dict[str, dict[str, Any]]:
        import math

        out: dict[str, dict[str, Any]] = {}
        if df is None or len(df) == 0:
            return out
        single = len(chunk) == 1

        def row_for(symbol: str) -> dict[str, Any] | None:
            try:
                sub = df if single else df[symbol]
            except Exception:
                return None
            sub = sub.dropna(how="all")
            if len(sub) == 0:
                return None
            row = sub.iloc[-1]  # the target date's bar
            vals = {
                "open": row.get("Open"),
                "high": row.get("High"),
                "low": row.get("Low"),
                "close": row.get("Close"),
                "volume": row.get("Volume"),
            }
            if vals["close"] is None or (isinstance(vals["close"], float) and math.isnan(vals["close"])):
                return None
            return {k: (float(v) if k != "volume" else int(v)) for k, v in vals.items() if v is not None}

        for symbol in chunk:
            bar = row_for(symbol)
            if bar is not None:
                out[symbol] = bar
        return out

    # --- intraday (Phase 7 / Step A2) ------------------------------------------
    def download_intraday(self, symbols: list[str], date: dt.date,
                          interval: str = "1m") -> dict[str, list[dict[str, Any]]]:
        """Return {symbol: [bar...]} of intraday bars for `date`. Each bar is
        {start (tz-aware), open, high, low, close, volume}. Resilient to gaps.

        Intraday deliberately uses Yahoo's unauthenticated chart endpoint instead of
        yfinance.download.  The latter shares cookie/crumb state across calls; once Yahoo
        rate-limits that state, every symbol can keep failing even while the chart endpoint
        is healthy.  query1/query2 failover and one bounded retry recover transient 429/5xx
        responses without turning a scheduled cycle into an unbounded wait.

        FD hygiene: one requests.Session is reused for the cycle and always closed."""
        import requests

        configure_yfinance()
        out: dict[str, list[dict[str, Any]]] = {}
        session = requests.Session()
        session.headers.update({
            "Accept": "application/json",
            # Yahoo currently rate-limits a fabricated full Chrome UA from this path,
            # while the chart response accepts the neutral UA.
            "User-Agent": "Mozilla/5.0",
        })
        try:
            for symbol in symbols:
                bars = self._download_intraday_chart(session, symbol, date, interval)
                if bars:
                    out[symbol] = bars
        finally:
            session.close()
        missing = sorted(set(symbols) - set(out))
        if missing:
            _LOG.warning("Yahoo intraday returned no bars for %d/%d symbols: %s",
                         len(missing), len(symbols), ",".join(missing))
        return out

    @staticmethod
    def _download_intraday_chart(session, symbol: str, date: dt.date,
                                 interval: str) -> list[dict[str, Any]]:
        """Fetch one symbol with host failover and a single bounded retry."""
        start = dt.datetime.combine(date, dt.time.min, tzinfo=dt.timezone.utc)
        end = start + dt.timedelta(days=1)
        params = {
            "period1": int(start.timestamp()),
            "period2": int(end.timestamp()),
            "interval": interval,
            "includePrePost": "false",
            "events": "div,splits",
        }
        for attempt in range(2):
            for host in _YAHOO_CHART_HOSTS:
                try:
                    response = session.get(
                        f"https://{host}/v8/finance/chart/{symbol}",
                        params=params,
                        timeout=10,
                    )
                    if response.status_code == 200:
                        bars = YFinanceAdapter._chart_bars(response.json(), date)
                        if bars:
                            return bars
                    elif response.status_code not in {429, 500, 502, 503, 504}:
                        response.raise_for_status()
                except Exception as exc:
                    _LOG.debug("Yahoo chart fetch failed for %s via %s: %s",
                               symbol, host, exc)
            if attempt == 0:
                time.sleep(0.5)
        return []

    @staticmethod
    def _chart_bars(payload: dict[str, Any], date: dt.date) -> list[dict[str, Any]]:
        """Pure Yahoo chart JSON -> Meridian bars, restricted to the requested session."""
        chart = payload.get("chart") or {}
        results = chart.get("result") or []
        if not results:
            return []
        result = results[0] or {}
        timestamps = result.get("timestamp") or []
        quotes = ((result.get("indicators") or {}).get("quote") or [])
        if not timestamps or not quotes:
            return []
        quote = quotes[0] or {}
        tz_name = (result.get("meta") or {}).get("exchangeTimezoneName") or "America/New_York"
        try:
            exchange_tz = ZoneInfo(tz_name)
        except Exception:
            exchange_tz = dt.timezone.utc

        bars: list[dict[str, Any]] = []
        for i, epoch in enumerate(timestamps):
            start = dt.datetime.fromtimestamp(epoch, dt.timezone.utc).astimezone(exchange_tz)
            if start.date() != date:
                continue
            close = _at(quote, "close", i)
            if _f(close) is None:
                continue
            bars.append({
                "start": start,
                "open": _f(_at(quote, "open", i)),
                "high": _f(_at(quote, "high", i)),
                "low": _f(_at(quote, "low", i)),
                "close": _f(close),
                "volume": _i(_at(quote, "volume", i)),
            })
        return bars


def _f(v):
    import math
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def _i(v):
    import math
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else int(v)


def _at(mapping: dict[str, Any], key: str, index: int):
    values = mapping.get(key) or []
    return values[index] if index < len(values) else None


def intraday_state_rows(symbol: str, bars: list[dict[str, Any]], interval_min: int) -> list[tuple]:
    """Pure: intraday bars -> ticker_state_1m rows (ts = bar CLOSE time, naive UTC).

    ts = bar start + interval, converted to UTC. ret_1m is the bar-over-bar return;
    rel_volume is the bar volume vs the session's mean bar volume. No-lookahead is the
    caller's job (filter ts <= now). Deterministic; golden-tested.
    """
    bars = sorted(bars, key=lambda b: b["start"])
    vols = [b["volume"] for b in bars if b.get("volume")]
    mean_vol = (sum(vols) / len(vols)) if vols else None
    rows: list[tuple] = []
    prev_close = None
    for b in bars:
        c = b.get("close")
        if c is None:
            continue
        close_ts = to_utc(b["start"] + dt.timedelta(minutes=interval_min)).replace(tzinfo=None)
        h, lo = b.get("high"), b.get("low")
        vwap = (h + lo + c) / 3 if None not in (h, lo) else c
        ret = (c / prev_close - 1.0) if prev_close else float("nan")
        rel = (b["volume"] / mean_vol) if (mean_vol and b.get("volume")) else float("nan")
        rows.append((symbol, close_ts, c, vwap, rel, None, ret))
        prev_close = c
    return rows
