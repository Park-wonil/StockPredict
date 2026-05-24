"""
Brinson 성과 귀인 + 턴오버 분석 + 스트레스 테스트 통합 테스트.

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest

from src.backtest.brinson import (
    BrinsonResult,
    SectorAttribution,
    compute_brinson_attribution,
    generate_brinson_report,
)
from src.backtest.turnover import (
    NetSharpeResult,
    TurnoverResult,
    compute_net_sharpe,
    compute_turnover,
    generate_turnover_report,
)
from src.backtest.stress import (
    ScenarioResult,
    StressTestResult,
    compute_historical_var,
    compute_stress_test,
    generate_stress_report,
    SCENARIO_DEFAULTS,
)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Brinson 성과 귀인
# ═══════════════════════════════════════════════════════════════════════════════

class TestBrinsonAttribution(unittest.TestCase):

    def _base_inputs(self):
        port_w = {"IT": 0.50, "금융": 0.30, "소비재": 0.20}
        bench_w = {"IT": 0.30, "금융": 0.40, "소비재": 0.30}
        port_r = {"IT": 0.10, "금융": 0.05, "소비재": 0.03}
        bench_r = {"IT": 0.08, "금융": 0.04, "소비재": 0.02}
        return port_w, bench_w, port_r, bench_r

    def test_returns_result_object(self):
        result = compute_brinson_attribution(*self._base_inputs())
        self.assertIsInstance(result, BrinsonResult)

    def test_active_return_equals_port_minus_bench(self):
        pw, bw, pr, br = self._base_inputs()
        result = compute_brinson_attribution(pw, bw, pr, br)
        expected_active = result.total_portfolio_return - result.total_benchmark_return
        self.assertAlmostEqual(result.total_active_return, expected_active, places=5)

    def test_attribution_sums_to_active_return(self):
        """배분+선종목+교호 합계 ≈ 초과수익."""
        result = compute_brinson_attribution(*self._base_inputs())
        explained = (
            result.total_allocation_effect
            + result.total_selection_effect
            + result.total_interaction_effect
        )
        self.assertAlmostEqual(explained, result.total_active_return, places=4)

    def test_sector_count_matches_union(self):
        """섹터 수 = 포트 ∪ 벤치마크 섹터 수."""
        result = compute_brinson_attribution(*self._base_inputs())
        self.assertEqual(len(result.sector_attributions), 3)

    def test_overweight_outperform_positive_allocation(self):
        """IT 초과비중 + IT 벤치 > 총 벤치 → 배분 효과 양수."""
        pw = {"IT": 0.80, "기타": 0.20}
        bw = {"IT": 0.50, "기타": 0.50}
        # IT bench_ret = 0.10, total_bench_ret = 0.10*0.5 + 0.02*0.5 = 0.06
        # alloc_IT = (0.8 - 0.5) * (0.10 - 0.06) = 0.3 * 0.04 = 0.012 > 0
        pr = {"IT": 0.10, "기타": 0.02}
        br = {"IT": 0.10, "기타": 0.02}
        result = compute_brinson_attribution(pw, bw, pr, br)
        it_attr = next(s for s in result.sector_attributions if s.sector == "IT")
        self.assertGreater(it_attr.allocation_effect, 0)

    def test_sector_total_effect_sum_equals_active_return(self):
        """섹터별 total_effect 합계 ≈ 초과수익."""
        result = compute_brinson_attribution(*self._base_inputs())
        sector_total = sum(s.total_effect for s in result.sector_attributions)
        self.assertAlmostEqual(sector_total, result.total_active_return, places=4)

    def test_equal_weights_zero_allocation(self):
        """동일 비중 → 배분 효과 0."""
        pw = {"A": 0.5, "B": 0.5}
        bw = {"A": 0.5, "B": 0.5}
        pr = {"A": 0.10, "B": 0.05}
        br = {"A": 0.08, "B": 0.03}
        result = compute_brinson_attribution(pw, bw, pr, br)
        self.assertAlmostEqual(result.total_allocation_effect, 0.0, places=8)

    def test_equal_returns_zero_selection_and_interaction(self):
        """섹터 내 동일 수익률 → 선종목·교호 효과 0."""
        pw = {"A": 0.6, "B": 0.4}
        bw = {"A": 0.4, "B": 0.6}
        pr = {"A": 0.05, "B": 0.02}  # port == bench return per sector
        br = {"A": 0.05, "B": 0.02}
        result = compute_brinson_attribution(pw, bw, pr, br)
        self.assertAlmostEqual(result.total_selection_effect, 0.0, places=8)
        self.assertAlmostEqual(result.total_interaction_effect, 0.0, places=8)

    def test_missing_sector_in_portfolio_uses_zero_weight(self):
        """포트폴리오에 없는 섹터 → 비중 0으로 처리."""
        pw = {"IT": 1.0}
        bw = {"IT": 0.5, "금융": 0.5}
        pr = {"IT": 0.10}
        br = {"IT": 0.08, "금융": 0.04}
        result = compute_brinson_attribution(pw, bw, pr, br)
        fin = next(s for s in result.sector_attributions if s.sector == "금융")
        self.assertEqual(fin.portfolio_weight, 0.0)

    def test_empty_inputs_raises(self):
        with self.assertRaises(ValueError):
            compute_brinson_attribution({}, {}, {}, {})

    def test_report_contains_brinson(self):
        result = compute_brinson_attribution(*self._base_inputs())
        md = generate_brinson_report(result)
        self.assertIn("Brinson", md)
        self.assertIn("배분", md)
        self.assertIn("선종목", md)

    def test_report_contains_sector(self):
        result = compute_brinson_attribution(*self._base_inputs())
        md = generate_brinson_report(result)
        self.assertIn("IT", md)
        self.assertIn("금융", md)

    def test_exports_from_init(self):
        from src.backtest import compute_brinson_attribution as cba
        self.assertTrue(callable(cba))

    def test_brinson_result_exported(self):
        from src.backtest import BrinsonResult as BR
        self.assertIs(BR, BrinsonResult)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. 턴오버 분석
# ═══════════════════════════════════════════════════════════════════════════════

class TestTurnover(unittest.TestCase):

    def _weight_series(self):
        return [
            {"A": 0.5, "B": 0.5},
            {"A": 0.6, "B": 0.4},
            {"A": 0.4, "B": 0.6},
            {"A": 0.5, "B": 0.3, "C": 0.2},
        ]

    def test_returns_turnover_result(self):
        result = compute_turnover(self._weight_series())
        self.assertIsInstance(result, TurnoverResult)

    def test_snapshot_count(self):
        """스냅샷 수 = 시계열 길이 - 1."""
        ws = self._weight_series()
        result = compute_turnover(ws)
        self.assertEqual(len(result.snapshots), len(ws) - 1)

    def test_two_way_is_double_one_way(self):
        result = compute_turnover(self._weight_series())
        self.assertAlmostEqual(
            result.avg_two_way_turnover, result.avg_one_way_turnover * 2, places=6
        )

    def test_no_change_zero_turnover(self):
        """비중 변화 없음 → 턴오버 0."""
        ws = [{"A": 0.5, "B": 0.5}] * 5
        result = compute_turnover(ws)
        self.assertAlmostEqual(result.avg_one_way_turnover, 0.0, places=6)

    def test_complete_replacement_turnover_1(self):
        """전체 교체 → 단방향 턴오버 ≈ 1.0."""
        ws = [{"A": 1.0}, {"B": 1.0}]
        result = compute_turnover(ws)
        self.assertAlmostEqual(result.avg_one_way_turnover, 1.0, places=6)

    def test_annualized_turnover_scales_with_freq(self):
        """연환산 = 기간당 × rebalance_per_year."""
        ws = self._weight_series()
        result = compute_turnover(ws, rebalance_per_year=12)
        expected = result.avg_one_way_turnover * 12
        self.assertAlmostEqual(result.annualized_turnover, expected, places=4)

    def test_max_turnover_ge_avg(self):
        result = compute_turnover(self._weight_series())
        self.assertGreaterEqual(result.max_turnover, result.avg_one_way_turnover)

    def test_empty_series_raises(self):
        with self.assertRaises(ValueError):
            compute_turnover([])

    def test_single_period_zero_snapshots(self):
        """1개 기간 → 스냅샷 0개."""
        result = compute_turnover([{"A": 1.0}])
        self.assertEqual(len(result.snapshots), 0)
        self.assertAlmostEqual(result.avg_one_way_turnover, 0.0)

    def test_exports_from_init(self):
        from src.backtest import compute_turnover as ct
        self.assertTrue(callable(ct))


class TestNetSharpe(unittest.TestCase):

    def _rets(self):
        import random
        rng = random.Random(42)
        return [rng.gauss(0.0008, 0.012) for _ in range(252)]

    def test_returns_net_sharpe_result(self):
        result = compute_net_sharpe(self._rets(), cost_per_period_pct=0.0)
        self.assertIsInstance(result, NetSharpeResult)

    def test_zero_cost_gross_equals_net(self):
        """비용 0 → 세전 = 세후 Sharpe."""
        result = compute_net_sharpe(self._rets(), cost_per_period_pct=0.0)
        self.assertAlmostEqual(result.gross_sharpe, result.net_sharpe, places=4)
        self.assertAlmostEqual(result.sharpe_degradation, 0.0, places=4)

    def test_cost_reduces_net_sharpe(self):
        """비용 존재 → 세후 Sharpe < 세전."""
        result = compute_net_sharpe(self._rets(), cost_per_period_pct=0.01)
        self.assertLess(result.net_sharpe, result.gross_sharpe)

    def test_net_return_less_than_gross(self):
        result = compute_net_sharpe(self._rets(), cost_per_period_pct=0.01)
        self.assertLess(result.net_return_pct, result.gross_return_pct)

    def test_breakeven_equals_total_cost(self):
        """손익분기 알파 = 연간 총비용."""
        cost = 0.005  # 0.005% per day × 252 = 1.26% per year
        result = compute_net_sharpe(self._rets(), cost_per_period_pct=cost)
        self.assertAlmostEqual(result.breakeven_alpha_pct, cost * 252, places=2)

    def test_insufficient_data_raises(self):
        with self.assertRaises(ValueError):
            compute_net_sharpe([0.01])

    def test_report_contains_sharpe(self):
        turnover = compute_turnover([{"A": 0.5, "B": 0.5}, {"A": 0.6, "B": 0.4}])
        net_sharpe = compute_net_sharpe(self._rets(), cost_per_period_pct=0.001)
        md = generate_turnover_report(turnover, net_sharpe)
        self.assertIn("Sharpe", md)
        self.assertIn("턴오버", md)

    def test_net_sharpe_exported(self):
        from src.backtest import compute_net_sharpe as cns
        self.assertTrue(callable(cns))


# ═══════════════════════════════════════════════════════════════════════════════
# 3. 스트레스 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestStressTest(unittest.TestCase):

    def _inputs(self):
        weights = {"삼성전자": 0.40, "SK하이닉스": 0.30, "NAVER": 0.30}
        betas = {"삼성전자": 1.1, "SK하이닉스": 1.4, "NAVER": 0.9}
        return weights, betas

    def test_returns_stress_result(self):
        w, b = self._inputs()
        result = compute_stress_test(w, b)
        self.assertIsInstance(result, StressTestResult)

    def test_scenario_count_matches_defaults(self):
        w, b = self._inputs()
        result = compute_stress_test(w, b)
        self.assertEqual(len(result.scenarios), len(SCENARIO_DEFAULTS))

    def test_custom_scenarios(self):
        w, b = self._inputs()
        custom = {"소폭 하락": -0.10, "대폭 하락": -0.40}
        result = compute_stress_test(w, b, custom)
        self.assertEqual(len(result.scenarios), 2)

    def test_portfolio_beta_weighted_average(self):
        """가중 베타 = Σ(비중 × 베타)."""
        w = {"A": 0.5, "B": 0.5}
        b = {"A": 1.0, "B": 2.0}
        result = compute_stress_test(w, b, {"shock": -0.1})
        self.assertAlmostEqual(result.portfolio_beta, 1.5, places=4)

    def test_high_beta_larger_loss(self):
        """고베타 포트폴리오 → 더 큰 손실."""
        w = {"A": 1.0}
        b_low = {"A": 0.5}
        b_high = {"A": 2.0}
        scenarios = {"crash": -0.30}
        r_low = compute_stress_test(w, b_low, scenarios)
        r_high = compute_stress_test(w, b_high, scenarios)
        self.assertLess(r_high.worst_loss_pct, r_low.worst_loss_pct)

    def test_positive_shock_positive_gain(self):
        """양수 충격 → 포트 수익 양수."""
        w = {"A": 1.0}
        b = {"A": 1.0}
        result = compute_stress_test(w, b, {"boom": 0.20})
        self.assertGreater(result.scenarios[0].portfolio_loss_pct, 0)

    def test_capital_gives_loss_in_krw(self):
        w, betas = self._inputs()
        result = compute_stress_test(w, betas, total_capital_krw=100_000_000.0)
        # 손실 KRW는 음수 (자본 감소)
        losses = [s.portfolio_loss_krw for s in result.scenarios if s.portfolio_loss_krw is not None]
        self.assertTrue(any(l < 0 for l in losses))

    def test_recovery_required_non_negative(self):
        """회복 필요 수익률 ≥ 0."""
        w, b = self._inputs()
        result = compute_stress_test(w, b)
        for s in result.scenarios:
            self.assertGreaterEqual(s.recovery_required_pct, 0)

    def test_missing_beta_defaults_to_one(self):
        """베타 미입력 종목 → 1.0 가정."""
        w = {"A": 0.5, "B": 0.5}
        b = {"A": 1.5}  # B는 미입력
        result = compute_stress_test(w, b, {"crash": -0.20})
        # 포트베타 = 0.5 × 1.5 + 0.5 × 1.0 = 1.25
        self.assertAlmostEqual(result.portfolio_beta, 1.25, places=4)

    def test_empty_weights_raises(self):
        with self.assertRaises(ValueError):
            compute_stress_test({}, {})

    def test_worst_scenario_is_minimum_loss(self):
        w, b = self._inputs()
        result = compute_stress_test(w, b)
        min_loss = min(s.portfolio_loss_pct for s in result.scenarios)
        self.assertEqual(result.worst_loss_pct, min_loss)

    def test_report_contains_stress(self):
        w, b = self._inputs()
        result = compute_stress_test(w, b)
        md = generate_stress_report(result)
        self.assertIn("스트레스", md)
        self.assertIn("베타", md)

    def test_report_contains_scenario_names(self):
        w, b = self._inputs()
        custom = {"폭락 시나리오": -0.40}
        result = compute_stress_test(w, b, custom)
        md = generate_stress_report(result)
        self.assertIn("폭락 시나리오", md)

    def test_exports_from_init(self):
        from src.backtest import compute_stress_test as cst
        self.assertTrue(callable(cst))

    def test_scenario_result_exported(self):
        from src.backtest import ScenarioResult as SR
        self.assertIs(SR, ScenarioResult)

    def test_scenario_defaults_exported(self):
        from src.backtest import SCENARIO_DEFAULTS as SD
        self.assertIsInstance(SD, dict)
        self.assertGreater(len(SD), 0)


class TestHistoricalVaR(unittest.TestCase):

    def _rets(self):
        import random
        rng = random.Random(1)
        return [rng.gauss(-0.001, 0.015) for _ in range(500)]

    def test_returns_tuple(self):
        var, cvar = compute_historical_var(self._rets())
        self.assertIsInstance(var, float)
        self.assertIsInstance(cvar, float)

    def test_cvar_ge_var(self):
        """CVaR ≥ VaR (더 보수적)."""
        var, cvar = compute_historical_var(self._rets())
        self.assertGreaterEqual(cvar, var)

    def test_both_positive(self):
        """VaR, CVaR 모두 양수 (손실 크기)."""
        var, cvar = compute_historical_var(self._rets())
        self.assertGreaterEqual(var, 0)
        self.assertGreaterEqual(cvar, 0)

    def test_insufficient_data_returns_zeros(self):
        var, cvar = compute_historical_var([0.01] * 5)
        self.assertEqual(var, 0.0)
        self.assertEqual(cvar, 0.0)

    def test_horizon_scaling(self):
        """보유기간 증가 → VaR 증가."""
        var1, _ = compute_historical_var(self._rets(), horizon_days=1)
        var5, _ = compute_historical_var(self._rets(), horizon_days=5)
        self.assertGreater(var5, var1)

    def test_higher_confidence_higher_var(self):
        """신뢰수준 높을수록 VaR 큼."""
        var95, _ = compute_historical_var(self._rets(), confidence=0.95)
        var99, _ = compute_historical_var(self._rets(), confidence=0.99)
        self.assertGreaterEqual(var99, var95)

    def test_historical_var_exported(self):
        from src.backtest import compute_historical_var as chv
        self.assertTrue(callable(chv))


if __name__ == "__main__":
    unittest.main()
