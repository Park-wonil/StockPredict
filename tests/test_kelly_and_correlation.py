"""
Kelly Criterion + 포트폴리오 상관관계/분산화 분석 테스트.

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest

from src.backtest.kelly import (
    KellyResult,
    compute_kelly_continuous,
    compute_kelly_discrete,
    generate_kelly_report,
)
from src.backtest.correlation import (
    CorrelationPair,
    CorrelationResult,
    compute_correlation_analysis,
    generate_correlation_report,
)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Kelly Criterion (연속형)
# ═══════════════════════════════════════════════════════════════════════════════

class TestKellyContinuous(unittest.TestCase):

    def _good_returns(self, n: int = 252) -> list[float]:
        import random
        rng = random.Random(42)
        return [rng.gauss(0.001, 0.01) for _ in range(n)]

    def test_returns_kelly_result(self):
        result = compute_kelly_continuous(self._good_returns())
        self.assertIsInstance(result, KellyResult)

    def test_positive_returns_positive_kelly(self):
        """양수 초과수익 → Full Kelly > 0."""
        returns = [0.002] * 252  # 높은 수익, 변동성 있는 값으로
        import random
        rng = random.Random(7)
        returns = [rng.gauss(0.002, 0.01) for _ in range(252)]
        result = compute_kelly_continuous(returns)
        self.assertGreater(result.full_kelly_fraction, 0)

    def test_quarter_kelly_le_half_le_full(self):
        """Quarter ≤ Half ≤ Full Kelly."""
        result = compute_kelly_continuous(self._good_returns())
        if result.full_kelly_fraction > 0:
            self.assertLessEqual(result.quarter_kelly_fraction, result.half_kelly_fraction)
            self.assertLessEqual(result.half_kelly_fraction, result.full_kelly_fraction)

    def test_recommended_le_full(self):
        """권장 비율 ≤ Full Kelly."""
        result = compute_kelly_continuous(self._good_returns())
        self.assertLessEqual(result.recommended_fraction, abs(result.full_kelly_fraction))

    def test_recommended_nonnegative(self):
        """권장 비율 ≥ 0."""
        result = compute_kelly_continuous(self._good_returns())
        self.assertGreaterEqual(result.recommended_fraction, 0.0)

    def test_negative_returns_non_positive_kelly(self):
        """음수 초과수익 → Full Kelly ≤ 0."""
        import random
        rng = random.Random(9)
        returns = [rng.gauss(-0.002, 0.01) for _ in range(252)]
        result = compute_kelly_continuous(returns)
        self.assertLessEqual(result.full_kelly_fraction, 0)

    def test_kelly_bounded_by_max(self):
        """Full Kelly ≤ max_kelly."""
        result = compute_kelly_continuous(self._good_returns(), max_kelly=2.0)
        self.assertLessEqual(abs(result.full_kelly_fraction), 2.0)

    def test_insufficient_data_raises(self):
        with self.assertRaises(ValueError):
            compute_kelly_continuous([0.01])

    def test_win_rate_none_for_continuous(self):
        """연속형 Kelly → win_rate, payoff_ratio None."""
        result = compute_kelly_continuous(self._good_returns())
        self.assertIsNone(result.win_rate)
        self.assertIsNone(result.payoff_ratio)

    def test_report_contains_kelly(self):
        result = compute_kelly_continuous(self._good_returns())
        md = generate_kelly_report(result)
        self.assertIn("Kelly", md)
        self.assertIn("Quarter", md)

    def test_exports_from_init(self):
        from src.backtest import compute_kelly_continuous as ckc
        self.assertTrue(callable(ckc))


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Kelly Criterion (이산형)
# ═══════════════════════════════════════════════════════════════════════════════

class TestKellyDiscrete(unittest.TestCase):

    def test_standard_case(self):
        """승률 60%, payoff 2 → Kelly > 0."""
        # f* = (0.6 × 2 - 0.4) / 2 = (1.2 - 0.4) / 2 = 0.4
        result = compute_kelly_discrete(win_rate=0.6, avg_win_pct=20.0, avg_loss_pct=10.0)
        self.assertGreater(result.full_kelly_fraction, 0)

    def test_50pct_win_equal_payoff_zero_kelly(self):
        """승률 50%, payoff 1:1 → Kelly ≈ 0."""
        # f* = (0.5 × 1 - 0.5) / 1 = 0
        result = compute_kelly_discrete(win_rate=0.5, avg_win_pct=10.0, avg_loss_pct=10.0)
        self.assertAlmostEqual(result.full_kelly_fraction, 0.0, places=4)

    def test_win_rate_stores(self):
        result = compute_kelly_discrete(win_rate=0.55, avg_win_pct=15.0, avg_loss_pct=10.0)
        self.assertAlmostEqual(result.win_rate, 0.55, places=4)

    def test_payoff_ratio_correct(self):
        """Payoff ratio = avg_win / avg_loss."""
        result = compute_kelly_discrete(win_rate=0.6, avg_win_pct=20.0, avg_loss_pct=10.0)
        self.assertAlmostEqual(result.payoff_ratio, 2.0, places=4)

    def test_invalid_win_rate_raises(self):
        with self.assertRaises(ValueError):
            compute_kelly_discrete(win_rate=1.5, avg_win_pct=10.0, avg_loss_pct=5.0)

    def test_zero_win_pct_raises(self):
        with self.assertRaises(ValueError):
            compute_kelly_discrete(win_rate=0.6, avg_win_pct=0.0, avg_loss_pct=10.0)

    def test_high_winrate_high_payoff_large_kelly(self):
        """높은 승률 + 높은 payoff → 큰 Kelly."""
        r_low = compute_kelly_discrete(win_rate=0.5, avg_win_pct=10.0, avg_loss_pct=10.0)
        r_high = compute_kelly_discrete(win_rate=0.7, avg_win_pct=20.0, avg_loss_pct=10.0)
        self.assertGreater(r_high.full_kelly_fraction, r_low.full_kelly_fraction)

    def test_exports_from_init(self):
        from src.backtest import compute_kelly_discrete as ckd
        self.assertTrue(callable(ckd))

    def test_kelly_result_exported(self):
        from src.backtest import KellyResult as KR
        self.assertIs(KR, KellyResult)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. 상관관계 & 분산화 분석
# ═══════════════════════════════════════════════════════════════════════════════

class TestCorrelationAnalysis(unittest.TestCase):

    def _make_inputs(self, n: int = 4, t: int = 60):
        import random
        rng = random.Random(42)
        tickers = [f"T{i}" for i in range(n)]
        rets = [[rng.gauss(0.0003, 0.012) for _ in range(t)] for _ in range(n)]
        w = [1.0 / n] * n
        return tickers, rets, w

    def test_returns_correlation_result(self):
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        self.assertIsInstance(result, CorrelationResult)

    def test_correlation_matrix_shape(self):
        """상관행렬 크기 = N×N."""
        t, r, w = self._make_inputs(4)
        result = compute_correlation_analysis(t, r, w)
        self.assertEqual(len(result.correlation_matrix), 4)
        self.assertEqual(len(result.correlation_matrix[0]), 4)

    def test_diagonal_is_one(self):
        """대각 원소 = 1 (자기 상관)."""
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        for i in range(len(t)):
            self.assertAlmostEqual(result.correlation_matrix[i][i], 1.0, places=5)

    def test_matrix_symmetric(self):
        """상관행렬은 대칭."""
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        m = result.correlation_matrix
        for i in range(len(t)):
            for j in range(len(t)):
                self.assertAlmostEqual(m[i][j], m[j][i], places=8)

    def test_correlation_in_range(self):
        """모든 상관계수 ∈ [-1, 1]."""
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        for row in result.correlation_matrix:
            for val in row:
                self.assertGreaterEqual(val, -1.0)
                self.assertLessEqual(val, 1.0)

    def test_diversification_ratio_ge_one(self):
        """DR ≥ 1 (분산화된 포트폴리오)."""
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        self.assertGreaterEqual(result.diversification_ratio, 1.0)

    def test_perfect_correlation_dr_one(self):
        """완전 상관 → DR = 1 (분산화 효과 없음)."""
        base = [0.01, -0.01, 0.02, -0.02, 0.005] * 20
        tickers = ["A", "B"]
        rets = [base[:100], base[:100]]  # 동일 시계열
        w = [0.5, 0.5]
        result = compute_correlation_analysis(tickers, rets, w)
        self.assertAlmostEqual(result.diversification_ratio, 1.0, places=2)

    def test_high_corr_pairs_detected(self):
        """임계값 이상 상관쌍 탐지."""
        base = [0.01, -0.01, 0.02, -0.02] * 30
        tickers = ["A", "B", "C"]
        # A, B 완전 상관; C 독립
        import random
        rng = random.Random(5)
        rets = [base[:120], [x * 0.98 for x in base[:120]],
                [rng.gauss(0, 0.01) for _ in range(120)]]
        w = [1/3, 1/3, 1/3]
        result = compute_correlation_analysis(tickers, rets, w, high_corr_threshold=0.90)
        self.assertGreater(len(result.high_correlation_pairs), 0)

    def test_effective_n_le_actual_n(self):
        """유효 종목 수 ≤ 실제 종목 수."""
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        self.assertLessEqual(result.effective_n, len(t))

    def test_effective_n_ge_one(self):
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        self.assertGreaterEqual(result.effective_n, 1.0)

    def test_concentration_risk_is_bool(self):
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        self.assertIsInstance(result.concentration_risk, bool)

    def test_empty_tickers_raises(self):
        with self.assertRaises(ValueError):
            compute_correlation_analysis([], [], [])

    def test_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            compute_correlation_analysis(["A", "B"], [[0.01] * 50], [0.5, 0.5])

    def test_report_contains_diversification(self):
        t, r, w = self._make_inputs()
        result = compute_correlation_analysis(t, r, w)
        md = generate_correlation_report(result)
        self.assertIn("분산화", md)
        self.assertIn("DR", md)

    def test_exports_from_init(self):
        from src.backtest import compute_correlation_analysis as cca
        self.assertTrue(callable(cca))

    def test_correlation_result_exported(self):
        from src.backtest import CorrelationResult as CR
        self.assertIs(CR, CorrelationResult)

    def test_kelly_continuous_exported(self):
        from src.backtest import compute_kelly_continuous as ckc
        self.assertTrue(callable(ckc))


if __name__ == "__main__":
    unittest.main()
