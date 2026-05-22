"""
글로벌·국내 시장 데이터 수집 및 룰 기반 신호 생성.
AI 없이 정량 임계값만으로 시장 환경을 판단한다.

데이터 소스:
  - yfinance : S&P500, NASDAQ, VIX, USD/KRW, WTI, 미국 10년물
  - pykrx    : KOSPI, KOSDAQ, 외국인/기관 순매수
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)


@contextmanager
def _quiet_pykrx_logging():
    pykrx_log = logging.getLogger("pykrx")
    prev_level = pykrx_log.level
    prev_disable = logging.root.manager.disable
    pykrx_log.setLevel(logging.CRITICAL)
    logging.disable(logging.INFO)
    try:
        yield
    finally:
        logging.disable(prev_disable)
        pykrx_log.setLevel(prev_level)

# ── 캐시 ────────────────────────────────────────────────────────────────────
_global_cache: dict = {}
_global_cache_until: datetime = datetime.min

_kr_cache: dict = {}
_kr_cache_until: datetime = datetime.min

_GLOBAL_TTL = timedelta(minutes=15)  # 글로벌 시장: 15분 캐싱
_KR_TTL     = timedelta(minutes=5)   # 국내 시장: 5분 캐싱


# ── 글로벌 시장 (yfinance) ───────────────────────────────────────────────────

_GLOBAL_SYMBOLS = [
    ("sp500",   "^GSPC",  "S&P 500",       "pt"),
    ("nasdaq",  "^IXIC",  "NASDAQ",         "pt"),
    ("vix",     "^VIX",   "VIX 공포지수",   ""),
    ("usd_krw", "KRW=X",  "USD/KRW",        "원"),
    ("wti",     "CL=F",   "WTI 원유",       "$"),
    ("us10y",   "^TNX",   "미국 10년물",    "%"),
    ("nikkei",  "^N225",  "닛케이 225",     "pt"),
]


def _fetch_global() -> dict:
    global _global_cache, _global_cache_until
    if datetime.now() < _global_cache_until and _global_cache:
        return _global_cache

    try:
        import yfinance as yf
    except ImportError:
        logger.warning("yfinance 미설치 — pip install yfinance")
        return {}

    result: dict = {}
    for key, symbol, label, unit in _GLOBAL_SYMBOLS:
        try:
            hist = yf.Ticker(symbol).history(period="5d", auto_adjust=True)
            if hist.empty or len(hist) < 1:
                continue
            price = float(hist["Close"].iloc[-1])
            prev  = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else price
            chg   = (price - prev) / prev * 100 if prev else 0.0
            result[key] = {
                "label":      label,
                "unit":       unit,
                "price":      round(price, 2),
                "change_pct": round(chg, 2),
            }
        except Exception as e:
            logger.debug("글로벌 시장 조회 실패 [%s]: %s", symbol, e)

    _global_cache = result
    _global_cache_until = datetime.now() + _GLOBAL_TTL
    return result


# ── 국내 시장 (pykrx) ───────────────────────────────────────────────────────

def _fetch_korean() -> dict:
    global _kr_cache, _kr_cache_until
    if datetime.now() < _kr_cache_until and _kr_cache:
        return _kr_cache

    result: dict = {}
    today = date.today()
    s = (today - timedelta(days=10)).strftime("%Y%m%d")
    e = today.strftime("%Y%m%d")

    try:
        from pykrx import stock as krx

        # KOSPI / KOSDAQ 지수
        for code, key, label in [("1001", "kospi", "KOSPI"), ("2001", "kosdaq", "KOSDAQ")]:
            try:
                with _quiet_pykrx_logging():
                    df = krx.get_index_ohlcv_by_date(s, e, code)
                if df is None or df.empty:
                    continue
                close_col = next((c for c in ["종가", "Close"] if c in df.columns), None)
                if close_col is None:
                    continue
                price = float(df[close_col].iloc[-1])
                prev  = float(df[close_col].iloc[-2]) if len(df) >= 2 else price
                chg   = (price - prev) / prev * 100 if prev else 0.0

                # 거래대금 (억원)
                vol_col = next((c for c in ["거래대금", "TradingValue"] if c in df.columns), None)
                vol_bn  = float(df[vol_col].iloc[-1]) / 1e8 if vol_col else None

                result[key] = {
                    "label":      label,
                    "price":      round(price, 2),
                    "change_pct": round(chg, 2),
                    "volume_bn":  round(vol_bn, 0) if vol_bn else None,
                }
            except Exception as inner:
                logger.debug("%s 지수 조회 실패: %s", label, inner)

        # 외국인·기관 순매수 (KOSPI 전체)
        try:
            with _quiet_pykrx_logging():
                net = krx.get_market_net_purchases_of_equities_by_date(s, e, "1001")
            if net is not None and not net.empty:
                row = net.iloc[-1]
                # 컬럼명이 버전마다 다를 수 있어 유연하게 처리
                foreign = _pick(row, ["외국인합계", "외국인", "Foreigner"])
                institution = _pick(row, ["기관합계", "기관", "Institution"])
                result["investor_flow"] = {
                    "foreign_net_bn":     round(foreign / 1e8, 0) if foreign is not None else None,
                    "institution_net_bn": round(institution / 1e8, 0) if institution is not None else None,
                }
        except Exception as e2:
            logger.debug("외국인 순매수 조회 실패: %s", e2)

    except Exception as e:
        logger.debug("pykrx 국내 시장 조회 실패: %s", e)

    _kr_cache = result
    _kr_cache_until = datetime.now() + _KR_TTL
    return result


def _pick(row: Any, candidates: list[str]) -> float | None:
    for col in candidates:
        if col in row.index:
            try:
                return float(row[col])
            except (TypeError, ValueError):
                pass
    return None


# ── 룰 기반 신호 생성 ────────────────────────────────────────────────────────

def _build_signals(g: dict, k: dict) -> list[dict]:
    """정량 임계값만으로 시장 신호 생성 — AI 없음."""
    out: list[dict] = []

    # ① VIX 공포지수
    v = (g.get("vix") or {}).get("price")
    if v is not None:
        if v < 15:
            s, note = "bull",    f"극저({v:.1f}) — 강한 위험선호"
        elif v < 20:
            s, note = "bull",    f"낮음({v:.1f}) — 위험선호 구간"
        elif v < 25:
            s, note = "neutral", f"보통({v:.1f}) — 중립"
        elif v < 30:
            s, note = "bear",    f"상승({v:.1f}) — 위험회피 시작"
        else:
            s, note = "bear",    f"고공({v:.1f}) — 공포 구간, 매매 주의"
        out.append({"key": "vix", "label": "VIX 공포지수",
                    "value": f"{v:.1f}", "note": note, "sentiment": s})

    # ② S&P 500 전일 등락
    sp = g.get("sp500") or {}
    chg = sp.get("change_pct")
    if chg is not None:
        price_str = f"{sp['price']:,.0f}pt"
        if chg > 1.0:
            s, note = "bull",    f"강한 상승({chg:+.2f}%) — 국내 갭업 가능성"
        elif chg > 0.3:
            s, note = "bull",    f"상승({chg:+.2f}%) — 우호적"
        elif chg > -0.3:
            s, note = "neutral", f"보합({chg:+.2f}%)"
        elif chg > -1.0:
            s, note = "bear",    f"하락({chg:+.2f}%) — 주의"
        else:
            s, note = "bear",    f"급락({chg:+.2f}%) — 국내 갭다운 위험"
        out.append({"key": "sp500", "label": "S&P 500",
                    "value": f"{price_str} {chg:+.2f}%", "note": note, "sentiment": s})

    # ③ NASDAQ
    nq = g.get("nasdaq") or {}
    chg_nq = nq.get("change_pct")
    if chg_nq is not None:
        if chg_nq > 0.5:
            s, note = "bull",    f"상승({chg_nq:+.2f}%) — 기술주 강세"
        elif chg_nq > -0.5:
            s, note = "neutral", f"보합({chg_nq:+.2f}%)"
        else:
            s, note = "bear",    f"하락({chg_nq:+.2f}%) — 기술주 약세"
        out.append({"key": "nasdaq", "label": "NASDAQ",
                    "value": f"{nq['price']:,.0f}pt {chg_nq:+.2f}%", "note": note, "sentiment": s})

    # ④ USD/KRW 환율
    fx = g.get("usd_krw") or {}
    krw = fx.get("price")
    if krw:
        fx_chg = fx.get("change_pct", 0)
        if krw < 1300:
            s, note = "bull",    "원화 강세 — 외국인 유입 우호"
        elif krw < 1370:
            s, note = "neutral", f"보통 ({krw:,.0f}원)"
        elif krw < 1420:
            s, note = "bear",    "원화 약세 — 외국인 이탈 가능성"
        else:
            s, note = "bear",    "원화 급약세 — 환율 리스크 高"
        out.append({"key": "usd_krw", "label": "USD/KRW",
                    "value": f"{krw:,.0f}원 ({fx_chg:+.2f}%)", "note": note, "sentiment": s})

    # ⑤ 미국 10년물 금리
    y10 = g.get("us10y") or {}
    y_price = y10.get("price")
    y_chg   = y10.get("change_pct", 0)
    if y_price is not None:
        if y_chg > 0.05:
            s, note = "bear",    f"금리 상승({y_chg:+.2f}%) — 성장주·부채 부담"
        elif y_chg < -0.05:
            s, note = "bull",    f"금리 하락({y_chg:+.2f}%) — 채권 강세, 주식 우호"
        else:
            s, note = "neutral", "금리 안정"
        out.append({"key": "us10y", "label": "미국 10년물",
                    "value": f"{y_price:.2f}%", "note": note, "sentiment": s})

    # ⑥ WTI 원유
    wti = g.get("wti") or {}
    wti_chg = wti.get("change_pct")
    if wti_chg is not None:
        wti_price = wti.get("price", 0)
        if wti_chg > 2.0:
            s, note = "bear",  f"급등({wti_chg:+.2f}%) — 인플레 우려"
        elif wti_chg < -2.0:
            s, note = "bull",  f"급락({wti_chg:+.2f}%) — 경기 우려이나 인플레 완화"
        else:
            s, note = "neutral", f"보합({wti_chg:+.2f}%)"
        out.append({"key": "wti", "label": "WTI 원유",
                    "value": f"${wti_price:.1f} {wti_chg:+.2f}%", "note": note, "sentiment": s})

    # ⑦ 외국인 순매수 (KOSPI)
    flow = k.get("investor_flow") or {}
    fn = flow.get("foreign_net_bn")
    if fn is not None:
        if fn > 2000:
            s, note = "bull",    f"강한 순매수 +{fn:,.0f}억 — 외국인 적극 유입"
        elif fn > 0:
            s, note = "bull",    f"순매수 +{fn:,.0f}억"
        elif fn > -2000:
            s, note = "bear",    f"순매도 {fn:,.0f}억"
        else:
            s, note = "bear",    f"강한 순매도 {fn:,.0f}억 — 외국인 급격 이탈"
        out.append({"key": "foreign", "label": "외국인 순매수(KOSPI)",
                    "value": f"{fn:+,.0f}억", "note": note, "sentiment": s})

    # ⑧ 닛케이 225 (아시아 분위기)
    nk = g.get("nikkei") or {}
    nk_chg = nk.get("change_pct")
    if nk_chg is not None:
        if nk_chg > 0.5:
            s, note = "bull",    f"상승({nk_chg:+.2f}%) — 아시아 우호"
        elif nk_chg > -0.5:
            s, note = "neutral", f"보합({nk_chg:+.2f}%)"
        else:
            s, note = "bear",    f"하락({nk_chg:+.2f}%) — 아시아 약세"
        out.append({"key": "nikkei", "label": "닛케이 225",
                    "value": f"{nk['price']:,.0f}pt {nk_chg:+.2f}%", "note": note, "sentiment": s})

    return out


# ── 종합 판단 ────────────────────────────────────────────────────────────────

_OVERALL_LABELS = {
    "STRONG_BULL": ("🚀", "강한 매수 우호", "#10b981"),
    "BULL":        ("📈", "매수 우호",       "#34d399"),
    "NEUTRAL":     ("➡️", "중립",            "#f59e0b"),
    "BEAR":        ("📉", "매수 비우호",     "#f87171"),
    "STRONG_BEAR": ("⚠️", "강한 위험회피",   "#ef4444"),
    "UNKNOWN":     ("❓", "데이터 부족",     "#6b84a8"),
}


def _overall(signals: list[dict]) -> dict:
    if not signals:
        icon, label, color = _OVERALL_LABELS["UNKNOWN"]
        return {
            "key": "UNKNOWN",
            "icon": icon,
            "label": label,
            "color": color,
            "bull": 0,
            "bear": 0,
            "neutral": 0,
        }
    bull = sum(1 for s in signals if s["sentiment"] == "bull")
    bear = sum(1 for s in signals if s["sentiment"] == "bear")
    ratio = bull / max(bull + bear, 1)
    if ratio >= 0.75:
        key = "STRONG_BULL"
    elif ratio >= 0.55:
        key = "BULL"
    elif ratio <= 0.25:
        key = "STRONG_BEAR"
    elif ratio <= 0.45:
        key = "BEAR"
    else:
        key = "NEUTRAL"
    icon, label, color = _OVERALL_LABELS[key]
    return {"key": key, "icon": icon, "label": label, "color": color,
            "bull": bull, "bear": bear, "neutral": len(signals) - bull - bear}


# ── 공개 인터페이스 ──────────────────────────────────────────────────────────

def build_market_analysis() -> dict[str, Any]:
    g = _fetch_global()
    k = _fetch_korean()
    signals = _build_signals(g, k)
    return {
        "global":     g,
        "korean":     k,
        "signals":    signals,
        "overall":    _overall(signals),
        "fetched_at": datetime.now().strftime("%H:%M:%S"),
    }
