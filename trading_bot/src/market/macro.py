"""
거시 경제 지표 수집.

무인증 소스:
  - Alternative.me Fear & Greed Index
  - yfinance 수익률 곡선 (3M / 10Y)

FRED_API_KEY 설정 시 추가:
  - CPI(YoY), 실업률, Fed Funds Rate, Core PCE
"""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

_fg_cache: dict = {}
_fg_cache_until: datetime = datetime.min
_ycurve_cache: dict = {}
_ycurve_cache_until: datetime = datetime.min
_fred_cache: dict = {}
_fred_cache_until: datetime = datetime.min

_FG_TTL    = timedelta(hours=1)
_YCURVE_TTL = timedelta(minutes=30)
_FRED_TTL  = timedelta(hours=6)


# ── Fear & Greed Index (Alternative.me) ─────────────────────────────────────

def get_fear_greed() -> dict:
    global _fg_cache, _fg_cache_until
    if datetime.now() < _fg_cache_until and _fg_cache:
        return _fg_cache
    try:
        req = urllib.request.Request(
            "https://api.alternative.me/fng/?limit=2",
            headers={"User-Agent": "StockPredict/1.0"},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read())["data"]
        today = data[0]
        prev  = data[1] if len(data) > 1 else data[0]
        val   = int(today["value"])
        prev_val = int(prev["value"])
        diff  = val - prev_val

        if val <= 25:   label, sentiment = "극도 공포",  "bear"
        elif val <= 45: label, sentiment = "공포",       "bear"
        elif val <= 55: label, sentiment = "중립",       "neutral"
        elif val <= 75: label, sentiment = "탐욕",       "bull"
        else:           label, sentiment = "극도 탐욕",  "bull"

        result = {
            "value": val, "label": label, "sentiment": sentiment,
            "prev_value": prev_val, "diff": diff,
            "classification": today.get("value_classification", ""),
        }
        _fg_cache = result
        _fg_cache_until = datetime.now() + _FG_TTL
        return result
    except Exception as e:
        logger.debug("Fear & Greed 조회 실패: %s", e)
        return {}


# ── 수익률 곡선 (yfinance) ───────────────────────────────────────────────────

def get_yield_curve() -> dict:
    """3M / 2Y / 10Y 수익률과 10Y-3M 스프레드 계산."""
    global _ycurve_cache, _ycurve_cache_until
    if datetime.now() < _ycurve_cache_until and _ycurve_cache:
        return _ycurve_cache
    try:
        import yfinance as yf
        symbols = {"3m": "^IRX", "10y": "^TNX", "30y": "^TYX"}
        rates: dict[str, float] = {}
        for key, sym in symbols.items():
            try:
                h = yf.Ticker(sym).history(period="5d", auto_adjust=True)
                if not h.empty:
                    rates[key] = round(float(h["Close"].iloc[-1]), 3)
            except Exception:
                pass

        result: dict[str, Any] = {"rates": rates}

        if "3m" in rates and "10y" in rates:
            spread = round(rates["10y"] - rates["3m"], 3)
            result["spread_10y_3m"] = spread
            if spread < -1.0:
                result["curve_status"] = "deeply_inverted"
                result["curve_note"]   = f"심각한 역전({spread:+.2f}%p) — 강한 침체 경고"
                result["curve_sentiment"] = "bear"
            elif spread < 0:
                result["curve_status"] = "inverted"
                result["curve_note"]   = f"역전({spread:+.2f}%p) — 침체 선행 신호"
                result["curve_sentiment"] = "bear"
            elif spread < 0.5:
                result["curve_status"] = "flat"
                result["curve_note"]   = f"평탄({spread:+.2f}%p) — 경기 둔화 주의"
                result["curve_sentiment"] = "neutral"
            elif spread < 1.5:
                result["curve_status"] = "normal"
                result["curve_note"]   = f"정상({spread:+.2f}%p)"
                result["curve_sentiment"] = "neutral"
            else:
                result["curve_status"] = "steep"
                result["curve_note"]   = f"가파름({spread:+.2f}%p) — 경기 확장 신호"
                result["curve_sentiment"] = "bull"

        _ycurve_cache = result
        _ycurve_cache_until = datetime.now() + _YCURVE_TTL
        return result
    except Exception as e:
        logger.debug("수익률 곡선 조회 실패: %s", e)
        return {}


# ── FRED 경제 지표 (API 키 선택) ─────────────────────────────────────────────

_FRED_SERIES = {
    "fedfunds":  ("FEDFUNDS",  "Fed 기준금리",     "%",  "neutral"),
    "cpi_yoy":   ("CPIAUCSL",  "미국 CPI(YoY)",    "%",  None),   # 직접 계산
    "unrate":    ("UNRATE",    "미국 실업률",       "%",  None),
    "pce":       ("PCEPI",     "Core PCE",         "%",  None),
}


def get_fred_indicators() -> dict:
    global _fred_cache, _fred_cache_until
    if datetime.now() < _fred_cache_until and _fred_cache:
        return _fred_cache

    api_key = os.getenv("FRED_API_KEY", "")
    if not api_key:
        return {"available": False, "reason": "FRED_API_KEY 미설정"}

    result: dict[str, Any] = {"available": True, "series": {}}
    base = "https://api.stlouisfed.org/fred/series/observations"

    for key, (series_id, label, unit, _sentiment) in _FRED_SERIES.items():
        try:
            url = (f"{base}?series_id={series_id}&api_key={api_key}"
                   f"&limit=13&sort_order=desc&file_type=json")
            req = urllib.request.Request(url, headers={"User-Agent": "StockPredict/1.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                obs = json.loads(r.read())["observations"]
            # 유효한 값만 추출
            vals = [(o["date"], float(o["value"])) for o in obs if o["value"] != "."]
            if not vals:
                continue
            latest_date, latest_val = vals[0]

            # CPI YoY 계산 (12개월 전과 비교)
            if key == "cpi_yoy" and len(vals) >= 13:
                yoy = (latest_val / vals[12][1] - 1) * 100
                sentiment = "bear" if yoy > 3.5 else "neutral" if yoy > 2.0 else "bull"
                result["series"][key] = {
                    "label": label, "value": round(yoy, 2), "unit": unit,
                    "date": latest_date, "sentiment": sentiment,
                    "note": f"{yoy:.1f}% — {'목표 이상' if yoy > 2.5 else '목표 범위'}",
                }
            else:
                prev_val = vals[1][1] if len(vals) > 1 else latest_val
                chg = latest_val - prev_val
                if key == "fedfunds":
                    sentiment = "bear" if latest_val > 5 else "neutral" if latest_val > 3 else "bull"
                    note = f"{latest_val:.2f}% (전월比 {chg:+.2f}%p)"
                elif key == "unrate":
                    sentiment = "bull" if latest_val < 4.5 else "neutral" if latest_val < 6 else "bear"
                    note = f"{latest_val:.1f}% — {'양호' if latest_val < 5 else '주의'}"
                else:
                    sentiment = "neutral"
                    note = f"{latest_val:.2f}"
                result["series"][key] = {
                    "label": label, "value": round(latest_val, 2), "unit": unit,
                    "date": latest_date, "sentiment": sentiment, "note": note,
                }
        except Exception as e:
            logger.debug("FRED %s 조회 실패: %s", series_id, e)

    _fred_cache = result
    _fred_cache_until = datetime.now() + _FRED_TTL
    return result


def build_macro() -> dict[str, Any]:
    return {
        "fear_greed":   get_fear_greed(),
        "yield_curve":  get_yield_curve(),
        "fred":         get_fred_indicators(),
        "fetched_at":   datetime.now().strftime("%H:%M:%S"),
    }
