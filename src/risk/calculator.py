"""
리스크 계량 지표 계산.

VaR (Value at Risk, 95% 신뢰수준)
CVaR / Expected Shortfall
실현 변동성 (Realized Volatility)
슬리피지 추정
리스크/리워드 비율
"""
from __future__ import annotations

import math
from typing import List, Optional

from src.risk.config import RiskConfig
from src.risk.models import RiskMetrics


def compute_risk_metrics(
    *,
    price_history: Optional[List[float]],
    order_value: float,
    avg_daily_volume: Optional[int],
    avg_daily_volume_krw: Optional[float],
    current_price: float,
    prev_close: Optional[float],
    config: RiskConfig,
) -> RiskMetrics:
    vol_20d = _realized_vol_20d(price_history)
    var_pct, es_pct = _var_cvar(price_history, config.var_confidence)

    var_krw = order_value * var_pct / 100 if var_pct is not None else None

    expected_dd = _expected_drawdown(vol_20d)

    liquidity_ratio = _liquidity_ratio(
        order_value, avg_daily_volume, avg_daily_volume_krw, current_price
    )
    slippage_pct = _slippage_estimate(liquidity_ratio, config)

    price_change_1d = (
        (current_price - prev_close) / prev_close * 100
        if prev_close and prev_close > 0
        else None
    )

    risk_reward = _risk_reward(var_pct, slippage_pct, vol_20d)

    return RiskMetrics(
        volatility_20d=vol_20d,
        var_95_pct=var_pct,
        var_95_krw=var_krw,
        expected_shortfall_pct=es_pct,
        expected_drawdown_pct=expected_dd,
        liquidity_ratio=liquidity_ratio,
        slippage_est_pct=slippage_pct,
        risk_reward_ratio=risk_reward,
        price_change_1d=price_change_1d,
    )


# ── Internal helpers ───────────────────────────────────────────────────────────

def _log_returns(prices: List[float]) -> List[float]:
    returns = []
    for i in range(1, len(prices)):
        if prices[i - 1] > 0 and prices[i] > 0:
            returns.append(math.log(prices[i] / prices[i - 1]))
    return returns


def _realized_vol_20d(price_history: Optional[List[float]]) -> Optional[float]:
    if not price_history or len(price_history) < 5:
        return None
    prices = price_history[-21:]  # 20 returns from 21 prices
    rets = _log_returns(prices)
    if len(rets) < 4:
        return None
    mean = sum(rets) / len(rets)
    variance = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    daily_vol = math.sqrt(variance)
    return round(daily_vol * math.sqrt(252) * 100, 2)  # annualized %


def _var_cvar(
    price_history: Optional[List[float]],
    confidence: float,
) -> tuple[Optional[float], Optional[float]]:
    """Historical simulation VaR and CVaR in percent (positive = loss)."""
    if not price_history or len(price_history) < 30:
        return None, None

    rets = _log_returns(price_history)
    if len(rets) < 20:
        return None, None

    sorted_rets = sorted(rets)
    cutoff_idx = max(0, int((1 - confidence) * len(sorted_rets)) - 1)

    var_return = sorted_rets[cutoff_idx]
    var_pct = -var_return * 100  # positive = loss

    tail_rets = sorted_rets[: cutoff_idx + 1]
    es_pct = -(sum(tail_rets) / len(tail_rets)) * 100 if tail_rets else var_pct

    return round(var_pct, 3), round(es_pct, 3)


def _expected_drawdown(vol_20d: Optional[float]) -> Optional[float]:
    """Simple approximation: E[max drawdown] ≈ σ_annual × √(T/252) for T=20."""
    if vol_20d is None:
        return None
    daily_vol = vol_20d / math.sqrt(252)
    expected_dd = daily_vol * math.sqrt(20)
    return round(expected_dd, 2)


def _liquidity_ratio(
    order_value: float,
    avg_daily_volume: Optional[int],
    avg_daily_volume_krw: Optional[float],
    current_price: float,
) -> Optional[float]:
    """Order value / estimated daily turnover. Lower is better."""
    if avg_daily_volume_krw and avg_daily_volume_krw > 0:
        return round(order_value / avg_daily_volume_krw, 4)
    if avg_daily_volume and avg_daily_volume > 0 and current_price > 0:
        est_turnover = avg_daily_volume * current_price
        return round(order_value / est_turnover, 4)
    return None


def _slippage_estimate(
    liquidity_ratio: Optional[float],
    config: RiskConfig,
) -> float:
    """
    슬리피지 추정 (% 단위).

    유동성 비율에 비례해 추가 슬리피지를 부과한다.
    기본값: base_slippage_pct (0.05%)
    유동성 비율 5% 초과 시: 선형 증가, 최대 0.5% 캡
    """
    base = config.base_slippage_pct
    if liquidity_ratio is None:
        return base

    # 유동성 비율이 max_order_volume_ratio 기준을 초과하는 배수에 따라 증가
    excess = max(0.0, liquidity_ratio - 0.01)
    extra = excess * 2.0  # 1% 초과 → +2% slippage per 1% excess
    slippage = min(base + extra, 0.5)
    return round(slippage, 4)


def _risk_reward(
    var_pct: Optional[float],
    slippage_pct: float,
    vol_20d: Optional[float],
) -> Optional[float]:
    """
    단순 리스크/리워드 비율.

    리스크 = VaR (없으면 연간 변동성의 일간 환산값)
    리워드 = 변동성의 절반 (기대 수익 근사치)
    """
    if vol_20d is None:
        return None

    daily_vol = vol_20d / math.sqrt(252)
    risk = var_pct if var_pct is not None else daily_vol
    reward = daily_vol * 0.5

    total_risk = risk + slippage_pct
    if total_risk <= 0:
        return None

    return round(reward / total_risk, 2)
