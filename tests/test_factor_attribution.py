"""
팩터 성과 귀인 단위 테스트.

테스트 범위:
  - 결측값 → "unknown/missing" 버킷 처리
  - 손실만 있는 경우
  - 이익만 있는 경우
  - 소표본 신뢰도 LOW 표시
  - 수치형 팩터 quantile 버킷 분리
  - 카테고리형 팩터 버킷 분리
  - profit_factor 계산 (손실 없음 → inf)
  - IC (Information Coefficient) 부호 검증
  - 단조성 (monotonicity) 부호 검증
  - 미래 데이터 누수 경고
  - Markdown 리포트 문자열 섹션 포함
  - 빈 거래 처리
  - trades/factors 길이 불일치 예외
  - 자동매수 연결 금지 문구

모두 네트워크 없이 더미 데이터로 실행된다.
"""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtest.factor_attribution import (
    AttributionReport,
    FactorAttribution,
    FactorBucket,
    MIN_TRADES_HIGH,
    MIN_TRADES_MED,
    compute_factor_attribution,
    generate_factor_attribution_report,
)
from src.backtest.models import Trade


# ── 헬퍼 ────────────────────────────────────────────────────────────────────

def _trade(entry: float, exit_: float, *, ticker: str = "005930") -> Trade:
    return Trade(
        ticker=ticker,
        entry_date=date(2023, 1, 2),
        exit_date=date(2023, 1, 3),
        entry_price=entry,
        exit_price=exit_,
        quantity=100,
        exit_reason="take_profit" if exit_ > entry else "stop_loss",
        fee=0.0,
    )


def _win(pct: float = 3.0) -> Trade:
    return _trade(10_000, 10_000 * (1 + pct / 100))


def _loss(pct: float = 2.0) -> Trade:
    return _trade(10_000, 10_000 * (1 - pct / 100))


def _make_factor_report(
    trades: list[Trade],
    factors: list[dict],
    columns: list[str] | None = None,
    n_quantiles: int = 4,
) -> AttributionReport:
    return compute_factor_attribution(
        trades, factors,
        factor_columns=columns,
        n_quantiles=n_quantiles,
    )


# ── 테스트 클래스 ─────────────────────────────────────────────────────────────

class TestMissingValues(unittest.TestCase):
    """결측값은 'unknown/missing' 버킷으로 흡수된다."""

    def test_none_factor_value_goes_to_missing_bucket(self):
        trades = [_win(), _loss(), _win()]
        factors = [
            {"rsi": 20.0},
            {"rsi": None},   # 결측
            {"rsi": 35.0},
        ]
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        bucket_names = [b.bucket for b in fa.buckets]
        self.assertIn("unknown/missing", bucket_names)

    def test_missing_key_goes_to_missing_bucket(self):
        trades = [_win(), _loss()]
        factors = [
            {"rsi": 25.0},
            {},              # 키 없음
        ]
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        bucket_names = [b.bucket for b in fa.buckets]
        self.assertIn("unknown/missing", bucket_names)

    def test_missing_bucket_has_correct_trade_count(self):
        trades = [_win(), _loss(), _loss()]
        factors = [
            {"factor_score": 0.8},
            {"factor_score": None},
            {"factor_score": None},
        ]
        report = _make_factor_report(trades, factors, ["factor_score"])
        fa = report.factor_attributions[0]
        miss = next(b for b in fa.buckets if b.bucket == "unknown/missing")
        self.assertEqual(miss.trade_count, 2)

    def test_all_missing_values_still_produces_report(self):
        trades = [_win(), _loss()]
        factors = [{"rsi": None}, {"rsi": None}]
        report = _make_factor_report(trades, factors, ["rsi"])
        self.assertEqual(len(report.factor_attributions), 1)
        fa = report.factor_attributions[0]
        self.assertEqual(len(fa.buckets), 1)
        self.assertEqual(fa.buckets[0].bucket, "unknown/missing")


class TestLossesOnly(unittest.TestCase):
    """손실만 있는 거래 집합."""

    def test_win_rate_is_zero(self):
        trades = [_loss(2.0), _loss(3.0), _loss(1.5)] * 5
        factors = [{"momentum": float(i % 4 + 1)} for i in range(len(trades))]
        report = _make_factor_report(trades, factors, ["momentum"])
        self.assertAlmostEqual(report.win_rate_overall, 0.0)

    def test_profit_factor_when_all_losses(self):
        trades = [_loss(2.0), _loss(3.0), _loss(1.0)] * 5
        factors = [{"momentum": 1.0}] * len(trades)
        report = _make_factor_report(trades, factors, ["momentum"])
        fa = report.factor_attributions[0]
        for b in fa.buckets:
            if b.trade_count > 0:
                self.assertEqual(b.profit_factor, 0.0)

    def test_contribution_score_negative_when_losses_only(self):
        trades = [_loss(2.0)] * 10
        factors = [{"score": float(i)} for i in range(10)]
        report = _make_factor_report(trades, factors, ["score"])
        fa = report.factor_attributions[0]
        real = [b for b in fa.buckets if b.bucket != "unknown/missing"]
        # 모든 버킷에서 win_rate < 0.5이므로 contribution < 0
        for b in real:
            self.assertLess(b.contribution_score, 0.0)


class TestWinsOnly(unittest.TestCase):
    """이익만 있는 거래 집합."""

    def test_win_rate_is_one(self):
        trades = [_win(3.0)] * 8
        factors = [{"quality": float(i)} for i in range(8)]
        report = _make_factor_report(trades, factors, ["quality"])
        self.assertAlmostEqual(report.win_rate_overall, 1.0)

    def test_profit_factor_infinite_when_no_losses(self):
        trades = [_win(2.0), _win(3.0), _win(1.0)] * 5
        factors = [{"quality": 1.0}] * 15
        report = _make_factor_report(trades, factors, ["quality"])
        fa = report.factor_attributions[0]
        for b in fa.buckets:
            if b.trade_count > 0 and b.bucket != "unknown/missing":
                self.assertEqual(b.profit_factor, float("inf"))

    def test_contribution_score_positive_when_wins_only(self):
        trades = [_win(2.0)] * 10
        factors = [{"score": float(i)} for i in range(10)]
        report = _make_factor_report(trades, factors, ["score"])
        fa = report.factor_attributions[0]
        real = [b for b in fa.buckets if b.bucket != "unknown/missing" and b.trade_count > 0]
        for b in real:
            self.assertGreater(b.contribution_score, 0.0)


class TestSmallSample(unittest.TestCase):
    """소표본 신뢰도 LOW 표시."""

    def test_fewer_than_min_med_is_low(self):
        n = MIN_TRADES_MED - 1  # 4건
        trades = [_win()] * n
        factors = [{"rsi": 25.0}] * n
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        for b in fa.buckets:
            if b.trade_count == n:
                self.assertEqual(b.confidence, "LOW")

    def test_exactly_min_med_is_medium(self):
        n = MIN_TRADES_MED  # 5건
        trades = [_win()] * n
        factors = [{"rsi": 25.0}] * n
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        for b in fa.buckets:
            if b.trade_count == n:
                self.assertIn(b.confidence, ("MEDIUM", "HIGH"))

    def test_high_confidence_requires_enough_trades(self):
        n = MIN_TRADES_HIGH  # 15건
        trades = [_win()] * n
        factors = [{"rsi": 25.0}] * n
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        found_high = any(b.confidence == "HIGH" for b in fa.buckets)
        self.assertTrue(found_high)


class TestBucketSeparation(unittest.TestCase):
    """수치형 팩터 분위수 버킷 분리."""

    def test_numeric_factor_creates_quantile_buckets(self):
        # 20개 거래에 factor_score 0~19 → 4분위수로 나뉨
        trades = [_win(2.0)] * 20
        factors = [{"factor_score": float(i)} for i in range(20)]
        report = _make_factor_report(trades, factors, ["factor_score"], n_quantiles=4)
        fa = report.factor_attributions[0]
        # unknown/missing 제외하고 최소 2개 이상 버킷
        real = [b for b in fa.buckets if b.bucket != "unknown/missing"]
        self.assertGreaterEqual(len(real), 2)

    def test_categorical_factor_creates_category_buckets(self):
        trades = [_win()] * 6 + [_loss()] * 6
        sectors = ["반도체", "화학", "반도체", "화학", "반도체", "화학"] * 2
        factors = [{"sector": s} for s in sectors]
        report = _make_factor_report(trades, factors, ["sector"])
        fa = report.factor_attributions[0]
        bucket_names = {b.bucket for b in fa.buckets}
        self.assertIn("반도체", bucket_names)
        self.assertIn("화학", bucket_names)

    def test_mixed_numeric_categorical_factors(self):
        trades = [_win(), _loss(), _win(), _loss()]
        factors = [
            {"rsi": 20.0, "sector": "반도체"},
            {"rsi": 35.0, "sector": "화학"},
            {"rsi": 25.0, "sector": "반도체"},
            {"rsi": 40.0, "sector": "화학"},
        ]
        report = _make_factor_report(trades, factors, ["rsi", "sector"])
        fa_names = {fa.factor_name for fa in report.factor_attributions}
        self.assertIn("rsi", fa_names)
        self.assertIn("sector", fa_names)

    def test_regime_categorical_factor(self):
        regimes = ["BULL", "BEAR", "SIDEWAYS", "BULL", "BEAR", "SIDEWAYS"]
        trades = [_win(), _loss(), _win(), _win(), _loss(), _win()]
        factors = [{"market_regime": r} for r in regimes]
        report = _make_factor_report(trades, factors, ["market_regime"])
        fa = report.factor_attributions[0]
        buckets_map = {b.bucket: b for b in fa.buckets}
        self.assertIn("BULL", buckets_map)
        self.assertIn("BEAR", buckets_map)
        self.assertIn("SIDEWAYS", buckets_map)


class TestProfitFactor(unittest.TestCase):
    """profit_factor 계산 검증."""

    def test_no_losses_gives_inf(self):
        trades = [_win(3.0), _win(2.0), _win(1.0)] * 5
        factors = [{"rsi": 25.0}] * 15
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        real = [b for b in fa.buckets if b.bucket != "unknown/missing" and b.trade_count > 0]
        for b in real:
            self.assertEqual(b.profit_factor, float("inf"))

    def test_no_gains_gives_zero(self):
        trades = [_loss(2.0), _loss(3.0), _loss(1.0)] * 5
        factors = [{"rsi": 35.0}] * 15
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        real = [b for b in fa.buckets if b.bucket != "unknown/missing" and b.trade_count > 0]
        for b in real:
            self.assertEqual(b.profit_factor, 0.0)

    def test_mixed_gives_positive_ratio(self):
        # 2승(+3%) 1패(-2%) → profit_factor ≈ 6 / 2 = 3.0
        trades = [_win(3.0), _win(3.0), _loss(2.0)] * 5
        factors = [{"rsi": 25.0}] * 15
        report = _make_factor_report(trades, factors, ["rsi"])
        fa = report.factor_attributions[0]
        real = [b for b in fa.buckets if b.bucket != "unknown/missing" and b.trade_count > 0]
        for b in real:
            self.assertGreater(b.profit_factor, 1.0)
            self.assertTrue(math.isfinite(b.profit_factor))


class TestIC(unittest.TestCase):
    """IC (Information Coefficient) 부호 및 단조성 검증."""

    def test_positive_ic_for_positively_correlated_factor(self):
        # 팩터 값이 클수록 수익률 높음 → IC 양수
        n = 20
        # factor = i, return = i * 0.5 → 완전 양의 상관
        trades = [_trade(10_000, 10_000 + i * 50) for i in range(n)]
        factors = [{"momentum_score": float(i)} for i in range(n)]
        report = _make_factor_report(trades, factors, ["momentum_score"])
        fa = report.factor_attributions[0]
        self.assertIsNotNone(fa.ic)
        self.assertGreater(fa.ic, 0.5)

    def test_negative_ic_for_negatively_correlated_factor(self):
        # 팩터 값이 클수록 손실 → IC 음수
        n = 20
        trades = [_trade(10_000, 10_000 - i * 50) for i in range(n)]
        factors = [{"risk_penalty": float(i)} for i in range(n)]
        report = _make_factor_report(trades, factors, ["risk_penalty"])
        fa = report.factor_attributions[0]
        self.assertIsNotNone(fa.ic)
        self.assertLess(fa.ic, -0.5)

    def test_ic_is_none_for_categorical_factor(self):
        trades = [_win(), _loss(), _win()]
        factors = [{"sector": "반도체"}, {"sector": "화학"}, {"sector": "반도체"}]
        report = _make_factor_report(trades, factors, ["sector"])
        fa = report.factor_attributions[0]
        self.assertIsNone(fa.ic)
        self.assertEqual(fa.factor_type, "categorical")

    def test_monotonicity_positive_when_higher_bucket_better(self):
        # Q1(낮은팩터) → 낮은수익, Q4(높은팩터) → 높은수익
        n = 20
        trades = [_trade(10_000, 10_000 + i * 50) for i in range(n)]
        factors = [{"value_score": float(i)} for i in range(n)]
        report = _make_factor_report(trades, factors, ["value_score"])
        fa = report.factor_attributions[0]
        self.assertIsNotNone(fa.monotonicity)
        self.assertGreater(fa.monotonicity, 0.0)


class TestLeakageWarning(unittest.TestCase):
    """미래 데이터 누수 경고 테스트."""

    def test_suspicious_factor_name_triggers_warning(self):
        trades = [_win(), _loss()]
        factors = [{"next_week_return": 3.0}, {"next_week_return": -2.0}]
        report = _make_factor_report(trades, factors, ["next_week_return"])
        self.assertTrue(len(report.leakage_warnings) > 0)

    def test_suspicious_name_variants(self):
        for fname in ("future_score", "t+1_signal", "tomorrow_open", "forward_pe"):
            trades = [_win(), _loss()]
            factors = [{"x": 1.0}, {"x": 2.0}]  # valid factor
            # We test via compute directly
            report = compute_factor_attribution(
                trades, factors,
                factor_columns=[fname],  # nonexistent → all None
            )
            # All values None → missing bucket, but leakage check on name
            fa = report.factor_attributions[0]
            self.assertIsNotNone(fa.data_leakage_warning,
                                 f"누수 경고 없음: {fname}")

    def test_normal_factor_name_no_warning(self):
        trades = [_win(), _loss()]
        factors = [{"rsi_14": 20.0}, {"rsi_14": 35.0}]
        report = _make_factor_report(trades, factors, ["rsi_14"])
        self.assertEqual(len(report.leakage_warnings), 0)

    def test_leakage_warning_in_report_markdown(self):
        trades = [_win(), _loss()]
        factors = [{"next_period_rtn": 3.0}, {"next_period_rtn": -2.0}]
        report = _make_factor_report(trades, factors, ["next_period_rtn"])
        md = generate_factor_attribution_report(report)
        self.assertIn("누수", md)
        self.assertIn("Look-ahead", md)


class TestMarkdownReport(unittest.TestCase):
    """Markdown 리포트 생성 및 섹션 검증."""

    def _make_rich_report(self) -> AttributionReport:
        # 20거래, 팩터 2종
        trades = [_win(3.0) if i % 3 != 0 else _loss(2.0) for i in range(20)]
        factors = [
            {
                "factor_score": float(i % 5),
                "sector": ["반도체", "화학", "자동차"][i % 3],
            }
            for i in range(20)
        ]
        return compute_factor_attribution(trades, factors, factor_columns=["factor_score", "sector"])

    def test_report_contains_required_sections(self):
        report = self._make_rich_report()
        md = generate_factor_attribution_report(report)
        for section in [
            "팩터 성과 귀인 분석 리포트",
            "팩터 요약",
            "팩터별 상세 분석",
            "팩터 기여도 순위",
            "수익에 기여한 팩터",
            "손실을 키운 팩터",
            "분석 한계",
        ]:
            self.assertIn(section, md, f"섹션 누락: {section}")

    def test_report_contains_no_auto_trading_warning(self):
        report = self._make_rich_report()
        md = generate_factor_attribution_report(report)
        self.assertIn("자동매수", md)
        self.assertIn("연결 금지", md)

    def test_report_contains_factor_names(self):
        report = self._make_rich_report()
        md = generate_factor_attribution_report(report)
        self.assertIn("factor_score", md)
        self.assertIn("sector", md)

    def test_report_file_written_to_disk(self):
        report = self._make_rich_report()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "attribution_report.md"
            generate_factor_attribution_report(report, output_path=out)
            self.assertTrue(out.exists())
            content = out.read_text(encoding="utf-8")
            self.assertGreater(len(content), 100)

    def test_empty_trades_report(self):
        report = compute_factor_attribution([], [])
        md = generate_factor_attribution_report(report)
        self.assertIn("거래 없음", md)

    def test_usage_note_in_report(self):
        report = self._make_rich_report()
        self.assertIn("자동매수", report.usage_note)

    def test_low_confidence_warning_in_report(self):
        # 2건짜리 버킷 → LOW 신뢰 → 리포트에 소표본 경고
        trades = [_win(), _loss()]
        factors = [{"quality_score": 1.0}, {"quality_score": 2.0}]
        report = compute_factor_attribution(trades, factors, factor_columns=["quality_score"])
        md = generate_factor_attribution_report(report)
        self.assertIn("소표본", md)


class TestEdgeCases(unittest.TestCase):
    """경계값 및 예외 처리."""

    def test_length_mismatch_raises(self):
        trades = [_win(), _loss()]
        factors = [{"rsi": 20.0}]  # 길이 불일치
        with self.assertRaises(ValueError):
            compute_factor_attribution(trades, factors)

    def test_empty_trades_returns_empty_report(self):
        report = compute_factor_attribution([], [])
        self.assertEqual(report.total_trades, 0)
        self.assertEqual(report.factor_attributions, [])
        self.assertEqual(report.total_return_pct, 0.0)

    def test_auto_detect_factor_columns(self):
        trades = [_win(), _loss()]
        factors = [{"rsi": 20.0, "gap": -2.5}, {"rsi": 35.0, "gap": -1.5}]
        report = compute_factor_attribution(trades, factors)  # factor_columns=None
        names = {fa.factor_name for fa in report.factor_attributions}
        self.assertIn("rsi", names)
        self.assertIn("gap", names)

    def test_single_unique_factor_value(self):
        # 모든 값이 동일하면 단일 버킷
        trades = [_win()] * 5 + [_loss()] * 5
        factors = [{"score": 1.0}] * 10
        report = _make_factor_report(trades, factors, ["score"])
        fa = report.factor_attributions[0]
        real = [b for b in fa.buckets if b.bucket != "unknown/missing"]
        self.assertEqual(len(real), 1)

    def test_total_return_matches_sum_of_trade_pnl_pct(self):
        trades = [_win(3.0), _loss(2.0), _win(1.5)]
        factors = [{"x": 1.0}] * 3
        report = _make_factor_report(trades, factors, ["x"])
        expected = sum(t.pnl_pct for t in trades)
        self.assertAlmostEqual(report.total_return_pct, round(expected, 4), places=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
