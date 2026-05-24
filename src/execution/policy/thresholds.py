"""DynamicThresholdEngine — 실측 fills/spread 기반 rolling percentile threshold.

실측 calibration (2026-05-19~24):
  slippage p75=28.8bps  p95=72.5bps
  spread   p50=17.3bps  p95=82.2bps
  latency  p90=1250ms   p95=1511ms

15분마다 자동 재보정.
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

_log = logging.getLogger("execution.policy.thresholds")

# ── Hard bounds (재보정 실패 시 폴백) ──────────────────────────────────────────
_HARD_MIN_SLIP_WARN = 10.0
_HARD_MAX_SLIP_WARN = 100.0
_HARD_MIN_SLIP_BLOCK = 30.0
_HARD_MAX_SLIP_BLOCK = 200.0
_HARD_MIN_SPREAD_WARN = 15.0
_HARD_MAX_SPREAD_BLOCK = 300.0
_HARD_MIN_LAT_WARN = 500.0
_HARD_MAX_LAT_BLOCK = 30_000.0

# ── 초기 seed 값 (실측 기반) ─────────────────────────────────────────────────
_SEED_THRESHOLDS = {
    "slippage_warn_bps":  28.8,
    "slippage_block_bps": 72.5,
    "spread_warn_bps":    34.4,
    "spread_block_bps":   82.2,
    "latency_warn_ms":    1_250.0,
    "latency_block_ms":   2_681.0,
    "partial_fill_warn":  0.25,
    "partial_fill_block": 0.50,
}


@dataclass
class ThresholdSet:
    slippage_warn_bps: float = 28.8
    slippage_block_bps: float = 72.5
    spread_warn_bps: float = 34.4
    spread_block_bps: float = 82.2
    latency_warn_ms: float = 1_250.0
    latency_block_ms: float = 2_681.0
    partial_fill_warn: float = 0.25
    partial_fill_block: float = 0.50
    calibrated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    n_fills: int = 0

    def slippage_verdict(self, bps: float) -> str:
        if bps >= self.slippage_block_bps:
            return "BLOCK"
        if bps >= self.slippage_warn_bps:
            return "WARN"
        return "ALLOW"

    def spread_verdict(self, bps: float) -> str:
        if bps >= self.spread_block_bps:
            return "BLOCK"
        if bps >= self.spread_warn_bps:
            return "WARN"
        return "ALLOW"

    def latency_verdict(self, ms: float) -> str:
        if ms >= self.latency_block_ms:
            return "BLOCK"
        if ms >= self.latency_warn_ms:
            return "WARN"
        return "ALLOW"


class DynamicThresholdEngine:
    """rolling fills 기반 자동 재보정 threshold 엔진. Thread-safe."""

    def __init__(
        self,
        db_path: Path,
        lookback_days: int = 5,
        min_fills_for_calibration: int = 30,
        refresh_interval_sec: float = 900.0,
    ) -> None:
        self._db = db_path
        self._lookback = lookback_days
        self._min_fills = min_fills_for_calibration
        self._refresh_interval = refresh_interval_sec
        self._lock = threading.RLock()
        # ticker별 + 전체(__all__) 캐시
        self._cache: dict[str, ThresholdSet] = {}
        self._last_refresh: dict[str, float] = {}

    def get(self, ticker: Optional[str] = None) -> ThresholdSet:
        """ticker별 (없으면 전체) threshold 반환. 만료 시 자동 재보정."""
        key = ticker or "__all__"
        if self._needs_refresh(key):
            self._recalibrate(key, ticker)
        with self._lock:
            return self._cache.get(key, ThresholdSet())

    def force_recalibrate(self, ticker: Optional[str] = None) -> ThresholdSet:
        key = ticker or "__all__"
        self._recalibrate(key, ticker)
        with self._lock:
            return self._cache.get(key, ThresholdSet())

    def _needs_refresh(self, key: str) -> bool:
        with self._lock:
            last = self._last_refresh.get(key, 0.0)
        return time.monotonic() - last > self._refresh_interval

    def _recalibrate(self, key: str, ticker: Optional[str]) -> None:
        try:
            ts = self._load_and_compute(ticker)
            with self._lock:
                self._cache[key] = ts
                self._last_refresh[key] = time.monotonic()
            _log.info(
                "[THRESHOLD] recalibrated key=%s n=%d slip_warn=%.1f slip_block=%.1f "
                "spread_warn=%.1f spread_block=%.1f",
                key, ts.n_fills,
                ts.slippage_warn_bps, ts.slippage_block_bps,
                ts.spread_warn_bps, ts.spread_block_bps,
            )
        except Exception as e:
            _log.warning("[THRESHOLD] recalibration failed key=%s: %s — keeping previous", key, e)

    def _load_and_compute(self, ticker: Optional[str]) -> ThresholdSet:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self._lookback)).isoformat()
        ticker_filter = "AND ticker = ?" if ticker else ""
        params_base = (cutoff, ticker) if ticker else (cutoff,)

        with self._db_conn() as conn:
            slips = conn.execute(
                f"""SELECT slippage_bps FROM fills
                    WHERE filled_at > ? {ticker_filter}
                      AND is_dry_run=0 AND slippage_bps IS NOT NULL
                    ORDER BY slippage_bps""",
                params_base,
            ).fetchall()
            spreads = conn.execute(
                f"""SELECT spread_bps FROM spread_snapshots
                    WHERE snapshot_at > ? {ticker_filter}
                      AND spread_bps IS NOT NULL
                    ORDER BY spread_bps""",
                params_base,
            ).fetchall()
            lats = conn.execute(
                f"""SELECT order_to_fill_ms FROM order_events
                    WHERE event_at > ? {ticker_filter}
                      AND is_dry_run=0 AND order_to_fill_ms IS NOT NULL
                    ORDER BY order_to_fill_ms""",
                params_base,
            ).fetchall()
            pf_rows = conn.execute(
                f"""SELECT json_extract(extra, '$.is_partial') as is_partial
                    FROM fills
                    WHERE filled_at > ? {ticker_filter}
                      AND is_dry_run=0 AND extra IS NOT NULL""",
                params_base,
            ).fetchall()

        slip_vals = [r[0] for r in slips if r[0] is not None]
        spread_vals = [r[0] for r in spreads if r[0] is not None]
        lat_vals = [r[0] for r in lats if r[0] is not None]
        pf_flags = [1 if r[0] else 0 for r in pf_rows if r[0] is not None]

        n_fills = len(slip_vals)
        if n_fills < self._min_fills:
            _log.debug("[THRESHOLD] insufficient fills n=%d < %d, using seed", n_fills, self._min_fills)
            return ThresholdSet(n_fills=n_fills)

        def _pct(lst: list, p: float) -> float:
            if not lst:
                return 0.0
            idx = int(len(lst) * p / 100)
            return float(lst[min(idx, len(lst) - 1)])

        slip_warn = _clamp(_pct(slip_vals, 75), _HARD_MIN_SLIP_WARN, _HARD_MAX_SLIP_WARN)
        slip_block = _clamp(_pct(slip_vals, 95), _HARD_MIN_SLIP_BLOCK, _HARD_MAX_SLIP_BLOCK)
        spread_warn = _clamp(_pct(spread_vals, 75) if spread_vals else _SEED_THRESHOLDS["spread_warn_bps"],
                             _HARD_MIN_SPREAD_WARN, _HARD_MAX_SPREAD_BLOCK)
        spread_block = _clamp(_pct(spread_vals, 95) if spread_vals else _SEED_THRESHOLDS["spread_block_bps"],
                              spread_warn * 1.5, _HARD_MAX_SPREAD_BLOCK)
        lat_warn = _clamp(_pct(lat_vals, 90) if lat_vals else _SEED_THRESHOLDS["latency_warn_ms"],
                          _HARD_MIN_LAT_WARN, _HARD_MAX_LAT_BLOCK)
        lat_block = _clamp(_pct(lat_vals, 99) if lat_vals else _SEED_THRESHOLDS["latency_block_ms"],
                           lat_warn * 1.5, _HARD_MAX_LAT_BLOCK)
        pf_rate = sum(pf_flags) / len(pf_flags) if pf_flags else 0.25

        return ThresholdSet(
            slippage_warn_bps=round(slip_warn, 2),
            slippage_block_bps=round(slip_block, 2),
            spread_warn_bps=round(spread_warn, 2),
            spread_block_bps=round(spread_block, 2),
            latency_warn_ms=round(lat_warn, 0),
            latency_block_ms=round(lat_block, 0),
            partial_fill_warn=min(max(pf_rate * 1.5, 0.15), 0.60),
            partial_fill_block=min(max(pf_rate * 2.5, 0.30), 0.80),
            n_fills=n_fills,
        )

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))
