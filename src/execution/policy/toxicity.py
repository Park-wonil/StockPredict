"""ToxicityDetector — 5개 차원의 execution toxicity 실시간 탐지.

각 component 0-100점 (높을수록 toxic).
가중합으로 최종 aggregate toxicity score 산출.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

from src.execution.policy.thresholds import DynamicThresholdEngine, ThresholdSet

_log = logging.getLogger("execution.policy.toxicity")

# 가중치
_WEIGHTS = {
    "spread": 0.30,
    "liquidity": 0.25,
    "slippage": 0.25,
    "latency": 0.10,
    "partial_fill": 0.10,
}

# 심각도 임계값
_SEV_CRITICAL = 75.0
_SEV_HIGH = 50.0
_SEV_MEDIUM = 25.0

# 최근 N건 롤링 윈도우
_ROLLING_FILLS = 20
_LOOKBACK_MIN = 60  # 1시간


@dataclass
class ComponentScore:
    name: str
    score: float           # 0-100 (높을수록 toxic)
    current_value: float
    threshold_warn: float
    threshold_block: float
    verdict: str           # OK / WARN / BLOCK

    @property
    def severity(self) -> str:
        if self.score >= _SEV_CRITICAL:
            return "CRITICAL"
        if self.score >= _SEV_HIGH:
            return "HIGH"
        if self.score >= _SEV_MEDIUM:
            return "MEDIUM"
        return "LOW"


@dataclass
class ToxicityResult:
    ticker: str
    aggregate: float                          # 0-100
    components: dict[str, ComponentScore] = field(default_factory=dict)
    regime: str = "NORMAL"
    detected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def severity(self) -> str:
        if self.aggregate >= _SEV_CRITICAL:
            return "CRITICAL"
        if self.aggregate >= _SEV_HIGH:
            return "HIGH"
        if self.aggregate >= _SEV_MEDIUM:
            return "MEDIUM"
        return "LOW"

    @property
    def is_toxic(self) -> bool:
        return self.aggregate >= _SEV_HIGH

    @property
    def worst_component(self) -> Optional[str]:
        if not self.components:
            return None
        return max(self.components, key=lambda k: self.components[k].score)

    def primary_reason(self) -> str:
        w = self.worst_component
        if not w or w not in self.components:
            return "aggregate toxicity elevated"
        c = self.components[w]
        return f"{w} toxicity: {c.current_value:.1f} (threshold={c.threshold_warn:.1f})"


class ToxicityDetector:
    """실시간 + 이력 기반 5차원 toxicity 탐지. Thread-safe."""

    def __init__(self, db_path: Path, threshold_engine: DynamicThresholdEngine) -> None:
        self._db = db_path
        self._thresholds = threshold_engine
        self._lock = threading.Lock()
        # ticker별 최근 fills 캐시 {ticker: [(slippage_bps, partial, latency_ms, ts)]}
        self._rolling_cache: dict[str, list] = {}
        self._cache_loaded_at: dict[str, float] = {}

    def score(
        self,
        ticker: str,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        regime: str = "NORMAL",
    ) -> ToxicityResult:
        ts = self._thresholds.get(ticker)
        rolling = self._get_rolling(ticker)

        components: dict[str, ComponentScore] = {
            "spread": self._spread_toxicity(orderbook, ts),
            "liquidity": self._liquidity_toxicity(orderbook, ts),
            "slippage": self._slippage_toxicity(rolling, ts),
            "latency": self._latency_toxicity(rolling, ts),
            "partial_fill": self._partial_fill_toxicity(rolling, ts),
        }

        aggregate = sum(
            _WEIGHTS[name] * comp.score for name, comp in components.items()
        )
        result = ToxicityResult(
            ticker=ticker,
            aggregate=round(aggregate, 2),
            components=components,
            regime=regime,
        )
        _log.debug(
            "[TOX] %s agg=%.1f spread=%.1f liq=%.1f slip=%.1f lat=%.1f pf=%.1f",
            ticker, aggregate,
            components["spread"].score, components["liquidity"].score,
            components["slippage"].score, components["latency"].score,
            components["partial_fill"].score,
        )
        return result

    # ── 5개 컴포넌트 ────────────────────────────────────────────────────────────

    def _spread_toxicity(
        self, orderbook: Optional[dict], ts: ThresholdSet
    ) -> ComponentScore:
        spread = _ob_spread_bps(orderbook)
        if spread is None:
            return _unknown_component("spread")

        if spread >= ts.spread_block_bps:
            score = 100.0
            verdict = "BLOCK"
        elif spread >= ts.spread_warn_bps:
            # 선형 보간
            score = 50.0 + 50.0 * (spread - ts.spread_warn_bps) / max(
                ts.spread_block_bps - ts.spread_warn_bps, 1.0
            )
            verdict = "WARN"
        else:
            score = 50.0 * spread / max(ts.spread_warn_bps, 1.0)
            verdict = "OK"

        return ComponentScore(
            name="spread", score=round(score, 2),
            current_value=spread,
            threshold_warn=ts.spread_warn_bps,
            threshold_block=ts.spread_block_bps,
            verdict=verdict,
        )

    def _liquidity_toxicity(
        self, orderbook: Optional[dict], ts: ThresholdSet
    ) -> ComponentScore:
        if not orderbook:
            return _unknown_component("liquidity")

        depth_ratio = _safe_float(orderbook.get("depth_ratio"))
        if depth_ratio is None:
            return _unknown_component("liquidity")

        # depth_ratio < 1 → 반대호가 부족 → toxic
        if depth_ratio < 0.5:
            score, verdict = 90.0, "BLOCK"
        elif depth_ratio < 1.0:
            score = 60.0 + 30.0 * (1.0 - depth_ratio) / 0.5
            verdict = "WARN"
        elif depth_ratio < 2.0:
            score = 30.0 * (2.0 - depth_ratio)
            verdict = "OK"
        else:
            score, verdict = 0.0, "OK"

        return ComponentScore(
            name="liquidity", score=round(score, 2),
            current_value=depth_ratio,
            threshold_warn=1.0, threshold_block=0.5,
            verdict=verdict,
        )

    def _slippage_toxicity(
        self, rolling: list, ts: ThresholdSet
    ) -> ComponentScore:
        slippages = [r["slippage_bps"] for r in rolling if r.get("slippage_bps") is not None]
        if not slippages:
            return _unknown_component("slippage")

        recent_mean = sum(slippages) / len(slippages)
        score = _ratio_score(recent_mean, ts.slippage_warn_bps, ts.slippage_block_bps)
        verdict = ts.slippage_verdict(recent_mean)

        return ComponentScore(
            name="slippage", score=round(score, 2),
            current_value=round(recent_mean, 2),
            threshold_warn=ts.slippage_warn_bps,
            threshold_block=ts.slippage_block_bps,
            verdict=verdict,
        )

    def _latency_toxicity(
        self, rolling: list, ts: ThresholdSet
    ) -> ComponentScore:
        lats = [r["latency_ms"] for r in rolling if r.get("latency_ms") is not None]
        if not lats:
            return _unknown_component("latency")

        recent_p90 = sorted(lats)[int(len(lats) * 0.9)]
        score = _ratio_score(recent_p90, ts.latency_warn_ms, ts.latency_block_ms)
        verdict = ts.latency_verdict(recent_p90)

        return ComponentScore(
            name="latency", score=round(score, 2),
            current_value=round(recent_p90, 0),
            threshold_warn=ts.latency_warn_ms,
            threshold_block=ts.latency_block_ms,
            verdict=verdict,
        )

    def _partial_fill_toxicity(
        self, rolling: list, ts: ThresholdSet
    ) -> ComponentScore:
        pf_flags = [r["is_partial"] for r in rolling if "is_partial" in r]
        if not pf_flags:
            return _unknown_component("partial_fill")

        pf_rate = sum(pf_flags) / len(pf_flags)
        score = _ratio_score(pf_rate, ts.partial_fill_warn, ts.partial_fill_block)
        verdict = "BLOCK" if pf_rate >= ts.partial_fill_block else (
            "WARN" if pf_rate >= ts.partial_fill_warn else "OK"
        )

        return ComponentScore(
            name="partial_fill", score=round(score, 2),
            current_value=round(pf_rate, 4),
            threshold_warn=ts.partial_fill_warn,
            threshold_block=ts.partial_fill_block,
            verdict=verdict,
        )

    # ── 롤링 캐시 ───────────────────────────────────────────────────────────────

    def _get_rolling(self, ticker: str) -> list:
        """최근 N fills 롤링 캐시 (5분 TTL)."""
        import time
        with self._lock:
            loaded_at = self._cache_loaded_at.get(ticker, 0.0)
            if time.monotonic() - loaded_at < 300.0:
                return self._rolling_cache.get(ticker, [])

        try:
            rows = self._load_rolling(ticker)
        except Exception as e:
            _log.debug("[TOX] rolling load failed %s: %s", ticker, e)
            return self._rolling_cache.get(ticker, [])

        import time as _time
        with self._lock:
            self._rolling_cache[ticker] = rows
            self._cache_loaded_at[ticker] = _time.monotonic()
        return rows

    def _load_rolling(self, ticker: str) -> list:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(minutes=_LOOKBACK_MIN)
        ).isoformat()
        with self._db_conn() as conn:
            rows = conn.execute(
                """SELECT f.slippage_bps,
                          json_extract(f.extra, '$.is_partial') as is_partial,
                          e.order_to_fill_ms as latency_ms
                   FROM fills f
                   LEFT JOIN order_events e ON f.order_id = e.order_id
                     AND e.event_type = 'FILLED'
                   WHERE f.ticker = ? AND f.filled_at > ? AND f.is_dry_run=0
                   ORDER BY f.id DESC LIMIT ?""",
                (ticker, cutoff, _ROLLING_FILLS),
            ).fetchall()
        return [
            {
                "slippage_bps": r[0],
                "is_partial": bool(r[1]) if r[1] is not None else None,
                "latency_ms": r[2],
            }
            for r in rows
        ]

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


# ── 유틸 ───────────────────────────────────────────────────────────────────────

def _unknown_component(name: str) -> ComponentScore:
    return ComponentScore(
        name=name, score=20.0, current_value=0.0,
        threshold_warn=0.0, threshold_block=0.0, verdict="OK",
    )


def _ratio_score(val: float, warn: float, block: float) -> float:
    if val >= block:
        return 100.0
    if val >= warn:
        return 50.0 + 50.0 * (val - warn) / max(block - warn, 1e-9)
    return 50.0 * val / max(warn, 1e-9)


def _ob_spread_bps(ob: Optional[dict]) -> Optional[float]:
    if not ob:
        return None
    explicit = _safe_float(ob.get("spread_bps") or ob.get("spread_pct"))
    if explicit:
        return explicit
    bid = _safe_float(ob.get("best_bid"))
    ask = _safe_float(ob.get("best_ask"))
    if bid and ask and bid > 0:
        return (ask - bid) / bid * 10_000
    return None


def _safe_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None
