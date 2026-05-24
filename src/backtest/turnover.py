"""
포트폴리오 턴오버(Turnover) 분석 및 비용 조정 Sharpe 계산.

턴오버 = 기간 중 변경된 포지션 비중의 합. 높을수록 거래비용 부담 증가.
비용 조정 Sharpe = (연환산 수익률 - 연간 비용) / 변동성.

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 비용 효율성 평가 목적.
  - 종목별 목표비중 시계열 기반. 외부 주입 필요.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class TurnoverSnapshot:
    """단일 기간의 턴오버 스냅샷."""
    period_index: int
    turnover_one_way: float    # 단방향 턴오버 (0~1)
    turnover_two_way: float    # 양방향 턴오버 (단방향 × 2)
    n_positions: int


@dataclass
class TurnoverResult:
    """포트폴리오 턴오버 전체 분석 결과."""
    avg_one_way_turnover: float       # 평균 단방향 턴오버 (기간당)
    avg_two_way_turnover: float       # 평균 양방향 턴오버
    annualized_turnover: float        # 연환산 단방향 턴오버 (rebalance_per_year 기반)
    max_turnover: float               # 최대 단방향 턴오버
    snapshots: list[TurnoverSnapshot]
    rebalance_per_year: int           # 연간 리밸런싱 횟수 (12=월, 52=주, 252=일)
    usage_note: str = (
        "턴오버 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "전략 비용 효율성 평가 목적으로만 사용하세요."
    )


@dataclass
class NetSharpeResult:
    """비용 조정 후 Sharpe Ratio 결과."""
    gross_return_pct: float           # 세전 연환산 수익률 (%)
    total_cost_pct: float             # 연간 총 비용률 (%)
    net_return_pct: float             # 비용 차감 후 수익률 (%)
    volatility_pct: float             # 연환산 변동성 (%)
    gross_sharpe: float               # 세전 Sharpe
    net_sharpe: float                 # 비용 차감 후 Sharpe
    sharpe_degradation: float         # gross - net Sharpe 감소분
    breakeven_alpha_pct: float        # 손익분기 알파 (net 0이 되는 총비용)
    usage_note: str = (
        "비용 조정 Sharpe는 자동매수 신호 생성에 직접 사용하지 마세요. "
        "전략 실현 가능성 평가 목적으로만 활용하세요."
    )


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_turnover(
    weight_series: list[dict[str, float]],
    *,
    rebalance_per_year: int = 252,
) -> TurnoverResult:
    """
    기간별 포트폴리오 비중 시계열에서 턴오버를 계산한다.

    Args:
        weight_series:       기간별 종목 비중 딕셔너리 리스트.
                             각 원소는 {ticker: weight} (합계 ≈ 1.0).
        rebalance_per_year:  연간 리밸런싱 횟수 (기본 252 = 일별).

    Returns:
        TurnoverResult — 턴오버 분석 결과.

    Raises:
        ValueError: weight_series가 비어 있음.
    """
    if not weight_series:
        raise ValueError("weight_series 가 비어 있습니다.")

    snapshots: list[TurnoverSnapshot] = []

    for i in range(1, len(weight_series)):
        prev = weight_series[i - 1]
        curr = weight_series[i]
        all_tickers = set(prev) | set(curr)
        one_way = sum(
            abs(curr.get(t, 0.0) - prev.get(t, 0.0)) for t in all_tickers
        ) / 2.0  # 단방향: 총 변화량의 절반 (매수 = 매도)
        snapshots.append(TurnoverSnapshot(
            period_index=i,
            turnover_one_way=round(one_way, 6),
            turnover_two_way=round(one_way * 2, 6),
            n_positions=len(curr),
        ))

    if not snapshots:
        return TurnoverResult(
            avg_one_way_turnover=0.0, avg_two_way_turnover=0.0,
            annualized_turnover=0.0, max_turnover=0.0,
            snapshots=[], rebalance_per_year=rebalance_per_year,
        )

    avg_1w = sum(s.turnover_one_way for s in snapshots) / len(snapshots)
    avg_2w = avg_1w * 2
    max_to = max(s.turnover_one_way for s in snapshots)
    annual_to = avg_1w * rebalance_per_year

    return TurnoverResult(
        avg_one_way_turnover=round(avg_1w, 6),
        avg_two_way_turnover=round(avg_2w, 6),
        annualized_turnover=round(annual_to, 4),
        max_turnover=round(max_to, 6),
        snapshots=snapshots,
        rebalance_per_year=rebalance_per_year,
    )


def compute_net_sharpe(
    daily_returns: list[float],
    *,
    cost_per_period_pct: float = 0.0,
    risk_free_annual_pct: float = 3.0,
    trading_days: int = 252,
) -> NetSharpeResult:
    """
    비용 차감 후 Sharpe Ratio를 계산한다.

    Args:
        daily_returns:         일별 총 수익률 (소수).
        cost_per_period_pct:   기간당 총 비용률 (%). 일별 기준이면 일 비용.
        risk_free_annual_pct:  연간 무위험 수익률 (%).
        trading_days:          연간 거래일 수.

    Returns:
        NetSharpeResult — 비용 조정 Sharpe.

    Raises:
        ValueError: daily_returns가 2개 미만.
    """
    n = len(daily_returns)
    if n < 2:
        raise ValueError("daily_returns는 최소 2개 이상 필요합니다.")

    mean_r = sum(daily_returns) / n
    var_r = sum((r - mean_r) ** 2 for r in daily_returns) / (n - 1)
    std_r = math.sqrt(max(var_r, 0.0))

    gross_annual_pct = mean_r * trading_days * 100
    vol_annual_pct = std_r * math.sqrt(trading_days) * 100
    total_cost_annual_pct = cost_per_period_pct * trading_days
    net_annual_pct = gross_annual_pct - total_cost_annual_pct

    rf = risk_free_annual_pct

    def _sharpe(ret_pct: float) -> float:
        if vol_annual_pct < 1e-9:
            return 0.0
        return (ret_pct - rf) / vol_annual_pct

    gross_sharpe = _sharpe(gross_annual_pct)
    net_sharpe = _sharpe(net_annual_pct)
    degradation = gross_sharpe - net_sharpe

    return NetSharpeResult(
        gross_return_pct=round(gross_annual_pct, 4),
        total_cost_pct=round(total_cost_annual_pct, 4),
        net_return_pct=round(net_annual_pct, 4),
        volatility_pct=round(vol_annual_pct, 4),
        gross_sharpe=round(gross_sharpe, 4),
        net_sharpe=round(net_sharpe, 4),
        sharpe_degradation=round(degradation, 4),
        breakeven_alpha_pct=round(total_cost_annual_pct, 4),
    )


def generate_turnover_report(turnover: TurnoverResult, net_sharpe: NetSharpeResult | None = None) -> str:
    """턴오버 및 비용 조정 Sharpe 결과를 Markdown으로 반환."""
    L: list[str] = []

    L += [
        "## 포트폴리오 턴오버 분석",
        "",
        "| 지표 | 값 |",
        "|------|-----|",
        f"| 평균 단방향 턴오버 (기간당) | {turnover.avg_one_way_turnover:.2%} |",
        f"| 평균 양방향 턴오버 | {turnover.avg_two_way_turnover:.2%} |",
        f"| 연환산 단방향 턴오버 | {turnover.annualized_turnover:.2f}× |",
        f"| 최대 단방향 턴오버 | {turnover.max_turnover:.2%} |",
        f"| 연간 리밸런싱 횟수 | {turnover.rebalance_per_year:,}회 |",
        "",
    ]

    if net_sharpe is not None:
        L += [
            "## 비용 조정 Sharpe Ratio",
            "",
            "| 지표 | 값 |",
            "|------|-----|",
            f"| 세전 연환산 수익률 | {net_sharpe.gross_return_pct:+.2f}% |",
            f"| 연간 총 비용 | -{net_sharpe.total_cost_pct:.2f}% |",
            f"| **비용 차감 후 수익률** | **{net_sharpe.net_return_pct:+.2f}%** |",
            f"| 연환산 변동성 | {net_sharpe.volatility_pct:.2f}% |",
            f"| 세전 Sharpe | {net_sharpe.gross_sharpe:+.4f} |",
            f"| **비용 차감 후 Sharpe** | **{net_sharpe.net_sharpe:+.4f}** |",
            f"| Sharpe 감소분 | {net_sharpe.sharpe_degradation:.4f} |",
            f"| 손익분기 필요 알파 | {net_sharpe.breakeven_alpha_pct:.2f}% |",
            "",
        ]

    L.append(f"> ⚠️ {turnover.usage_note}")
    L.append("")

    return "\n".join(L)
