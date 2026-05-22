"""기술적 지표 계산"""
import pandas as pd
import numpy as np
import logging
from datetime import date, datetime, timedelta

logger = logging.getLogger(__name__)

_OHLCV_CACHE: dict[tuple[str, int, str], pd.DataFrame] = {}


def _fetch_ohlcv_pykrx(ticker: str, days: int = 60) -> pd.DataFrame:
    """pykrx 일봉 OHLCV — API 키 불필요, 모의/실전 무관."""
    cache_key = (ticker, int(days), date.today().isoformat())
    if cache_key in _OHLCV_CACHE:
        return _OHLCV_CACHE[cache_key].copy()
    try:
        from pykrx import stock as krx
        end = date.today()
        start = end - timedelta(days=days + 30)  # 영업일 여유분
        df = krx.get_market_ohlcv_by_date(
            start.strftime('%Y%m%d'),
            end.strftime('%Y%m%d'),
            ticker,
        )
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.reset_index()
        col_map = {
            '날짜': 'date', '시가': 'open', '고가': 'high',
            '저가': 'low',  '종가': 'close', '거래량': 'volume',
            'Date': 'date', 'Open': 'open', 'High': 'high',
            'Low': 'low',   'Close': 'close', 'Volume': 'volume',
        }
        df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
        for col in ('open', 'high', 'low', 'close', 'volume'):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')
        needed = [c for c in ('date', 'open', 'high', 'low', 'close', 'volume') if c in df.columns]
        normalized = df[needed].dropna().sort_values('date').reset_index(drop=True)
        _OHLCV_CACHE[cache_key] = normalized
        return normalized.copy()
    except Exception as e:
        logger.warning("[%s] pykrx OHLCV 조회 실패: %s", ticker, e)
        return pd.DataFrame()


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


def calculate_atr(highs: pd.Series, lows: pd.Series, closes: pd.Series, period: int = 14) -> float:
    """Average True Range — Wilder's smoothing. 종목별 실제 변동폭."""
    if len(closes) < period + 1:
        return float('nan')
    prev_close = closes.shift(1)
    tr = pd.concat([
        highs - lows,
        (highs - prev_close).abs(),
        (lows - prev_close).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(com=period - 1, min_periods=period).mean()
    return float(atr.iloc[-1])


def build_atr_and_volume(
    kis_client,
    ticker: str,
    atr_period: int = 14,
    vol_period: int = 20,
) -> tuple[float, float]:
    """
    pykrx 일봉으로 ATR과 평균 거래량 계산.
    KIS API(모의투자 404 문제) 대신 pykrx를 사용하여 안정적으로 계산.
    반환: (atr, avg_volume)  — 실패 시 (nan, nan)
    """
    df = _fetch_ohlcv_pykrx(ticker, days=max(atr_period + vol_period + 10, 60))
    return build_atr_and_volume_from_bars(df, ticker, atr_period=atr_period, vol_period=vol_period)


def build_atr_and_volume_from_bars(
    df: pd.DataFrame,
    ticker: str,
    atr_period: int = 14,
    vol_period: int = 20,
) -> tuple[float, float]:
    """Calculate ATR and average volume from already fetched OHLCV bars."""
    if df.empty or len(df) < atr_period + 1:
        logger.warning("[%s] ATR/거래량 일봉 부족 (%d봉)", ticker, len(df))
        return float('nan'), float('nan')

    atr = calculate_atr(df['high'], df['low'], df['close'], atr_period)
    avg_vol = float(df['volume'].tail(vol_period).mean()) if 'volume' in df.columns else float('nan')
    return atr, avg_vol


def build_rsi_series(kis_client, ticker: str, period: int = 14) -> tuple[float, int]:
    """
    pykrx 일봉 종가로 RSI(period) 계산.
    KIS 분봉(모의투자에서 봉 부족) 대신 일봉을 사용하여 안정적으로 계산.
    반환: (rsi_value, bar_count)
    """
    df = _fetch_ohlcv_pykrx(ticker, days=max(period * 3, 60))
    return build_rsi_series_from_bars(df, ticker, period=period)


def build_rsi_series_from_bars(
    df: pd.DataFrame,
    ticker: str,
    period: int = 14,
) -> tuple[float, int]:
    """Calculate RSI from already fetched OHLCV bars."""
    bar_count = len(df)
    if bar_count < period + 1:
        logger.warning("[%s] RSI 계산 부족 (%d봉)", ticker, bar_count)
        return float('nan'), bar_count

    rsi = calculate_rsi(df['close'], period)
    logger.info("[%s] RSI(%d) = %.1f (일봉 %d개)", ticker, period, rsi, bar_count)
    return rsi, bar_count


# ── 전문가급 추가 지표 ────────────────────────────────────────────────────────


def calculate_macd(
    closes: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> dict:
    """MACD (12/26/9). 반환값 모두 None이면 데이터 부족."""
    if len(closes) < slow + signal:
        return {"macd": None, "signal": None, "histogram": None,
                "bullish_cross": False, "histogram_rising": False, "above_zero": False}

    ema_fast = closes.ewm(span=fast, adjust=False).mean()
    ema_slow = closes.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line

    m_last  = float(macd_line.iloc[-1])
    s_last  = float(signal_line.iloc[-1])
    h_last  = float(histogram.iloc[-1])
    h_prev  = float(histogram.iloc[-2]) if len(histogram) >= 2 else h_last
    m_prev  = float(macd_line.iloc[-2])  if len(macd_line) >= 2 else m_last
    s_prev  = float(signal_line.iloc[-2]) if len(signal_line) >= 2 else s_last

    return {
        "macd":             round(m_last, 4),
        "signal":           round(s_last, 4),
        "histogram":        round(h_last, 4),
        "histogram_prev":   round(h_prev, 4),
        "bullish_cross":    m_prev <= s_prev and m_last > s_last,   # MACD가 시그널 상향 돌파
        "histogram_rising": h_last > h_prev,                          # 히스토그램 증가 (모멘텀 전환)
        "above_zero":       m_last > 0,                               # MACD가 0선 위
    }


def calculate_bollinger_bands(
    closes: pd.Series,
    period: int = 20,
    std_mult: float = 2.0,
) -> dict:
    """볼린저 밴드. %B=0이면 하단, 1이면 상단."""
    if len(closes) < period:
        return {"upper": None, "middle": None, "lower": None,
                "pct_b": None, "width_pct": None, "near_lower": False}

    mid  = closes.rolling(period).mean()
    std  = closes.rolling(period).std(ddof=1)
    up   = mid + std_mult * std
    lo   = mid - std_mult * std

    last  = float(closes.iloc[-1])
    u, m, l = float(up.iloc[-1]), float(mid.iloc[-1]), float(lo.iloc[-1])
    bw    = u - l
    pct_b = (last - l) / bw if bw > 0 else 0.5

    return {
        "upper":      round(u, 0),
        "middle":     round(m, 0),
        "lower":      round(l, 0),
        "pct_b":      round(pct_b, 4),       # <0.2 = 하단권 (과매도)
        "width_pct":  round(bw / m * 100, 2) if m > 0 else None,
        "near_lower": pct_b <= 0.20,          # 하단 20% 이내 (갭다운 반전 신뢰도↑)
        "below_lower": last < l,              # 밴드 이탈 (극단적 과매도)
    }


def calculate_moving_averages(closes: pd.Series) -> dict:
    """MA5/20/60/120 및 배열·위치 관계."""
    n = len(closes)
    last = float(closes.iloc[-1]) if n > 0 else None
    ma = {}
    for p in (5, 20, 60, 120):
        ma[f"ma{p}"] = float(closes.tail(p).mean()) if n >= p else None

    ma20, ma60, ma120 = ma["ma20"], ma["ma60"], ma["ma120"]

    return {
        **ma,
        "price_above_ma20":  last is not None and ma20  is not None and last > ma20,
        "price_above_ma60":  last is not None and ma60  is not None and last > ma60,
        "price_above_ma120": last is not None and ma120 is not None and last > ma120,
        "ma20_above_ma60":   ma20  is not None and ma60  is not None and ma20  > ma60,
        "ma60_above_ma120":  ma60  is not None and ma120 is not None and ma60  > ma120,
        # 현재가와 MA60의 괴리율 (음수 = 하락 이탈)
        "pct_from_ma60": (
            round((last - ma60) / ma60 * 100, 2)
            if last is not None and ma60 is not None and ma60 > 0 else None
        ),
    }


def calculate_stoch_rsi(
    closes: pd.Series,
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> dict:
    """Stochastic RSI — RSI보다 민감한 단기 과매도 감지."""
    needed = rsi_period + stoch_period + k_smooth + d_smooth
    if len(closes) < needed:
        return {"k": None, "d": None, "oversold": False, "overbought": False}

    delta    = closes.diff().dropna()
    gain     = delta.clip(lower=0)
    loss     = (-delta).clip(lower=0)
    avg_gain = gain.ewm(com=rsi_period - 1, min_periods=rsi_period).mean()
    avg_loss = loss.ewm(com=rsi_period - 1, min_periods=rsi_period).mean()
    rs       = avg_gain / avg_loss.replace(0, np.nan)
    rsi_s    = (100 - 100 / (1 + rs)).dropna()

    if len(rsi_s) < stoch_period:
        return {"k": None, "d": None, "oversold": False, "overbought": False}

    rsi_min = rsi_s.rolling(stoch_period).min()
    rsi_max = rsi_s.rolling(stoch_period).max()
    rng     = rsi_max - rsi_min
    raw_k   = (100 * (rsi_s - rsi_min) / rng.replace(0, np.nan)).dropna()
    k_line  = raw_k.rolling(k_smooth).mean()
    d_line  = k_line.rolling(d_smooth).mean()

    def _safe(s: pd.Series) -> float | None:
        v = float(s.iloc[-1]) if not s.empty else None
        return None if v is None or np.isnan(v) else round(v, 2)

    k_val = _safe(k_line)
    d_val = _safe(d_line)

    return {
        "k":          k_val,
        "d":          d_val,
        "oversold":   k_val is not None and k_val < 20,
        "overbought": k_val is not None and k_val > 80,
        "bullish_cross": (  # %K가 %D를 상향 돌파 (과매도 탈출 신호)
            k_val is not None and d_val is not None and k_val > d_val
            and len(k_line) >= 2 and len(d_line) >= 2
            and float(k_line.iloc[-2]) <= float(d_line.iloc[-2])
        ),
    }


def calculate_vwrsi(
    closes: pd.Series,
    volume: pd.Series,
    period: int = 14,
) -> dict:
    """
    Volume-Weighted RSI — 거래량 가중 RSI.
    거래량이 많은 날의 가격 변동에 더 큰 가중치를 부여.
    표준 RSI 대비 급등/급락 당일 허위 신호가 적음.
    과매도(vwrsi ≤ 30) + 표준 RSI 과매도 동시 → 강한 반전 신뢰도.
    """
    min_bars = period + 5
    if len(closes) < min_bars or len(volume) < min_bars:
        return {"vwrsi": None, "oversold": False, "confirms_rsi": False}

    delta = closes.diff()
    vol = volume.copy()
    avg_vol = vol.rolling(period).mean()
    vol_weight = (vol / avg_vol.replace(0, np.nan)).fillna(1.0).clip(upper=5.0)

    weighted_delta = delta * vol_weight
    gain = weighted_delta.clip(lower=0)
    loss = (-weighted_delta).clip(lower=0)

    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    vwrsi_series = 100 - (100 / (1 + rs))

    val = float(vwrsi_series.iloc[-1]) if not vwrsi_series.empty else None
    if val is not None and np.isnan(val):
        val = None

    return {
        "vwrsi":       round(val, 2) if val is not None else None,
        "oversold":    val is not None and val <= 30,
        "confirms_rsi": val is not None and val <= 30,  # 표준 RSI와 함께 이중 확인
    }


def calculate_cmf(
    highs: pd.Series,
    lows: pd.Series,
    closes: pd.Series,
    volume: pd.Series,
    period: int = 20,
) -> dict:
    """
    Chaikin Money Flow (CMF) — 매수/매도 압력 측정.
    CMF > 0: 매수 압력 (축적), < 0: 매도 압력 (분배).
    갭다운 후 CMF가 0 이상으로 전환 → 스마트머니 매수 신호.
    범위: [-1, +1]
    """
    if len(closes) < period:
        return {"cmf": None, "accumulating": False}

    clv = ((closes - lows) - (highs - closes)) / (highs - lows).replace(0, np.nan)
    clv = clv.fillna(0.0)
    money_flow_vol = clv * volume
    cmf_series = money_flow_vol.rolling(period).sum() / volume.rolling(period).sum().replace(0, np.nan)

    val = float(cmf_series.iloc[-1]) if not cmf_series.empty else None
    if val is not None and np.isnan(val):
        val = None

    return {
        "cmf":         round(val, 4) if val is not None else None,
        "accumulating": val is not None and val > 0.05,   # 뚜렷한 매수압력
        "distributing": val is not None and val < -0.05,  # 뚜렷한 매도압력
    }


def calculate_volume_trend(volume: pd.Series, period: int = 20) -> dict:
    """거래량 추세 분석."""
    if len(volume) < period:
        return {"avg_20d": None, "ratio_vs_avg": None,
                "trend_5v20": None, "surging": False}

    avg_20   = float(volume.tail(period).mean())
    avg_5    = float(volume.tail(5).mean())
    last_vol = float(volume.iloc[-1])
    ratio    = last_vol / avg_20 if avg_20 > 0 else 1.0
    trend    = avg_5   / avg_20  if avg_20 > 0 else 1.0

    return {
        "avg_20d":     round(avg_20, 0),
        "ratio_vs_avg": round(ratio, 2),   # 오늘 / 20일 평균
        "trend_5v20":  round(trend, 2),    # 최근 5일 / 20일 (1이상=거래량 증가 추세)
        "surging":     ratio >= 2.0,        # 2배 이상 거래량 폭증
    }


def _compute_signal_score(ind: dict) -> int:
    """
    기술적 지표 종합 신호 품질 점수 (0-100).

    갭다운 반전 매수 관점에서 각 지표의 강도를 수치화.
    점수가 높을수록 반전 신뢰도 높음.

    구성:
      RSI 과매도         최대 30점
      MACD 모멘텀        최대 20점
      볼린저밴드         최대 20점
      Stoch RSI          최대 15점
      거래량 급등        최대 15점
      VWRSI 이중확인     보너스 +5점 (RSI 과매도 시에만)
      CMF 축적 신호      보너스 +5점
    """
    score = 0

    # ① RSI (30점)
    rsi = ind.get("rsi")
    rsi_oversold = False
    if rsi is not None and not (isinstance(rsi, float) and np.isnan(rsi)):
        if   rsi <= 15: score += 30; rsi_oversold = True
        elif rsi <= 20: score += 25; rsi_oversold = True
        elif rsi <= 25: score += 18; rsi_oversold = True
        elif rsi <= 30: score += 10; rsi_oversold = True
        elif rsi <= 35: score +=  3

    # ② MACD (20점)
    macd = ind.get("macd") or {}
    if macd.get("bullish_cross"):      score += 20
    elif macd.get("histogram_rising"): score += 10

    # ③ 볼린저밴드 위치 (20점)
    bb = ind.get("bb") or {}
    pct_b = bb.get("pct_b")
    if pct_b is not None:
        if   bb.get("below_lower"):   score += 20
        elif pct_b <= 0.10:           score += 16
        elif pct_b <= 0.20:           score += 12
        elif pct_b <= 0.30:           score +=  6

    # ④ Stochastic RSI (15점)
    srsi = ind.get("stoch_rsi") or {}
    k_val = srsi.get("k")
    if k_val is not None:
        if   k_val <= 5:  score += 15
        elif k_val <= 10: score += 12
        elif k_val <= 20: score +=  8
        elif k_val <= 30: score +=  3
    if srsi.get("bullish_cross") and k_val is not None and k_val < 30:
        score += 5

    # ⑤ 거래량 급등 (15점)
    vol = ind.get("volume") or {}
    vol_ratio = vol.get("ratio_vs_avg") or 1.0
    if   vol_ratio >= 4.0: score += 15
    elif vol_ratio >= 3.0: score += 12
    elif vol_ratio >= 2.0: score +=  8
    elif vol_ratio >= 1.5: score +=  4
    elif vol_ratio >= 1.2: score +=  2

    # ⑥ VWRSI 이중 확인 (보너스 +5점) — RSI 과매도 + 거래량 가중 RSI 동시 과매도
    vwrsi = ind.get("vwrsi") or {}
    if rsi_oversold and vwrsi.get("confirms_rsi"):
        score += 5

    # ⑦ CMF 축적 신호 (보너스 +5점) — 갭다운 중 스마트머니 매수
    cmf = ind.get("cmf") or {}
    if cmf.get("accumulating"):
        score += 5

    return min(100, max(0, score))


def build_signal_indicators(bars: pd.DataFrame, ticker: str = "") -> dict:
    """
    OHLCV 일봉에서 매수 판단에 필요한 모든 기술적 지표를 한 번에 계산.

    반환값:
      ok            bool
      rsi           float
      macd          dict (macd, signal, histogram, bullish_cross, ...)
      bb            dict (upper, middle, lower, pct_b, near_lower, ...)
      ma            dict (ma20/60/120, price_above_ma60, pct_from_ma60, ...)
      stoch_rsi     dict (k, d, oversold, bullish_cross, ...)
      volume        dict (avg_20d, ratio_vs_avg, surging, ...)
      atr           float
      signal_score  int  (0-100 종합 신호 품질)
    """
    if bars.empty or len(bars) < 30:
        return {"ok": False, "reason": f"봉 부족({len(bars)}개)", "signal_score": 0}

    closes = bars["close"]
    result: dict = {"ok": True, "bar_count": len(bars)}

    result["rsi"]       = calculate_rsi(closes, 14)
    result["macd"]      = calculate_macd(closes)
    result["bb"]        = calculate_bollinger_bands(closes)
    result["ma"]        = calculate_moving_averages(closes)
    result["stoch_rsi"] = calculate_stoch_rsi(closes)

    if "volume" in bars.columns:
        result["volume"] = calculate_volume_trend(bars["volume"])
        result["vwrsi"]  = calculate_vwrsi(closes, bars["volume"])
    else:
        result["vwrsi"] = {"vwrsi": None, "oversold": False, "confirms_rsi": False}

    if all(c in bars.columns for c in ("high", "low", "close")):
        result["atr"] = calculate_atr(bars["high"], bars["low"], closes)
        if "volume" in bars.columns:
            result["cmf"] = calculate_cmf(bars["high"], bars["low"], closes, bars["volume"])
    else:
        result["atr"] = float("nan")
        result["cmf"] = {"cmf": None, "accumulating": False, "distributing": False}

    result["signal_score"] = _compute_signal_score(result)

    if ticker:
        logger.debug(
            "[%s] 신호점수=%d | RSI=%.1f | MACD히스토그램=%.4f | %sB=%.2f | StochK=%s",
            ticker,
            result["signal_score"],
            result["rsi"] if not (isinstance(result["rsi"], float) and np.isnan(result["rsi"])) else -1,
            (result["macd"] or {}).get("histogram") or 0,
            "",
            (result["bb"] or {}).get("pct_b") or 0.5,
            (result["stoch_rsi"] or {}).get("k"),
        )

    return result
