"""
경제 뉴스 수집 및 분석.

- RSS 파싱: urllib + xml.etree (의존성 없음)
- 키워드 감성: ANTHROPIC_API_KEY 없어도 동작
- AI 요약:    ANTHROPIC_API_KEY 설정 시 자동 활성화
"""
from __future__ import annotations

import logging
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

_cache: dict = {}
_cache_until: datetime = datetime.min
_NEWS_TTL = timedelta(hours=2)   # 뉴스/요약 캐싱 2시간
_DEFAULT_AI_MODEL = "claude-3-5-haiku-latest"

# ── RSS 피드 목록 ────────────────────────────────────────────────────────────

_FEEDS = [
    ("연합뉴스 경제",   "https://www.yna.co.kr/rss/economy.xml"),
    ("한국경제 증권",   "https://www.hankyung.com/feed/finance"),
    ("연합뉴스 증권",   "https://www.yna.co.kr/rss/stock.xml"),
]

# ── 키워드 감성 사전 ─────────────────────────────────────────────────────────

_BULL_KW = [
    "금리 인하", "기준금리 인하", "경기 회복", "수출 증가", "무역흑자",
    "외국인 순매수", "실적 개선", "영업이익 증가", "코스피 상승",
    "자사주 매입", "배당 확대", "AI 투자", "반도체 호황",
    "소비자심리 개선", "고용 증가", "물가 안정",
]
_BEAR_KW = [
    "금리 인상", "기준금리 인상", "경기 침체", "수출 감소", "무역적자",
    "외국인 순매도", "실적 악화", "영업손실", "코스피 하락",
    "관세", "보호무역", "반도체 불황", "고물가", "인플레이션",
    "실업률 상승", "가계부채", "환율 급등", "원화 약세",
    "신용등급 하락", "파산", "위기", "충격",
]


def _kw_sentiment(text: str) -> str:
    t = text.lower()
    bull = sum(1 for k in _BULL_KW if k in text)
    bear = sum(1 for k in _BEAR_KW if k in text)
    if bear > bull:     return "bear"
    if bull > bear:     return "bull"
    return "neutral"


# ── RSS 파싱 ─────────────────────────────────────────────────────────────────

def _clean(text: str) -> str:
    """HTML 태그·CDATA 제거."""
    text = re.sub(r"<[^>]+>", "", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:200]


def _fetch_feed(name: str, url: str) -> list[dict]:
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 StockPredict/1.0",
            "Accept":     "application/rss+xml, application/xml, text/xml",
        })
        with urllib.request.urlopen(req, timeout=8) as r:
            raw = r.read()
        root = ET.fromstring(raw)
        ns   = {"atom": "http://www.w3.org/2005/Atom"}
        items: list[dict] = []
        for item in (root.findall(".//item") or root.findall(".//atom:entry", ns))[:5]:
            def t(tag: str) -> str:
                el = item.find(tag)
                if el is None:
                    el = item.find(f"atom:{tag}", ns)
                return _clean(el.text if el is not None else "")
            title = t("title")
            if not title:
                continue
            desc = t("description") or t("summary") or t("content")
            items.append({
                "source":    name,
                "title":     title,
                "summary":   desc,
                "sentiment": _kw_sentiment(title + " " + desc),
            })
        return items
    except Exception as e:
        logger.debug("[%s] RSS 조회 실패: %s", name, e)
        return []


def collect_news() -> list[dict]:
    """모든 피드에서 최신 뉴스 수집, 최대 20건."""
    all_items: list[dict] = []
    for name, url in _FEEDS:
        all_items.extend(_fetch_feed(name, url))
        if len(all_items) >= 20:
            break
    return all_items[:20]


# ── AI 요약 (ANTHROPIC_API_KEY 있을 때만) ────────────────────────────────────

def _ai_summary(headlines: list[str]) -> tuple[str | None, str | None, str | None]:
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key or not headlines:
        return None, None, None
    try:
        import anthropic
    except ImportError:
        return None, None, "anthropic 패키지 미설치"

    model = (
        os.getenv("ANTHROPIC_NEWS_MODEL")
        or os.getenv("ANTHROPIC_MODEL")
        or _DEFAULT_AI_MODEL
    )
    try:
        client = anthropic.Anthropic(api_key=api_key)
        prompt = (
            "다음은 오늘 주요 한국 경제 뉴스 헤드라인입니다.\n\n"
            + "\n".join(f"- {_clean(h)}" for h in headlines[:12])
            + "\n\n"
            "한국 주식시장 투자자 관점에서 3-4문장으로 요약해 주세요:\n"
            "① 핵심 이슈 ② 시장에 미치는 영향 ③ 주목할 섹터 또는 종목군\n"
            "제공된 헤드라인에 없는 숫자·사실·종목명은 만들지 마세요.\n"
            "투자 권유나 매수/매도 지시는 하지 마세요."
        )
        msg = client.messages.create(
            model=model,
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        return msg.content[0].text.strip(), model, None
    except Exception as e:
        logger.debug("AI 뉴스 요약 실패: %s", e)
        return None, model, str(e)[:120]


# ── 공개 인터페이스 ──────────────────────────────────────────────────────────

def build_news_digest() -> dict[str, Any]:
    global _cache, _cache_until
    if datetime.now() < _cache_until and _cache:
        return _cache

    news = collect_news()

    bull_count = sum(1 for n in news if n["sentiment"] == "bull")
    bear_count = sum(1 for n in news if n["sentiment"] == "bear")
    total      = len(news)

    # 키워드 기반 전체 감성
    if not total:
        overall_sentiment = "neutral"
    elif bear_count / total >= 0.6:
        overall_sentiment = "bear"
    elif bull_count / total >= 0.6:
        overall_sentiment = "bull"
    else:
        overall_sentiment = "neutral"

    # AI 요약 (API 키 있을 때)
    headlines = [n["title"] for n in news]
    ai_text, ai_model, ai_error = _ai_summary(headlines)

    result: dict[str, Any] = {
        "news":               news,
        "total":              total,
        "bull_count":         bull_count,
        "bear_count":         bear_count,
        "overall_sentiment":  overall_sentiment,
        "ai_summary":         ai_text,
        "ai_available":       bool(os.getenv("ANTHROPIC_API_KEY")),
        "ai_model":           ai_model,
        "ai_error":           ai_error,
        "fetched_at":         datetime.now().strftime("%H:%M:%S"),
    }
    _cache = result
    _cache_until = datetime.now() + _NEWS_TTL
    return result
