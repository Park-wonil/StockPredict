"""
팩터 안정성(Factor Stability) 분석 테스트.

Walk-forward 구간별 IC 일관성 측정.
네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest

from src.backtest.factor_stability import (
    FactorStabilityResult,
    WindowICResult,
    compute_factor_stability,
    generate_factor_stability_report,
)


class TestComputeFactorStability(unittest.TestCase):

    def test_stable_positive_ic(self):
        """모든 윈도우 양수 IC → STABLE."""
        train_ics = [0.10, 0.12, 0.08, 0.11, 0.09]
        test_ics  = [0.08, 0.09, 0.07, 0.10, 0.08]
        result = compute_factor_stability(train_ics, test_ics)
        self.assertEqual(result.stability_grade, "STABLE")

    def test_unstable_mixed_sign(self):
        """부호가 뒤집히는 IC → UNSTABLE."""
        train_ics = [0.10, -0.08, 0.09, -0.07, 0.05]
        test_ics  = [-0.05, 0.06, -0.04, 0.08, -0.03]
        result = compute_factor_stability(train_ics, test_ics)
        self.assertIn(result.stability_grade, ("UNSTABLE", "MODERATE"))

    def test_length_mismatch_raises(self):
        """길이 불일치 → ValueError."""
        with self.assertRaises(ValueError):
            compute_factor_stability([0.1, 0.2], [0.1])

    def test_window_count_matches_input(self):
        """window_results 길이 = 입력 길이."""
        result = compute_factor_stability([0.1, 0.2, 0.3], [0.08, 0.15, 0.12])
        self.assertEqual(len(result.window_results), 3)

    def test_positive_rate_all_positive(self):
        """모두 양수 IC → ic_positive_rate = 1.0."""
        result = compute_factor_stability([0.1] * 5, [0.08, 0.07, 0.09, 0.06, 0.10])
        self.assertAlmostEqual(result.ic_positive_rate, 1.0, places=4)

    def test_positive_rate_half_positive(self):
        """절반 양수 IC → ic_positive_rate ≈ 0.5."""
        result = compute_factor_stability(
            [0.1] * 4,
            [0.08, -0.06, 0.07, -0.05],
        )
        self.assertAlmostEqual(result.ic_positive_rate, 0.5, places=4)

    def test_ic_mean_computed(self):
        """test_ic_mean = 평균 검증 IC."""
        test_ics = [0.08, 0.10, 0.06]
        result = compute_factor_stability([0.1] * 3, test_ics)
        expected = sum(test_ics) / len(test_ics)
        self.assertAlmostEqual(result.test_ic_mean, expected, places=4)

    def test_ic_std_computed(self):
        """test_ic_std = 표준편차."""
        test_ics = [0.08, 0.10, 0.06]
        result = compute_factor_stability([0.1] * 3, test_ics)
        mean = sum(test_ics) / 3
        expected_std = math.sqrt(sum((v - mean) ** 2 for v in test_ics) / 2)
        self.assertAlmostEqual(result.test_ic_std, expected_std, places=4)

    def test_ic_ir_positive_for_stable_factor(self):
        """안정적 양수 IC → IR 양수."""
        result = compute_factor_stability([0.1] * 6, [0.08, 0.09, 0.07, 0.10, 0.08, 0.09])
        self.assertIsNotNone(result.test_ic_ir)
        self.assertGreater(result.test_ic_ir, 0)

    def test_hit_rate_all_high_ic(self):
        """모두 |IC| > 0.05 → hit_rate = 1.0."""
        result = compute_factor_stability([0.1] * 4, [0.08, 0.09, 0.07, 0.10])
        self.assertAlmostEqual(result.ic_hit_rate, 1.0, places=4)

    def test_hit_rate_none_pass_threshold(self):
        """모두 |IC| < 0.05 → hit_rate = 0.0."""
        result = compute_factor_stability([0.01] * 4, [0.01, 0.02, 0.01, 0.03])
        self.assertAlmostEqual(result.ic_hit_rate, 0.0, places=4)

    def test_worst_window_has_lowest_ic(self):
        """worst_window_idx = test IC가 가장 낮은 윈도우."""
        test_ics = [0.08, -0.05, 0.10, 0.03, 0.07]
        result = compute_factor_stability([0.1] * 5, test_ics)
        self.assertIsNotNone(result.worst_window_idx)
        self.assertEqual(
            result.window_results[result.worst_window_idx].test_ic,
            min(test_ics),
        )

    def test_best_window_has_highest_ic(self):
        """best_window_idx = test IC가 가장 높은 윈도우."""
        test_ics = [0.08, -0.05, 0.10, 0.03, 0.07]
        result = compute_factor_stability([0.1] * 5, test_ics)
        self.assertIsNotNone(result.best_window_idx)
        self.assertEqual(
            result.window_results[result.best_window_idx].test_ic,
            max(test_ics),
        )

    def test_none_test_ic_handled(self):
        """None test IC → 집계에서 제외."""
        result = compute_factor_stability([0.1, 0.1, 0.1], [0.08, None, 0.09])
        # None은 제외하고 2개만 집계
        self.assertAlmostEqual(result.test_ic_mean, (0.08 + 0.09) / 2, places=4)

    def test_all_none_test_ic(self):
        """모든 test IC None → UNSTABLE + None 집계값."""
        result = compute_factor_stability([0.1] * 3, [None, None, None])
        self.assertIsNone(result.test_ic_mean)
        self.assertEqual(result.stability_grade, "UNSTABLE")

    def test_ic_decay_computed(self):
        """IC 감쇠비 = test_ic / train_ic."""
        result = compute_factor_stability([0.10], [0.05])
        self.assertIsNotNone(result.window_results[0].ic_decay)
        self.assertAlmostEqual(result.window_results[0].ic_decay, 0.5, places=4)

    def test_empty_inputs_returns_unstable(self):
        """빈 입력 → UNSTABLE."""
        result = compute_factor_stability([], [])
        self.assertEqual(result.stability_grade, "UNSTABLE")
        self.assertEqual(len(result.window_results), 0)

    def test_single_window(self):
        """단일 윈도우 → 결과 산출 가능."""
        result = compute_factor_stability([0.1], [0.08])
        self.assertEqual(len(result.window_results), 1)
        self.assertIsNotNone(result.test_ic_mean)

    def test_generate_report_markdown(self):
        """generate_factor_stability_report 결과는 Markdown 문자열."""
        result = compute_factor_stability([0.1] * 5, [0.08, 0.09, 0.07, 0.10, 0.08])
        md = generate_factor_stability_report(result)
        self.assertIn("팩터 안정성", md)
        self.assertIn("자동매수", md)

    def test_report_contains_stability_grade(self):
        result = compute_factor_stability([0.1] * 5, [0.08, 0.09, 0.07, 0.10, 0.08])
        md = generate_factor_stability_report(result)
        self.assertIn(result.stability_grade, md)

    def test_report_contains_ir(self):
        result = compute_factor_stability([0.1] * 5, [0.08, 0.09, 0.07, 0.10, 0.08])
        md = generate_factor_stability_report(result)
        self.assertIn("IC 정보비율", md)

    def test_exports_from_init(self):
        from src.backtest import compute_factor_stability as cfs
        self.assertTrue(callable(cfs))

    def test_factor_name_in_report(self):
        result = compute_factor_stability([0.1] * 3, [0.08, 0.09, 0.07], factor_name="모멘텀")
        md = generate_factor_stability_report(result)
        self.assertIn("모멘텀", md)


if __name__ == "__main__":
    unittest.main()
