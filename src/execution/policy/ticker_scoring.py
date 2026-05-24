"""ExecutionTickerScoring — 롤링 실측 기반 ticker별 execution 품질 점수.

5개 지표: slippage, spread, partial_fill_rate, latency, fill_completion
가중합 0-100 (높을수록 나쁨). 30분 TTL 캐시.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

_log = logging.getLogger("execution.policy.ticker_scoring")

_LOOKBACK_DAYS = 5
_MIN_FILLS = 10
_CACHE_TTL = 1800.0  # 30분

# 지표 가중치
_W = {
    "slippage":        0.35,
    "spread":          0.25,
    "partial_fill":    0.20,
    "latency":         0.10,
    "fill_completion": 0.10,
}

# 각 지표별 warn/block 기준 (슬리피지·스프레드 bps, latency ms, 비율)
_REF = {
    "slippage_warn":        28.8,
    "slippage_block":       72.5,
    "spread_warn":          34.4,
    "spread_block":         82.2,
    "latency_warn":       1250.0,
    "latency_block":      2681.0,
    "partial_fill_warn":    0.25,
    "partial_fill_block":   0.50,
    "fill_completion_warn": 0.80,   # fill_completion < warn → bad
    "fill_completion_block":0.50,
}


@dataclass
class TickerScore:
    ticker: str
    total: float                          # 0-100
    slippage_score: float
    spread_score: float
    partial_fill_score: float
    latency_score: float
    fill_completion_score: float
    verdict: str                          # ALLOW / WARN / BLOCK
    n_fills: int
    scored_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def is_blocked(self) -> bool:
        return self.verdict == "BLOCK"


class ExecutionTickerScoring:
    """ticker별 execution 품질 점수 산출. Thread-safe."""

    def __init__(self, db_path: Path) -> None:
        self._db = db_path
        self._lock = threading.Lock()
        self._cache: dict[str, TickerScore] = {}
        self._loaded_at: dict[str, float] = {}

    def score(self, ticker: str, *, force: bool = False) -> TickerScore:
        with self._lock:
            loaded_at = self._loaded_at.get(ticker, 0.0)
            if not force and time.monotonic() - loaded_at < _CACHE_TTL:
                cached = self._cache.get(ticker)
                if cached is not None:
                    return cached

        try:
            ts = self._compute(ticker)
        except Exception as e:
            _log.warning("[SCORE] compute failed %s: %s", ticker, e)
            return _unknown_score(ticker)

        with self._lock:
            self._cache[ticker] = ts
            self._loaded_at[ticker] = time.monotonic()
        return ts

    def score_all(self) -> list[TickerScore]:
        """DB 내 활성 ticker 전체 채점."""
        tickers = self._active_tickers()
        return [self.score(t) for t in tickers]

    def _compute(self, ticker: str) -> TickerScore:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=_LOOKBACK_DAYS)
        ).isoformat()

        with self._db_conn() as conn:
            fills = conn.execute(
                """SELECT slippage_bps, fill_qty, fill_price * fill_qty AS fill_value,
                          json_extract(extra, '$.is_partial') AS is_partial
                   FROM fills
                   WHERE ticker = ? AND filled_at > ? AND is_dry_run = 0""",
                (ticker, cutoff),
            ).fetchall()

            spreads = conn.execute(
                """SELECT spread_bps FROM spread_snapshots
                   WHERE ticker = ? AND snapshot_at > ? AND spread_bps IS NOT NULL""",
                (ticker, cutoff),
            ).fetchall()

            latencies = conn.execute(
                """SELECT order_to_fill_ms FROM order_events
                   WHERE ticker = ? AND event_at > ? AND is_dry_run = 0
                     AND order_to_fill_ms IS NOT NULL""",
                (ticker, cutoff),
            ).fetchall()

            orders = conn.execute(
                """SELECT COUNT(DISTINCT order_id) AS n_orders
                   FROM order_events
                   WHERE ticker = ? AND event_at > ? AND is_dry_run = 0""",
                (ticker, cutoff),
            ).fetchone()

        n_fills = len(fills)
        if n_fills < _MIN_FILLS:
            return _unknown_score(ticker, n_fills=n_fills)

        slip_vals = [r[0] for r in fills if r[0] is not None]
        pf_flags  = [1 if r[3] else 0 for r in fills if r[3] is not None]
        spread_vals = [r[0] for r in spreads]
        lat_vals    = [r[0] for r in latencies]
        n_orders    = orders[0] if orders else 0

        slip_mean = _mean(slip_vals)
        spread_mean = _mean(spread_vals)
        lat_p90 = _percentile(lat_vals, 90) if lat_vals else 0.0
        pf_rate = _mean(pf_flags) if pf_flags else 0.0
        fill_completion = n_fills / max(n_orders, 1)  # 주문 대비 체결 수

        s_slip = _ratio_score(slip_mean, _REF["slippage_warn"], _REF["slippage_block"])
        s_spread = _ratio_score(spread_mean, _REF["spread_warn"], _REF["spread_block"])
        s_pf = _ratio_score(pf_rate, _REF["partial_fill_warn"], _REF["partial_fill_block"])
        s_lat = _ratio_score(lat_p90, _REF["latency_warn"], _REF["latency_block"])
        # fill_completion 은 낮을수록 나쁨 → 반전
        fc_bad = 1.0 - min(fill_completion, 1.0)
        fc_warn_bad = 1.0 - _REF["fill_completion_warn"]
        fc_block_bad = 1.0 - _REF["fill_completion_block"]
        s_fc = _ratio_score(fc_bad, fc_warn_bad, fc_block_bad)

        total = (
            _W["slippage"]        * s_slip +
            _W["spread"]          * s_spread +
            _W["partial_fill"]    * s_pf +
            _W["latency"]         * s_lat +
            _W["fill_completion"] * s_fc
        )
        total = round(total, 2)

        if total >= 75.0:
            verdict = "BLOCK"
        elif total >= 40.0:
            verdict = "WARN"
        else:
            verdict = "ALLOW"

        ts = TickerScore(
            ticker=ticker,
            total=total,
            slippage_score=round(s_slip, 2),
            spread_score=round(s_spread, 2),
            partial_fill_score=round(s_pf, 2),
            latency_score=round(s_lat, 2),
            fill_completion_score=round(s_fc, 2),
            verdict=verdict,
            n_fills=n_fills,
        )
        _log.info(
            "[SCORE] %s total=%.1f slip=%.1f spread=%.1f pf=%.1f lat=%.1f fc=%.1f → %s",
            ticker, total, s_slip, s_spread, s_pf, s_lat, s_fc, verdict,
        )
        return ts

    def _active_tickers(self) -> list[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=_LOOKBACK_DAYS)).isoformat()
        with self._db_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT ticker FROM fills WHERE filled_at > ? AND is_dry_run=0",
                (cutoff,),
            ).fetchall()
        return [r[0] for r in rows]

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


# ── 유틸 ───────────────────────────────────────────────────────────────────────

def _ratio_score(val: float, warn: float, block: float) -> float:
    if val >= block:
        return 100.0
    if val >= warn:
        return 50.0 + 50.0 * (val - warn) / max(block - warn, 1e-9)
    return 50.0 * val / max(warn, 1e-9)


def _mean(lst: list) -> float:
    return sum(lst) / len(lst) if lst else 0.0


def _percentile(lst: list, p: float) -> float:
    if not lst:
        return 0.0
    s = sorted(lst)
    idx = int(len(s) * p / 100)
    return float(s[min(idx, len(s) - 1)])


def _unknown_score(ticker: str, *, n_fills: int = 0) -> TickerScore:
    return TickerScore(
        ticker=ticker, total=20.0,
        slippage_score=20.0, spread_score=20.0,
        partial_fill_score=20.0, latency_score=20.0,
        fill_completion_score=20.0,
        verdict="ALLOW", n_fills=n_fills,
    )
