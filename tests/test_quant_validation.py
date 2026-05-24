"""
퀀트 검증 파이프라인 단위 테스트.

테스트 범위:
  - 빈 Walk-forward 결과 처리
  - 승인 기준 개별 통과/거부 (기준 완화 금지 검증 포함)
  - 승인 아티팩트 JSON 저장 및 필드 검증
  - baseline / quant 전략 이름별 파일 분리
  - WalkForwardSummary 수치 계산 정확성
  - Monte Carlo 결과 통계 경계값
  - validation_grade 계산 (A/B/C/D/F)
  - production_readiness_pct 범위 및 단조성
  - Markdown 리포트 생성 및 섹션 검증

모두 네트워크 없이 더미 데이터로 실행된다.
"""
from __future__ import annotations

import importlib
import json
import sys
import tempfile
import unittest
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.backtest.approval import (
    APPROVAL_CRITERIA,
    ApprovalResult,
    compute_production_readiness_pct,
    compute_validation_grade,
    evaluate_approval,
    write_approval_artifact,
)
from src.backtest.metrics import MonteCarloResult, monte_carlo_simulation
from src.backtest.models import Trade
from src.backtest.optimizer import (
    OptimizationParams,
    WalkForwardRow,
    WalkForwardSummary,
    compute_walk_forward_summary,
)

import quant_validate as _qv


# ── 헬퍼 ───────────────────────────────────────────────────────────────────────

def _make_summary(**kwargs) -> WalkForwardSummary:
    defaults = dict(
        windows=8,
        profitable_windows=6,
        robustness_score=0.75,
        avg_test_return_pct=3.1,
        avg_test_sharpe=0.95,
        avg_test_mdd_pct=4.5,
        total_test_trades=52,
        most_common_gap=-2.0,
        most_common_rsi=30.0,
        param_stability_pct=0.625,
        avg_train_score=20.0,
        train_test_correlation=0.45,
    )
    defaults.update(kwargs)
    return WalkForwardSummary(**defaults)


def _make_row(window: int, *, return_pct: float = 2.0, gap: float = -2.0,
              rsi: float = 30.0, trades: int = 8) -> WalkForwardRow:
    p = OptimizationParams(
        gap_threshold_pct=gap,
        rsi_buy_threshold=rsi,
        take_profit_pct=3.0,
        stop_loss_pct=2.0,
    )
    return WalkForwardRow(
        window=window,
        train_start=date(2022, 1, 1),
        train_end=date(2022, 6, 30),
        test_start=date(2022, 7, 1),
        test_end=date(2022, 7, 31),
        train_score=15.0,
        params=p,
        test_total_return_pct=return_pct,
        test_cagr_pct=return_pct * 1.2,
        test_mdd_pct=abs(return_pct) * 0.8,
        test_sharpe_ratio=0.9,
        test_profit_factor=1.5,
        test_win_rate_pct=60.0,
        test_expectancy_krw=50_000,
        test_total_trades=trades,
    )


def _make_trade(pnl_krw: float, entry: float = 10_000) -> Trade:
    qty = 100
    exit_price = entry + pnl_krw / qty
    return Trade(
        ticker="005930",
        entry_date=date(2023, 1, 2),
        exit_date=date(2023, 1, 3),
        entry_price=entry,
        exit_price=exit_price,
        quantity=qty,
        exit_reason="take_profit" if pnl_krw > 0 else "stop_loss",
        fee=0.0,
    )


def _make_md_payload(**kwargs) -> dict:
    """Markdown 리포트 테스트용 더미 payload."""
    return {
        "validated_at": datetime.now().isoformat(),
        "start_date": "2022-01-01",
        "end_date": "2024-12-31",
        "universe_size": kwargs.get("universe_size", 100),
        "strategies": kwargs.get("strategies", [
            {
                "strategy_name": "gapdown_rsi",
                "approval_status": kwargs.get("status", "APPROVED"),
                "rejection_reasons": kwargs.get("reasons", []),
                "validation_grade": kwargs.get("grade", "B"),
                "production_readiness_pct": kwargs.get("readiness", 72.5),
                "risk_summary": "주요 위험 지표 정상 범위",
                "overfit_warning": "NONE: 과최적화 징후 없음.",
                "recommended_action": "모의투자 투입 가능.",
                "next_required_validation": "6개월 모의투자 실적 모니터링",
                "data_limitations": "pykrx 일봉 데이터 사용",
                "operator_notes": "수동 검토 후 반영",
                "summary": {
                    "windows": 8, "profitable_windows": 6,
                    "robustness_score": 0.75, "avg_test_return_pct": 3.1,
                    "avg_test_sharpe": 0.95, "avg_test_mdd_pct": 4.5,
                    "total_test_trades": 52, "param_stability_pct": 0.625,
                    "train_test_correlation": 0.45,
                },
                "monte_carlo": None,
            }
        ]),
    }


# ── 기존 테스트 클래스 ─────────────────────────────────────────────────────────

class TestComputeWalkForwardSummary(unittest.TestCase):
    """compute_walk_forward_summary() 수치 계산 검증."""

    def test_empty_rows(self):
        s = compute_walk_forward_summary([])
        self.assertEqual(s.windows, 0)
        self.assertEqual(s.robustness_score, 0.0)
        self.assertEqual(s.total_test_trades, 0)

    def test_all_profitable(self):
        rows = [_make_row(i, return_pct=3.0) for i in range(1, 5)]
        s = compute_walk_forward_summary(rows)
        self.assertEqual(s.windows, 4)
        self.assertEqual(s.profitable_windows, 4)
        self.assertAlmostEqual(s.robustness_score, 1.0)
        self.assertAlmostEqual(s.avg_test_return_pct, 3.0, places=3)

    def test_mixed_profitability(self):
        rows = (
            [_make_row(i, return_pct=5.0) for i in range(1, 5)] +
            [_make_row(i, return_pct=-2.0) for i in range(5, 9)]
        )
        s = compute_walk_forward_summary(rows)
        self.assertEqual(s.profitable_windows, 4)
        self.assertAlmostEqual(s.robustness_score, 0.5)

    def test_param_stability_unanimous(self):
        rows = [_make_row(i, gap=-2.0, rsi=30.0) for i in range(1, 9)]
        s = compute_walk_forward_summary(rows)
        self.assertAlmostEqual(s.param_stability_pct, 1.0)
        self.assertAlmostEqual(s.most_common_gap, -2.0)
        self.assertAlmostEqual(s.most_common_rsi, 30.0)

    def test_param_stability_split(self):
        rows = (
            [_make_row(i, gap=-2.0, rsi=30.0) for i in range(1, 5)] +
            [_make_row(i, gap=-2.5, rsi=25.0) for i in range(5, 9)]
        )
        s = compute_walk_forward_summary(rows)
        self.assertAlmostEqual(s.param_stability_pct, 0.5)

    def test_total_trades(self):
        rows = [_make_row(i, trades=10) for i in range(1, 6)]
        s = compute_walk_forward_summary(rows)
        self.assertEqual(s.total_test_trades, 50)

    def test_correlation_positive(self):
        rows = []
        for i in range(1, 7):
            r = _make_row(i, return_pct=float(i))
            rows.append(r)
        s = compute_walk_forward_summary(rows)
        self.assertGreater(s.train_test_correlation, -1.0)


class TestEvaluateApproval(unittest.TestCase):
    """승인/거부 기준 개별 검증."""

    def test_approved_all_criteria_met(self):
        summary = _make_summary()
        result = evaluate_approval(summary, "test_strategy", {"gap": -2.0})
        self.assertEqual(result.approval_status, "APPROVED")
        self.assertEqual(len(result.rejection_reasons), 0)

    def test_rejected_empty_summary(self):
        empty = _make_summary(windows=0)
        result = evaluate_approval(empty, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        self.assertIn("워크포워드 윈도우 0개", result.rejection_reasons[0])

    def test_rejected_low_robustness(self):
        s = _make_summary(robustness_score=0.40, profitable_windows=3)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("강건성", reasons_text)

    def test_rejected_insufficient_trades(self):
        s = _make_summary(total_test_trades=15)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("거래", reasons_text)

    def test_rejected_high_mdd(self):
        s = _make_summary(avg_test_mdd_pct=12.5)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("MDD", reasons_text)

    def test_rejected_negative_correlation(self):
        s = _make_summary(train_test_correlation=-0.35)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("과최적화", reasons_text)

    def test_rejected_low_param_stability(self):
        s = _make_summary(param_stability_pct=0.10)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("파라미터", reasons_text)

    def test_multiple_rejection_reasons(self):
        s = _make_summary(
            robustness_score=0.30,
            total_test_trades=5,
            avg_test_mdd_pct=20.0,
            train_test_correlation=-0.5,
            param_stability_pct=0.05,
        )
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        self.assertGreaterEqual(len(result.rejection_reasons), 4)

    def test_custom_criteria(self):
        strict = {**APPROVAL_CRITERIA, "robustness_score_min": 0.90}
        s = _make_summary(robustness_score=0.75)
        result = evaluate_approval(s, "test", {}, criteria=strict)
        self.assertEqual(result.approval_status, "REJECTED")

    def test_result_fields(self):
        s = _make_summary()
        bp = {"gap_threshold_pct": -2.0, "rsi_buy_threshold": 30.0}
        result = evaluate_approval(s, "gapdown_rsi", bp)
        self.assertEqual(result.strategy_name, "gapdown_rsi")
        self.assertIsNotNone(result.evaluated_at)
        self.assertIsInstance(result.criteria, dict)
        self.assertEqual(result.best_param_set, bp)


class TestWriteApprovalArtifact(unittest.TestCase):
    """승인 아티팩트 JSON 파일 저장 및 필드 검증."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.out = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _make_result(self, strategy: str, approved: bool = True) -> ApprovalResult:
        s = _make_summary() if approved else _make_summary(robustness_score=0.1)
        bp = {"gap_threshold_pct": -2.0}
        return evaluate_approval(s, strategy, bp)

    def test_file_created(self):
        result = self._make_result("gapdown_rsi")
        path = write_approval_artifact(result, self.out)
        self.assertTrue(path.exists())

    def test_strategy_name_in_filename_baseline(self):
        result = self._make_result("gapdown_rsi")
        path = write_approval_artifact(result, self.out)
        self.assertIn("gapdown_rsi", path.name)

    def test_strategy_name_in_filename_quant(self):
        result = self._make_result("gapdown_rsi_quant")
        path = write_approval_artifact(result, self.out)
        self.assertIn("gapdown_rsi_quant", path.name)

    def test_baseline_quant_separate_files(self):
        r1 = self._make_result("gapdown_rsi")
        r2 = self._make_result("gapdown_rsi_quant")
        p1 = write_approval_artifact(r1, self.out)
        p2 = write_approval_artifact(r2, self.out)
        self.assertNotEqual(p1.name, p2.name)
        self.assertTrue(p1.exists())
        self.assertTrue(p2.exists())

    def test_json_required_fields(self):
        result = self._make_result("gapdown_rsi")
        path = write_approval_artifact(result, self.out)
        data = json.loads(path.read_text(encoding="utf-8"))

        required = [
            "strategy_name", "approval_status", "rejection_reasons",
            "best_param_set", "evaluated_at", "summary", "criteria", "usage_note",
        ]
        for field in required:
            self.assertIn(field, data, f"필드 누락: {field}")

    def test_summary_fields_in_json(self):
        result = self._make_result("gapdown_rsi")
        path = write_approval_artifact(result, self.out)
        data = json.loads(path.read_text(encoding="utf-8"))
        summary = data["summary"]

        for key in [
            "windows", "profitable_windows", "robustness_score",
            "avg_test_return_pct", "avg_test_sharpe", "avg_test_mdd_pct",
            "total_test_trades", "param_stability_pct", "train_test_correlation",
        ]:
            self.assertIn(key, summary, f"summary 필드 누락: {key}")

    def test_rejected_artifact_status(self):
        result = self._make_result("gapdown_rsi", approved=False)
        path = write_approval_artifact(result, self.out)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["approval_status"], "REJECTED")
        self.assertGreater(len(data["rejection_reasons"]), 0)

    def test_usage_note_present(self):
        result = self._make_result("gapdown_rsi")
        path = write_approval_artifact(result, self.out)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("자동매수", data["usage_note"])


class TestMonteCarloSimulation(unittest.TestCase):
    """Monte Carlo 경계값 및 통계 검증."""

    def _make_trades(self, n_wins: int, n_losses: int,
                     win_pnl: float = 30_000, loss_pnl: float = -20_000) -> list[Trade]:
        trades = []
        for _ in range(n_wins):
            trades.append(_make_trade(win_pnl))
        for _ in range(n_losses):
            trades.append(_make_trade(loss_pnl))
        return trades

    def test_empty_trades(self):
        result = monte_carlo_simulation([], n_sims=100, initial_capital=10_000_000)
        self.assertEqual(result.n_simulations, 0)

    def test_too_few_trades(self):
        trades = self._make_trades(2, 2)
        result = monte_carlo_simulation(trades, n_sims=100, initial_capital=10_000_000)
        self.assertEqual(result.n_simulations, 0)

    def test_mdd_percentiles_ordered(self):
        trades = self._make_trades(30, 20)
        result = monte_carlo_simulation(trades, n_sims=500, initial_capital=10_000_000)
        self.assertGreater(result.n_simulations, 0)
        self.assertLessEqual(result.mdd_p5, result.mdd_p50)
        self.assertLessEqual(result.mdd_p50, result.mdd_p95)

    def test_return_percentiles_ordered(self):
        trades = self._make_trades(30, 20)
        result = monte_carlo_simulation(trades, n_sims=500, initial_capital=10_000_000)
        self.assertLessEqual(result.return_p5, result.return_p50)
        self.assertLessEqual(result.return_p50, result.return_p95)

    def test_profitable_strategy_high_percentile(self):
        trades = self._make_trades(50, 10, win_pnl=50_000, loss_pnl=-10_000)
        result = monte_carlo_simulation(trades, n_sims=1_000, initial_capital=10_000_000)
        self.assertGreater(result.actual_return_pct, 0)

    def test_prob_positive_range(self):
        trades = self._make_trades(20, 20)
        result = monte_carlo_simulation(trades, n_sims=500, initial_capital=10_000_000)
        self.assertGreaterEqual(result.prob_positive, 0.0)
        self.assertLessEqual(result.prob_positive, 1.0)

    def test_prob_outperform_range(self):
        trades = self._make_trades(20, 20)
        result = monte_carlo_simulation(trades, n_sims=500, initial_capital=10_000_000)
        self.assertGreaterEqual(result.prob_outperform_actual, 0.0)
        self.assertLessEqual(result.prob_outperform_actual, 1.0)

    def test_reproducible_with_seed(self):
        trades = self._make_trades(20, 15)
        r1 = monte_carlo_simulation(trades, n_sims=200, initial_capital=10_000_000)
        r2 = monte_carlo_simulation(trades, n_sims=200, initial_capital=10_000_000)
        self.assertEqual(r1.mdd_p50, r2.mdd_p50)
        self.assertEqual(r1.return_p95, r2.return_p95)


# ── 신규 테스트 클래스 ─────────────────────────────────────────────────────────

class TestValidationGrade(unittest.TestCase):
    """compute_validation_grade() — A/B/C/D/F 등급 계산 검증."""

    def test_grade_A_approved_high_readiness(self):
        # 완벽한 summary → readiness = 100 → APPROVED → A
        s = _make_summary(
            robustness_score=1.0, avg_test_mdd_pct=0.0, total_test_trades=200,
            param_stability_pct=1.0, train_test_correlation=1.0,
        )
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "APPROVED")
        grade = compute_validation_grade(result)
        self.assertEqual(grade, "A")

    def test_grade_B_approved_moderate_readiness(self):
        # robustness=0.75, mdd=4.5, trades=52, stab=0.625, corr=0.45
        # readiness ≈ 22.5 + 17.5 + 10.4 + 9.4 + 4.5 = ~64 → B
        s = _make_summary()
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "APPROVED")
        grade = compute_validation_grade(result)
        self.assertIn(grade, ("A", "B"))

    def test_grade_F_zero_windows(self):
        s = _make_summary(windows=0)
        result = evaluate_approval(s, "test", {})
        grade = compute_validation_grade(result)
        self.assertEqual(grade, "F")

    def test_grade_D_exactly_two_rejections(self):
        # robustness=0.3 (거부) + trades=5 (거부) = 2건
        s = _make_summary(robustness_score=0.3, total_test_trades=5)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")
        self.assertEqual(len(result.rejection_reasons), 2)
        grade = compute_validation_grade(result)
        self.assertEqual(grade, "D")

    def test_grade_F_three_or_more_rejections(self):
        s = _make_summary(
            robustness_score=0.3, total_test_trades=5,
            avg_test_mdd_pct=12.0, train_test_correlation=-0.3,
        )
        result = evaluate_approval(s, "test", {})
        self.assertGreaterEqual(len(result.rejection_reasons), 3)
        grade = compute_validation_grade(result)
        self.assertEqual(grade, "F")

    def test_grade_C_single_rejection(self):
        # 1건 거부 → C
        s = _make_summary(total_test_trades=15)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(len(result.rejection_reasons), 1)
        grade = compute_validation_grade(result)
        self.assertEqual(grade, "C")

    def test_grade_always_in_valid_set(self):
        for summary_kwargs in [
            {},
            {"robustness_score": 0.3, "total_test_trades": 5},
            {"windows": 0},
            {"robustness_score": 0.3, "total_test_trades": 5,
             "avg_test_mdd_pct": 12.0, "train_test_correlation": -0.3,
             "param_stability_pct": 0.05},
        ]:
            s = _make_summary(**summary_kwargs)
            result = evaluate_approval(s, "test", {})
            grade = compute_validation_grade(result)
            self.assertIn(grade, ("A", "B", "C", "D", "F"),
                          f"등급 범위 오류: {grade} (kwargs={summary_kwargs})")


class TestProductionReadinessPct(unittest.TestCase):
    """compute_production_readiness_pct() — 범위 및 단조성 검증."""

    def test_zero_for_zero_windows(self):
        s = _make_summary(windows=0)
        self.assertEqual(compute_production_readiness_pct(s), 0.0)

    def test_near_100_for_perfect_summary(self):
        s = _make_summary(
            robustness_score=1.0, avg_test_mdd_pct=0.0, total_test_trades=200,
            param_stability_pct=1.0, train_test_correlation=1.0,
        )
        readiness = compute_production_readiness_pct(s)
        self.assertGreaterEqual(readiness, 90.0)
        self.assertLessEqual(readiness, 100.0)

    def test_always_in_0_100_range(self):
        for kwargs in [
            {},
            {"robustness_score": 0.1, "avg_test_mdd_pct": 20.0,
             "train_test_correlation": -0.9, "param_stability_pct": 0.0,
             "total_test_trades": 0},
        ]:
            s = _make_summary(**kwargs)
            r = compute_production_readiness_pct(s)
            self.assertGreaterEqual(r, 0.0, f"음수 준비도: {r}")
            self.assertLessEqual(r, 100.0, f"100 초과 준비도: {r}")

    def test_higher_robustness_gives_higher_readiness(self):
        s_low = _make_summary(robustness_score=0.40)
        s_high = _make_summary(robustness_score=0.90)
        self.assertGreater(
            compute_production_readiness_pct(s_high),
            compute_production_readiness_pct(s_low),
        )

    def test_lower_mdd_gives_higher_readiness(self):
        s_bad = _make_summary(avg_test_mdd_pct=12.0)
        s_good = _make_summary(avg_test_mdd_pct=2.0)
        self.assertGreater(
            compute_production_readiness_pct(s_good),
            compute_production_readiness_pct(s_bad),
        )

    def test_more_trades_gives_higher_readiness(self):
        s_few = _make_summary(total_test_trades=10)
        s_many = _make_summary(total_test_trades=100)
        self.assertGreater(
            compute_production_readiness_pct(s_many),
            compute_production_readiness_pct(s_few),
        )

    def test_negative_correlation_gives_zero_correlation_score(self):
        s_neg = _make_summary(train_test_correlation=-0.5)
        s_zero = _make_summary(train_test_correlation=0.0)
        # 음수 corr의 기여분은 0, zero corr도 0 — 둘 다 같아야 함
        self.assertAlmostEqual(
            compute_production_readiness_pct(s_neg),
            compute_production_readiness_pct(s_zero),
            places=1,
        )


class TestMarkdownReport(unittest.TestCase):
    """generate_validation_report_md() — 파일 생성 및 섹션 검증."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.out = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_file_created(self):
        payload = _make_md_payload()
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        self.assertTrue(path.exists())

    def test_filename_contains_date(self):
        payload = _make_md_payload()
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        self.assertIn("20241231", path.name)

    def test_extension_is_md(self):
        payload = _make_md_payload()
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        self.assertEqual(path.suffix, ".md")

    def test_required_sections_present(self):
        payload = _make_md_payload()
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        content = path.read_text(encoding="utf-8")
        required_sections = [
            "검증 개요",
            "전략별 승인 상태",
            "핵심 성과 지표",
            "거부 사유",
            "과최적화 위험",
            "실전 투입 가능성",
            "다음 검증 과제",
            "자동매매 연결 금지 안내",
        ]
        for section in required_sections:
            self.assertIn(section, content, f"섹션 누락: {section}")

    def test_strategy_name_in_report(self):
        payload = _make_md_payload()
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        content = path.read_text(encoding="utf-8")
        self.assertIn("gapdown_rsi", content)

    def test_no_auto_trading_connection_warning(self):
        payload = _make_md_payload()
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        content = path.read_text(encoding="utf-8")
        self.assertIn("자동매수", content)
        self.assertIn("금지", content)

    def test_rejected_strategy_shows_reasons(self):
        payload = _make_md_payload(
            status="REJECTED",
            reasons=["표본 부족으로 통계적 유의성 미달: 15건 (기준 30건)"],
        )
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        content = path.read_text(encoding="utf-8")
        self.assertIn("표본 부족", content)

    def test_approved_strategy_shows_no_rejection_reasons_header_content(self):
        payload = _make_md_payload(status="APPROVED", reasons=[])
        path = _qv.generate_validation_report_md(payload, self.out, date(2024, 12, 31))
        content = path.read_text(encoding="utf-8")
        self.assertIn("거부 사유 없음", content)


class TestApprovalCriteriaNotRelaxed(unittest.TestCase):
    """승인 기준이 완화되지 않았는지 확인 — 기준값 하한선 검증."""

    def test_robustness_min_at_least_055(self):
        self.assertGreaterEqual(APPROVAL_CRITERIA["robustness_score_min"], 0.55)

    def test_total_trades_min_at_least_30(self):
        self.assertGreaterEqual(APPROVAL_CRITERIA["total_test_trades_min"], 30)

    def test_mdd_max_at_most_8_pct(self):
        self.assertLessEqual(APPROVAL_CRITERIA["avg_test_mdd_pct_max"], 8.0)

    def test_correlation_min_is_nonnegative(self):
        self.assertGreaterEqual(APPROVAL_CRITERIA["train_test_correlation_min"], 0.0)

    def test_param_stability_min_at_least_025(self):
        self.assertGreaterEqual(APPROVAL_CRITERIA["param_stability_pct_min"], 0.25)

    def test_just_below_robustness_threshold_rejected(self):
        s = _make_summary(robustness_score=0.549)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")

    def test_exact_thresholds_approved(self):
        s = _make_summary(
            robustness_score=0.55,
            total_test_trades=30,
            avg_test_mdd_pct=8.0,
            train_test_correlation=0.0,
            param_stability_pct=0.25,
        )
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "APPROVED")

    def test_just_above_mdd_threshold_rejected(self):
        s = _make_summary(avg_test_mdd_pct=8.01)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")

    def test_just_below_trades_threshold_rejected(self):
        s = _make_summary(total_test_trades=29)
        result = evaluate_approval(s, "test", {})
        self.assertEqual(result.approval_status, "REJECTED")


class TestApprovalJsonCompleteness(unittest.TestCase):
    """승인/거부 JSON 아티팩트 필드 완전성 검증."""

    _REQUIRED_FIELDS = [
        "strategy_name", "approval_status", "rejection_reasons",
        "best_param_set", "evaluated_at", "summary", "criteria", "usage_note",
    ]

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.out = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _write_and_load(self, approved: bool = True) -> dict:
        s = _make_summary() if approved else _make_summary(
            robustness_score=0.1, total_test_trades=5
        )
        result = evaluate_approval(s, "test_strategy", {"gap": -2.0})
        path = write_approval_artifact(result, self.out)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_all_required_fields_approved(self):
        data = self._write_and_load(approved=True)
        for field in self._REQUIRED_FIELDS:
            self.assertIn(field, data, f"승인 아티팩트 필드 누락: {field}")

    def test_all_required_fields_rejected(self):
        data = self._write_and_load(approved=False)
        for field in self._REQUIRED_FIELDS:
            self.assertIn(field, data, f"거부 아티팩트 필드 누락: {field}")

    def test_rejection_reasons_nonempty_when_rejected(self):
        data = self._write_and_load(approved=False)
        self.assertEqual(data["approval_status"], "REJECTED")
        self.assertIsInstance(data["rejection_reasons"], list)
        self.assertGreater(len(data["rejection_reasons"]), 0)

    def test_rejection_reasons_empty_when_approved(self):
        data = self._write_and_load(approved=True)
        self.assertEqual(data["approval_status"], "APPROVED")
        self.assertEqual(len(data["rejection_reasons"]), 0)

    def test_usage_note_mentions_no_auto_trading(self):
        for approved in (True, False):
            data = self._write_and_load(approved=approved)
            self.assertIn("자동매수", data["usage_note"])

    def test_professional_rejection_reason_language(self):
        """거부 사유가 전문적 진단 언어를 포함하는지 확인."""
        s = _make_summary(total_test_trades=15)
        result = evaluate_approval(s, "test", {})
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("통계", reasons_text)

    def test_mdd_rejection_reason_mentions_capital_preservation(self):
        s = _make_summary(avg_test_mdd_pct=12.0)
        result = evaluate_approval(s, "test", {})
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("자본 보존", reasons_text)

    def test_overfit_rejection_reason_mentions_overfit(self):
        s = _make_summary(train_test_correlation=-0.3)
        result = evaluate_approval(s, "test", {})
        reasons_text = " ".join(result.rejection_reasons)
        self.assertIn("과최적화", reasons_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
