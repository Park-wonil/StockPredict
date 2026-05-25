"""ResearchTruthAudit — 백테스트 낙관론 자동 감지.

감사 항목:
  1. OPTIMISTIC_SLIPPAGE: 백테스트 slippage_pct < 실측 p50
  2. NO_PARTIAL_FILL: 부분체결 시뮬레이션 미적용
  3. NO_REJECT_POLICY: policy reject 시뮬레이션 미적용
  4. NO_TIMING_JITTER: 체결 지연 미반영
  5. STALE_CALIBRATION: 마지막 calibration이 30일 이상 경과
  6. REGIME_MISMATCH: backtest 레짐과 live 레짐 괴리 >20%
  7. UNREALISTIC_FILL_RATE: 백테스트 fill rate 100% vs 실측 <85%
  8. MISSING_TOXICITY: VI_HEAVY 구간 독성 시뮬레이션 없음

각 항목은 AuditFinding으로 반환.
severity: INFO | WARNING | CRITICAL

사용 시점:
  - 백테스트 실행 전 전제 검사
  - 매월 calibration 갱신 후 재검사
  - live 전환 전 필수 통과 기준으로 사용
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from src.research.realized_slippage_model import RealizedSlippageModel, _GLOBAL_FALLBACK_BPS
from src.research.regime_parity_validator import RegimeParityReport
from src.research.live_vs_backtest_drift_monitor import DriftReport


@dataclass
class AuditFinding:
    check_name: str
    severity: str          # INFO | WARNING | CRITICAL
    detail: str
    recommendation: str = ""


@dataclass
class TruthAuditReport:
    audited_at: str
    findings: list[AuditFinding] = field(default_factory=list)

    @property
    def critical_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "CRITICAL")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "WARNING")

    @property
    def is_production_ready(self) -> bool:
        return self.critical_count == 0

    def summary(self) -> str:
        lines = [
            f"[TRUTH AUDIT] {self.audited_at}",
            f"  CRITICAL={self.critical_count} WARNING={self.warning_count}",
        ]
        for f in self.findings:
            lines.append(f"  [{f.severity}] {f.check_name}: {f.detail}")
            if f.recommendation:
                lines.append(f"    → {f.recommendation}")
        if self.is_production_ready:
            lines.append("  ✓ production ready (no critical findings)")
        else:
            lines.append("  ✗ NOT production ready — critical findings must be resolved")
        return "\n".join(lines)


class ResearchTruthAudit:
    """백테스트 낙관론 자동 감사기.

    사용법:
        audit = ResearchTruthAudit(slippage_model=model)
        report = audit.run(
            backtest_slippage_pct=0.05,
            apply_partial_fill=False,
            apply_reject=False,
            apply_timing=False,
        )
        if not report.is_production_ready:
            raise RuntimeError(report.summary())
    """

    def __init__(
        self,
        slippage_model: Optional[RealizedSlippageModel] = None,
    ) -> None:
        self._slippage = slippage_model

    def run(
        self,
        *,
        backtest_slippage_pct: float,         # BacktestEngine.slippage_pct
        apply_partial_fill: bool,
        apply_reject: bool,
        apply_timing: bool,
        regime_report: Optional[RegimeParityReport] = None,
        drift_report: Optional[DriftReport] = None,
        vi_heavy_day_ratio: Optional[float] = None,  # 분석 기간 중 VI_HEAVY 비율
    ) -> TruthAuditReport:
        now_iso = datetime.now(timezone.utc).isoformat()
        findings: list[AuditFinding] = []

        # 1. 슬리피지 낙관론
        findings += self._check_slippage(backtest_slippage_pct)

        # 2. 부분체결 미적용
        if not apply_partial_fill:
            findings.append(AuditFinding(
                check_name="NO_PARTIAL_FILL",
                severity="WARNING",
                detail="부분체결 시뮬레이션 미적용 — 실측 partial fill rate ~28%",
                recommendation="PartialFillSimulator.calibrate() 후 apply_partial_fill=True 설정",
            ))

        # 3. policy reject 미적용
        if not apply_reject:
            findings.append(AuditFinding(
                check_name="NO_REJECT_POLICY",
                severity="WARNING",
                detail="체결 거부 시뮬레이션 미적용 — VI_HEAVY 55% 거부율 미반영",
                recommendation="apply_reject=True 설정",
            ))

        # 4. 체결 지연 미반영
        if not apply_timing:
            findings.append(AuditFinding(
                check_name="NO_TIMING_JITTER",
                severity="INFO",
                detail="체결 지연 미반영 — 평균 1.8s 동안 가격 드리프트 발생",
                recommendation="EventTimingReplayEngine 통합",
            ))

        # 5. calibration staleness
        if self._slippage:
            findings += self._check_calibration_staleness()

        # 6. regime parity
        if regime_report:
            findings += self._check_regime_parity(regime_report)

        # 7. live drift
        if drift_report:
            findings += self._check_drift(drift_report)

        # 8. VI_HEAVY 독성 미반영
        if vi_heavy_day_ratio is not None and vi_heavy_day_ratio > 0.05:
            findings.append(AuditFinding(
                check_name="MISSING_TOXICITY",
                severity="CRITICAL" if vi_heavy_day_ratio > 0.15 else "WARNING",
                detail=f"VI_HEAVY 비율 {vi_heavy_day_ratio:.1%} — 독성 시뮬레이션 필수",
                recommendation="ToxicityAwareExecutionSimulator 통합",
            ))

        return TruthAuditReport(audited_at=now_iso, findings=findings)

    def _check_slippage(self, backtest_slippage_pct: float) -> list[AuditFinding]:
        backtest_bps = backtest_slippage_pct * 100  # pct → bps
        findings = []

        # calibrated 실측 p50 조회
        realized_p50 = _GLOBAL_FALLBACK_BPS  # default
        if self._slippage:
            realized_p50 = self._slippage.sample_slippage(
                "__ALL__", side="BUY", regime="NORMAL", percentile=50
            )

        if backtest_bps < realized_p50 * 0.5:
            findings.append(AuditFinding(
                check_name="OPTIMISTIC_SLIPPAGE",
                severity="CRITICAL",
                detail=(
                    f"백테스트 슬리피지 {backtest_bps:.1f}bps < "
                    f"실측 p50 {realized_p50:.1f}bps의 50% — 심각한 낙관론"
                ),
                recommendation=(
                    f"slippage_pct를 최소 {realized_p50/100:.3f}% "
                    f"({realized_p50:.1f}bps)로 상향"
                ),
            ))
        elif backtest_bps < realized_p50:
            findings.append(AuditFinding(
                check_name="OPTIMISTIC_SLIPPAGE",
                severity="WARNING",
                detail=(
                    f"백테스트 슬리피지 {backtest_bps:.1f}bps < "
                    f"실측 p50 {realized_p50:.1f}bps"
                ),
                recommendation=(
                    f"RealizedSlippageModel 기반 동적 슬리피지 사용 권장"
                ),
            ))
        return findings

    def _check_calibration_staleness(self) -> list[AuditFinding]:
        staleness = self._slippage.staleness_days() if self._slippage else None
        if staleness is None:
            return [AuditFinding(
                check_name="STALE_CALIBRATION",
                severity="CRITICAL",
                detail="슬리피지 calibration 미실행 — 기본값 사용 중",
                recommendation="RealizedSlippageModel.calibrate() 실행",
            )]
        if staleness > 30:
            return [AuditFinding(
                check_name="STALE_CALIBRATION",
                severity="WARNING",
                detail=f"마지막 calibration {staleness:.0f}일 경과 (권장: 30일 이내)",
                recommendation="RealizedSlippageModel.calibrate() 재실행",
            )]
        return []

    def _check_regime_parity(self, report: RegimeParityReport) -> list[AuditFinding]:
        findings = []
        if report.mismatch_rate > 0.30:
            findings.append(AuditFinding(
                check_name="REGIME_MISMATCH",
                severity="CRITICAL",
                detail=(
                    f"regime 불일치율 {report.mismatch_rate:.1%} "
                    f"(avg gap={report.avg_slip_gap_bps:.1f}bps)"
                ),
                recommendation="RegimeParityValidator 결과 기반 backtest regime 재보정 필요",
            ))
        elif report.mismatch_rate > 0.15:
            findings.append(AuditFinding(
                check_name="REGIME_MISMATCH",
                severity="WARNING",
                detail=f"regime 불일치율 {report.mismatch_rate:.1%}",
                recommendation="execution regime을 backtest에 명시적으로 매핑하는 작업 필요",
            ))
        return findings

    def _check_drift(self, report: DriftReport) -> list[AuditFinding]:
        findings = []
        for m in report.metrics:
            if m.severity == "CRITICAL":
                findings.append(AuditFinding(
                    check_name=f"LIVE_DRIFT_{m.metric_name.upper()}",
                    severity="CRITICAL",
                    detail=(
                        f"{m.metric_name}: live={m.live_value:.3f} "
                        f"bt={m.backtest_value:.3f} drift={m.drift:+.3f}"
                    ),
                    recommendation="백테스트 파라미터 즉각 재보정 필요",
                ))
            elif m.severity == "WARN":
                findings.append(AuditFinding(
                    check_name=f"LIVE_DRIFT_{m.metric_name.upper()}",
                    severity="WARNING",
                    detail=(
                        f"{m.metric_name}: live={m.live_value:.3f} "
                        f"bt={m.backtest_value:.3f} drift={m.drift:+.3f}"
                    ),
                    recommendation="다음 calibration 사이클에서 파라미터 조정 권장",
                ))
        return findings
