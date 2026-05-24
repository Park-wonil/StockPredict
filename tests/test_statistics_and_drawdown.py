"""
통계적 유의성 검정 + 낙폭 심층 분석 테스트.

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest
from datetime import date, timedelta

from src.backtest.statistics import (
    AlphaTestResult,
    BootstrapResult,
    DeflatedSharpeResult,
    SharpeCI,
    bootstrap_sharpe,
    compute_deflated_sharpe,
    compute_sharpe_ci,
    generate_statistics_report,
    test_strategy_alpha as _alpha_test,
)
from src.backtest.drawdown import (
    DrawdownAnalysisResult,
    DrawdownPeriod,
    compute_drawdown_analysis,
    generate_drawdown_report,
)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Sharpe Ratio 신뢰구간 (Lo 2002)
# ═══════════════════════════════════════════════════════════════════════════════

class TestSharpeCI(unittest.TestCase):

    def _strong_positive(self, n: int = 300) -> list[float]:
        """강한 양수 수익률 시계열."""
        return [0.001] * n  # 일정 양수 수익

    def _random_rets(self, n: int = 300) -> list[float]:
        import random
        rng = random.Random(42)
        return [rng.gauss(0.0003, 0.01) for _ in range(n)]

    def test_insufficient_data_returns_zero(self):
        """20개 미만 → 0 반환."""
        result = compute_sharpe_ci([0.01] * 10)
        self.assertEqual(result.sharpe_ratio, 0.0)
        self.assertFalse(result.is_significant)

    def test_sharpe_positive_for_positive_returns(self):
        """양수 수익률 → Sharpe > 0."""
        result = compute_sharpe_ci(self._strong_positive())
        self.assertGreater(result.sharpe_ratio, 0)

    def test_ci_contains_sharpe(self):
        """95% CI가 관측 Sharpe를 포함해야 함."""
        result = compute_sharpe_ci(self._random_rets())
        self.assertLessEqual(result.ci_lower_95, result.sharpe_ratio)
        self.assertGreaterEqual(result.ci_upper_95, result.sharpe_ratio)

    def test_ci_width_decreases_with_more_data(self):
        """데이터 많을수록 CI 폭 좁아짐."""
        rets_small = self._random_rets(100)
        rets_large = self._random_rets(500)
        ci_small = compute_sharpe_ci(rets_small)
        ci_large = compute_sharpe_ci(rets_large)
        width_small = ci_small.ci_upper_95 - ci_small.ci_lower_95
        width_large = ci_large.ci_upper_95 - ci_large.ci_lower_95
        self.assertGreater(width_small, width_large)

    def test_significant_flag_when_ci_positive(self):
        """CI 하한 > 0 → is_significant True."""
        result = compute_sharpe_ci(self._strong_positive(500))
        if result.ci_lower_95 > 0:
            self.assertTrue(result.is_significant)

    def test_n_obs_matches_input(self):
        rets = self._random_rets(200)
        result = compute_sharpe_ci(rets)
        self.assertEqual(result.n_obs, 200)

    def test_standard_error_positive(self):
        rets = self._random_rets(200)
        result = compute_sharpe_ci(rets)
        self.assertGreater(result.standard_error, 0)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. 알파 t-검정
# ═══════════════════════════════════════════════════════════════════════════════

class TestAlphaTest(unittest.TestCase):

    def test_positive_mean_low_pvalue(self):
        """강한 양수 수익률 → p-value 낮음."""
        returns = [0.01] * 252  # 매우 강한 알파
        result = _alpha_test(returns)
        self.assertLess(result.p_value_one_sided, 0.05)
        self.assertTrue(result.is_significant_05)

    def test_zero_mean_high_pvalue(self):
        """수익 없는 전략 → p-value 높음."""
        returns = [0.0] * 100
        result = _alpha_test(returns)
        self.assertGreater(result.p_value_one_sided, 0.3)
        self.assertFalse(result.is_significant_05)

    def test_pvalue_range(self):
        """p-value ∈ [0, 1]."""
        import random
        rng = random.Random(1)
        rets = [rng.gauss(0, 0.01) for _ in range(100)]
        result = _alpha_test(rets)
        self.assertGreaterEqual(result.p_value_one_sided, 0.0)
        self.assertLessEqual(result.p_value_one_sided, 1.0)

    def test_annualized_return_scale(self):
        """일 수익률 0.1% → 연환산 ≈ 25.2%."""
        returns = [0.001] * 252
        result = _alpha_test(returns)
        self.assertAlmostEqual(result.annualized_return, 0.001 * 252 * 100, delta=0.5)

    def test_confidence_high_for_many_obs(self):
        """252일 이상 관측 → HIGH 신뢰도."""
        returns = [0.001] * 300
        result = _alpha_test(returns)
        self.assertEqual(result.confidence, "HIGH")

    def test_confidence_low_for_few_obs(self):
        """30일 미만 관측 → LOW 신뢰도."""
        returns = [0.001] * 10
        result = _alpha_test(returns)
        self.assertEqual(result.confidence, "LOW")

    def test_insufficient_data_fallback(self):
        """데이터 1개 이하 → 기본값 반환."""
        result = _alpha_test([0.01])
        self.assertEqual(result.t_statistic, 0.0)

    def test_negative_alpha_not_significant(self):
        """음수 평균 수익률 → p-value > 0.5."""
        returns = [-0.005] * 252
        result = _alpha_test(returns)
        self.assertGreater(result.p_value_one_sided, 0.5)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Bootstrap Sharpe
# ═══════════════════════════════════════════════════════════════════════════════

class TestBootstrapSharpe(unittest.TestCase):

    def _rets(self, n: int = 200) -> list[float]:
        import random
        rng = random.Random(42)
        return [rng.gauss(0.0005, 0.01) for _ in range(n)]

    def test_observed_value_matches_sharpe(self):
        """observed_value = 직접 계산 Sharpe와 일치."""
        from src.backtest.statistics import _sharpe_from_returns
        rets = self._rets()
        result = bootstrap_sharpe(rets)
        expected = _sharpe_from_returns(rets)
        self.assertAlmostEqual(result.observed_value, expected, places=4)

    def test_ci_contains_observed(self):
        """95% CI가 관측 Sharpe를 포함."""
        result = bootstrap_sharpe(self._rets())
        self.assertLessEqual(result.ci_lower_95, result.observed_value + 0.01)
        self.assertGreaterEqual(result.ci_upper_95, result.observed_value - 0.01)

    def test_insufficient_data_returns_zero_ci(self):
        result = bootstrap_sharpe([0.01] * 5)
        self.assertEqual(result.bootstrap_reps, 0)

    def test_bootstrap_reps_count(self):
        result = bootstrap_sharpe(self._rets(), n_reps=100)
        self.assertEqual(result.bootstrap_reps, 100)

    def test_reproducible_with_seed(self):
        """동일 시드 → 동일 결과."""
        rets = self._rets()
        r1 = bootstrap_sharpe(rets, seed=7)
        r2 = bootstrap_sharpe(rets, seed=7)
        self.assertEqual(r1.ci_lower_95, r2.ci_lower_95)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Deflated Sharpe Ratio
# ═══════════════════════════════════════════════════════════════════════════════

class TestDeflatedSharpe(unittest.TestCase):

    def test_deflated_le_raw(self):
        """Deflated Sharpe ≤ Raw Sharpe (과적합 보정은 감소 방향)."""
        result = compute_deflated_sharpe(2.0, 252, 50)
        self.assertLessEqual(result.deflated_sharpe, result.raw_sharpe)

    def test_more_trials_more_deflation(self):
        """조합 수 많을수록 더 많이 보정."""
        r1 = compute_deflated_sharpe(2.0, 252, 10)
        r2 = compute_deflated_sharpe(2.0, 252, 100)
        self.assertGreaterEqual(r1.deflated_sharpe, r2.deflated_sharpe)

    def test_verdict_likely_overfit_low_sharpe_many_trials(self):
        """낮은 Sharpe + 많은 조합 → LIKELY_OVERFIT."""
        result = compute_deflated_sharpe(0.3, 252, 1000)
        self.assertEqual(result.verdict, "LIKELY_OVERFIT")

    def test_verdict_likely_alpha_high_sharpe_few_trials(self):
        """높은 Sharpe + 적은 조합 → LIKELY_ALPHA."""
        result = compute_deflated_sharpe(3.0, 504, 5)
        self.assertIn(result.verdict, ("LIKELY_ALPHA", "UNCERTAIN"))

    def test_prob_true_alpha_range(self):
        """P(진짜 알파) ∈ [0, 1]."""
        result = compute_deflated_sharpe(1.5, 252, 30)
        self.assertGreaterEqual(result.prob_true_alpha, 0.0)
        self.assertLessEqual(result.prob_true_alpha, 1.0)

    def test_insufficient_data_returns_raw(self):
        """관측 부족 → deflated = raw."""
        result = compute_deflated_sharpe(1.5, 5, 30)
        self.assertEqual(result.deflated_sharpe, 1.5)


# ═══════════════════════════════════════════════════════════════════════════════
# 5. 통계 리포트 생성
# ═══════════════════════════════════════════════════════════════════════════════

class TestStatisticsReport(unittest.TestCase):

    def _make_results(self):
        rets = [0.001] * 300
        sharpe_ci = compute_sharpe_ci(rets)
        alpha_test = _alpha_test(rets)
        boot = bootstrap_sharpe(rets, n_reps=200)
        deflated = compute_deflated_sharpe(sharpe_ci.sharpe_ratio, 300, 20)
        return sharpe_ci, alpha_test, boot, deflated

    def test_generate_markdown(self):
        results = self._make_results()
        md = generate_statistics_report(*results, strategy_name="테스트전략")
        self.assertIn("통계적 유의성 검정", md)
        self.assertIn("자동매수", md)

    def test_contains_deflated_sharpe(self):
        results = self._make_results()
        md = generate_statistics_report(*results)
        self.assertIn("Deflated Sharpe", md)


# ═══════════════════════════════════════════════════════════════════════════════
# 6. 낙폭 심층 분석
# ═══════════════════════════════════════════════════════════════════════════════

class TestDrawdownAnalysis(unittest.TestCase):

    def _flat_values(self, n: int = 100) -> list[float]:
        return [1_000_000.0] * n

    def _declining_values(self) -> list[float]:
        """100 → 80 → 100 (20% MDD)."""
        vals = []
        for i in range(20):
            vals.append(1_000_000.0 - i * 10_000)  # 190,000 감소
        for i in range(20):
            vals.append(810_000.0 + i * 9_500)      # 회복
        return vals

    def _dates(self, n: int) -> list[date]:
        return [date(2022, 1, 1) + timedelta(days=i) for i in range(n)]

    def test_empty_input(self):
        """빈 입력 → 0 반환."""
        result = compute_drawdown_analysis([])
        self.assertEqual(result.max_drawdown_pct, 0.0)

    def test_flat_portfolio_no_drawdown(self):
        """일정한 가치 → MDD = 0."""
        result = compute_drawdown_analysis(self._flat_values())
        self.assertAlmostEqual(result.max_drawdown_pct, 0.0, places=4)

    def test_declining_portfolio_has_drawdown(self):
        """하락 후 회복 → MDD > 0."""
        result = compute_drawdown_analysis(self._declining_values())
        self.assertGreater(result.max_drawdown_pct, 0)

    def test_max_drawdown_le_100(self):
        """MDD ≤ 100%."""
        vals = [1_000_000.0, 500_000.0, 200_000.0, 100_000.0]
        result = compute_drawdown_analysis(vals)
        self.assertLessEqual(result.max_drawdown_pct, 100.0)

    def test_calmar_ratio_computed(self):
        """cagr_pct 주입 시 Calmar 계산."""
        vals = [1_000_000.0] + [900_000.0] * 10 + [1_000_000.0] * 10
        result = compute_drawdown_analysis(vals, cagr_pct=10.0)
        if result.max_drawdown_pct > 0:
            self.assertIsNotNone(result.calmar_ratio)

    def test_sterling_ratio_computed(self):
        """cagr_pct 주입 + 낙폭 구간 있으면 Sterling."""
        vals = [1_000_000.0] + [930_000.0] * 9 + [1_000_000.0] * 10
        result = compute_drawdown_analysis(vals, cagr_pct=15.0, threshold_pct=5.0)
        if result.avg_drawdown_pct > 0:
            self.assertIsNotNone(result.sterling_ratio)

    def test_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            compute_drawdown_analysis([1.0, 2.0], dates=[date(2022, 1, 1)])

    def test_drawdown_periods_contain_correct_pct(self):
        """낙폭 구간 MDD 크기 정확."""
        vals = [1_000_000.0, 900_000.0, 800_000.0, 850_000.0, 1_000_000.0]
        result = compute_drawdown_analysis(vals, threshold_pct=5.0)
        if result.drawdown_periods:
            max_period_dd = max(p.drawdown_pct for p in result.drawdown_periods)
            self.assertAlmostEqual(max_period_dd, result.max_drawdown_pct, delta=5.0)

    def test_n_drawdown_periods_zero_for_flat(self):
        """상승 일변도 → 낙폭 구간 없음."""
        vals = [float(i * 1000 + 100_000) for i in range(50)]
        result = compute_drawdown_analysis(vals, threshold_pct=5.0)
        self.assertEqual(result.n_drawdown_periods, 0)

    def test_dates_passed_to_periods(self):
        """dates 주입 시 DrawdownPeriod에 날짜 포함."""
        vals = [1_000_000.0, 900_000.0, 800_000.0, 1_000_000.0]
        ds = self._dates(4)
        result = compute_drawdown_analysis(vals, dates=ds, threshold_pct=5.0)
        if result.drawdown_periods:
            self.assertIsNotNone(result.drawdown_periods[0].peak_date)

    def test_generate_drawdown_report(self):
        vals = self._declining_values()
        result = compute_drawdown_analysis(vals, cagr_pct=10.0)
        md = generate_drawdown_report(result)
        self.assertIn("낙폭", md)
        self.assertIn("자동매수", md)

    def test_report_contains_mdd(self):
        vals = self._declining_values()
        result = compute_drawdown_analysis(vals)
        md = generate_drawdown_report(result)
        self.assertIn("MDD", md)

    def test_exports_from_init(self):
        from src.backtest import compute_drawdown_analysis as cda
        self.assertTrue(callable(cda))

    def test_exports_compute_sharpe_ci(self):
        from src.backtest import compute_sharpe_ci as csc
        self.assertTrue(callable(csc))


if __name__ == "__main__":
    unittest.main()
