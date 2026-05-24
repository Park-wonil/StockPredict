"""
리스크 버짓(Risk Budget) 할당 — 포트폴리오 리스크 균등 분배.

Risk Parity 방식으로 각 포지션의 리스크 기여도를 균등화하거나,
사용자 정의 리스크 버짓에 따라 포지션 크기를 조정한다.

주요 기능:
  - 개별 종목 변동성(σᵢ) 기반 역가중치 포지션 사이징
  - Equal Risk Contribution (ERC) 목표 계산
  - 포지션별 리스크 기여도 사후 분석
  - 리스크 버짓 초과 경고

설계 원칙:
  - 자동매수 실행 로직과 무관. 포지션 사이징 참고용.
  - 변동성 추정: 일별 수익률의 지수 이동 표준편차(EWM std).
  - 최소 변동성 임계값 적용으로 divison-by-zero 방지.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


# ── 상수 ──────────────────────────────────────────────────────────────────────

MIN_VOLATILITY: float = 0.001   # 최소 변동성 (0.1% 일변동) — zero-div 방지
EWM_HALFLIFE: int = 20           # EWM half-life (거래일)
EWM_ALPHA: float = 1.0 - 0.5 ** (1.0 / EWM_HALFLIFE)  # EWM 감쇠 계수


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class PositionRiskMetrics:
    """단일 포지션의 리스크 지표."""
    ticker: str
    volatility: float           # 추정 일별 변동성 (소수, 예: 0.02 = 2%)
    target_weight: float        # 목표 포지션 비중 (합계 1.0)
    target_notional_krw: float  # 목표 포지션 금액 (원)
    risk_contribution_pct: float  # 포트폴리오 리스크 기여도 (%)
    risk_budget_pct: float      # 배정 리스크 버짓 (%)
    budget_utilization: float   # 실제 기여 / 버짓 (1.0 = 완벽 균등)


@dataclass
class RiskBudgetResult:
    """리스크 버짓 할당 전체 결과."""
    total_capital_krw: float
    method: str                          # "equal_risk" | "volatility_target" | "custom"
    positions: list[PositionRiskMetrics]
    portfolio_volatility: float          # 포트폴리오 전체 변동성 (σ_p, 단순 가중합 근사)
    max_single_risk_pct: float           # 최대 단일 종목 리스크 기여도
    concentration_risk: bool             # 단일 종목 > 33% 리스크 기여 여부
    usage_note: str = (
        "리스크 버짓 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "포지션 사이징 참고용으로만 사용하세요."
    )


# ── 내부 유틸 ─────────────────────────────────────────────────────────────────

def estimate_volatility_ewm(
    daily_returns: list[float],
    *,
    alpha: float = EWM_ALPHA,
    min_vol: float = MIN_VOLATILITY,
) -> float:
    """
    지수 이동 가중 표준편차(EWM std)로 변동성을 추정한다.

    Args:
        daily_returns: 일별 수익률 (소수 단위).
        alpha:         EWM 감쇠 계수 (기본: half-life=20일).
        min_vol:       최소 변동성 하한.

    Returns:
        추정 일별 변동성 (소수).
    """
    if not daily_returns:
        return min_vol

    # EWM 분산 계산
    ewm_mean = daily_returns[0]
    ewm_var = 0.0
    for r in daily_returns[1:]:
        ewm_mean = alpha * r + (1 - alpha) * ewm_mean
        ewm_var = alpha * (r - ewm_mean) ** 2 + (1 - alpha) * ewm_var

    vol = math.sqrt(max(ewm_var, 0.0))
    return max(vol, min_vol)


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_risk_budget(
    tickers: list[str],
    volatilities: list[float],
    total_capital_krw: float,
    *,
    method: str = "equal_risk",
    risk_budgets: dict[str, float] | None = None,
    target_volatility: float | None = None,
) -> RiskBudgetResult:
    """
    리스크 버짓 기반 포지션 사이징을 계산한다.

    Args:
        tickers:          종목 코드 목록 (길이 N).
        volatilities:     종목별 일별 변동성 (소수, 길이 N).
        total_capital_krw: 총 투자 가능 자금 (원).
        method:           사이징 방법:
                          "equal_risk" — 리스크 기여도 균등.
                          "volatility_target" — target_volatility 달성.
                          "custom" — risk_budgets 사용자 지정.
        risk_budgets:     {ticker: budget_pct} 사용자 리스크 버짓.
                          method="custom" 시 필수. 합계 100 기준.
        target_volatility: 포트폴리오 목표 변동성 (소수).
                           method="volatility_target" 시 사용.

    Returns:
        RiskBudgetResult — 리스크 버짓 할당 결과.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: 길이 불일치, 알 수 없는 method.
    """
    n = len(tickers)
    if n != len(volatilities):
        raise ValueError(f"tickers({n}) != volatilities({len(volatilities)}) 길이 불일치")
    if method not in ("equal_risk", "volatility_target", "custom"):
        raise ValueError(f"알 수 없는 method: {method}")
    if method == "custom" and not risk_budgets:
        raise ValueError("method='custom' 시 risk_budgets 필수")

    # 변동성 보정 (최솟값 적용)
    vols = [max(v, MIN_VOLATILITY) for v in volatilities]

    # 리스크 버짓 결정
    if method == "equal_risk":
        # Equal Risk Contribution: 각 종목 동등 리스크 배분
        budgets_pct = {t: 100.0 / n for t in tickers}
    elif method == "custom":
        raw_b = {t: risk_budgets.get(t, 0.0) for t in tickers}  # type: ignore[union-attr]
        total_b = sum(raw_b.values())
        budgets_pct = {t: v / total_b * 100 for t, v in raw_b.items()} if total_b > 0 else {t: 100.0 / n for t in tickers}
    else:
        # volatility_target: 역변동성 가중
        budgets_pct = {t: 100.0 / n for t in tickers}  # 기본값, 아래에서 조정

    # 역변동성 가중치 계산 (ERC 근사)
    inv_vols = [1.0 / v for v in vols]
    total_inv = sum(inv_vols)
    raw_weights = [iv / total_inv for iv in inv_vols]

    # 포지션 금액 계산
    if method == "volatility_target" and target_volatility:
        # 포트폴리오 변동성 스케일링
        port_vol_raw = sum(w * v for w, v in zip(raw_weights, vols))
        scale = min(target_volatility / max(port_vol_raw, 1e-9), 1.0)
        weights = [w * scale for w in raw_weights]
    else:
        weights = raw_weights

    # 정규화
    total_w = sum(weights)
    weights = [w / total_w for w in weights] if total_w > 0 else [1.0 / n] * n

    # 포트폴리오 변동성 (가중합 근사, 상관계수 1 가정 = 보수적)
    port_vol = sum(w * v for w, v in zip(weights, vols))

    # 리스크 기여도: wᵢ × σᵢ / σ_p × 100%
    risk_contribs = [
        w * v / max(port_vol, 1e-12) * 100
        for w, v in zip(weights, vols)
    ]

    positions: list[PositionRiskMetrics] = []
    for i, ticker in enumerate(tickers):
        positions.append(PositionRiskMetrics(
            ticker=ticker,
            volatility=round(vols[i], 6),
            target_weight=round(weights[i], 6),
            target_notional_krw=round(weights[i] * total_capital_krw, 0),
            risk_contribution_pct=round(risk_contribs[i], 4),
            risk_budget_pct=round(budgets_pct.get(ticker, 100.0 / n), 4),
            budget_utilization=round(
                risk_contribs[i] / budgets_pct.get(ticker, 100.0 / n), 4
            ) if budgets_pct.get(ticker, 0) > 0 else 0.0,
        ))

    max_risk = max(p.risk_contribution_pct for p in positions) if positions else 0.0

    return RiskBudgetResult(
        total_capital_krw=total_capital_krw,
        method=method,
        positions=positions,
        portfolio_volatility=round(port_vol, 6),
        max_single_risk_pct=round(max_risk, 4),
        concentration_risk=max_risk > 33.0,
    )


def generate_risk_budget_report(result: RiskBudgetResult) -> str:
    """RiskBudgetResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## 리스크 버짓 할당 리포트",
        "",
        f"- **총 투자 자본**: {result.total_capital_krw:,.0f}원",
        f"- **사이징 방법**: `{result.method}`",
        f"- **포트폴리오 변동성(σ_p)**: {result.portfolio_volatility:.4f} ({result.portfolio_volatility*100:.2f}% 일간)",
        f"- **최대 단일 종목 리스크 기여**: {result.max_single_risk_pct:.1f}%",
    ]
    if result.concentration_risk:
        L.append("- ⚠️ **집중 리스크 경고**: 단일 종목 리스크 기여도 33% 초과")
    L.append("")

    L += [
        "| 종목 | 일변동성 | 목표비중 | 목표금액 | 리스크기여 | 버짓 | 활용률 |",
        "|------|---------|---------|---------|----------|------|--------|",
    ]
    for p in result.positions:
        util_icon = "✅" if 0.8 <= p.budget_utilization <= 1.2 else "⚠️"
        L.append(
            f"| {p.ticker} | {p.volatility:.3f} ({p.volatility*100:.1f}%) "
            f"| {p.target_weight:.3f} ({p.target_weight*100:.1f}%) "
            f"| {p.target_notional_krw:,.0f}원 "
            f"| {p.risk_contribution_pct:.1f}% "
            f"| {p.risk_budget_pct:.1f}% "
            f"| {util_icon} {p.budget_utilization:.2f} |"
        )
    L.append("")

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
