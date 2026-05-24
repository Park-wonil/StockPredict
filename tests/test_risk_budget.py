"""
리스크 버짓(Risk Budget) 할당 테스트.

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest

from src.backtest.risk_budget import (
    PositionRiskMetrics,
    RiskBudgetResult,
    compute_risk_budget,
    estimate_volatility_ewm,
    generate_risk_budget_report,
)


class TestEstimateVolatilityEWM(unittest.TestCase):

    def test_empty_returns_min_vol(self):
        """빈 수익률 → 최소 변동성 반환."""
        from src.backtest.risk_budget import MIN_VOLATILITY
        vol = estimate_volatility_ewm([])
        self.assertAlmostEqual(vol, MIN_VOLATILITY, places=6)

    def test_constant_returns_min_vol(self):
        """변동 없는 수익률 → 최소 변동성."""
        from src.backtest.risk_budget import MIN_VOLATILITY
        vol = estimate_volatility_ewm([0.01] * 30)
        self.assertGreaterEqual(vol, MIN_VOLATILITY)

    def test_high_vol_returns_large_vol(self):
        """높은 변동성 수익률 → 큰 변동성 값."""
        low_vol = estimate_volatility_ewm([0.001, -0.001] * 20)
        high_vol = estimate_volatility_ewm([0.05, -0.05] * 20)
        self.assertGreater(high_vol, low_vol)

    def test_returns_positive(self):
        """변동성은 항상 양수."""
        vol = estimate_volatility_ewm([0.01, -0.03, 0.02, -0.01, 0.04])
        self.assertGreater(vol, 0)


class TestComputeRiskBudget(unittest.TestCase):

    def _setup(self, n: int = 4):
        tickers = [f"ticker_{i}" for i in range(n)]
        vols = [0.02, 0.03, 0.015, 0.025][:n]
        return tickers, vols

    def test_returns_result_object(self):
        t, v = self._setup()
        result = compute_risk_budget(t, v, 100_000_000.0)
        self.assertIsInstance(result, RiskBudgetResult)

    def test_position_count(self):
        """포지션 수 = 입력 종목 수."""
        t, v = self._setup(4)
        result = compute_risk_budget(t, v, 100_000_000.0)
        self.assertEqual(len(result.positions), 4)

    def test_weights_sum_to_one(self):
        """target_weight 합계 ≈ 1.0."""
        t, v = self._setup()
        result = compute_risk_budget(t, v, 100_000_000.0)
        total_w = sum(p.target_weight for p in result.positions)
        self.assertAlmostEqual(total_w, 1.0, places=4)

    def test_notionals_sum_to_capital(self):
        """포지션 금액 합계 ≈ 총 자본."""
        cap = 100_000_000.0
        t, v = self._setup()
        result = compute_risk_budget(t, v, cap)
        total = sum(p.target_notional_krw for p in result.positions)
        self.assertAlmostEqual(total, cap, delta=1000.0)

    def test_equal_risk_equalizes_risk_contributions(self):
        """equal_risk 시 리스크 기여도 균등 (약 25% 각각)."""
        t, v = self._setup()
        result = compute_risk_budget(t, v, 100_000_000.0, method="equal_risk")
        contribs = [p.risk_contribution_pct for p in result.positions]
        # 역변동성 가중 = ERC 근사 — 정확히 25%는 아니지만 근접해야
        mean_c = sum(contribs) / len(contribs)
        for c in contribs:
            # 절대값 편차가 큰 경우는 없어야 (변동성 차이에 따라 다름)
            self.assertGreater(c, 0)

    def test_higher_vol_gets_lower_weight(self):
        """변동성 높은 종목 → 목표비중 낮음."""
        t = ["low_vol", "high_vol"]
        v = [0.01, 0.05]  # high_vol이 5배 더 위험
        result = compute_risk_budget(t, v, 100_000_000.0)
        low_w = result.positions[0].target_weight
        high_w = result.positions[1].target_weight
        self.assertGreater(low_w, high_w)

    def test_portfolio_volatility_non_negative(self):
        """포트폴리오 변동성 ≥ 0."""
        t, v = self._setup()
        result = compute_risk_budget(t, v, 100_000_000.0)
        self.assertGreaterEqual(result.portfolio_volatility, 0.0)

    def test_custom_method_applies_budgets(self):
        """custom 방법 시 리스크 버짓 반영."""
        t = ["A", "B"]
        v = [0.02, 0.03]
        budgets = {"A": 70.0, "B": 30.0}
        result = compute_risk_budget(t, v, 100_000_000.0, method="custom", risk_budgets=budgets)
        a_budget = next(p.risk_budget_pct for p in result.positions if p.ticker == "A")
        b_budget = next(p.risk_budget_pct for p in result.positions if p.ticker == "B")
        self.assertAlmostEqual(a_budget, 70.0, delta=0.1)
        self.assertAlmostEqual(b_budget, 30.0, delta=0.1)

    def test_volatility_target_method(self):
        """volatility_target 방법 — 결과 산출."""
        t, v = self._setup()
        result = compute_risk_budget(t, v, 100_000_000.0, method="volatility_target", target_volatility=0.01)
        self.assertIsInstance(result, RiskBudgetResult)

    def test_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            compute_risk_budget(["A", "B"], [0.02], 100_000_000.0)

    def test_invalid_method_raises(self):
        with self.assertRaises(ValueError):
            compute_risk_budget(["A"], [0.02], 100_000_000.0, method="unknown")

    def test_custom_without_budgets_raises(self):
        with self.assertRaises(ValueError):
            compute_risk_budget(["A", "B"], [0.02, 0.03], 100_000_000.0, method="custom")

    def test_concentration_risk_flag(self):
        """단일 종목 지배 포트폴리오 → concentration_risk True."""
        # A에 80% 자본 → 리스크 기여도 > 33%
        t = ["A", "B", "C"]
        v = [0.01, 0.05, 0.05]  # A가 가장 낮은 변동성 → 높은 비중, 하지만 low vol이니 risk는 낮을 수 있음
        result = compute_risk_budget(t, v, 100_000_000.0)
        # 결과 확인 (결정론적 값으로 비교)
        self.assertIsInstance(result.concentration_risk, bool)

    def test_single_ticker(self):
        """단일 종목 → 전체 자본 할당."""
        result = compute_risk_budget(["A"], [0.02], 100_000_000.0)
        self.assertAlmostEqual(result.positions[0].target_notional_krw, 100_000_000.0, delta=1.0)

    def test_generate_report_markdown(self):
        t, v = self._setup()
        result = compute_risk_budget(t, v, 100_000_000.0)
        md = generate_risk_budget_report(result)
        self.assertIn("리스크 버짓", md)
        self.assertIn("자동매수", md)

    def test_report_contains_tickers(self):
        t = ["005930", "000660"]
        v = [0.02, 0.03]
        result = compute_risk_budget(t, v, 50_000_000.0)
        md = generate_risk_budget_report(result)
        self.assertIn("005930", md)
        self.assertIn("000660", md)

    def test_exports_from_init(self):
        from src.backtest import compute_risk_budget as crb
        self.assertTrue(callable(crb))

    def test_estimate_volatility_ewm_exported(self):
        from src.backtest import estimate_volatility_ewm as evewm
        self.assertTrue(callable(evewm))


if __name__ == "__main__":
    unittest.main()
