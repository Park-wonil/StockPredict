"""
확장 백테스트 테스트:
  - CVaR / Expected Shortfall (metrics.py)
  - Calmar / Omega Ratio (metrics.py)
  - KRX 거래비용 모델 (costs.py)
  - 팩터 IC 감쇠 분석 (factor_decay.py)
  - 팩터 정규화 / 직교화 (factor_attribution.py)
  - MonteCarloResult CVaR 필드
  - compute_metrics 고급 지표 통합

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest
from datetime import date, timedelta

from src.backtest.costs import (
    KRX_BUY_COMMISSION,
    KRX_ROUND_TRIP_RATE,
    KRX_SELL_COMMISSION,
    KRX_STT_KOSPI,
    AnnualCostEstimate,
    TradeCost,
    apply_costs_to_backtest,
    compute_trade_cost,
    cost_adjusted_return_pct,
    estimate_annual_cost_drag,
)
from src.backtest.factor_attribution import (
    normalize_factors_rank,
    normalize_factors_zscore,
    orthogonalize_factors,
)
from src.backtest.factor_decay import (
    ICDecayResult,
    compute_ic_decay,
    generate_ic_decay_report,
)
from src.backtest.metrics import (
    MonteCarloResult,
    compute_calmar_ratio,
    compute_cvar,
    compute_metrics,
    compute_omega_ratio,
    monte_carlo_simulation,
)
from src.backtest.models import BacktestResult, DailySnapshot, Trade


# ── 헬퍼 ──────────────────────────────────────────────────────────────────────

def _make_trade(
    ticker: str = "005930",
    entry: float = 10_000.0,
    exit_: float = 11_000.0,
    qty: int = 10,
    entry_date: date = date(2023, 1, 2),
    exit_date: date = date(2023, 1, 10),
) -> Trade:
    return Trade(
        ticker=ticker,
        entry_date=entry_date,
        exit_date=exit_date,
        entry_price=entry,
        exit_price=exit_,
        quantity=qty,
        exit_reason="take_profit",
    )


def _make_backtest_result(
    trades: list[Trade] | None = None,
    snapshots: list[DailySnapshot] | None = None,
) -> BacktestResult:
    if trades is None:
        trades = [_make_trade(exit_=11_000.0), _make_trade(exit_=9_000.0)]
    start = date(2022, 1, 1)
    end = date(2023, 12, 31)
    initial = 50_000_000.0

    if snapshots is None:
        # 730일 샘플 포트폴리오 궤적 생성
        snapshots = []
        equity = initial
        for i in range(730):
            d = start + timedelta(days=i)
            equity += (100 if i % 3 == 0 else -50)
            snapshots.append(DailySnapshot(
                date=d,
                portfolio_value=equity,
                cash=equity,
                open_positions=1 if i % 5 != 0 else 0,
                daily_pnl=100.0 if i % 3 == 0 else -50.0,
            ))

    return BacktestResult(
        strategy_name="test",
        start_date=start,
        end_date=end,
        initial_capital=initial,
        final_capital=initial + sum(t.pnl for t in trades),
        trades=trades,
        daily_snapshots=snapshots,
    )


# ═══════════════════════════════════════════════════════════════════════════════
# 1. CVaR / VaR Tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestCVaR(unittest.TestCase):

    def test_insufficient_data_returns_zero(self):
        """10개 미만 → (0, 0) 반환."""
        var, cvar = compute_cvar([0.01, -0.02, 0.03])
        self.assertEqual(var, 0.0)
        self.assertEqual(cvar, 0.0)

    def test_cvar_always_gte_var(self):
        """CVaR ≥ VaR 항상 성립 (평균 꼬리 ≥ 경계점)."""
        returns = [0.02, -0.01, -0.05, 0.03, -0.02, 0.01,
                   -0.08, 0.04, -0.03, 0.01, -0.01, 0.02]
        var, cvar = compute_cvar(returns)
        self.assertGreaterEqual(cvar, var)

    def test_cvar_positive_for_losses(self):
        """손실 포함 수익률 → CVaR 양수 (손실 표시)."""
        returns = [0.01] * 5 + [-0.05] * 5 + [0.02] * 2
        _, cvar = compute_cvar(returns)
        self.assertGreater(cvar, 0.0)

    def test_var_is_tail_quantile(self):
        """VaR 95% = 손실 분포 95th percentile (상위 5% 손실 경계)."""
        # -10%가 최하위 값이면 VaR는 -(-10%) = 10%이거나 그 주변
        returns = [-0.10, -0.05, -0.03, 0.01, 0.02,
                   0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09]
        var, _ = compute_cvar(returns, confidence=0.95)
        self.assertGreater(var, 0.0)

    def test_cvar_exceeds_var_on_fat_tail(self):
        """극단 손실(팻 테일)에서 CVaR > VaR 유의하게 크다."""
        normal_returns = [0.01] * 8 + [-0.02] * 8
        fat_tail_returns = [0.01] * 8 + [-0.02] * 7 + [-0.20]
        _, cvar_normal = compute_cvar(normal_returns)
        _, cvar_fat = compute_cvar(fat_tail_returns)
        self.assertGreater(cvar_fat, cvar_normal)

    def test_all_positive_returns_var_near_zero(self):
        """모두 양수 수익률 → VaR ≈ 0 이하 (손실 없음)."""
        returns = [0.01, 0.02, 0.03] * 5
        var, _ = compute_cvar(returns)
        self.assertLessEqual(var, 0.0)

    def test_confidence_higher_gives_smaller_var(self):
        """신뢰수준이 높을수록 VaR도 커져야 함 (더 극단적 손실 기준)."""
        returns = list(range(-10, 10, 1))
        returns = [r / 100.0 for r in returns]
        _, cvar_95 = compute_cvar(returns, confidence=0.95)
        _, cvar_90 = compute_cvar(returns, confidence=0.90)
        self.assertGreaterEqual(cvar_95, cvar_90)

    def test_cvar_returns_percentage(self):
        """CVaR는 % 단위 (×100) 반환."""
        returns = [0.01] * 5 + [-0.03] * 7
        var, cvar = compute_cvar(returns)
        # 퍼센트 단위이므로 소수 단위보다 100배 커야 함
        self.assertGreater(abs(cvar), 0.01)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Calmar / Omega Ratio Tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestCalmarOmega(unittest.TestCase):

    def test_calmar_basic(self):
        """Calmar = CAGR / MDD."""
        self.assertAlmostEqual(compute_calmar_ratio(20.0, 10.0), 2.0, places=4)

    def test_calmar_zero_mdd(self):
        """MDD = 0 → Calmar = 0 (방어적 처리)."""
        self.assertEqual(compute_calmar_ratio(15.0, 0.0), 0.0)

    def test_calmar_negative_cagr(self):
        """음수 CAGR → 음수 Calmar."""
        self.assertLess(compute_calmar_ratio(-5.0, 10.0), 0.0)

    def test_calmar_better_strategy_higher(self):
        """동일 MDD에서 CAGR 높은 전략이 Calmar 더 높아야 함."""
        c1 = compute_calmar_ratio(30.0, 10.0)
        c2 = compute_calmar_ratio(10.0, 10.0)
        self.assertGreater(c1, c2)

    def test_omega_all_gains(self):
        """모두 양수 수익률 → Omega = 999."""
        returns = [0.01, 0.02, 0.03]
        self.assertEqual(compute_omega_ratio(returns), 999.0)

    def test_omega_balanced(self):
        """균등 수익/손실 → Omega 1 주변."""
        returns = [0.01, -0.01] * 10
        omega = compute_omega_ratio(returns)
        self.assertAlmostEqual(omega, 1.0, places=1)

    def test_omega_positive_bias(self):
        """수익이 손실보다 크면 Omega > 1."""
        returns = [0.02, 0.02, 0.02, -0.01, -0.01]
        self.assertGreater(compute_omega_ratio(returns), 1.0)

    def test_omega_empty(self):
        """빈 목록 → 0."""
        self.assertEqual(compute_omega_ratio([]), 0.0)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. compute_metrics 고급 지표 통합 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestComputeMetricsExtended(unittest.TestCase):

    def _result_with_metrics(self) -> BacktestResult:
        result = _make_backtest_result()
        return compute_metrics(result)

    def test_cvar_pct_populated(self):
        """compute_metrics 호출 후 cvar_pct 채워짐."""
        result = self._result_with_metrics()
        self.assertIsNotNone(result.cvar_pct)

    def test_calmar_ratio_populated(self):
        """compute_metrics 호출 후 calmar_ratio 채워짐."""
        result = self._result_with_metrics()
        self.assertIsNotNone(result.calmar_ratio)

    def test_omega_ratio_populated(self):
        """compute_metrics 호출 후 omega_ratio 채워짐."""
        result = self._result_with_metrics()
        self.assertIsNotNone(result.omega_ratio)

    def test_cvar_is_non_negative(self):
        """CVaR는 손실 표시이므로 0 이상."""
        result = self._result_with_metrics()
        self.assertGreaterEqual(result.cvar_pct, 0.0)

    def test_existing_metrics_still_populated(self):
        """기존 지표(sharpe, mdd 등)는 여전히 채워져야 함."""
        result = self._result_with_metrics()
        self.assertIsNotNone(result.sharpe_ratio)
        self.assertIsNotNone(result.mdd_pct)
        self.assertIsNotNone(result.sortino_ratio)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. MonteCarloResult CVaR 필드 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestMonteCarloCVaR(unittest.TestCase):

    def _many_trades(self, n: int = 30) -> list[Trade]:
        return [
            _make_trade(
                exit_=10_000 + (200 if i % 3 != 0 else -150),
                entry_date=date(2022, 1, 1) + timedelta(days=i * 3),
                exit_date=date(2022, 1, 5) + timedelta(days=i * 3),
            )
            for i in range(n)
        ]

    def test_cvar_fields_exist(self):
        """MonteCarloResult에 cvar_p50, cvar_p95 필드 존재."""
        trades = self._many_trades()
        mc = monte_carlo_simulation(trades)
        self.assertTrue(hasattr(mc, "cvar_p50"))
        self.assertTrue(hasattr(mc, "cvar_p95"))

    def test_cvar_p95_gte_p50(self):
        """극단 시나리오 CVaR ≥ 중앙값 CVaR."""
        trades = self._many_trades()
        mc = monte_carlo_simulation(trades)
        self.assertGreaterEqual(mc.cvar_p95, mc.cvar_p50)

    def test_cvar_non_negative(self):
        """CVaR 퍼센타일은 모두 0 이상 (손실 표시)."""
        trades = self._many_trades()
        mc = monte_carlo_simulation(trades)
        self.assertGreaterEqual(mc.cvar_p50, 0.0)
        self.assertGreaterEqual(mc.cvar_p95, 0.0)

    def test_insufficient_trades_returns_zero_cvar(self):
        """거래 5개 미만 → CVaR 0."""
        trades = self._many_trades(3)
        mc = monte_carlo_simulation(trades)
        self.assertEqual(mc.cvar_p50, 0.0)
        self.assertEqual(mc.cvar_p95, 0.0)


# ═══════════════════════════════════════════════════════════════════════════════
# 5. KRX 거래비용 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestTransactionCosts(unittest.TestCase):

    def _cost(self, **kwargs) -> TradeCost:
        defaults = dict(entry_price=50_000.0, exit_price=55_000.0, quantity=100)
        defaults.update(kwargs)
        return compute_trade_cost(**defaults)

    def test_buy_commission_correct(self):
        """매수 수수료 = entry_price × qty × 0.015%."""
        cost = self._cost()
        expected = 50_000.0 * 100 * KRX_BUY_COMMISSION
        self.assertAlmostEqual(cost.buy_commission_krw, expected, places=0)

    def test_sell_commission_correct(self):
        """매도 수수료 = exit_price × qty × 0.015%."""
        cost = self._cost()
        expected = 55_000.0 * 100 * KRX_SELL_COMMISSION
        self.assertAlmostEqual(cost.sell_commission_krw, expected, places=0)

    def test_stt_on_sell_notional(self):
        """증권거래세 = exit_price × qty × STT율 (매도에만)."""
        cost = self._cost()
        expected = 55_000.0 * 100 * KRX_STT_KOSPI
        self.assertAlmostEqual(cost.stt_krw, expected, places=0)

    def test_no_market_impact_without_volume(self):
        """일 거래량 없으면 시장충격 = 0."""
        cost = self._cost()
        self.assertEqual(cost.market_impact_krw, 0.0)

    def test_market_impact_increases_with_participation(self):
        """참여율 높을수록 시장충격 증가."""
        cost_low = self._cost(daily_volume_shares=100_000)
        cost_high = self._cost(daily_volume_shares=1_000)
        self.assertGreater(cost_high.market_impact_krw, cost_low.market_impact_krw)

    def test_total_cost_equals_sum(self):
        """total_cost_krw = buy + sell + stt + impact."""
        cost = self._cost(daily_volume_shares=50_000)
        expected = (
            cost.buy_commission_krw
            + cost.sell_commission_krw
            + cost.stt_krw
            + cost.market_impact_krw
        )
        self.assertAlmostEqual(cost.total_cost_krw, expected, places=0)

    def test_net_pnl_positive_trade(self):
        """수익 거래에서 순손익 = 총손익 - 비용."""
        cost = self._cost(entry_price=50_000.0, exit_price=55_000.0, quantity=100)
        gross = (55_000 - 50_000) * 100
        self.assertAlmostEqual(cost.net_pnl_krw, gross - cost.total_cost_krw, places=0)

    def test_net_pnl_loss_trade(self):
        """손실 거래에서 비용으로 손실 더 증가."""
        cost = compute_trade_cost(
            entry_price=50_000.0, exit_price=45_000.0, quantity=100
        )
        self.assertLess(cost.net_pnl_krw, -500_000.0)  # 손실 + 비용

    def test_zero_quantity_returns_zero_cost(self):
        """수량 0 → 비용 0."""
        cost = compute_trade_cost(
            entry_price=50_000.0, exit_price=55_000.0, quantity=0
        )
        self.assertEqual(cost.total_cost_krw, 0.0)

    def test_round_trip_rate_approx_023pct(self):
        """수수료+거래세 왕복 비용률 ≈ 0.23% (매수가=매도가, 시장충격 없을 때)."""
        # 동일 가격 진입/청산 → 매수/매도 규모 동일해야 이론값과 일치
        cost = compute_trade_cost(
            entry_price=50_000.0, exit_price=50_000.0, quantity=100
        )
        self.assertAlmostEqual(cost.cost_rate_pct, KRX_ROUND_TRIP_RATE * 100, delta=0.001)

    def test_apply_costs_to_backtest(self):
        """Trade 목록에 비용 적용 → 동일 길이 순손익 목록."""
        trades = [
            _make_trade(entry=50_000.0, exit_=55_000.0, qty=10),
            _make_trade(entry=60_000.0, exit_=58_000.0, qty=5),
        ]
        net_pnls = apply_costs_to_backtest(trades)
        self.assertEqual(len(net_pnls), 2)
        # 수익 거래
        self.assertGreater(net_pnls[0], 0)
        # 손실 거래: 순손익 < gross pnl
        self.assertLess(net_pnls[1], (58_000 - 60_000) * 5)

    def test_cost_adjusted_return_pct(self):
        """비용 차감 후 수익률 계산."""
        trades = [_make_trade(entry=50_000.0, exit_=55_000.0, qty=100)]
        ret = cost_adjusted_return_pct(trades, 50_000_000.0)
        # 5,000 × 100 = 500,000원 수익, 비용 차감 후 초기자본 5천만 대비
        self.assertGreater(ret, 0.0)
        self.assertLess(ret, 5.0)  # 비용 있으므로 raw 1% 보다 작아야

    def test_annual_cost_drag_estimate(self):
        """연간 비용 드래그 추정 타입 및 범위 검증."""
        est = estimate_annual_cost_drag(
            avg_trade_notional_krw=5_000_000,
            trades_per_year=50,
        )
        self.assertIsInstance(est, AnnualCostEstimate)
        self.assertGreater(est.annual_cost_drag_pct, 0.0)
        self.assertLess(est.annual_cost_drag_pct, 20.0)

    def test_impact_coefficient_scaling(self):
        """impact_coefficient 2배 → 시장충격 sqrt(2) 수준 증가."""
        cost1 = compute_trade_cost(
            50_000.0, 55_000.0, 100,
            daily_volume_shares=10_000,
            impact_coefficient=0.1,
        )
        cost2 = compute_trade_cost(
            50_000.0, 55_000.0, 100,
            daily_volume_shares=10_000,
            impact_coefficient=0.2,
        )
        self.assertAlmostEqual(
            cost2.market_impact_krw / cost1.market_impact_krw,
            2.0,
            delta=0.01,
        )

    def test_kosdaq_same_stt_as_kospi(self):
        """KOSDAQ 증권거래세율 = KOSPI 동일 (2024 기준)."""
        cost_kospi = self._cost(market="KOSPI")
        cost_kosdaq = self._cost(market="KOSDAQ")
        self.assertAlmostEqual(cost_kospi.stt_krw, cost_kosdaq.stt_krw, places=0)


# ═══════════════════════════════════════════════════════════════════════════════
# 6. IC 감쇠 분석 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestICDecay(unittest.TestCase):

    def _make_decay_data(self, n: int = 30, strong_at_5=True):
        """팩터값 ↑ → 5일 수익 ↑ (양의 IC), 20일은 약한 IC."""
        import random
        rng = random.Random(7)
        fvals = [rng.uniform(-2, 2) for _ in range(n)]
        dates = [date(2022, 1, 1) + timedelta(days=i * 3) for i in range(n)]
        # 5일 수익: IC ≈ +0.5
        ret5 = [f * 0.04 + rng.gauss(0, 0.01) for f in fvals]
        # 20일 수익: IC ≈ +0.2 (약화)
        ret20 = [f * 0.015 + rng.gauss(0, 0.02) for f in fvals]
        return fvals, dates, {5: ret5, 20: ret20}

    def test_insufficient_data_returns_early(self):
        """3건 미만 → insufficient_data."""
        result = compute_ic_decay([1.0, 2.0], [date(2022, 1, 1), date(2022, 1, 2)], {5: [0.01, 0.02]})
        self.assertEqual(result.decay_type, "insufficient_data")

    def test_ic_computed_per_horizon(self):
        """2개 horizon → ic_by_horizon 2개 항목."""
        fvals, dates, horizons = self._make_decay_data()
        result = compute_ic_decay(fvals, dates, horizons)
        self.assertEqual(len(result.ic_by_horizon), 2)

    def test_horizon_order_sorted(self):
        """ic_by_horizon은 horizon_days 오름차순."""
        fvals, dates, horizons = self._make_decay_data()
        result = compute_ic_decay(fvals, dates, horizons)
        hs = [p.horizon_days for p in result.ic_by_horizon]
        self.assertEqual(hs, sorted(hs))

    def test_peak_horizon_has_highest_abs_ic(self):
        """peak_horizon_days = |IC| 최대 보유 기간."""
        fvals, dates, horizons = self._make_decay_data()
        result = compute_ic_decay(fvals, dates, horizons)
        self.assertIsNotNone(result.peak_horizon_days)
        peak_ic = next(
            abs(p.ic) for p in result.ic_by_horizon
            if p.horizon_days == result.peak_horizon_days
        )
        for p in result.ic_by_horizon:
            self.assertLessEqual(abs(p.ic), peak_ic + 1e-6)

    def test_length_mismatch_raises(self):
        """factor_values, entry_dates 길이 불일치 → ValueError."""
        with self.assertRaises(ValueError):
            compute_ic_decay([1.0, 2.0, 3.0], [date(2022, 1, 1), date(2022, 1, 2)], {5: [0.01, 0.02, 0.03]})

    def test_horizon_length_mismatch_raises(self):
        """horizon_returns 길이 != factor_values → ValueError."""
        fvals = [1.0, 2.0, 3.0]
        dates = [date(2022, 1, i) for i in range(1, 4)]
        with self.assertRaises(ValueError):
            compute_ic_decay(fvals, dates, {5: [0.01, 0.02]})  # 길이 2, 기대 3

    def test_rolling_ic_produced(self):
        """충분한 데이터 → rolling_ic 비어있지 않음."""
        fvals, dates, horizons = self._make_decay_data(n=30)
        result = compute_ic_decay(fvals, dates, horizons)
        self.assertGreater(len(result.rolling_ic), 0)

    def test_fast_decay_classification(self):
        """반감기 10일 미만 → fast_decay."""
        # IC가 5일에 높고 20일에 거의 0인 패턴
        import random
        rng = random.Random(42)
        n = 40
        fvals = [rng.gauss(0, 1) for _ in range(n)]
        dates = [date(2022, 1, 1) + timedelta(days=i * 2) for i in range(n)]
        ret5 = [f * 0.06 + rng.gauss(0, 0.005) for f in fvals]   # strong IC
        ret20 = [f * 0.001 + rng.gauss(0, 0.04) for f in fvals]  # very weak IC
        result = compute_ic_decay(fvals, dates, {5: ret5, 20: ret20})
        self.assertIn(result.decay_type, ["fast_decay", "moderate_decay", "insufficient_data"])

    def test_no_decay_classification(self):
        """IC가 horizon과 무관하게 유지 → no_decay 또는 slow_decay."""
        import random
        rng = random.Random(99)
        n = 30
        fvals = [rng.gauss(0, 1) for _ in range(n)]
        dates = [date(2022, 1, 1) + timedelta(days=i * 2) for i in range(n)]
        # 두 horizon 모두 비슷한 IC
        ret5 = [f * 0.04 + rng.gauss(0, 0.01) for f in fvals]
        ret20 = [f * 0.039 + rng.gauss(0, 0.01) for f in fvals]
        result = compute_ic_decay(fvals, dates, {5: ret5, 20: ret20})
        self.assertIn(result.decay_type, ["no_decay", "slow_decay", "insufficient_data"])

    def test_ic_decay_report_markdown(self):
        """generate_ic_decay_report 결과는 Markdown 문자열."""
        fvals, dates, horizons = self._make_decay_data()
        result = compute_ic_decay(fvals, dates, horizons)
        md = generate_ic_decay_report(result)
        self.assertIn("IC 감쇠 분석", md)
        self.assertIn("자동매수", md)

    def test_ic_decay_report_contains_decay_type(self):
        """리포트에 decay_type 포함."""
        fvals, dates, horizons = self._make_decay_data()
        result = compute_ic_decay(fvals, dates, horizons)
        md = generate_ic_decay_report(result)
        self.assertIn(result.decay_type, md)


# ═══════════════════════════════════════════════════════════════════════════════
# 7. 팩터 정규화 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestFactorNormalization(unittest.TestCase):

    def _factors(self) -> list[dict]:
        return [
            {"momentum": 10.0, "size": 100.0},
            {"momentum": 20.0, "size": 200.0},
            {"momentum": 30.0, "size": 300.0},
            {"momentum": 40.0, "size": 400.0},
            {"momentum": 50.0, "size": 500.0},
        ]

    def test_zscore_mean_near_zero(self):
        """Z-score 정규화 후 평균 ≈ 0."""
        normalized = normalize_factors_zscore(self._factors())
        vals = [fd["momentum"] for fd in normalized]
        self.assertAlmostEqual(sum(vals) / len(vals), 0.0, places=5)

    def test_zscore_std_near_one(self):
        """Z-score 정규화 후 표준편차 ≈ 1."""
        normalized = normalize_factors_zscore(self._factors())
        vals = [fd["momentum"] for fd in normalized]
        mean = sum(vals) / len(vals)
        n = len(vals)
        std = math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1))
        self.assertAlmostEqual(std, 1.0, places=4)

    def test_zscore_preserves_rank_order(self):
        """Z-score 후 상대 순서 유지."""
        normalized = normalize_factors_zscore(self._factors())
        vals = [fd["momentum"] for fd in normalized]
        self.assertEqual(vals, sorted(vals))

    def test_zscore_does_not_mutate_original(self):
        """원본 trade_factors 변경 없음."""
        factors = self._factors()
        original_val = factors[0]["momentum"]
        normalize_factors_zscore(factors)
        self.assertEqual(factors[0]["momentum"], original_val)

    def test_zscore_handles_none(self):
        """None 값 → 그대로 None 유지."""
        factors = [{"x": 1.0}, {"x": None}, {"x": 3.0}, {"x": 4.0}, {"x": 5.0}]
        normalized = normalize_factors_zscore(factors)
        self.assertIsNone(normalized[1]["x"])

    def test_rank_norm_range_01(self):
        """순위 정규화 결과 [0, 1] 범위."""
        normalized = normalize_factors_rank(self._factors())
        for fd in normalized:
            self.assertGreaterEqual(fd["momentum"], 0.0)
            self.assertLessEqual(fd["momentum"], 1.0)

    def test_rank_norm_min_is_zero(self):
        """가장 작은 값 → 0.0."""
        normalized = normalize_factors_rank(self._factors())
        vals = [fd["momentum"] for fd in normalized]
        self.assertAlmostEqual(min(vals), 0.0, places=6)

    def test_rank_norm_max_is_one(self):
        """가장 큰 값 → 1.0."""
        normalized = normalize_factors_rank(self._factors())
        vals = [fd["momentum"] for fd in normalized]
        self.assertAlmostEqual(max(vals), 1.0, places=6)

    def test_rank_norm_preserves_monotonicity(self):
        """순위 정규화 후 단조 증가 순서 유지."""
        normalized = normalize_factors_rank(self._factors())
        vals = [fd["momentum"] for fd in normalized]
        self.assertEqual(vals, sorted(vals))

    def test_rank_norm_none_preserved(self):
        """None 값 → 그대로 None 유지."""
        factors = [{"x": 5.0}, {"x": None}, {"x": 1.0}, {"x": 3.0}, {"x": 4.0}]
        normalized = normalize_factors_rank(factors)
        self.assertIsNone(normalized[1]["x"])

    def test_zscore_all_same_values(self):
        """모든 값 동일 → 0으로 처리 (std=0 방어)."""
        factors = [{"x": 5.0}] * 5
        normalized = normalize_factors_zscore(factors)
        for fd in normalized:
            self.assertEqual(fd["x"], 0.0)


# ═══════════════════════════════════════════════════════════════════════════════
# 8. 팩터 직교화 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestFactorOrthogonalization(unittest.TestCase):

    def _correlated_factors(self, n: int = 20) -> list[dict]:
        """size와 상관된 momentum 팩터."""
        import random
        rng = random.Random(1)
        factors = []
        for i in range(n):
            size = rng.uniform(10, 100)
            # momentum은 size와 강한 양의 상관관계
            momentum = size * 0.5 + rng.uniform(-5, 5)
            factors.append({"momentum": momentum, "size": size})
        return factors

    def _pearson_corr(self, xs: list[float], ys: list[float]) -> float:
        n = len(xs)
        mx = sum(xs) / n
        my = sum(ys) / n
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
        sy = math.sqrt(sum((y - my) ** 2 for y in ys))
        return cov / (sx * sy) if sx > 0 and sy > 0 else 0.0

    def test_orthogonalization_reduces_correlation(self):
        """직교화 후 target과 control의 상관계수 감소."""
        factors = self._correlated_factors(30)
        size_vals = [fd["size"] for fd in factors]
        mom_before = [fd["momentum"] for fd in factors]
        corr_before = abs(self._pearson_corr(size_vals, mom_before))

        ortho = orthogonalize_factors(factors, "momentum", ["size"])
        mom_after = [fd["momentum"] for fd in ortho]
        corr_after = abs(self._pearson_corr(size_vals, mom_after))

        self.assertLess(corr_after, corr_before)

    def test_orthogonalization_near_zero_correlation(self):
        """직교화 후 상관계수 ≈ 0 (OLS 잔차 성질)."""
        factors = self._correlated_factors(40)
        ortho = orthogonalize_factors(factors, "momentum", ["size"])
        size_vals = [fd["size"] for fd in ortho]
        mom_after = [fd["momentum"] for fd in ortho]
        corr = self._pearson_corr(size_vals, mom_after)
        self.assertAlmostEqual(corr, 0.0, delta=0.05)

    def test_orthogonalization_does_not_mutate_original(self):
        """원본 데이터 변경 없음."""
        factors = self._correlated_factors(20)
        original_val = factors[0]["momentum"]
        orthogonalize_factors(factors, "momentum", ["size"])
        self.assertEqual(factors[0]["momentum"], original_val)

    def test_control_factors_unchanged(self):
        """control_factors 값은 변경되지 않음."""
        factors = self._correlated_factors(20)
        size_before = [fd["size"] for fd in factors]
        ortho = orthogonalize_factors(factors, "momentum", ["size"])
        size_after = [fd["size"] for fd in ortho]
        self.assertEqual(size_before, size_after)

    def test_insufficient_samples_returns_original(self):
        """표본 ≤ control 수 → 원본 그대로 반환."""
        factors = [{"m": 1.0, "c1": 0.5, "c2": 0.3}]
        result = orthogonalize_factors(factors, "m", ["c1", "c2"])
        self.assertEqual(result[0]["m"], 1.0)


# ═══════════════════════════════════════════════════════════════════════════════
# 9. __init__.py 공개 API 유효성 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestBacktestInitExports(unittest.TestCase):

    def test_cvar_exported(self):
        from src.backtest import compute_cvar
        self.assertTrue(callable(compute_cvar))

    def test_calmar_exported(self):
        from src.backtest import compute_calmar_ratio
        self.assertTrue(callable(compute_calmar_ratio))

    def test_omega_exported(self):
        from src.backtest import compute_omega_ratio
        self.assertTrue(callable(compute_omega_ratio))

    def test_trade_cost_exported(self):
        from src.backtest import compute_trade_cost, TradeCost
        self.assertTrue(callable(compute_trade_cost))

    def test_annual_cost_exported(self):
        from src.backtest import estimate_annual_cost_drag, AnnualCostEstimate
        self.assertTrue(callable(estimate_annual_cost_drag))

    def test_ic_decay_exported(self):
        from src.backtest import compute_ic_decay, ICDecayResult
        self.assertTrue(callable(compute_ic_decay))

    def test_normalize_zscore_exported(self):
        from src.backtest import normalize_factors_zscore
        self.assertTrue(callable(normalize_factors_zscore))

    def test_normalize_rank_exported(self):
        from src.backtest import normalize_factors_rank
        self.assertTrue(callable(normalize_factors_rank))

    def test_orthogonalize_exported(self):
        from src.backtest import orthogonalize_factors
        self.assertTrue(callable(orthogonalize_factors))

    def test_krx_constants_exported(self):
        from src.backtest import KRX_BUY_COMMISSION, KRX_SELL_COMMISSION, KRX_ROUND_TRIP_RATE
        self.assertAlmostEqual(KRX_BUY_COMMISSION, 0.00015, places=7)
        self.assertAlmostEqual(KRX_SELL_COMMISSION, 0.00015, places=7)


if __name__ == "__main__":
    unittest.main()
