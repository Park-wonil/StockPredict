"""
KRX 거래비용 모델: 수수료 + 증권거래세 + 시장충격.

설계 원칙:
  - 자동매수 실행 로직과 무관하며, 백테스트 비용 추정 목적으로만 사용.
  - 시장충격: Almgren-Chriss 단순화 (선형 참여율 모델).
  - 세율: 2024년 기준 (KOSPI/KOSDAQ 동일, 매도에만 증권거래세 적용).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


# ── KRX 비용 상수 (2024년 기준) ─────────────────────────────────────────────────

KRX_BUY_COMMISSION: float = 0.00015    # 매수 수수료 0.015% (증권사 기준)
KRX_SELL_COMMISSION: float = 0.00015   # 매도 수수료 0.015%
KRX_STT_KOSPI: float = 0.0020          # 증권거래세 0.20% (KOSPI, 매도에만 부과)
KRX_STT_KOSDAQ: float = 0.0020         # 증권거래세 0.20% (KOSDAQ, 매도에만 부과)
KRX_ROUND_TRIP_RATE: float = (          # 시장충격 제외 왕복 비용률
    KRX_BUY_COMMISSION + KRX_SELL_COMMISSION + KRX_STT_KOSPI
)


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TradeCost:
    """단일 거래의 비용 구성 분석."""
    buy_commission_krw: float    # 매수 수수료 (원)
    sell_commission_krw: float   # 매도 수수료 (원)
    stt_krw: float               # 증권거래세 (원, 매도 기준)
    market_impact_krw: float     # 시장충격 비용 추정 (원)
    total_cost_krw: float        # 합계 (원)
    cost_rate_pct: float         # 매수 규모 대비 비용률 (%)
    net_pnl_krw: float           # 비용 차감 후 순 손익 (원)


@dataclass(frozen=True)
class AnnualCostEstimate:
    """연간 거래비용 드래그 추정."""
    round_trip_cost_rate_pct: float   # 왕복 비용률 (시장충격 포함, %)
    annual_cost_drag_pct: float       # 연간 비용 드래그 (%)
    breakeven_alpha_pct: float        # 비용 회수를 위한 최소 연간 알파 (%)
    trades_per_year: float            # 가정 거래 횟수/년
    avg_trade_notional_krw: float     # 가정 거래 규모 (원)


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_trade_cost(
    entry_price: float,
    exit_price: float,
    quantity: int,
    *,
    gross_pnl_krw: float | None = None,
    daily_volume_shares: float | None = None,
    impact_coefficient: float = 0.1,
    market: str = "KOSPI",
) -> TradeCost:
    """
    KRX 단일 거래의 총 비용을 계산한다.

    Args:
        entry_price:         매수 체결가 (원/주).
        exit_price:          매도 체결가 (원/주).
        quantity:            거래 수량 (주). 0이면 비용 0.
        gross_pnl_krw:       비용 차감 전 총손익 (원).
                             None 이면 (exit - entry) × quantity 로 계산.
        daily_volume_shares: 당일 종목 거래량 (주). None → 시장충격 0.
        impact_coefficient:  시장충격 계수 λ (선형 참여율 모델).
                             participation_rate = quantity / daily_volume,
                             impact_bps = λ × sqrt(participation_rate).
        market:              "KOSPI" | "KOSDAQ" (증권거래세율 결정).

    Returns:
        TradeCost — 비용 구성 및 순손익.
    """
    if quantity == 0 or entry_price <= 0:
        return TradeCost(
            buy_commission_krw=0.0,
            sell_commission_krw=0.0,
            stt_krw=0.0,
            market_impact_krw=0.0,
            total_cost_krw=0.0,
            cost_rate_pct=0.0,
            net_pnl_krw=gross_pnl_krw or 0.0,
        )

    buy_notional = entry_price * quantity
    sell_notional = exit_price * quantity

    buy_comm = buy_notional * KRX_BUY_COMMISSION
    sell_comm = sell_notional * KRX_SELL_COMMISSION

    stt_rate = KRX_STT_KOSDAQ if market.upper() == "KOSDAQ" else KRX_STT_KOSPI
    stt = sell_notional * stt_rate

    # Almgren-Chriss 단순화: impact_bps = λ × sqrt(participation_rate)
    impact = 0.0
    if daily_volume_shares and daily_volume_shares > 0:
        participation = quantity / daily_volume_shares
        impact_bps = impact_coefficient * math.sqrt(max(participation, 0.0))
        impact = (buy_notional + sell_notional) * impact_bps / 10_000.0

    total_cost = buy_comm + sell_comm + stt + impact

    if gross_pnl_krw is None:
        gross_pnl_krw = (exit_price - entry_price) * quantity

    cost_rate = total_cost / buy_notional * 100.0 if buy_notional > 0 else 0.0

    return TradeCost(
        buy_commission_krw=round(buy_comm, 2),
        sell_commission_krw=round(sell_comm, 2),
        stt_krw=round(stt, 2),
        market_impact_krw=round(impact, 2),
        total_cost_krw=round(total_cost, 2),
        cost_rate_pct=round(cost_rate, 6),
        net_pnl_krw=round(gross_pnl_krw - total_cost, 2),
    )


def estimate_annual_cost_drag(
    avg_trade_notional_krw: float,
    trades_per_year: float,
    *,
    avg_daily_volume_shares: float | None = None,
    avg_shares_per_trade: float = 100.0,
    impact_coefficient: float = 0.1,
    market: str = "KOSPI",
) -> AnnualCostEstimate:
    """
    연간 거래비용 드래그를 추정한다.

    Args:
        avg_trade_notional_krw: 거래당 평균 매수 규모 (원).
        trades_per_year:        연간 거래 횟수.
        avg_daily_volume_shares: 종목 평균 일 거래량 (주). None → 시장충격 0.
        avg_shares_per_trade:   거래당 평균 수량 (주).
        impact_coefficient:     시장충격 계수.
        market:                 거래 시장.

    Returns:
        AnnualCostEstimate — 연간 비용 추정.
    """
    avg_price = avg_trade_notional_krw / max(avg_shares_per_trade, 1.0)
    qty = max(1, int(avg_shares_per_trade))

    sample = compute_trade_cost(
        entry_price=avg_price,
        exit_price=avg_price,  # 중립 거래 (수익 0 기준)
        quantity=qty,
        daily_volume_shares=avg_daily_volume_shares,
        impact_coefficient=impact_coefficient,
        market=market,
    )

    round_trip_rate = sample.cost_rate_pct
    annual_drag = round_trip_rate * trades_per_year

    return AnnualCostEstimate(
        round_trip_cost_rate_pct=round(round_trip_rate, 6),
        annual_cost_drag_pct=round(annual_drag, 4),
        breakeven_alpha_pct=round(annual_drag, 4),
        trades_per_year=trades_per_year,
        avg_trade_notional_krw=avg_trade_notional_krw,
    )


def apply_costs_to_backtest(
    trades: list[Any],
    *,
    daily_volumes: dict[str, float] | None = None,
    impact_coefficient: float = 0.1,
    market: str = "KOSPI",
) -> list[float]:
    """
    백테스트 Trade 목록에 KRX 거래비용을 적용해 순손익 목록을 반환한다.

    Args:
        trades:           Trade 목록 (src.backtest.models.Trade).
        daily_volumes:    ticker → 일 평균 거래량(주). None → 시장충격 0.
        impact_coefficient: 시장충격 계수.
        market:           거래 시장.

    Returns:
        [net_pnl_krw, ...] — trades와 동일 순서.
        자동매수 실행에 연결하지 말 것.
    """
    results: list[float] = []
    for t in trades:
        vol = daily_volumes.get(t.ticker) if daily_volumes else None
        cost_result = compute_trade_cost(
            entry_price=t.entry_price,
            exit_price=t.exit_price,
            quantity=t.quantity,
            daily_volume_shares=vol,
            impact_coefficient=impact_coefficient,
            market=market,
        )
        results.append(cost_result.net_pnl_krw)
    return results


def cost_adjusted_return_pct(
    trades: list[Any],
    initial_capital: float,
    *,
    daily_volumes: dict[str, float] | None = None,
    impact_coefficient: float = 0.1,
    market: str = "KOSPI",
) -> float:
    """비용 차감 후 총 수익률 (%)."""
    net_pnls = apply_costs_to_backtest(
        trades,
        daily_volumes=daily_volumes,
        impact_coefficient=impact_coefficient,
        market=market,
    )
    total_net = sum(net_pnls)
    if initial_capital <= 0:
        return 0.0
    return round(total_net / initial_capital * 100.0, 4)
