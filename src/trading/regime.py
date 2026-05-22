"""
시장 레짐(Regime) 감지.

KOSPI 지수 데이터를 이용해 현재 시장이 강세/약세/횡보인지 판단한다.

판단 기준 (3개 중 2개 이상 충족):
  BULL  : 20일 수익률 > +2%  AND  종가 > MA60  AND  MA20 > MA60
  BEAR  : 20일 수익률 < -3%  OR   (종가 < MA60  AND  MA20 < MA60)
  SIDEWAYS: 나머지

데이터 출처: pykrx (KOSPI 지수 = "1001")
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import List, Optional

from src.core.logger import get_logger
from src.trading.models import MarketRegime

_log = get_logger("trading.regime")
_KOSPI_INDEX = "1001"


def detect_regime(as_of: Optional[date] = None) -> MarketRegime:
    """
    현재(또는 as_of 기준) KOSPI 레짐을 감지한다.
    데이터 조회 실패 시 UNKNOWN을 반환하며 거래를 차단하지 않는다.
    """
    as_of = as_of or date.today()
    prices = _fetch_kospi(as_of, lookback=90)

    if len(prices) < 65:
        _log.warning("KOSPI 레짐 감지 실패: 데이터 부족 (%d일)", len(prices))
        return MarketRegime(
            regime="UNKNOWN",
            kospi_change_20d=None,
            kospi_above_ma60=None,
            ma20_above_ma60=None,
            note="KOSPI 데이터 부족",
        )

    current = prices[-1]
    change_20d = (current - prices[-21]) / prices[-21] * 100 if len(prices) >= 21 else None
    ma20 = sum(prices[-20:]) / 20
    ma60 = sum(prices[-60:]) / 60
    above_ma60 = current > ma60
    golden = ma20 > ma60

    bull_signals = sum([
        change_20d is not None and change_20d > 2.0,
        above_ma60,
        golden,
    ])
    bear_signals = sum([
        change_20d is not None and change_20d < -3.0,
        not above_ma60,
        not golden,
    ])

    if bull_signals >= 2:
        regime = "BULL"
    elif bear_signals >= 2:
        regime = "BEAR"
    else:
        regime = "SIDEWAYS"

    note = (
        f"KOSPI {current:,.0f}pt | "
        f"20일수익률 {change_20d:+.1f}% | "
        f"MA20={ma20:,.0f} MA60={ma60:,.0f}"
    )
    _log.info("레짐: %s | %s", regime, note)

    return MarketRegime(
        regime=regime,
        kospi_change_20d=round(change_20d, 2) if change_20d is not None else None,
        kospi_above_ma60=above_ma60,
        ma20_above_ma60=golden,
        note=note,
    )


def _fetch_kospi(as_of: date, lookback: int = 90) -> List[float]:
    """KOSPI 지수 종가 조회. pykrx 실패 시 yfinance(^KS11) 폴백."""
    prices = _fetch_kospi_pykrx(as_of, lookback)
    if prices:
        return prices
    return _fetch_kospi_yfinance(as_of, lookback)


def _fetch_kospi_pykrx(as_of: date, lookback: int) -> List[float]:
    import logging as _logging
    # pykrx 내부 logger가 % 포함 예외 메시지로 Logging error를 발생시키므로 임시 차단
    _pykrx_log = _logging.getLogger("pykrx")
    _prev_level = _pykrx_log.level
    _prev_disable = _logging.root.manager.disable
    _pykrx_log.setLevel(_logging.CRITICAL)
    _logging.disable(_logging.INFO)
    try:
        from pykrx import stock as krx
        start = (as_of - timedelta(days=lookback + 30)).strftime("%Y%m%d")
        end = as_of.strftime("%Y%m%d")
        df = krx.get_index_ohlcv_by_date(start, end, _KOSPI_INDEX)
        if df is None or df.empty:
            return []
        col = next(
            (c for c in ["종가", "Close", "close"] if c in df.columns), None
        )
        if not col:
            return []
        prices = df[col].dropna().tolist()
        return [float(p) for p in prices if p > 0]
    except Exception:
        return []
    finally:
        _logging.disable(_prev_disable)
        _pykrx_log.setLevel(_prev_level)


def _fetch_kospi_yfinance(as_of: date, lookback: int) -> List[float]:
    try:
        import yfinance as yf
        start = (as_of - timedelta(days=lookback + 30)).strftime("%Y-%m-%d")
        end = as_of.strftime("%Y-%m-%d")
        df = yf.download("^KS11", start=start, end=end, progress=False, auto_adjust=True)
        if df is None or df.empty:
            return []
        # MultiIndex 컬럼 평탄화 (yfinance ≥0.2)
        if isinstance(df.columns, __import__("pandas").MultiIndex):
            df.columns = [c[0] for c in df.columns]
        col = "Close" if "Close" in df.columns else df.columns[0]
        prices = df[col].dropna().tolist()
        return [float(p) for p in prices if p > 0]
    except Exception as e:
        _log.warning("yfinance KOSPI(^KS11) 조회 실패: %s", e)
        return []
