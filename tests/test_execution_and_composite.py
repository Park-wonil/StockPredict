"""
체결 품질 + 멀티팩터 합성 점수 테스트.

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest

from src.backtest.execution_quality import (
    ExecutionQualityReport,
    TradeExecutionMetrics,
    compute_execution_quality,
    compute_slippage_bps,
    generate_execution_quality_report,
)
from src.backtest.composite import (
    CompositeScore,
    CompositeScoreResult,
    compute_composite_scores,
    generate_composite_report,
    rank_by_composite_score,
)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. compute_slippage_bps 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestComputeSlippageBps(unittest.TestCase):

    def test_buy_above_vwap_is_positive(self):
        """매수 체결가 > VWAP → 양수 슬리피지 (불리)."""
        slip = compute_slippage_bps(10_100.0, 10_000.0, "BUY")
        self.assertGreater(slip, 0)

    def test_buy_below_vwap_is_negative(self):
        """매수 체결가 < VWAP → 음수 슬리피지 (유리)."""
        slip = compute_slippage_bps(9_900.0, 10_000.0, "BUY")
        self.assertLess(slip, 0)

    def test_sell_below_vwap_is_positive(self):
        """매도 체결가 < VWAP → 양수 슬리피지 (불리)."""
        slip = compute_slippage_bps(9_900.0, 10_000.0, "SELL")
        self.assertGreater(slip, 0)

    def test_sell_above_vwap_is_negative(self):
        """매도 체결가 > VWAP → 음수 슬리피지 (유리)."""
        slip = compute_slippage_bps(10_100.0, 10_000.0, "SELL")
        self.assertLess(slip, 0)

    def test_exact_vwap_is_zero(self):
        """체결가 = VWAP → 슬리피지 0."""
        self.assertEqual(compute_slippage_bps(10_000.0, 10_000.0, "BUY"), 0.0)
        self.assertEqual(compute_slippage_bps(10_000.0, 10_000.0, "SELL"), 0.0)

    def test_1pct_slippage_is_100bps(self):
        """1% 슬리피지 = 100 bps."""
        slip = compute_slippage_bps(10_100.0, 10_000.0, "BUY")
        self.assertAlmostEqual(slip, 100.0, delta=0.1)

    def test_zero_reference_price_returns_zero(self):
        """기준가 0 → 슬리피지 0 (방어적 처리)."""
        self.assertEqual(compute_slippage_bps(10_000.0, 0.0, "BUY"), 0.0)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. compute_execution_quality 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestExecutionQuality(unittest.TestCase):

    def _entries(self, n: int = 5, slip_pct: float = 0.001):
        """슬리피지 있는 매수 목록."""
        return [
            {
                "ticker": f"00{i:04d}",
                "executed_price": 10_000 * (1 + slip_pct),
                "vwap": 10_000.0,
                "decision_price": 10_000.0,
                "quantity": 100,
            }
            for i in range(n)
        ]

    def _exits(self, n: int = 5, slip_pct: float = 0.001):
        """슬리피지 있는 매도 목록."""
        return [
            {
                "ticker": f"00{i:04d}",
                "executed_price": 11_000 * (1 - slip_pct),
                "vwap": 11_000.0,
                "decision_price": 11_000.0,
                "quantity": 100,
            }
            for i in range(n)
        ]

    def test_returns_report_object(self):
        result = compute_execution_quality(self._entries(), self._exits())
        self.assertIsInstance(result, ExecutionQualityReport)

    def test_trade_count(self):
        """entries + exits = 총 체결 건수."""
        result = compute_execution_quality(self._entries(3), self._exits(4))
        self.assertEqual(result.total_trades, 7)

    def test_no_slippage_gives_grade_a(self):
        """슬리피지 0 → A등급."""
        entries = [{"ticker": "A", "executed_price": 10_000.0, "vwap": 10_000.0,
                    "decision_price": 10_000.0, "quantity": 100}]
        exits = [{"ticker": "A", "executed_price": 11_000.0, "vwap": 11_000.0,
                   "decision_price": 11_000.0, "quantity": 100}]
        result = compute_execution_quality(entries, exits)
        self.assertEqual(result.quality_grade, "A")

    def test_high_slippage_gives_low_grade(self):
        """높은 슬리피지 → C 또는 D 등급."""
        entries = [{"ticker": "A", "executed_price": 10_500.0, "vwap": 10_000.0,
                    "decision_price": 10_000.0, "quantity": 100}] * 5
        exits = [{"ticker": "A", "executed_price": 9_500.0, "vwap": 10_000.0,
                   "decision_price": 10_000.0, "quantity": 100}] * 5
        result = compute_execution_quality(entries, exits)
        self.assertIn(result.quality_grade, ["C", "D"])

    def test_buy_slippage_positive_when_executed_above_vwap(self):
        """체결가 > VWAP → avg_buy_slippage_bps 양수."""
        entries = [{"ticker": "A", "executed_price": 10_100.0, "vwap": 10_000.0,
                    "decision_price": 10_000.0, "quantity": 100}]
        result = compute_execution_quality(entries, [])
        self.assertGreater(result.avg_buy_slippage_bps, 0)

    def test_empty_entries_exits(self):
        """빈 목록 → 체결 건수 0."""
        result = compute_execution_quality([], [])
        self.assertEqual(result.total_trades, 0)
        self.assertEqual(result.avg_buy_slippage_bps, 0.0)

    def test_slippage_cost_non_negative(self):
        """슬리피지 총 비용 ≥ 0."""
        result = compute_execution_quality(self._entries(), self._exits())
        self.assertGreaterEqual(result.total_slippage_cost_krw, 0.0)

    def test_slippage_cost_rate_non_negative(self):
        result = compute_execution_quality(self._entries(), self._exits())
        self.assertGreaterEqual(result.slippage_cost_rate_pct, 0.0)

    def test_generate_report_markdown(self):
        result = compute_execution_quality(self._entries(3), self._exits(3))
        md = generate_execution_quality_report(result)
        self.assertIn("체결 품질", md)
        self.assertIn("자동매수", md)

    def test_report_contains_grade(self):
        result = compute_execution_quality(self._entries(), self._exits())
        md = generate_execution_quality_report(result)
        self.assertIn(result.quality_grade, md)

    def test_exports_from_init(self):
        from src.backtest import compute_execution_quality as ceq
        self.assertTrue(callable(ceq))


# ═══════════════════════════════════════════════════════════════════════════════
# 3. compute_composite_scores 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestCompositeScores(unittest.TestCase):

    def _factors(self, n: int = 10) -> list[dict]:
        import random
        rng = random.Random(42)
        return [
            {"momentum": rng.gauss(0, 1), "value": rng.gauss(0, 1)}
            for _ in range(n)
        ]

    def test_equal_weight_returns_result(self):
        result = compute_composite_scores(self._factors(), method="equal_weight")
        self.assertIsInstance(result, CompositeScoreResult)

    def test_score_count_equals_input(self):
        """점수 개수 = 입력 거래 수."""
        factors = self._factors(15)
        result = compute_composite_scores(factors)
        self.assertEqual(len(result.scores), 15)

    def test_equal_weight_sums_to_one(self):
        """equal_weight 시 가중치 합 = 1."""
        result = compute_composite_scores(self._factors())
        self.assertAlmostEqual(sum(result.factor_weights.values()), 1.0, places=5)

    def test_ic_weight_respects_ic_values(self):
        """IC 가중 시 IC 높은 팩터의 가중치 높음."""
        factors = self._factors()
        ic_w = {"momentum": 0.8, "value": 0.2}
        result = compute_composite_scores(factors, method="ic_weight", ic_weights=ic_w)
        self.assertGreater(
            result.factor_weights["momentum"],
            result.factor_weights["value"],
        )

    def test_custom_weight_applied(self):
        """사용자 가중치 정확히 적용."""
        factors = self._factors()
        cw = {"momentum": 3.0, "value": 1.0}
        result = compute_composite_scores(factors, method="custom_weight", custom_weights=cw)
        # momentum 가중치는 value의 3배
        self.assertAlmostEqual(
            result.factor_weights["momentum"] / result.factor_weights["value"],
            3.0,
            delta=0.001,
        )

    def test_missing_factor_handled(self):
        """결측 팩터(None) → missing_factors에 포함."""
        factors = [{"momentum": 1.0}, {"momentum": None}, {"momentum": 2.0}]
        result = compute_composite_scores(factors)
        missing_one = [cs for cs in result.scores if "momentum" in cs.missing_factors]
        self.assertEqual(len(missing_one), 1)

    def test_all_missing_factor_confidence_low(self):
        """모든 팩터 결측 → confidence LOW."""
        factors = [{"x": None}] * 5
        result = compute_composite_scores(factors)
        for cs in result.scores:
            self.assertEqual(cs.confidence, "LOW")

    def test_no_missing_confidence_high(self):
        """결측 없음 → confidence HIGH."""
        factors = self._factors()
        result = compute_composite_scores(factors)
        for cs in result.scores:
            self.assertEqual(cs.confidence, "HIGH")

    def test_winsorize_limits_extremes(self):
        """Winsorization 후 극단값 완화."""
        factors = [{"x": 100.0}] + [{"x": float(i)} for i in range(9)]
        result_no_win = compute_composite_scores(factors, winsorize_pct=0.0)
        result_win = compute_composite_scores(factors, winsorize_pct=0.1)
        # Winsorization 적용 시 최대 점수가 더 낮아야 함
        max_no_win = max(cs.score for cs in result_no_win.scores)
        max_win = max(cs.score for cs in result_win.scores)
        self.assertGreaterEqual(max_no_win, max_win)

    def test_rank_by_composite_score_descending(self):
        """rank_by_composite_score 내림차순 정렬."""
        result = compute_composite_scores(self._factors())
        ranked = rank_by_composite_score(result)
        scores = [cs.score for _, cs in ranked]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_rank_by_composite_score_ascending(self):
        """오름차순 정렬 옵션."""
        result = compute_composite_scores(self._factors())
        ranked = rank_by_composite_score(result, descending=False)
        scores = [cs.score for _, cs in ranked]
        self.assertEqual(scores, sorted(scores))

    def test_invalid_method_raises(self):
        with self.assertRaises(ValueError):
            compute_composite_scores(self._factors(), method="invalid")

    def test_ic_weight_without_ic_weights_raises(self):
        with self.assertRaises(ValueError):
            compute_composite_scores(self._factors(), method="ic_weight")

    def test_custom_weight_without_weights_raises(self):
        with self.assertRaises(ValueError):
            compute_composite_scores(self._factors(), method="custom_weight")

    def test_top_factor_identified(self):
        """최고 가중치 팩터가 top_factor."""
        factors = self._factors()
        cw = {"momentum": 9.0, "value": 1.0}
        result = compute_composite_scores(factors, method="custom_weight", custom_weights=cw)
        self.assertEqual(result.top_factor, "momentum")

    def test_generate_report_markdown(self):
        result = compute_composite_scores(self._factors())
        md = generate_composite_report(result)
        self.assertIn("합성 점수", md)
        self.assertIn("자동매수", md)

    def test_tickers_in_scores(self):
        """tickers 주입 시 CompositeScore에 ticker 포함."""
        factors = self._factors(3)
        tickers = ["005930", "000660", "035720"]
        result = compute_composite_scores(factors, tickers=tickers)
        self.assertEqual(result.scores[0].ticker, "005930")

    def test_exports_from_init(self):
        from src.backtest import compute_composite_scores as ccs
        self.assertTrue(callable(ccs))


if __name__ == "__main__":
    unittest.main()
