"""AlphaApprovalGate — 전략 production 승인 최종 관문.

통과 기준 (모두 충족 시 APPROVED):
  1. leakage_passed         — LeakageAudit CRITICAL 0건
  2. wf_robustness_score    >= 0.55 (55% 이상 walk-forward fold에서 수익)
  3. mt_corrected_pvalue    < 0.05 (다중 검정 보정 후 유의성)
  4. oos_days               >= 60 (최소 60일 OOS 기간)
  5. param_stability_score  >= 0.85 (이웃 파라미터 성능 감소 < 15%)
  6. regime_robustness      — 충분 표본 레짐 전체에서 Sharpe > 0
  7. factor_half_life_days  >= 3 (IC 반감기 3일 이상)
  8. governance_status      — experiment가 OOS_TRACKED 상태여야 함

각 기준은 독립적으로 평가되어 reject reason에 기록.
soft_mode=True이면 WARNING만 발행하고 APPROVED 처리 (shadow 기간용).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.governance.leakage_audit import LeakageFinding
from src.governance.walk_forward_validator import WalkForwardResult
from src.governance.out_of_sample_tracker import OOSEvaluation
from src.governance.research_governance_engine import ResearchGovernanceEngine

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_MIN_WF_ROBUSTNESS = 0.55
_MIN_OOS_DAYS = 60
_MAX_MT_PVALUE = 0.05
_MIN_PARAM_STABILITY = 0.85
_MIN_FACTOR_HALFLIFE = 3.0


@dataclass
class GateCheckResult:
    check_name: str
    passed: bool
    value: Optional[float]
    threshold: Optional[float]
    detail: str


@dataclass
class ApprovalGateReport:
    experiment_id: str
    strategy_name: str
    gate_status: str           # APPROVED | REJECTED | SHADOW_APPROVED
    checks: list[GateCheckResult] = field(default_factory=list)
    rejection_reasons: list[str] = field(default_factory=list)
    evaluated_at: str = ""

    @property
    def all_passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def failed_checks(self) -> list[GateCheckResult]:
        return [c for c in self.checks if not c.passed]

    def summary(self) -> str:
        lines = [
            f"[ALPHA GATE] {self.strategy_name} → {self.gate_status}",
            f"  experiment={self.experiment_id}",
        ]
        for c in self.checks:
            mark = "✓" if c.passed else "✗"
            val_str = f"={c.value:.4f}" if c.value is not None else ""
            thr_str = f" (threshold={c.threshold})" if c.threshold is not None else ""
            lines.append(f"  [{mark}] {c.check_name}{val_str}{thr_str}: {c.detail}")
        if self.rejection_reasons:
            lines.append("  REJECTION REASONS:")
            for r in self.rejection_reasons:
                lines.append(f"    - {r}")
        return "\n".join(lines)


class AlphaApprovalGate:
    """전략 production 승인 최종 관문.

    사용법:
        gate = AlphaApprovalGate(governance_engine)
        gate.init()
        report = gate.evaluate(
            experiment_id=eid,
            strategy_name="gapdown_rsi",
            leakage_findings=[],        # LeakageAudit 결과
            wf_result=wf_result,        # WalkForwardResult
            oos_eval=oos_eval,          # OOSEvaluation
            mt_corrected_pvalue=0.032,
            param_stability_score=0.92,
            regime_robustness_passed=True,
            factor_half_life_days=8.5,
        )
        if report.gate_status == "APPROVED":
            governance.approve(eid, approver="gate_system")
    """

    def __init__(
        self,
        governance_engine: ResearchGovernanceEngine,
        db_path: Path = _DB_PATH,
        min_wf_robustness: float = _MIN_WF_ROBUSTNESS,
        min_oos_days: int = _MIN_OOS_DAYS,
        max_mt_pvalue: float = _MAX_MT_PVALUE,
        min_param_stability: float = _MIN_PARAM_STABILITY,
        min_factor_halflife: float = _MIN_FACTOR_HALFLIFE,
        soft_mode: bool = False,
    ) -> None:
        self._gov = governance_engine
        self._db = db_path
        self._min_wf = min_wf_robustness
        self._min_oos = min_oos_days
        self._max_mt = max_mt_pvalue
        self._min_stability = min_param_stability
        self._min_halflife = min_factor_halflife
        self._soft = soft_mode

    def init(self) -> None:
        with self._rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS alpha_approvals (
                    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id          TEXT NOT NULL UNIQUE,
                    approval_status        TEXT NOT NULL,
                    leakage_passed         INTEGER NOT NULL,
                    wf_robustness_score    REAL,
                    mt_corrected_pvalue    REAL,
                    oos_days               INTEGER,
                    param_stability_score  REAL,
                    regime_robustness_score REAL,
                    factor_half_life_days  REAL,
                    rejection_reasons      TEXT,
                    approved_by            TEXT,
                    approved_at            TEXT,
                    notes                  TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_approvals_exp
                    ON alpha_approvals(experiment_id);
            """)

    def evaluate(
        self,
        experiment_id: str,
        strategy_name: str,
        leakage_findings: list[LeakageFinding],
        wf_result: WalkForwardResult,
        oos_eval: OOSEvaluation,
        mt_corrected_pvalue: float,
        param_stability_score: float,          # 1.0 - max_degradation_pct/100
        regime_robustness_passed: bool,
        factor_half_life_days: Optional[float] = None,
        approver: str = "gate_system",
        notes: Optional[str] = None,
    ) -> ApprovalGateReport:
        now = datetime.now(timezone.utc).isoformat()
        checks: list[GateCheckResult] = []
        rejections: list[str] = []

        # Check 1: Leakage
        critical_leakage = sum(1 for f in leakage_findings if f.severity == "CRITICAL")
        passed = critical_leakage == 0
        checks.append(GateCheckResult(
            check_name="LEAKAGE_AUDIT",
            passed=passed,
            value=float(critical_leakage),
            threshold=0.0,
            detail=f"{critical_leakage} CRITICAL leakage finding(s)",
        ))
        if not passed:
            rejections.append(f"leakage: {critical_leakage} CRITICAL finding(s)")

        # Check 2: Walk-forward robustness
        wf_score = wf_result.robustness_score
        passed = wf_score >= self._min_wf
        checks.append(GateCheckResult(
            check_name="WF_ROBUSTNESS",
            passed=passed,
            value=round(wf_score, 4),
            threshold=self._min_wf,
            detail=f"robustness_score={wf_score:.3f} ({len(wf_result.folds)} folds)",
        ))
        if not passed:
            rejections.append(
                f"walk-forward robustness {wf_score:.3f} < {self._min_wf}"
            )

        # Check 3: Multiple testing p-value
        passed = mt_corrected_pvalue < self._max_mt
        checks.append(GateCheckResult(
            check_name="MULTIPLE_TESTING",
            passed=passed,
            value=round(mt_corrected_pvalue, 6),
            threshold=self._max_mt,
            detail=f"corrected p-value={mt_corrected_pvalue:.5f}",
        ))
        if not passed:
            rejections.append(
                f"multiple-testing corrected p={mt_corrected_pvalue:.5f} >= {self._max_mt}"
            )

        # Check 4: OOS period
        passed = oos_eval.oos_days >= self._min_oos
        checks.append(GateCheckResult(
            check_name="OOS_PERIOD",
            passed=passed,
            value=float(oos_eval.oos_days),
            threshold=float(self._min_oos),
            detail=f"OOS period={oos_eval.oos_days}d",
        ))
        if not passed:
            rejections.append(
                f"OOS period {oos_eval.oos_days}d < {self._min_oos}d minimum"
            )

        # Check 5: OOS degradation (live Sharpe > 0)
        passed = oos_eval.live_sharpe > 0 and oos_eval.degradation_ratio >= 0.4
        checks.append(GateCheckResult(
            check_name="OOS_DEGRADATION",
            passed=passed,
            value=round(oos_eval.degradation_ratio, 4),
            threshold=0.4,
            detail=(
                f"live={oos_eval.live_sharpe:.3f} bt={oos_eval.backtest_sharpe:.3f} "
                f"ratio={oos_eval.degradation_ratio:.3f}"
            ),
        ))
        if not passed:
            rejections.append(
                f"OOS degradation: live_sharpe={oos_eval.live_sharpe:.3f} "
                f"ratio={oos_eval.degradation_ratio:.3f} < 0.40"
            )

        # Check 6: Parameter stability
        passed = param_stability_score >= self._min_stability
        checks.append(GateCheckResult(
            check_name="PARAM_STABILITY",
            passed=passed,
            value=round(param_stability_score, 4),
            threshold=self._min_stability,
            detail=f"stability_score={param_stability_score:.3f}",
        ))
        if not passed:
            rejections.append(
                f"param stability {param_stability_score:.3f} < {self._min_stability}"
            )

        # Check 7: Regime robustness
        checks.append(GateCheckResult(
            check_name="REGIME_ROBUSTNESS",
            passed=regime_robustness_passed,
            value=1.0 if regime_robustness_passed else 0.0,
            threshold=1.0,
            detail="all sufficient-sample regimes positive" if regime_robustness_passed
                   else "one or more regimes failed",
        ))
        if not regime_robustness_passed:
            rejections.append("regime robustness: at least one regime has Sharpe <= 0")

        # Check 8: Factor half-life
        if factor_half_life_days is not None:
            passed = factor_half_life_days >= self._min_halflife
            checks.append(GateCheckResult(
                check_name="FACTOR_HALFLIFE",
                passed=passed,
                value=round(factor_half_life_days, 2),
                threshold=self._min_halflife,
                detail=f"IC half-life={factor_half_life_days:.1f}d",
            ))
            if not passed:
                rejections.append(
                    f"factor IC half-life {factor_half_life_days:.1f}d < {self._min_halflife}d"
                )

        # Check 9: Governance status
        try:
            exp = self._gov.get_experiment(experiment_id)
            gov_ok = exp.status in ("OOS_TRACKED", "APPROVED")
        except KeyError:
            gov_ok = False
        checks.append(GateCheckResult(
            check_name="GOVERNANCE_STATUS",
            passed=gov_ok,
            value=None,
            threshold=None,
            detail=f"experiment status={getattr(exp, 'status', 'NOT_FOUND') if 'exp' in dir() else 'NOT_FOUND'}",
        ))
        if not gov_ok:
            rejections.append("experiment not in OOS_TRACKED status")

        # Determine gate status
        has_failures = len(rejections) > 0
        if self._soft:
            gate_status = "SHADOW_APPROVED"
        elif has_failures:
            gate_status = "REJECTED"
        else:
            gate_status = "APPROVED"

        report = ApprovalGateReport(
            experiment_id=experiment_id,
            strategy_name=strategy_name,
            gate_status=gate_status,
            checks=checks,
            rejection_reasons=rejections,
            evaluated_at=now,
        )

        self._persist(report, wf_result.robustness_score, mt_corrected_pvalue,
                      oos_eval.oos_days, param_stability_score,
                      1.0 if regime_robustness_passed else 0.0,
                      factor_half_life_days, approver, notes)

        if gate_status == "APPROVED":
            try:
                self._gov.approve(experiment_id, approver=approver, notes=notes)
            except Exception:
                pass  # 이미 approved이거나 상태 전환 불가 — 무시

        return report

    def _persist(
        self,
        report: ApprovalGateReport,
        wf_score: float,
        mt_pvalue: float,
        oos_days: int,
        param_stability: float,
        regime_score: float,
        factor_halflife: Optional[float],
        approver: str,
        notes: Optional[str],
    ) -> None:
        leakage_passed = int(
            next((c.passed for c in report.checks if c.check_name == "LEAKAGE_AUDIT"), False)
        )
        reasons_json = json.dumps(report.rejection_reasons, ensure_ascii=False)
        now = report.evaluated_at
        try:
            with self._rw() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO alpha_approvals "
                    "(experiment_id,approval_status,leakage_passed,wf_robustness_score,"
                    "mt_corrected_pvalue,oos_days,param_stability_score,"
                    "regime_robustness_score,factor_half_life_days,"
                    "rejection_reasons,approved_by,approved_at,notes) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (report.experiment_id, report.gate_status, leakage_passed,
                     wf_score, mt_pvalue, oos_days, param_stability,
                     regime_score, factor_halflife,
                     reasons_json, approver, now, notes),
                )
        except Exception:
            pass

    def _rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
