"""기술적 지표 계산"""
import pandas as pd
import numpy as np
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


def calculate_rsi(closes: pd.Series, period: int = 14) -> float:
    """
    RSI 계산 (Wilder's smoothed moving average 방식)
    closes: 종가 시리즈 (시간순, 오래된 것이 앞)
    """
    if len(closes) < period + 1:
        return float('nan')

    delta = closes.diff().dropna()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)

    # Wilder's smoothing (EMA with alpha = 1/period)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return float(rsi.iloc[-1])


def resample_to_30min(minute_df: pd.DataFrame) -> pd.DataFrame:
    """
    1분봉 DataFrame → 30분봉 리샘플
    minute_df 컬럼: time(HHMMSS str), open, high, low, close, volume
    """
    if minute_df.empty:
        return pd.DataFrame()

    df = minute_df.copy()
    today = datetime.now().strftime('%Y%m%d')
    df['dt'] = pd.to_datetime(today + df['time'].astype(str).str.zfill(6), format='%Y%m%d%H%M%S')
    df = df.set_index('dt').sort_index()

    resampled = df.resample('30min', label='left', closed='left').agg({
        'open': 'first',
        'high': 'max',
        'low': 'min',
        'close': 'last',
        'volume': 'sum',
    }).dropna(subset=['close'])

    return resampled.reset_index()


def build_rsi_series(kis_client, ticker: str, period: int = 14) -> tuple[float, int]:
    """
    종목의 현재 RSI(period) 계산.
    - 오늘 분봉 + 전일 분봉을 합쳐 30분봉 RSI 계산
    - 반환: (rsi_value, bar_count)
    """
    now = datetime.now()

    # 오늘 09:00 ~ 현재 시간 분봉
    end_time = now.strftime('%H%M%S')
    today_bars = kis_client.get_minute_bars(ticker, end_time=end_time)

    # 전일 전체 분봉 (15:30 기준)
    yesterday_bars = kis_client.get_minute_bars(ticker, end_time='153000')

    # 30분봉으로 변환 후 합치기
    def to_30min(df):
        if df.empty:
            return pd.DataFrame()
        return resample_to_30min(df)

    frames = [to_30min(yesterday_bars), to_30min(today_bars)]
    combined = pd.concat([f for f in frames if not f.empty], ignore_index=True)

    if combined.empty or len(combined) < period + 1:
        logger.warning("[%s] RSI 계산 부족 (%d봉)", ticker, len(combined))
        return float('nan'), len(combined)

    rsi = calculate_rsi(combined['close'], period)
    logger.info("[%s] RSI(%d) = %.1f  (봉 수: %d)", ticker, period, rsi, len(combined))
    return rsi, len(combined)
