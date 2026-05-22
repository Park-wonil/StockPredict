"""
종합 시장 환경 점수 (0~100) + AI 최종 매수 확인.

이미 캐싱된 시장 데이터를 재사용하므로 추가 API 호출 없음.
AI 확인은 ANTHROPIC_API_KEY 설정 시에만 실행되며,
실제 주문 직전(조건 충족 종목당 1회)에만 호출한다.

점수 구성 (합계 100점):
  VIX 공포지수      25점
  S&P500 방향       20점
  USD/KRW 환율      15점
  외국인 순매수      20점
  수익률 곡선        10점
  뉴스 감성          10점

등급:
  A  70-100  정상 매수 (포지션 100%)
  B  50-69   부분 매수 (포지션 70%)
  C  35-49   소극 매수 (포지션 50%)
  D   0-34   매수 보류
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


# ── 종합 시장 환경 점수 ──────────────────────────────────────────────────────

def compute_environment_score() -> dict[str, Any]:
    """모든 시장 데이터를 통합한 0-100 환경 점수 반환."""
    from src.market.analysis import _fetch_global, _fetch_korean
    from src.market.macro import get_fear_greed, get_yield_curve
    from src.market.news_digest import build_news_digest

    g   = _fetch_global()
    k   = _fetch_korean()
    fg  = get_fear_greed()
    yc  = get_yield_curve()
    nd  = build_news_digest()

    scores: dict[str, float] = {}
    detail: dict[str, str]   = {}

    # ① VIX 공포지수 (max 25점)
    vix = (g.get("vix") or {}).get("price")
    if vix is not None:
        if vix < 15:   pts, note = 25, f"극저({vix:.1f}) — 강한 위험선호"
        elif vix < 20: pts, note = 20, f"낮음({vix:.1f}) — 위험선호"
        elif vix < 25: pts, note = 12, f"보통({vix:.1f}) — 중립"
        elif vix < 30: pts, note =  5, f"상승({vix:.1f}) — 위험회피"
        else:          pts, note =  0, f"고공({vix:.1f}) — 공포 구간"
        scores["vix"], detail["vix"] = pts, note

    # ② S&P500 전일 등락 (max 20점)
    sp_chg = (g.get("sp500") or {}).get("change_pct")
    if sp_chg is not None:
        if sp_chg > 1.0:    pts, note = 20, f"급등({sp_chg:+.2f}%) — 갭업 기대"
        elif sp_chg > 0.3:  pts, note = 15, f"상승({sp_chg:+.2f}%) — 우호"
        elif sp_chg > -0.3: pts, note = 10, f"보합({sp_chg:+.2f}%)"
        elif sp_chg > -1.0: pts, note =  4, f"하락({sp_chg:+.2f}%) — 주의"
        else:               pts, note =  0, f"급락({sp_chg:+.2f}%) — 갭다운 위험"
        scores["sp500"], detail["sp500"] = pts, note

    # ③ USD/KRW 환율 (max 15점)
    krw = (g.get("usd_krw") or {}).get("price")
    if krw:
        if krw < 1300:   pts, note = 15, f"{krw:,.0f}원 — 원화 강세"
        elif krw < 1370: pts, note = 10, f"{krw:,.0f}원 — 보통"
        elif krw < 1420: pts, note =  4, f"{krw:,.0f}원 — 원화 약세"
        else:            pts, note =  0, f"{krw:,.0f}원 — 급약세 위험"
        scores["usd_krw"], detail["usd_krw"] = pts, note

    # ④ 외국인 순매수 (max 20점)
    fn = (k.get("investor_flow") or {}).get("foreign_net_bn")
    if fn is not None:
        if fn > 2000:    pts, note = 20, f"+{fn:,.0f}억 — 강한 유입"
        elif fn > 300:   pts, note = 15, f"+{fn:,.0f}억 — 순매수"
        elif fn > -300:  pts, note = 10, f"{fn:,.0f}억 — 보합"
        elif fn > -2000: pts, note =  4, f"{fn:,.0f}억 — 순매도"
        else:            pts, note =  0, f"{fn:,.0f}억 — 강한 이탈"
        scores["foreign"], detail["foreign"] = pts, note

    # ⑤ 수익률 곡선 10Y-3M 스프레드 (max 10점)
    spread = yc.get("spread_10y_3m")
    if spread is not None:
        if spread > 1.5:    pts, note = 10, f"+{spread:.2f}%p — 정상 가파름"
        elif spread > 0.5:  pts, note =  8, f"+{spread:.2f}%p — 정상"
        elif spread > 0.0:  pts, note =  5, f"+{spread:.2f}%p — 평탄 주의"
        elif spread > -0.5: pts, note =  2, f"{spread:.2f}%p — 역전 시작"
        else:               pts, note =  0, f"{spread:.2f}%p — 역전 (침체 경고)"
        scores["yield_curve"], detail["yield_curve"] = pts, note

    # ⑥ 뉴스 감성 (max 10점)
    news_sent = nd.get("overall_sentiment", "neutral")
    if news_sent == "bull":
        pts, note = 10, f"우호 ({nd.get('bull_count',0)}건)"
    elif news_sent == "neutral":
        pts, note = 6,  "중립"
    else:
        pts, note = 0,  f"비우호 ({nd.get('bear_count',0)}건)"
    scores["news"], detail["news"] = pts, note

    total = sum(scores.values())
    missing = 100 - (25 + 20 + 15 + 20 + 10 + 10)  # = 0 (완전한 경우)
    max_possible = 25 + 20 + 15 + 20 + 10 + 10

    # 데이터 누락 시 최대 점수에서 비율 보정
    available_max = sum({
        "vix": 25, "sp500": 20, "usd_krw": 15,
        "foreign": 20, "yield_curve": 10, "news": 10,
    }[k] for k in scores)
    if available_max > 0 and available_max < max_possible:
        total = int(total * max_possible / available_max)

    if total >= 70:   grade, pos_mult = "A", 1.0
    elif total >= 50: grade, pos_mult = "B", 0.7
    elif total >= 35: grade, pos_mult = "C", 0.5
    else:             grade, pos_mult = "D", 0.0

    ai_summary = nd.get("ai_summary")

    return {
        "score":             total,
        "grade":             grade,
        "position_mult":     pos_mult,
        "tradeable":         total >= 35,
        "scores":            scores,
        "detail":            detail,
        "vix":               vix,
        "sp500_chg":         sp_chg,
        "usd_krw":           krw,
        "foreign_net_bn":    fn,
        "yield_spread":      spread,
        "news_sentiment":    news_sent,
        "news_ai_summary":   ai_summary,
    }


# ── AI 최종 매수 확인 ─────────────────────────────────────────────────────────

_AI_CONFIRM_MODEL = "claude-haiku-4-5-20251001"   # 저비용


def ai_trade_confirm(
    ticker: str,
    name: str,
    gap_pct: float,
    rsi: float,
    volume_ratio: float,
    env: dict[str, Any],
    *,
    signal_score: int = 0,
    ind: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    기술적 조건이 충족된 종목에 대해 AI가 시장 맥락까지 반영하여
    최종 매수 여부를 판단한다.

    반환: {"decision": "BUY_CONFIRM|PASS", "reason": str, "confidence": int}
    """
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        return {"decision": "BUY_CONFIRM", "reason": "AI 확인 비활성 (기본 승인)", "confidence": 50}

    score   = env.get("score", 50)
    grade   = env.get("grade", "?")
    detail  = env.get("detail", {})
    ai_news = env.get("news_ai_summary") or "뉴스 요약 없음"

    detail_lines = "\n".join(f"  - {k}: {v}" for k, v in detail.items())

    # 다중 지표 요약
    ind = ind or {}
    macd_info  = ind.get("macd") or {}
    bb_info    = ind.get("bb") or {}
    srsi_info  = ind.get("stoch_rsi") or {}
    vwrsi_info = ind.get("vwrsi") or {}
    cmf_info   = ind.get("cmf") or {}
    ind_lines = []
    if macd_info.get("bullish_cross"):
        ind_lines.append("MACD 불리시 크로스 — 모멘텀 전환")
    elif macd_info.get("histogram_rising"):
        ind_lines.append("MACD 히스토그램 상승 중 — 모멘텀 회복")
    pct_b = bb_info.get("pct_b")
    if pct_b is not None:
        ind_lines.append(f"볼린저밴드 %B={pct_b:.2f} ({'하단이탈' if bb_info.get('below_lower') else '하단권' if pct_b <= 0.2 else '중립'})")
    sk = srsi_info.get("k")
    if sk is not None:
        ind_lines.append(f"StochRSI K={sk:.0f} ({'과매도' if sk < 20 else '보통'})")
    vw = vwrsi_info.get("vwrsi")
    if vw is not None:
        ind_lines.append(f"VWRSI={vw:.0f} ({'거래량 가중 과매도 ✓' if vwrsi_info.get('confirms_rsi') else '보통'})")
    cmf_val = cmf_info.get("cmf")
    if cmf_val is not None:
        cmf_label = '축적(매수압력)' if cmf_info.get("accumulating") else '분배(매도압력)' if cmf_info.get("distributing") else '중립'
        ind_lines.append(f"CMF={cmf_val:.3f} ({cmf_label})")
    ind_summary = "\n".join(f"  - {l}" for l in ind_lines) or "  - 지표 요약 없음"

    prompt = f"""당신은 퀀트 트레이더입니다. 다음 데이터를 보고 '{name}({ticker})' 시장가 매수 여부를 결정하세요.

## 기술적 신호 (종합점수 {signal_score}/100)
- 갭다운: {gap_pct:+.1f}% (전일比 시초가)
- RSI(14): {rsi:.1f} (30 이하 = 과매도)
- 거래량 비율: {volume_ratio:.2f}x (20일 평균 대비)
{ind_summary}

## 시장 환경 점수: {score}/100 ({grade}등급)
{detail_lines}

## 오늘 뉴스 AI 요약
{ai_news}

---
위 모든 정보를 종합하여 판단하세요.
반드시 아래 JSON 형식으로만 응답하세요 (다른 텍스트 없이):
{{"decision": "BUY_CONFIRM", "reason": "한 문장 이유", "confidence": 75}}

decision은 BUY_CONFIRM 또는 PASS 중 하나.
confidence는 0-100 (확신 정도).
이유는 가장 결정적인 근거 1가지만 한 문장으로."""

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        msg = client.messages.create(
            model=_AI_CONFIRM_MODEL,
            max_tokens=120,
            messages=[{"role": "user", "content": prompt}],
        )
        text = msg.content[0].text.strip()
        # JSON 파싱
        result = json.loads(text)
        if result.get("decision") not in ("BUY_CONFIRM", "PASS"):
            result["decision"] = "BUY_CONFIRM"
        logger.info("[AI확인] %s(%s) → %s (확신:%d%%) %s",
                    name, ticker, result["decision"],
                    result.get("confidence", 0), result.get("reason", ""))
        return result
    except Exception as e:
        logger.warning("[AI확인] 실패 (%s) — 기본 승인", e)
        return {"decision": "BUY_CONFIRM", "reason": f"AI 오류 ({e})", "confidence": 50}
