"""RegimeRobustnessValidator — 레짐 조건별 전략 강건성 검증.

검증 대상:
  1. bull/bear/sideways — 국면별 Sharpe, 수익률, MDD
  2. volatility_expansion — 30일 실현변동성 > 25% 기간
  3. liquidity_crisis — 거래량 < 60일 평균의 50% 기간
  4. execution_toxicity — VI_HEAVY 포함 독성 실행 환경

각 레짐에서 Sharpe > 0 이면 통과.
레짐 간 최대 Sharpe 격차 > gap_threshold이면 불안정 경고.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd


_MIN_DAYS_PER_REGIME = 10
_SHARPE_POSITIVE_THRESHOLD = 0.0
_VOL_EXPANSION_THRESHOLD = 0.25        # 25% 연환산 실현변동성
_LIQUIDITY_CRISIS_THRESHOLD = 0.50     # 60일 평균의 50%
_REGIME_GAP_WARNING = 0.8              # Sharpe 격차 경고 임계
_REGIME_GAP_CRITICAL = 1.5            # Sharpe 격차 위험 임계


@dataclass
class RegimeMetrics:
    regime_name: str
    n_days: int
    sharpe: float
    cagr_pct: float
    mdd_pct: float
    win_rate_pct: float
    is_sufficient_sample: bool
    passed: bool                 # sharpe > 0


@dataclass
class RobustnessReport:
    strategy_name: str
    regime_results: list[RegimeMetrics] = field(default_factory=list)
    max_sharpe_gap: float = 0.0
    robustness_score: float = 0.0   # 통과 레짐 비율
    is_robust: bool = False         # 모든 충분 표본 레짐에서 Sharpe > 0
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> str:
        lines = [
            f"[REGIME ROBUSTNESS] {self.strategy_name} "
            f"score={self.robustness_score:.2f} robust={self.is_robust}"
        ]
        for r in self.regime_results:
            status = "PASS" if r.passed else "FAIL"
            lines.append(
                f"  [{status}] {r.regime_name}: sharpe={r.sharpe:.3f} "
                f"cagr={r.cagr_pct:.1f}% mdd={r.mdd_pct:.1f}% n={r.n_days}"
            )
        for w in self.warnings:
            lines.append(f"  [WARN] {w}")
        return "\n".join(lines)


class RegimeRobustnessValidator:
    """레짐 조건별 전략 강건성 검증기.

    사용법:
        daily_returns_by_regime = {
            "BULL": pd.Series([...]),
            "BEAR": pd.Series([...]),
            "SIDEWAYS": pd.Series([...]),
        }
        validator = RegimeRobustnessValidator()
        report = validator.validate_regimes(daily_returns_by_regime, "my_strategy")
        assert report.is_robust
    """

    def __init__(
        self,
        min_days: int = _MIN_DAYS_PER_REGIME,
        sharpe_threshold: float = _SHARPE_POSITIVE_THRESHOLD,
        gap_warning: float = _REGIME_GAP_WARNING,
        gap_critical: float = _REGIME_GAP_CRITICAL,
        annual_factor: int = 252,
    ) -> None:
        self._min_days = min_days
        self._sharpe_threshold = sharpe_threshold
        self._gap_warning = gap_warning
        self._gap_critical = gap_critical
        self._annual = annual_factor

    def validate_regimes(
        self,
        daily_returns_by_regime: dict[str, pd.Series],
        strategy_name: str = "",
    ) -> RobustnessReport:
        """BULL/BEAR/SIDEWAYS 레짐별 강건성 검증."""
        regime_results = []
        for regime_name, returns in daily_returns_by_regime.items():
            metrics = self._compute_metrics(regime_name, returns)
            regime_results.append(metrics)
        return self._build_report(strategy_name, regime_results)

    def validate_volatility_expansion(
        self,
        all_returns: pd.Series,                  # 전체 일별 수익률 (index=date)
        all_ohlcv_df: Optional[pd.DataFrame],    # volume 포함 OHLCV (선택)
        vol_window: int = 30,
        strategy_name: str = "",
    ) -> RobustnessReport:
        """변동성 팽창 구간(고변동성) vs 정상 구간 강건성 비교."""
        rolling_vol = all_returns.rolling(vol_window).std() * math.sqrt(self._annual)
        high_vol_mask = rolling_vol > _VOL_EXPANSION_THRESHOLD

        high_vol_returns = all_returns[high_vol_mask]
        normal_returns = all_returns[~high_vol_mask]

        by_regime = {}
        if len(high_vol_returns) >= self._min_days:
            by_regime["VOL_EXPANSION"] = high_vol_returns
        if len(normal_returns) >= self._min_days:
            by_regime["VOL_NORMAL"] = normal_returns

        return self.validate_regimes(by_regime, strategy_name or "vol_expansion")

    def validate_liquidity_crisis(
        self,
        all_returns: pd.Series,
        volume_series: pd.Series,
        vol_window: int = 60,
        strategy_name: str = "",
    ) -> RobustnessReport:
        """유동성 위기 구간(거래량 급감) vs 정상 구간 강건성 비교."""
        rolling_avg_vol = volume_series.rolling(vol_window).mean()
        low_liq_mask = volume_series < rolling_avg_vol * _LIQUIDITY_CRISIS_THRESHOLD

        aligned = pd.DataFrame({
            "ret": all_returns, "low_liq": low_liq_mask
        }).dropna()

        low_liq_ret = aligned.loc[aligned["low_liq"], "ret"]
        normal_ret  = aligned.loc[~aligned["low_liq"], "ret"]

        by_regime = {}
        if len(low_liq_ret) >= self._min_days:
            by_regime["LIQUIDITY_CRISIS"] = low_liq_ret
        if len(normal_ret) >= self._min_days:
            by_regime["LIQ_NORMAL"] = normal_ret

        return self.validate_regimes(by_regime, strategy_name or "liquidity_crisis")

    def validate_execution_toxicity(
        self,
        returns_normal: pd.Series,
        returns_vi_heavy: pd.Series,
        vi_slippage_mult: float = 6.0,
        strategy_name: str = "",
    ) -> RobustnessReport:
        """VI_HEAVY 독성 실행 환경 강건성 검증.

        VI_HEAVY 구간에서는 슬리피지 6배 적용 후 수익률 조정.
        adjusted_return = raw_return - (vi_slippage_mult - 1) × avg_slippage_cost
        avg_slippage_cost: 정상 구간 기준 추정 (returns 단위 = pct)
        """
        avg_daily_slip = abs(returns_normal.mean()) * 0.02  # 2% 수익의 비용 추정
        toxicity_adjusted = returns_vi_heavy - avg_daily_slip * (vi_slippage_mult - 1)

        by_regime = {
            "EXEC_NORMAL":    returns_normal,
            "VI_HEAVY_TOXIC": toxicity_adjusted,
        }
        return self.validate_regimes(by_regime, strategy_name or "execution_toxicity")

    def _compute_metrics(self, regime_name: str, returns: pd.Series) -> RegimeMetrics:
        n = len(returns)
        is_sufficient = n >= self._min_days

        if n < 2:
            return RegimeMetrics(
                regime_name=regime_name, n_days=n,
                sharpe=0.0, cagr_pct=0.0, mdd_pct=0.0, win_rate_pct=0.0,
                is_sufficient_sample=False, passed=False,
            )

        mu = returns.mean()
        sigma = returns.std()
        sharpe = (mu / sigma * math.sqrt(self._annual)) if sigma > 1e-10 else 0.0
        cagr = ((1 + mu) ** self._annual - 1) * 100

        # MDD
        cum = (1 + returns).cumprod()
        roll_max = cum.cummax()
        drawdown = (cum - roll_max) / roll_max
        mdd = float(drawdown.min()) * -100

        win_rate = (returns > 0).sum() / n * 100

        return RegimeMetrics(
            regime_name=regime_name, n_days=n,
            sharpe=round(sharpe, 4), cagr_pct=round(cagr, 2),
            mdd_pct=round(mdd, 2), win_rate_pct=round(win_rate, 2),
            is_sufficient_sample=is_sufficient,
            passed=sharpe > self._sharpe_threshold and is_sufficient,
        )

    def _build_report(
        self, strategy_name: str, regime_results: list[RegimeMetrics]
    ) -> RobustnessReport:
        warnings = []
        sufficient = [r for r in regime_results if r.is_sufficient_sample]

        if not sufficient:
            return RobustnessReport(
                strategy_name=strategy_name,
                regime_results=regime_results,
                robustness_score=0.0,
                is_robust=False,
                warnings=["insufficient data in all regimes"],
            )

        sharpes = [r.sharpe for r in sufficient]
        max_gap = max(sharpes) - min(sharpes)

        if max_gap > self._gap_critical:
            warnings.append(
                f"CRITICAL: regime Sharpe gap={max_gap:.2f} > {self._gap_critical} — "
                "strategy performance highly regime-dependent"
            )
        elif max_gap > self._gap_warning:
            warnings.append(
                f"regime Sharpe gap={max_gap:.2f} — "
                "performance varies significantly across regimes"
            )

        passed_count = sum(1 for r in sufficient if r.passed)
        robustness_score = passed_count / len(sufficient)
        is_robust = all(r.passed for r in sufficient)

        return RobustnessReport(
            strategy_name=strategy_name,
            regime_results=regime_results,
            max_sharpe_gap=round(max_gap, 4),
            robustness_score=round(robustness_score, 4),
            is_robust=is_robust,
            warnings=warnings,
        )
