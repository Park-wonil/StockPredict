"""
전략 인터페이스 + 갭다운-RSI 전략 구현 (퀀트 등급).

백테스트용 일봉 기반 근사:
  - 진입가: 당일 시가(open) + 슬리피지
  - 익절: 당일 고가(high) ≥ 진입가 × (1 + take_profit_pct/100)
  - 손절: 당일 저가(low)  ≤ 진입가 × (1 - stop_loss_pct/100)
  - EOD:  둘 다 미도달 시 당일 종가(close)

RSI는 당일 종가를 쓰지 않고 전일까지의 종가만 사용한다.
실제 봇은 장중 KIS API로 분봉을 보지만, 백테스트에서는
일봉의 high/low로 당일 익절/손절 여부를 판정한다.
익절과 손절이 같은 날 모두 발생하면 보수적으로 손절 처리.

GapDownRSIQuantStrategy: ATR 기반 손절·익절 + MACD/BB 다중 지표 필터.
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from datetime import date
from typing import Dict, List, Optional, Tuple

import pandas as pd


class AbstractStrategy(ABC):
    name: str = "abstract"

    @abstractmethod
    def generate_signals(
        self,
        ticker: str,
        ohlcv: pd.DataFrame,
        as_of: date,
    ) -> Optional[str]:
        """당일 매수 신호 반환. "BUY" 또는 None."""

    @abstractmethod
    def exit_price(
        self,
        entry_price: float,
        ohlcv_day: pd.Series,
    ) -> Tuple[float, str]:
        """당일 청산가와 사유 반환. (price, reason)"""


class GapDownRSIStrategy(AbstractStrategy):
    """
    갭다운(-gap_threshold_pct%) + RSI(rsi_period) ≤ rsi_buy_threshold → 매수
    익절: +take_profit_pct%
    손절: -stop_loss_pct%
    """
    name = "gapdown_rsi"

    def __init__(
        self,
        gap_threshold_pct: float = -2.0,
        rsi_period: int = 14,
        rsi_buy_threshold: float = 30.0,
        take_profit_pct: float = 3.0,
        stop_loss_pct: float = 2.0,
    ) -> None:
        self.gap_threshold_pct = gap_threshold_pct
        self.rsi_period = rsi_period
        self.rsi_buy_threshold = rsi_buy_threshold
        self.take_profit_pct = take_profit_pct
        self.stop_loss_pct = stop_loss_pct

    def generate_signals(
        self,
        ticker: str,
        ohlcv: pd.DataFrame,
        as_of: date,
    ) -> Optional[str]:
        """as_of 당일 데이터까지 포함된 ohlcv에서 당일 신호 생성."""
        today_mask = ohlcv["date"] == as_of
        if not today_mask.any():
            return None

        today = ohlcv[today_mask].iloc[0]

        # 전일 종가 (갭 계산)
        prev_rows = ohlcv[ohlcv["date"] < as_of]
        if prev_rows.empty:
            return None
        prev_close = prev_rows.iloc[-1]["close"]

        if prev_close <= 0 or today["open"] <= 0:
            return None

        gap_pct = (today["open"] - prev_close) / prev_close * 100
        if gap_pct > self.gap_threshold_pct:
            return None

        # 갭은 당일 시가에서 관측 가능하지만, 당일 종가는 장 마감 전 알 수 없다.
        # 그래서 RSI는 반드시 전일 종가까지만 사용한다.
        rsi = self._rsi(ohlcv, as_of, include_today=False)
        if rsi is None or math.isnan(rsi):
            return None

        if rsi <= self.rsi_buy_threshold:
            return "BUY"
        return None

    def exit_price(
        self,
        entry_price: float,
        ohlcv_day: pd.Series,
    ) -> Tuple[float, str]:
        tp = entry_price * (1 + self.take_profit_pct / 100)
        sl = entry_price * (1 - self.stop_loss_pct / 100)

        high = ohlcv_day["high"]
        low = ohlcv_day["low"]
        close = ohlcv_day["close"]

        hit_tp = high >= tp
        hit_sl = low <= sl

        # 같은 날 둘 다 발생 → 보수적으로 손절
        if hit_sl:
            return sl, "stop_loss"
        if hit_tp:
            return tp, "take_profit"
        return close, "eod"

    def _rsi(
        self,
        ohlcv: pd.DataFrame,
        as_of: date,
        *,
        include_today: bool = False,
    ) -> Optional[float]:
        mask = ohlcv["date"] <= as_of if include_today else ohlcv["date"] < as_of
        closes = ohlcv[mask]["close"]
        needed = self.rsi_period + 1
        if len(closes) < needed:
            return None

        closes = closes.iloc[-(self.rsi_period * 3):].reset_index(drop=True)
        delta = closes.diff().dropna()
        gain = delta.clip(lower=0)
        loss = (-delta).clip(lower=0)

        avg_gain = gain.ewm(com=self.rsi_period - 1, min_periods=self.rsi_period).mean()
        avg_loss = loss.ewm(com=self.rsi_period - 1, min_periods=self.rsi_period).mean()

        rs = avg_gain / avg_loss.replace(0, float("nan"))
        rsi_series = 100 - (100 / (1 + rs))
        if rsi_series.empty:
            return None
        val = rsi_series.iloc[-1]
        return float(val) if not math.isnan(val) else None


class GapDownRSIQuantStrategy(GapDownRSIStrategy):
    """
    퀀트 등급 갭다운 전략 — ATR 기반 손절·익절 + 다중 지표 필터.

    추가 입장 조건:
      - MACD 히스토그램 상승 (모멘텀 전환)
      - 볼린저밴드 하단 20% 이내 (pct_b ≤ 0.20) 또는 이탈
      - 거래량 ≥ 20일 평균 × min_volume_ratio

    ATR 기반 청산:
      - TP1: entry + atr × atr_tp1_mult (50% 청산 시뮬레이션)
      - TP2: entry + atr × atr_tp2_mult (나머지 청산)
      - SL:  entry - atr × atr_stop_mult

    NOTE: 일봉 근사라 트레일링 스탑·시간 스탑은 재현 불가. TP1 이후
          잔여 포지션은 TP2 또는 손절로 당일 종가 기준 처리한다.
    """
    name = "gapdown_rsi_quant"

    def __init__(
        self,
        gap_threshold_pct: float = -2.0,
        rsi_period: int = 14,
        rsi_buy_threshold: float = 30.0,
        take_profit_pct: float = 3.0,
        stop_loss_pct: float = 2.0,
        atr_period: int = 14,
        atr_stop_mult: float = 1.5,
        atr_tp1_mult: float = 1.5,
        atr_tp2_mult: float = 3.0,
        min_volume_ratio: float = 1.2,
        require_macd: bool = True,
        require_bb: bool = True,
    ) -> None:
        super().__init__(gap_threshold_pct, rsi_period, rsi_buy_threshold,
                         take_profit_pct, stop_loss_pct)
        self.atr_period = atr_period
        self.atr_stop_mult = atr_stop_mult
        self.atr_tp1_mult = atr_tp1_mult
        self.atr_tp2_mult = atr_tp2_mult
        self.min_volume_ratio = min_volume_ratio
        self.require_macd = require_macd
        self.require_bb = require_bb

    def generate_signals(
        self,
        ticker: str,
        ohlcv: pd.DataFrame,
        as_of: date,
    ) -> Optional[str]:
        # 부모 클래스의 갭다운 + RSI 조건 확인
        base = super().generate_signals(ticker, ohlcv, as_of)
        if base is None:
            return None

        hist = ohlcv[ohlcv["date"] < as_of]
        if len(hist) < 30:
            return base  # 데이터 부족 → 기본 신호 유지

        closes = hist["close"]

        # 거래량 필터
        if "volume" in ohlcv.columns:
            today_mask = ohlcv["date"] == as_of
            today_vol = float(ohlcv[today_mask]["volume"].iloc[0]) if today_mask.any() else 0
            avg_vol = float(hist["volume"].tail(20).mean()) if len(hist) >= 20 else 0
            if avg_vol > 0 and today_vol / avg_vol < self.min_volume_ratio:
                return None

        # MACD 히스토그램 상승 (모멘텀 전환 신호)
        if self.require_macd and len(closes) >= 35:
            ema12 = closes.ewm(span=12, adjust=False).mean()
            ema26 = closes.ewm(span=26, adjust=False).mean()
            macd_line = ema12 - ema26
            signal_line = macd_line.ewm(span=9, adjust=False).mean()
            histogram = macd_line - signal_line
            if len(histogram) >= 2:
                if histogram.iloc[-1] <= histogram.iloc[-2]:
                    return None  # 히스토그램 감소 → 모멘텀 약화

        # 볼린저밴드 하단 20% 이내
        if self.require_bb and len(closes) >= 20:
            mid = closes.rolling(20).mean()
            std = closes.rolling(20).std(ddof=1)
            lo = mid - 2 * std
            up = mid + 2 * std
            last = float(closes.iloc[-1])
            lo_v = float(lo.iloc[-1])
            up_v = float(up.iloc[-1])
            bw = up_v - lo_v
            pct_b = (last - lo_v) / bw if bw > 0 else 0.5
            if pct_b > 0.20:  # 밴드 하단 20% 초과 → 필터링
                return None

        return "BUY"

    def exit_price(
        self,
        entry_price: float,
        ohlcv_day: pd.Series,
    ) -> Tuple[float, str]:
        # ATR 기반 손절·익절 적용 (미리 계산된 atr 필드 우선, 없으면 고정 비율)
        atr = ohlcv_day.get("_atr") if hasattr(ohlcv_day, "get") else None

        if atr and not math.isnan(atr) and atr > 0:
            tp1 = entry_price + atr * self.atr_tp1_mult
            tp2 = entry_price + atr * self.atr_tp2_mult
            sl = entry_price - atr * self.atr_stop_mult
        else:
            tp1 = entry_price * (1 + self.take_profit_pct / 100)
            tp2 = entry_price * (1 + self.take_profit_pct * 2 / 100)
            sl = entry_price * (1 - self.stop_loss_pct / 100)

        high = ohlcv_day["high"]
        low = ohlcv_day["low"]
        close = ohlcv_day["close"]

        if low <= sl:
            return sl, "stop_loss"
        if high >= tp2:
            # TP1 + TP2 둘 다 도달 (트랜치 청산 → 일봉 근사는 TP2로 퉁침)
            return tp2, "take_profit"
        if high >= tp1:
            # 1차 익절 후 당일 종가 기준 잔여 청산
            return float((tp1 + close) / 2), "tp1_partial"
        return close, "eod"
