"""FactorDecayMonitor — IC/Sharpe 감쇠, live alpha decay, crowding 감지.

측정 항목:
  1. IC decay curve      — horizon별 Information Coefficient 감쇠
  2. Sharpe decay        — 보유 기간별 위험조정수익 감쇠
  3. live alpha decay    — 실전 rolling IC vs backtest IC 비교
  4. regime-specific     — BULL/BEAR/SIDEWAYS별 반감기 분리
  5. crowding suspicion  — factor 간 상관관계 기반 crowd 신호

IC 반감기 추정: IC(h) ≈ IC(1) × exp(-λh) → h½ = ln(2)/λ
DB 저장: factor_decay_log 테이블 (migration 008)
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_DEFAULT_HORIZONS = [1, 5, 10, 20, 60]
_MIN_SAMPLE_SIZE = 10
_CROWDING_CORR_THRESHOLD = 0.70


@dataclass
class ICDecayPoint:
    horizon_days: int
    ic: float
    sample_size: int
    regime: str = "ALL"


@dataclass
class SharpDecayPoint:
    horizon_days: int
    sharpe: float
    sample_size: int


@dataclass
class ICDecayCurve:
    factor_name: str
    regime: str
    points: list[ICDecayPoint]
    half_life_days: Optional[float]      # None이면 단조 감쇠 없음 (항상 양수 아님)
    is_monotone_decay: bool

    def ic_at(self, horizon: int) -> Optional[float]:
        for p in self.points:
            if p.horizon_days == horizon:
                return p.ic
        return None


@dataclass
class CrowdingAlert:
    factor_a: str
    factor_b: str
    correlation: float
    severity: str   # WARNING | CRITICAL


@dataclass
class LiveDecayReport:
    factor_name: str
    backtest_ic: float
    live_rolling_ics: list[tuple[str, float]]   # [(period_label, ic), ...]
    decay_ratio: float                          # live_avg_ic / backtest_ic
    is_decayed: bool                            # decay_ratio < 0.5


class FactorDecayMonitor:
    """IC 감쇠 추적 및 crowding 감지.

    사용법:
        monitor = FactorDecayMonitor()
        monitor.init()

        curve = monitor.compute_ic_decay(
            factor_values=factor_series,      # pd.Series: index=date
            forward_returns=returns_series,   # pd.Series: index=date, values=T+h return
            factor_name="gap_pct",
            horizons=[1, 5, 10, 20],
        )
        print(f"IC half-life: {curve.half_life_days:.1f}d")

        alerts = monitor.detect_crowding(factor_corr_matrix)
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db = db_path

    def init(self) -> None:
        with self._rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS factor_decay_log (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id TEXT NOT NULL,
                    factor_name   TEXT NOT NULL,
                    horizon_days  INTEGER NOT NULL,
                    ic            REAL NOT NULL,
                    half_life_days REAL,
                    sample_size   INTEGER,
                    regime        TEXT NOT NULL DEFAULT 'ALL',
                    measured_at   TEXT NOT NULL,
                    UNIQUE(experiment_id, factor_name, horizon_days, regime)
                );
                CREATE INDEX IF NOT EXISTS idx_fdecay_exp
                    ON factor_decay_log(experiment_id);
            """)

    def compute_ic_decay(
        self,
        factor_values: pd.Series,
        forward_returns: pd.Series,
        factor_name: str,
        horizons: list[int] = _DEFAULT_HORIZONS,
        regime: str = "ALL",
        experiment_id: Optional[str] = None,
    ) -> ICDecayCurve:
        """horizon별 IC 계산 및 반감기 추정.

        forward_returns: index=date, values=해당 horizon의 누적 수익률
        (horizon 1 → 다음 날 수익률, horizon 5 → 다음 주 수익률 등)
        """
        points: list[ICDecayPoint] = []

        base_aligned = pd.DataFrame({
            "factor": factor_values,
            "ret_h1": forward_returns,
        }).dropna()

        if len(base_aligned) < _MIN_SAMPLE_SIZE:
            return ICDecayCurve(
                factor_name=factor_name, regime=regime,
                points=[], half_life_days=None, is_monotone_decay=False,
            )

        for h in sorted(horizons):
            # h-period forward return: shift factor back by h-1 so factor[t] predicts ret[t+h]
            aligned = pd.DataFrame({
                "factor": factor_values,
                "ret": forward_returns.shift(-(h - 1)),
            }).dropna()
            if len(aligned) < _MIN_SAMPLE_SIZE:
                continue
            ic = _pearson(aligned["factor"].tolist(), aligned["ret"].tolist())
            points.append(ICDecayPoint(
                horizon_days=h, ic=round(ic, 5),
                sample_size=len(aligned), regime=regime,
            ))

        half_life = self._estimate_half_life(points)
        is_monotone = self._check_monotone_decay(points)

        curve = ICDecayCurve(
            factor_name=factor_name, regime=regime,
            points=points, half_life_days=half_life, is_monotone_decay=is_monotone,
        )

        if experiment_id:
            self._persist_decay(experiment_id, factor_name, curve)

        return curve

    def compute_sharpe_decay(
        self,
        daily_returns: pd.Series,
        horizons: list[int] = _DEFAULT_HORIZONS,
        annual_factor: int = 252,
    ) -> list[SharpDecayPoint]:
        """보유 기간별 Sharpe 계산. 단기 전략의 장기 보유 성능 감쇠 확인."""
        results = []
        for h in sorted(horizons):
            # h-day cumulative returns
            rolling = daily_returns.rolling(h).sum().dropna()
            if len(rolling) < _MIN_SAMPLE_SIZE:
                continue
            mu = rolling.mean()
            sigma = rolling.std()
            if sigma < 1e-10:
                continue
            # annualize: multiply by sqrt(annual_factor/h)
            sharpe = (mu / sigma) * math.sqrt(annual_factor / h)
            results.append(SharpDecayPoint(
                horizon_days=h, sharpe=round(sharpe, 4), sample_size=len(rolling)
            ))
        return results

    def compute_regime_decay(
        self,
        factor_values: pd.Series,
        forward_returns: pd.Series,
        regime_series: pd.Series,          # index=date, values="BULL"|"BEAR"|"SIDEWAYS"
        factor_name: str,
        horizons: list[int] = _DEFAULT_HORIZONS,
        experiment_id: Optional[str] = None,
    ) -> dict[str, ICDecayCurve]:
        """레짐별 IC 감쇠 곡선 분리 계산."""
        curves: dict[str, ICDecayCurve] = {}
        aligned = pd.DataFrame({
            "factor": factor_values,
            "ret": forward_returns,
            "regime": regime_series,
        }).dropna()

        for regime in aligned["regime"].unique():
            subset = aligned[aligned["regime"] == regime]
            curve = self.compute_ic_decay(
                factor_values=subset["factor"],
                forward_returns=subset["ret"],
                factor_name=factor_name,
                horizons=horizons,
                regime=str(regime),
                experiment_id=experiment_id,
            )
            curves[str(regime)] = curve
        return curves

    def detect_crowding(
        self,
        factor_corr_matrix: pd.DataFrame,    # factor × factor correlation
    ) -> list[CrowdingAlert]:
        """factor 간 상관계수 기반 crowding 감지.

        corr > 0.85 → CRITICAL (crowd trade 붕괴 위험)
        corr > 0.70 → WARNING
        """
        alerts = []
        factors = factor_corr_matrix.columns.tolist()
        for i, fa in enumerate(factors):
            for j, fb in enumerate(factors):
                if j <= i:
                    continue
                corr = factor_corr_matrix.loc[fa, fb]
                if not math.isfinite(corr):
                    continue
                if abs(corr) > 0.85:
                    alerts.append(CrowdingAlert(
                        factor_a=fa, factor_b=fb,
                        correlation=round(corr, 4), severity="CRITICAL",
                    ))
                elif abs(corr) > _CROWDING_CORR_THRESHOLD:
                    alerts.append(CrowdingAlert(
                        factor_a=fa, factor_b=fb,
                        correlation=round(corr, 4), severity="WARNING",
                    ))
        return alerts

    def compute_live_decay(
        self,
        factor_name: str,
        backtest_ic: float,
        live_factor_values: pd.Series,
        live_forward_returns: pd.Series,
        rolling_window: int = 30,
    ) -> LiveDecayReport:
        """live rolling IC vs backtest IC 비교.

        live_ic_avg / backtest_ic < 0.5 → 알파 소멸 경고.
        """
        points = []
        factor = live_factor_values.dropna()
        rets = live_forward_returns.dropna()
        aligned = pd.DataFrame({"f": factor, "r": rets}).dropna()

        if len(aligned) >= rolling_window:
            for start_idx in range(0, len(aligned) - rolling_window + 1, rolling_window // 2):
                window = aligned.iloc[start_idx: start_idx + rolling_window]
                ic = _pearson(window["f"].tolist(), window["r"].tolist())
                label = str(window.index[0])[:10] if hasattr(window.index[0], '__str__') else str(start_idx)
                points.append((label, round(ic, 5)))

        live_avg = sum(ic for _, ic in points) / max(len(points), 1) if points else 0.0
        decay_ratio = live_avg / backtest_ic if abs(backtest_ic) > 1e-10 else 0.0

        return LiveDecayReport(
            factor_name=factor_name,
            backtest_ic=round(backtest_ic, 5),
            live_rolling_ics=points,
            decay_ratio=round(decay_ratio, 4),
            is_decayed=decay_ratio < 0.5,
        )

    def _estimate_half_life(self, points: list[ICDecayPoint]) -> Optional[float]:
        """IC(h) = IC(1) × exp(-λh) 에서 λ 추정 → h½ = ln(2)/λ."""
        pos_points = [(p.horizon_days, p.ic) for p in points if p.ic > 0]
        if len(pos_points) < 2:
            return None
        # ln(IC(h)) = ln(IC(1)) - λ*h → linear regression of (h, ln(IC))
        xs = [h for h, _ in pos_points]
        ys = [math.log(ic) for _, ic in pos_points]
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        denom = sum((x - mx) ** 2 for x in xs)
        if abs(denom) < 1e-10:
            return None
        lam = -num / denom   # slope of ln(IC) vs h is -λ
        if lam <= 0:
            return None
        return round(math.log(2) / lam, 2)

    def _check_monotone_decay(self, points: list[ICDecayPoint]) -> bool:
        if len(points) < 2:
            return False
        ics = [p.ic for p in sorted(points, key=lambda p: p.horizon_days)]
        return all(ics[i] >= ics[i + 1] for i in range(len(ics) - 1))

    def _persist_decay(
        self, experiment_id: str, factor_name: str, curve: ICDecayCurve
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._rw() as conn:
                for pt in curve.points:
                    conn.execute(
                        "INSERT OR REPLACE INTO factor_decay_log "
                        "(experiment_id,factor_name,horizon_days,ic,half_life_days,"
                        "sample_size,regime,measured_at) VALUES (?,?,?,?,?,?,?,?)",
                        (experiment_id, factor_name, pt.horizon_days, pt.ic,
                         curve.half_life_days, pt.sample_size, curve.regime, now),
                    )
        except Exception:
            pass

    def _rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx < 1e-10 or dy < 1e-10:
        return 0.0
    return num / (dx * dy)
