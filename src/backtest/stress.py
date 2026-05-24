"""
스트레스 테스트 / 시나리오 분석.

역사적 위기 시나리오 또는 가상 충격을 포트폴리오에 적용해
최악 손실 규모를 사전에 정량화한다.

설계 원칙:
  - 자동매수 실행 로직과 무관. 포트폴리오 리스크 프로파일 이해 목적.
  - 시나리오 수익률은 외부 주입. 내부에서 시장 데이터 수집하지 않음.
  - 상관관계 충격(correlation shock) 및 변동성 충격도 지원.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


# ── 기본 시나리오 상수 ─────────────────────────────────────────────────────────

# 참고용 역사적 주요 위기 최대 낙폭 (KOSPI 기준 근사치)
SCENARIO_DEFAULTS: dict[str, float] = {
    "COVID-19 폭락 (2020-02~03)": -0.35,
    "글로벌 금융위기 (2008-10)": -0.50,
    "닷컴 버블 붕괴 (2001-09)": -0.30,
    "아시아 외환위기 (1997-11)": -0.60,
    "테이퍼 탠트럼 (2013-06)": -0.12,
    "러시아-우크라이나 (2022-01)": -0.18,
}


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class ScenarioResult:
    """단일 시나리오 스트레스 결과."""
    scenario_name: str
    market_shock_pct: float           # 시장 충격 (%)
    portfolio_loss_pct: float         # 포트폴리오 예상 손실 (%)
    portfolio_loss_krw: float | None  # 절대 손실 금액 (KRW), 자본 미입력 시 None
    recovery_required_pct: float      # 회복에 필요한 수익률 (%)


@dataclass
class StressTestResult:
    """전체 스트레스 테스트 결과."""
    portfolio_beta: float             # 시장 대비 포트폴리오 베타
    scenarios: list[ScenarioResult]
    worst_scenario: str               # 최대 손실 시나리오명
    worst_loss_pct: float             # 최대 예상 손실 (%)
    var_custom_pct: float | None      # 사용자 정의 VaR (%), 제공 시
    usage_note: str = (
        "스트레스 테스트는 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "극단적 시장 환경에서의 리스크 파악 목적으로만 사용하세요."
    )


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_stress_test(
    portfolio_weights: dict[str, float],
    asset_betas: dict[str, float],
    scenarios: dict[str, float] | None = None,
    *,
    total_capital_krw: float | None = None,
) -> StressTestResult:
    """
    시나리오 기반 스트레스 테스트를 실행한다.

    포트폴리오 손실 = Σ(비중ᵢ × βᵢ × 시장충격)

    Args:
        portfolio_weights:  종목별 포트폴리오 비중 (합계 ≈ 1.0).
        asset_betas:        종목별 시장 베타. 미입력 종목은 베타 1.0 가정.
        scenarios:          시나리오명 → 시장 충격 수익률 (소수).
                            None이면 SCENARIO_DEFAULTS 사용.
        total_capital_krw:  총 투자금 (KRW). 절대 손실 계산용 (선택).

    Returns:
        StressTestResult — 스트레스 테스트 결과.

    Raises:
        ValueError: portfolio_weights가 비어 있음.
    """
    if not portfolio_weights:
        raise ValueError("portfolio_weights가 비어 있습니다.")

    if scenarios is None:
        scenarios = SCENARIO_DEFAULTS

    # 포트폴리오 가중 베타
    portfolio_beta = sum(
        w * asset_betas.get(ticker, 1.0)
        for ticker, w in portfolio_weights.items()
    )

    scenario_results: list[ScenarioResult] = []

    for name, shock in scenarios.items():
        loss_pct = portfolio_beta * shock * 100  # 음수 = 손실
        loss_krw = (
            total_capital_krw * (loss_pct / 100)
            if total_capital_krw is not None
            else None
        )
        # 회복에 필요한 수익률: loss / (1 + loss) 근사
        if loss_pct < -99.9:
            recovery = float("inf")
        elif loss_pct < 0:
            recovery = abs(loss_pct) / (1.0 + loss_pct / 100) * 100
        else:
            recovery = 0.0

        scenario_results.append(ScenarioResult(
            scenario_name=name,
            market_shock_pct=round(shock * 100, 2),
            portfolio_loss_pct=round(loss_pct, 4),
            portfolio_loss_krw=round(loss_krw, 0) if loss_krw is not None else None,
            recovery_required_pct=round(recovery, 2),
        ))

    # 최악 시나리오
    worst = min(scenario_results, key=lambda s: s.portfolio_loss_pct)

    return StressTestResult(
        portfolio_beta=round(portfolio_beta, 4),
        scenarios=scenario_results,
        worst_scenario=worst.scenario_name,
        worst_loss_pct=worst.portfolio_loss_pct,
        var_custom_pct=None,
    )


def compute_historical_var(
    daily_returns: list[float],
    *,
    confidence: float = 0.95,
    horizon_days: int = 1,
) -> tuple[float, float]:
    """
    역사적 시뮬레이션 VaR 및 CVaR 계산.

    Args:
        daily_returns: 일별 수익률 (소수).
        confidence:    신뢰 수준 (기본 95%).
        horizon_days:  보유 기간 (일). 스케일링 = √T 적용.

    Returns:
        (var_pct, cvar_pct) — 모두 양수 (손실 크기).
    """
    n = len(daily_returns)
    if n < 10:
        return 0.0, 0.0

    sorted_rets = sorted(daily_returns)
    cutoff_idx = int((1.0 - confidence) * n)
    cutoff_idx = max(1, min(cutoff_idx, n - 1))

    var_daily = -sorted_rets[cutoff_idx - 1]
    tail = sorted_rets[:cutoff_idx]
    cvar_daily = -sum(tail) / len(tail) if tail else var_daily

    scale = math.sqrt(horizon_days)
    return round(var_daily * scale * 100, 4), round(cvar_daily * scale * 100, 4)


def generate_stress_report(result: StressTestResult) -> str:
    """StressTestResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## 스트레스 테스트 / 시나리오 분석",
        "",
        f"- **포트폴리오 가중 베타**: {result.portfolio_beta:.3f}",
        f"- **최악 시나리오**: {result.worst_scenario}",
        f"- **최대 예상 손실**: {result.worst_loss_pct:.2f}%",
        "",
        "### 시나리오별 분석",
        "",
        "| 시나리오 | 시장 충격 | 포트 예상손실 | 회복 필요수익률 |",
        "|---------|---------|------------|-------------|",
    ]

    for s in sorted(result.scenarios, key=lambda x: x.portfolio_loss_pct):
        loss_krw_str = (
            f" ({s.portfolio_loss_krw:,.0f}원)"
            if s.portfolio_loss_krw is not None
            else ""
        )
        L.append(
            f"| {s.scenario_name} "
            f"| {s.market_shock_pct:+.1f}% "
            f"| {s.portfolio_loss_pct:+.2f}%{loss_krw_str} "
            f"| {s.recovery_required_pct:.1f}% |"
        )

    L.append("")
    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
