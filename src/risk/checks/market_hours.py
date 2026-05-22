"""
체크 #7: 장초반/장마감 과도한 변동성 회피.

한국 주식 시장 특성:
  - 09:00-09:30: 장 시작 직후 유동성 불안정, 허수 호가 다수
  - 15:15-15:30: 장 마감 직전 포지션 정리 물량 집중
  - 09:00 전 / 15:30 후: 시간외 거래 (정규장 아님)

정규장 외 시간 → BLOCK
장초반/장마감 → WARN
"""
from __future__ import annotations

from datetime import datetime, time

import pytz

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck

_KST = pytz.timezone("Asia/Seoul")

_MARKET_OPEN  = time(9, 0)
_MARKET_CLOSE = time(15, 30)


class MarketHoursCheck(AbstractRiskCheck):
    name = "market_hours"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        cfg = self.config
        now_kst = ctx.timestamp.astimezone(_KST).time()

        details = {
            "current_time_kst": now_kst.strftime("%H:%M:%S"),
            "market_open": _MARKET_OPEN.strftime("%H:%M"),
            "market_close": _MARKET_CLOSE.strftime("%H:%M"),
        }

        # 정규장 외
        if now_kst < _MARKET_OPEN or now_kst >= _MARKET_CLOSE:
            return self._block(
                f"정규장 외 시간: {now_kst.strftime('%H:%M')} "
                f"(정규장: {_MARKET_OPEN.strftime('%H:%M')}~"
                f"{_MARKET_CLOSE.strftime('%H:%M')})",
                details,
            )

        # 장초반 회피 구간 (09:00 ~ 09:00+open_avoid_minutes)
        open_avoid = time(
            cfg.market_open_hour,
            cfg.market_open_minute + cfg.open_avoid_minutes,
        )
        if now_kst < open_avoid:
            return self._warn(
                f"장초반 변동성 구간: {now_kst.strftime('%H:%M')} "
                f"(09:00~{open_avoid.strftime('%H:%M')} 회피 권장)",
                {**details, "avoid_until": open_avoid.strftime("%H:%M")},
            )

        # 장마감 전 회피 구간 (15:30 - close_avoid_minutes ~ 15:30)
        close_avoid_from = time(
            cfg.market_close_hour,
            cfg.market_close_minute - cfg.close_avoid_minutes,
        )
        if now_kst >= close_avoid_from:
            return self._warn(
                f"장마감 전 변동성 구간: {now_kst.strftime('%H:%M')} "
                f"({close_avoid_from.strftime('%H:%M')}~15:30 회피 권장)",
                {**details, "avoid_from": close_avoid_from.strftime("%H:%M")},
            )

        return self._pass(
            f"정규 거래 시간: {now_kst.strftime('%H:%M')}",
            details,
        )
