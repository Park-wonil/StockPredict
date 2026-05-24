"""
Walk-forward 결과 기반 파라미터 승인 파이프라인.

승인 기준 (보수적):
  robustness_score    >= 0.55   55% 이상 윈도우에서 수익
  total_test_trades   >= 30     통계적 유의성 확보
  avg_test_mdd_pct    <= 8.0    최대낙폭 8% 이내 (절대값 기준)
  train_test_correlation >= 0   학습/검증 상관계수 비음수 (과최적화 없음)
  param_stability_pct >= 0.25   25% 이상 윈도우에서 동일 파라미터 선택

승인 아티팩트: paper_approved_params.json
  - 실전/모의 자동매수와 직접 연결하지 않는다.
  - 운용자가 수동으로 cfg에 반영하거나 별도 승인 절차를 거친다.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from src.backtest.optimizer import WalkForwardSummary


# ── 승인 기준 (보수적) ─────────────────────────────────────────────────────────

APPROVAL_CRITERIA: dict[str, Any] = {
    "robustness_score_min":       0.55,
    "total_test_trades_min":      30,
    "avg_test_mdd_pct_max":       8.0,   # 절대값 기준 (MDD는 양수로 저장됨)
    "train_test_correlation_min": 0.0,
    "param_stability_pct_min":    0.25,
}


@dataclass
class ApprovalResult:
    strategy_name: str
    approval_status: str          # "APPROVED" | "REJECTED"
    rejection_reasons: list[str]
    summary: WalkForwardSummary
    best_param_set: dict[str, float]
    criteria: dict[str, Any]
    evaluated_at: str


def compute_production_readiness_pct(summary: WalkForwardSummary) -> float:
    """
    Walk-forward 결과를 0~100점 실전 투입 준비도 점수로 환산.

    배점:
      강건성         30pt  robustness_score × 30
      MDD            25pt  max(0, 25 × (1 - mdd / 15))
      거래 표본      20pt  min(20, trades / 100 × 20)
      파라미터 안정  15pt  param_stability_pct × 15
      학습/검증 상관 10pt  max(0, corr × 10)
    """
    if summary.windows == 0:
        return 0.0
    score = min(30.0, summary.robustness_score * 30.0)
    score += max(0.0, 25.0 * (1.0 - summary.avg_test_mdd_pct / 15.0))
    score += min(20.0, summary.total_test_trades / 100.0 * 20.0)
    score += min(15.0, summary.param_stability_pct * 15.0)
    score += max(0.0, min(10.0, summary.train_test_correlation * 10.0))
    return round(score, 1)


def compute_validation_grade(result: ApprovalResult) -> str:
    """
    승인 결과 + 준비도 점수로 A/B/C/D/F 등급 산정.

      A: APPROVED + 준비도 >= 80점
      B: APPROVED + 준비도 >= 60점
      C: APPROVED (준비도 < 60) 또는 REJECTED 사유 1개
      D: REJECTED 사유 2개
      F: REJECTED 사유 3개 이상 또는 윈도우 0
    """
    if result.summary.windows == 0:
        return "F"
    readiness = compute_production_readiness_pct(result.summary)
    n = len(result.rejection_reasons)
    if result.approval_status == "APPROVED":
        if readiness >= 80.0:
            return "A"
        if readiness >= 60.0:
            return "B"
        return "C"
    if n <= 1:
        return "C"
    if n == 2:
        return "D"
    return "F"


def evaluate_approval(
    summary: WalkForwardSummary,
    strategy_name: str,
    best_param_set: dict[str, float],
    *,
    criteria: dict[str, Any] | None = None,
) -> ApprovalResult:
    """WalkForwardSummary를 검토해 승인/거부 결정을 반환한다."""
    crit = criteria or APPROVAL_CRITERIA
    reasons: list[str] = []

    if summary.windows == 0:
        reasons.append(
            "워크포워드 윈도우 0개 — 검증 데이터 부족으로 통계적 평가 불가"
        )
        return ApprovalResult(
            strategy_name=strategy_name,
            approval_status="REJECTED",
            rejection_reasons=reasons,
            summary=summary,
            best_param_set=best_param_set,
            criteria=crit,
            evaluated_at=datetime.now().isoformat(),
        )

    if summary.robustness_score < crit["robustness_score_min"]:
        reasons.append(
            f"시장 국면별 강건성 부족: 수익 윈도우 {summary.robustness_score:.0%} "
            f"(기준 {crit['robustness_score_min']:.0%}) — "
            "시장 환경에 따른 전략 성과 편차 과다, 특정 국면에 과의존 가능성"
        )

    if summary.total_test_trades < crit["total_test_trades_min"]:
        reasons.append(
            f"표본 부족으로 통계적 유의성 미달: 검증 구간 거래 {summary.total_test_trades}건 "
            f"(기준 {crit['total_test_trades_min']}건) — "
            "신뢰구간이 과도하게 넓어 파라미터 추정 신뢰성 저하"
        )

    if summary.avg_test_mdd_pct > crit["avg_test_mdd_pct_max"]:
        reasons.append(
            f"자본 보존 기준 미달: 평균 MDD {summary.avg_test_mdd_pct:.2f}% "
            f"(기준 {crit['avg_test_mdd_pct_max']:.1f}%) — "
            "복리 자산 성장에 치명적인 연속 손실 구간 과다"
        )

    if summary.train_test_correlation < crit["train_test_correlation_min"]:
        reasons.append(
            f"과최적화 가능성 높음: 학습/검증 상관계수 {summary.train_test_correlation:.3f} "
            f"(기준 >= {crit['train_test_correlation_min']:.1f}) — "
            "학습 구간 최적화가 검증 구간 수익에 역방향 연관, 실전 성과 저하 우려"
        )

    if summary.param_stability_pct < crit["param_stability_pct_min"]:
        reasons.append(
            f"파라미터 선택 불안정: 최우수 파라미터 선택 빈도 {summary.param_stability_pct:.0%} "
            f"(기준 {crit['param_stability_pct_min']:.0%}) — "
            "전략 파라미터가 시장 국면마다 달라져 일관된 운용 어려움"
        )

    status = "APPROVED" if not reasons else "REJECTED"
    return ApprovalResult(
        strategy_name=strategy_name,
        approval_status=status,
        rejection_reasons=reasons,
        summary=summary,
        best_param_set=best_param_set,
        criteria=crit,
        evaluated_at=datetime.now().isoformat(),
    )


def write_approval_artifact(
    result: ApprovalResult,
    output_dir: Path | str = "reports/quant",
) -> Path:
    """승인 아티팩트를 paper_approved_params_{strategy}.json으로 저장한다."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    safe_name = result.strategy_name.replace(" ", "_").replace("(", "").replace(")", "")
    path = output_dir / f"paper_approved_params_{safe_name}.json"

    payload: dict[str, Any] = {
        "strategy_name":    result.strategy_name,
        "approval_status":  result.approval_status,
        "rejection_reasons": result.rejection_reasons,
        "best_param_set":   result.best_param_set,
        "criteria":         result.criteria,
        "evaluated_at":     result.evaluated_at,
        "summary": {
            "windows":                result.summary.windows,
            "profitable_windows":     result.summary.profitable_windows,
            "robustness_score":       result.summary.robustness_score,
            "avg_test_return_pct":    result.summary.avg_test_return_pct,
            "avg_test_sharpe":        result.summary.avg_test_sharpe,
            "avg_test_mdd_pct":       result.summary.avg_test_mdd_pct,
            "total_test_trades":      result.summary.total_test_trades,
            "param_stability_pct":    result.summary.param_stability_pct,
            "train_test_correlation": result.summary.train_test_correlation,
            "most_common_gap":        result.summary.most_common_gap,
            "most_common_rsi":        result.summary.most_common_rsi,
        },
        "usage_note": (
            "이 파일은 자동매수와 직접 연결되지 않습니다. "
            "운용자가 수동으로 검토 후 config에 반영하세요."
        ),
    }

    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
