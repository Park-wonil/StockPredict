"""
시장 국면 분석 + 포트폴리오 팩터 노출도 테스트.

네트워크 의존성 없음. 모든 테스트는 합성 데이터로 실행.
"""
from __future__ import annotations

import math
import unittest
from datetime import date, timedelta

from src.backtest.regime import (
    REGIME_BEAR,
    REGIME_BULL,
    REGIME_SIDEWAYS,
    REGIME_UNKNOWN,
    RegimeAnalysisResult,
    classify_regime,
    compute_regime_analysis,
    generate_regime_report,
    infer_regime_from_returns,
)
from src.backtest.portfolio_exposure import (
    FactorExposure,
    PortfolioExposureResult,
    compute_portfolio_exposure,
    generate_exposure_report,
)


# ── 헬퍼 ──────────────────────────────────────────────────────────────────────

def _dates(n: int, start: date = date(2022, 1, 3)) -> list[date]:
    return [start + timedelta(days=i * 5) for i in range(n)]


def _simple_regime_map(dates: list[date], pattern: list[str]) -> dict[date, str]:
    """dates를 pattern에 매핑. pattern은 순환 반복."""
    return {d: pattern[i % len(pattern)] for i, d in enumerate(dates)}


# ═══════════════════════════════════════════════════════════════════════════════
# 1. classify_regime 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestClassifyRegime(unittest.TestCase):

    def test_exact_date_match(self):
        d = date(2022, 3, 15)
        regime_map = {d: "BULL"}
        self.assertEqual(classify_regime(d, regime_map), REGIME_BULL)

    def test_month_start_fallback(self):
        regime_map = {date(2022, 3, 1): "BEAR"}
        self.assertEqual(classify_regime(date(2022, 3, 15), regime_map), REGIME_BEAR)

    def test_unknown_when_not_found(self):
        regime_map = {date(2022, 4, 1): "BULL"}
        self.assertEqual(classify_regime(date(2022, 3, 15), regime_map), REGIME_UNKNOWN)

    def test_case_insensitive(self):
        d = date(2022, 5, 10)
        regime_map = {d: "bear"}
        self.assertEqual(classify_regime(d, regime_map), REGIME_BEAR)

    def test_sideways_recognized(self):
        d = date(2022, 6, 1)
        regime_map = {d: "SIDEWAYS"}
        self.assertEqual(classify_regime(d, regime_map), REGIME_SIDEWAYS)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. infer_regime_from_returns 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestInferRegime(unittest.TestCase):

    def test_empty_returns(self):
        result = infer_regime_from_returns([])
        self.assertEqual(result, {})

    def test_all_positive_is_bull(self):
        dates_returns = [(date(2022, 1, 1) + timedelta(i), 0.02) for i in range(25)]
        result = infer_regime_from_returns(dates_returns)
        last_d = dates_returns[-1][0]
        self.assertEqual(result[last_d], REGIME_BULL)

    def test_all_negative_is_bear(self):
        dates_returns = [(date(2022, 1, 1) + timedelta(i), -0.02) for i in range(25)]
        result = infer_regime_from_returns(dates_returns)
        last_d = dates_returns[-1][0]
        self.assertEqual(result[last_d], REGIME_BEAR)

    def test_zero_return_is_sideways(self):
        dates_returns = [(date(2022, 1, 1) + timedelta(i), 0.0) for i in range(25)]
        result = infer_regime_from_returns(dates_returns)
        last_d = dates_returns[-1][0]
        self.assertEqual(result[last_d], REGIME_SIDEWAYS)

    def test_result_covers_all_dates(self):
        n = 30
        dates_returns = [(date(2022, 1, 1) + timedelta(i), 0.001) for i in range(n)]
        result = infer_regime_from_returns(dates_returns)
        self.assertEqual(len(result), n)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. compute_regime_analysis 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestRegimeAnalysis(unittest.TestCase):

    def _setup(self, n: int = 30):
        import random
        rng = random.Random(42)
        dates = _dates(n)
        returns = [rng.uniform(-0.05, 0.08) for _ in range(n)]
        regime_map = _simple_regime_map(dates, [REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS])
        return dates, returns, regime_map

    def test_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            compute_regime_analysis(
                [date(2022, 1, 1)] * 5,
                [0.01] * 3,
                {},
            )

    def test_returns_regime_stats(self):
        dates, returns, regime_map = self._setup()
        result = compute_regime_analysis(dates, returns, regime_map)
        self.assertIsInstance(result, RegimeAnalysisResult)
        self.assertGreater(len(result.regime_stats), 0)

    def test_all_trades_assigned(self):
        """모든 거래가 어느 국면에든 배정됨."""
        dates, returns, regime_map = self._setup(30)
        result = compute_regime_analysis(dates, returns, regime_map)
        total = sum(s.trade_count for s in result.regime_stats)
        self.assertEqual(total, 30)

    def test_dominant_regime_is_most_common(self):
        """지배 국면은 거래수가 가장 많은 국면."""
        dates, returns, regime_map = self._setup(30)
        result = compute_regime_analysis(dates, returns, regime_map)
        dominant_count = next(
            (s.trade_count for s in result.regime_stats if s.regime == result.dominant_regime),
            0,
        )
        for s in result.regime_stats:
            self.assertGreaterEqual(dominant_count, s.trade_count)

    def test_robustness_score_range(self):
        """강건성 점수 [0, 1] 범위."""
        dates, returns, regime_map = self._setup()
        result = compute_regime_analysis(dates, returns, regime_map)
        self.assertGreaterEqual(result.regime_robustness_score, 0.0)
        self.assertLessEqual(result.regime_robustness_score, 1.0)

    def test_win_rate_range(self):
        """각 국면 승률 [0, 1] 범위."""
        dates, returns, regime_map = self._setup()
        result = compute_regime_analysis(dates, returns, regime_map)
        for s in result.regime_stats:
            self.assertGreaterEqual(s.win_rate, 0.0)
            self.assertLessEqual(s.win_rate, 1.0)

    def test_with_factors_produces_ic(self):
        """팩터 주입 시 IC 계산."""
        import random
        rng = random.Random(7)
        n = 30
        dates = _dates(n)
        returns = [rng.uniform(-0.03, 0.05) for _ in range(n)]
        fvals = [rng.gauss(0, 1) for _ in range(n)]
        trade_factors = [{"momentum": v} for v in fvals]
        regime_map = _simple_regime_map(dates, [REGIME_BULL, REGIME_BEAR])
        result = compute_regime_analysis(dates, returns, regime_map, trade_factors=trade_factors)
        self.assertGreater(len(result.regime_factor_ics), 0)

    def test_regime_factor_ics_have_factor_name(self):
        import random
        rng = random.Random(3)
        n = 30
        dates = _dates(n)
        returns = [rng.uniform(-0.02, 0.04) for _ in range(n)]
        trade_factors = [{"size": rng.gauss(0, 1)} for _ in range(n)]
        regime_map = _simple_regime_map(dates, [REGIME_BULL, REGIME_SIDEWAYS])
        result = compute_regime_analysis(dates, returns, regime_map, trade_factors=trade_factors)
        if result.regime_factor_ics:
            self.assertEqual(result.regime_factor_ics[0].factor_name, "size")

    def test_report_generation(self):
        """generate_regime_report는 Markdown 문자열 반환."""
        dates, returns, regime_map = self._setup()
        result = compute_regime_analysis(dates, returns, regime_map)
        md = generate_regime_report(result)
        self.assertIn("국면", md)
        self.assertIn("자동매수", md)

    def test_report_contains_robustness_score(self):
        dates, returns, regime_map = self._setup()
        result = compute_regime_analysis(dates, returns, regime_map)
        md = generate_regime_report(result)
        self.assertIn("강건성", md)

    def test_bull_wins_high_robustness(self):
        """모든 국면에서 양수 수익 → 강건성 1.0."""
        n = 30
        dates = _dates(n)
        returns = [0.02] * n  # 모두 수익
        # 각 국면 10개씩 배정
        regime_map = {}
        for i, d in enumerate(dates):
            if i < 10:
                regime_map[d] = REGIME_BULL
            elif i < 20:
                regime_map[d] = REGIME_BEAR
            else:
                regime_map[d] = REGIME_SIDEWAYS
        result = compute_regime_analysis(dates, returns, regime_map)
        self.assertAlmostEqual(result.regime_robustness_score, 1.0, places=2)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. compute_portfolio_exposure 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestPortfolioExposure(unittest.TestCase):

    def _setup(self):
        tickers = ["005930", "000660", "035720", "035420"]
        values = [10_000_000.0, 8_000_000.0, 6_000_000.0, 4_000_000.0]
        factors = [
            {"momentum": 1.5, "size": 100.0},
            {"momentum": 0.8, "size": 80.0},
            {"momentum": -0.5, "size": 50.0},
            {"momentum": -1.2, "size": 30.0},
        ]
        return tickers, values, factors

    def test_returns_result_object(self):
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        self.assertIsInstance(result, PortfolioExposureResult)

    def test_weights_sum_to_one(self):
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        self.assertAlmostEqual(sum(result.weights), 1.0, places=5)

    def test_hhi_range(self):
        """HHI ∈ [1/N, 1]."""
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        n = len(t)
        self.assertGreaterEqual(result.hhi, 1.0 / n - 1e-6)
        self.assertLessEqual(result.hhi, 1.0 + 1e-6)

    def test_effective_n_inverse_hhi(self):
        """실효 종목수 = 1 / HHI."""
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        self.assertAlmostEqual(result.effective_n, 1.0 / result.hhi, delta=0.01)

    def test_equal_weight_effective_n_equals_n(self):
        """균등 가중 → 실효 종목수 = N."""
        t = ["A", "B", "C", "D"]
        v = [1_000_000.0] * 4
        f = [{"x": float(i)} for i in range(4)]
        result = compute_portfolio_exposure(t, v, f)
        self.assertAlmostEqual(result.effective_n, 4.0, delta=0.01)

    def test_high_concentration_warning(self):
        """단일 종목 집중 → concentration_warning 존재."""
        t = ["A", "B", "C", "D"]
        v = [9_000_000.0, 100_000.0, 100_000.0, 100_000.0]  # A에 집중
        f = [{"x": float(i)} for i in range(4)]
        result = compute_portfolio_exposure(t, v, f)
        self.assertIsNotNone(result.concentration_warning)

    def test_no_warning_for_diversified(self):
        """균등 분산 포트폴리오 → 경고 없음."""
        t, v, f = self._setup()
        v_eq = [1_000_000.0] * 4
        result = compute_portfolio_exposure(t, v_eq, f)
        self.assertIsNone(result.concentration_warning)

    def test_factor_exposure_produced(self):
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        self.assertGreater(len(result.factor_exposures), 0)

    def test_positive_tilt_for_high_factor_portfolio(self):
        """높은 팩터 값 종목에 집중 → 가중노출도 양수."""
        t = ["A", "B"]
        v = [9_000_000.0, 1_000_000.0]  # A에 90% 집중
        f = [{"momentum": 2.0}, {"momentum": -2.0}]  # A = 높은 momentum
        result = compute_portfolio_exposure(t, v, f)
        momentum_exp = next(
            fe.weighted_exposure for fe in result.factor_exposures
            if fe.factor_name == "momentum"
        )
        self.assertGreater(momentum_exp, 0)

    def test_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            compute_portfolio_exposure(
                ["A", "B"],
                [1_000_000.0, 2_000_000.0, 3_000_000.0],
                [{"x": 1.0}, {"x": 2.0}],
            )

    def test_zero_total_value_raises(self):
        with self.assertRaises(ValueError):
            compute_portfolio_exposure(["A", "B"], [0.0, 0.0], [{"x": 1.0}, {"x": 2.0}])

    def test_generate_exposure_report(self):
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        md = generate_exposure_report(result)
        self.assertIn("팩터 노출도", md)
        self.assertIn("자동매수", md)

    def test_report_contains_hhi(self):
        t, v, f = self._setup()
        result = compute_portfolio_exposure(t, v, f)
        md = generate_exposure_report(result)
        self.assertIn("HHI", md)


# ═══════════════════════════════════════════════════════════════════════════════
# 5. __init__.py 공개 API 테스트
# ═══════════════════════════════════════════════════════════════════════════════

class TestNewExports(unittest.TestCase):

    def test_regime_analysis_exported(self):
        from src.backtest import compute_regime_analysis
        self.assertTrue(callable(compute_regime_analysis))

    def test_portfolio_exposure_exported(self):
        from src.backtest import compute_portfolio_exposure
        self.assertTrue(callable(compute_portfolio_exposure))

    def test_regime_constants_exported(self):
        from src.backtest import REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS
        self.assertEqual(REGIME_BULL, "BULL")
        self.assertEqual(REGIME_BEAR, "BEAR")

    def test_infer_regime_exported(self):
        from src.backtest import infer_regime_from_returns
        self.assertTrue(callable(infer_regime_from_returns))

    def test_generate_regime_report_exported(self):
        from src.backtest import generate_regime_report
        self.assertTrue(callable(generate_regime_report))

    def test_generate_exposure_report_exported(self):
        from src.backtest import generate_exposure_report
        self.assertTrue(callable(generate_exposure_report))


if __name__ == "__main__":
    unittest.main()
