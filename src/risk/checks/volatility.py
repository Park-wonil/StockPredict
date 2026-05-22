"""
체크 #3: Volatility Spike 감지.

당일 가격 변동이 역사적 변동성의 N배를 초과하면 경고/차단.
극단적 변동성 구간에서는 예측 불가능한 슬리피지 발생.
"""
from __future__ import annotations

import math
from typing import List

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class VolatilitySpikeCheck(AbstractRiskCheck):
    name = "volatility_spike"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        prices = ctx.price_history
        prev_close = ctx.prev_close

        if not prices or len(prices) < 21:
            return self._no_data("price_history(최소 21일 필요)")

        if prev_close is None or prev_close <= 0:
            return self._no_data("prev_close")

        current_price = ctx.request.price

        # 당일 등락률
        day_change_pct = abs((current_price - prev_close) / prev_close * 100)

        # 20일 일간 변동성 (표준편차)
        hist_vol_20d = _realized_vol(prices[-21:])  # 20개 수익률

        if hist_vol_20d is None or hist_vol_20d <= 0:
            return self._warn(
                "변동성 계산 불가 — 데이터 불충분",
                {"available_days": len(prices)},
            )

        # 연율화 → 일간 변환
        daily_vol_pct = hist_vol_20d / math.sqrt(252)
        spike_ratio = day_change_pct / daily_vol_pct if daily_vol_pct > 0 else 0

        cfg = self.config
        details = {
            "day_change_pct": round(day_change_pct, 2),
            "daily_vol_pct": round(daily_vol_pct, 2),
            "hist_vol_20d_annualized": round(hist_vol_20d, 2),
            "spike_ratio": round(spike_ratio, 2),
            "block_threshold": cfg.volatility_spike_block_multiplier,
            "warn_threshold": cfg.volatility_spike_multiplier,
        }

        if spike_ratio >= cfg.volatility_spike_block_multiplier:
            return self._block(
                f"변동성 스파이크 차단: 당일 변동 {day_change_pct:.1f}% = "
                f"일간 변동성의 {spike_ratio:.1f}배 "
                f"(차단 기준: {cfg.volatility_spike_block_multiplier}배)",
                details,
            )

        if spike_ratio >= cfg.volatility_spike_multiplier:
            return self._warn(
                f"변동성 스파이크 경고: 당일 변동 {day_change_pct:.1f}% = "
                f"일간 변동성의 {spike_ratio:.1f}배",
                details,
            )

        return self._pass(
            f"변동성 정상: spike_ratio={spike_ratio:.1f}배",
            details,
        )


def _realized_vol(prices: List[float]) -> float | None:
    """로그 수익률 기반 연율화 변동성 (%)."""
    if len(prices) < 2:
        return None
    returns = []
    for i in range(1, len(prices)):
        if prices[i - 1] > 0 and prices[i] > 0:
            returns.append(math.log(prices[i] / prices[i - 1]))
    if len(returns) < 2:
        return None
    n = len(returns)
    mean = sum(returns) / n
    variance = sum((r - mean) ** 2 for r in returns) / (n - 1)
    return math.sqrt(variance * 252) * 100  # 연율화, %
