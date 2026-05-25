"""ParameterStabilityAnalyzer — 파라미터 과최적화·불안정성 정량화.

분석 항목:
  1. neighbor_sensitivity  — 인접 파라미터에서의 성능 감소율
  2. overfit_score         — de Prado Haircut Sharpe: 탐색 횟수 보정 후 실질 Sharpe
  3. regime_stability      — 레짐별 최적 파라미터 일치율
  4. parameter_drift       — 롤링 윈도우별 최적 파라미터 변화량
  5. sensitivity_map       — 각 파라미터의 성능 기여 히트맵

설계:
  - BacktestEngine에 직접 의존하지 않고 scorer callable을 주입받는다
  - scorer: (params_dict) → float (Sharpe ratio)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Optional


@dataclass
class NeighborPoint:
    param_name: str
    param_value: Any
    neighbor_value: Any
    best_score: float
    neighbor_score: float
    degradation_pct: float    # (best - neighbor) / |best| * 100


@dataclass
class NeighborSensitivityResult:
    best_params: dict[str, Any]
    best_score: float
    neighbors: list[NeighborPoint] = field(default_factory=list)

    @property
    def max_degradation_pct(self) -> float:
        if not self.neighbors:
            return 0.0
        return max(n.degradation_pct for n in self.neighbors)

    @property
    def is_stable(self) -> bool:
        """기준: 모든 인접 파라미터에서 성능 감소 < 15%."""
        return self.max_degradation_pct < 15.0

    def sensitive_params(self, threshold_pct: float = 10.0) -> list[str]:
        return [n.param_name for n in self.neighbors if n.degradation_pct > threshold_pct]


@dataclass
class OverfitReport:
    train_sharpe: float
    n_trials: int
    n_observations: int
    haircut_sharpe: float         # de Prado 보정 후 Sharpe
    deflation_ratio: float        # haircut / train (1.0이면 무보정)
    expected_max_by_luck: float   # 순전히 운으로 달성 가능한 최대 Sharpe
    is_overfit: bool              # haircut < 0 또는 deflation < 0.5


@dataclass
class RegimeStabilityResult:
    param_sets_by_regime: dict[str, dict[str, Any]]   # regime → best params
    consistency_score: float    # 동일 파라미터 선택 비율 (1.0 = 완전 일치)
    dominant_params: dict[str, Any]
    is_stable: bool             # consistency_score >= threshold


@dataclass
class ParameterDriftResult:
    drift_scores: list[float]   # 윈도우별 파라미터 변화량 (0=변화없음)
    avg_drift: float
    max_drift: float
    is_stable: bool             # avg_drift <= drift_threshold


class ParameterStabilityAnalyzer:
    """파라미터 과최적화 정량화 및 안정성 검증.

    사용법:
        analyzer = ParameterStabilityAnalyzer(scorer=backtest_scorer)
        sensitivity = analyzer.neighbor_sensitivity(
            best_params={"gap_threshold_pct": -2.0, "rsi_buy_threshold": 30.0},
            param_grid={"gap_threshold_pct": [-3.0,-2.0,-1.5], "rsi_buy_threshold": [25.0,30.0,35.0]},
        )
        if not sensitivity.is_stable:
            raise RuntimeError(f"params too sensitive: {sensitivity.sensitive_params()}")

        overfit = analyzer.compute_overfit_score(
            train_sharpe=1.8, n_trials=48, n_observations=504
        )
        if overfit.is_overfit:
            raise RuntimeError(f"haircut_sharpe={overfit.haircut_sharpe:.3f}")
    """

    def __init__(
        self,
        scorer: Optional[Callable[[dict[str, Any]], float]] = None,
        drift_threshold: float = 0.3,
        regime_consistency_threshold: float = 0.5,
    ) -> None:
        self._scorer = scorer
        self._drift_threshold = drift_threshold
        self._regime_threshold = regime_consistency_threshold

    def neighbor_sensitivity(
        self,
        best_params: dict[str, Any],
        param_grid: dict[str, list[Any]],
        degradation_threshold_pct: float = 15.0,
    ) -> NeighborSensitivityResult:
        """최적 파라미터 인접 값에서의 성능 감소 측정."""
        if self._scorer is None:
            raise RuntimeError("scorer callable required for neighbor_sensitivity")

        best_score = self._scorer(best_params)
        neighbors: list[NeighborPoint] = []

        for param_name, grid_values in param_grid.items():
            best_val = best_params.get(param_name)
            if best_val not in grid_values:
                continue
            idx = grid_values.index(best_val)
            adjacent = []
            if idx > 0:
                adjacent.append(grid_values[idx - 1])
            if idx < len(grid_values) - 1:
                adjacent.append(grid_values[idx + 1])

            for neighbor_val in adjacent:
                test_params = {**best_params, param_name: neighbor_val}
                neighbor_score = self._scorer(test_params)
                denom = abs(best_score) if abs(best_score) > 1e-10 else 1.0
                degradation = (best_score - neighbor_score) / denom * 100.0
                neighbors.append(NeighborPoint(
                    param_name=param_name,
                    param_value=best_val,
                    neighbor_value=neighbor_val,
                    best_score=round(best_score, 4),
                    neighbor_score=round(neighbor_score, 4),
                    degradation_pct=round(degradation, 2),
                ))

        return NeighborSensitivityResult(
            best_params=best_params,
            best_score=round(best_score, 4),
            neighbors=neighbors,
        )

    def compute_overfit_score(
        self,
        train_sharpe: float,
        n_trials: int,
        n_observations: int,
        annual_factor: int = 252,
    ) -> OverfitReport:
        """de Prado Haircut Sharpe Ratio.

        n_trials: 파라미터 탐색 횟수 (그리드 크기)
        n_observations: 학습 기간 거래일 수

        Expected max Sharpe by luck (Type-I error):
          E[max|Z_i|] ≈ sqrt(2 * ln(n_trials)) for independent trials
          → expected_max = this / sqrt(n_observations / annual_factor)

        Haircut: haircut_sharpe = train_sharpe - expected_max_by_luck
        """
        if n_trials <= 0 or n_observations <= 0:
            return OverfitReport(
                train_sharpe=train_sharpe, n_trials=n_trials,
                n_observations=n_observations, haircut_sharpe=train_sharpe,
                deflation_ratio=1.0, expected_max_by_luck=0.0, is_overfit=False,
            )
        # Expected max absolute value of n_trials standard normals
        # Approximation: E[max|Z|] ≈ sqrt(2*ln(2*n_trials)) for large n
        expected_max_t_stat = math.sqrt(2.0 * math.log(max(n_trials, 2)))
        years = n_observations / annual_factor
        expected_max_sharpe = expected_max_t_stat / math.sqrt(max(years, 0.01))

        haircut = train_sharpe - expected_max_sharpe
        deflation = haircut / train_sharpe if abs(train_sharpe) > 1e-10 else 0.0

        return OverfitReport(
            train_sharpe=round(train_sharpe, 4),
            n_trials=n_trials,
            n_observations=n_observations,
            haircut_sharpe=round(haircut, 4),
            deflation_ratio=round(deflation, 4),
            expected_max_by_luck=round(expected_max_sharpe, 4),
            is_overfit=(haircut <= 0.0 or deflation < 0.5),
        )

    def regime_stability(
        self,
        param_sets_by_regime: dict[str, dict[str, Any]],
    ) -> RegimeStabilityResult:
        """레짐별 최적 파라미터 일치율 계산.

        모든 파라미터가 모든 레짐에서 같으면 consistency_score=1.0.
        파라미터 하나라도 레짐 간 차이가 있으면 점수 감소.
        """
        if not param_sets_by_regime:
            return RegimeStabilityResult(
                param_sets_by_regime={}, consistency_score=1.0,
                dominant_params={}, is_stable=True,
            )

        regimes = list(param_sets_by_regime.keys())
        first_params = param_sets_by_regime[regimes[0]]
        all_keys = set(first_params.keys())

        param_matches = 0
        param_total = 0
        for key in all_keys:
            values = [param_sets_by_regime[r].get(key) for r in regimes]
            param_total += 1
            if len(set(str(v) for v in values)) == 1:
                param_matches += 1

        consistency = param_matches / max(param_total, 1)

        # dominant: mode per param
        dominant: dict[str, Any] = {}
        for key in all_keys:
            values = [param_sets_by_regime[r].get(key) for r in regimes]
            counts: dict[str, int] = {}
            for v in values:
                sv = str(v)
                counts[sv] = counts.get(sv, 0) + 1
            dominant_str = max(counts, key=counts.get)
            dominant[key] = next(
                v for v in values if str(v) == dominant_str
            )

        return RegimeStabilityResult(
            param_sets_by_regime=param_sets_by_regime,
            consistency_score=round(consistency, 4),
            dominant_params=dominant,
            is_stable=consistency >= self._regime_threshold,
        )

    def parameter_drift(
        self,
        historical_param_sets: list[dict[str, Any]],
    ) -> ParameterDriftResult:
        """시간 순서로 나열된 최적 파라미터 변화량 추적.

        drift_score = 연속 윈도우 간 파라미터 변화 파라미터 비율.
        """
        if len(historical_param_sets) < 2:
            return ParameterDriftResult(
                drift_scores=[], avg_drift=0.0, max_drift=0.0, is_stable=True
            )

        drift_scores = []
        for i in range(1, len(historical_param_sets)):
            prev = historical_param_sets[i - 1]
            curr = historical_param_sets[i]
            all_keys = set(prev) | set(curr)
            if not all_keys:
                drift_scores.append(0.0)
                continue
            changed = sum(
                1 for k in all_keys
                if str(prev.get(k)) != str(curr.get(k))
            )
            drift_scores.append(changed / len(all_keys))

        avg = sum(drift_scores) / len(drift_scores)
        return ParameterDriftResult(
            drift_scores=[round(d, 4) for d in drift_scores],
            avg_drift=round(avg, 4),
            max_drift=round(max(drift_scores), 4),
            is_stable=avg <= self._drift_threshold,
        )
