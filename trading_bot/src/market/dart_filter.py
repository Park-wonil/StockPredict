"""
DART(전자공시시스템) 기반 펀더멘탈 위험 필터.

갭다운 원인을 분류한다:
  - 일시적 과매도 (반등 가능) → SAFE
  - 주의 공시 (패널티 부여)   → CAUTION
  - 근본적 손상 (매수 차단)   → BLOCK

6시간 캐시로 반복 API 호출을 억제한다.
DART API 키가 없으면 무조건 SAFE 반환 (필터 비활성).

API 문서: https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

DART_API_BASE = "https://opendart.fss.or.kr/api"
_CACHE_TTL = 6 * 3600          # 6시간
_CORP_MAP_TTL = 86400          # 기업코드 맵 갱신 주기 (24시간)

# ── 위험 분류 키워드 ──────────────────────────────────────────────────────────

_BLOCK_PATTERNS = [
    "횡령", "배임", "사기", "분식회계",
    "상장폐지", "관리종목", "투자주의", "투자경고", "투자위험",
    "유상증자",                     # 주식 희석 (갭다운 원인 1순위)
    "제3자 배정", "대규모 유상증자",
    "출자전환", "주권재발행", "무상감자",
    "부도", "파산", "기업회생", "회생절차", "법정관리",
    "영업정지", "인허가 취소", "행정처분",
    "손상차손", "자본잠식", "완전자본잠식",
    "검찰", "수사",
]

_CAUTION_PATTERNS = [
    "영업손실", "순손실", "당기순손실", "영업적자",
    "매출 감소", "실적 악화", "대규모 손실",
    "담보제공", "질권설정", "채무보증",
    "대표이사 변경", "주요주주 변동",
    "소송", "가처분", "가압류",
    "공시의무 위반", "불성실공시",
    "전환사채", "신주인수권부사채",  # 잠재적 희석
]

_POSITIVE_PATTERNS = [
    "흑자전환", "수주", "계약체결", "대형계약",
    "자사주 매입", "자기주식 취득",
    "배당", "실적 개선", "매출 증가",
]


# ── 결과 모델 ─────────────────────────────────────────────────────────────────

@dataclass
class DartRiskResult:
    """단일 종목 DART 위험 분류 결과."""
    ticker: str
    risk_level: str               # 'SAFE' | 'CAUTION' | 'BLOCK'
    block_keywords: list[str] = field(default_factory=list)
    caution_keywords: list[str] = field(default_factory=list)
    positive_keywords: list[str] = field(default_factory=list)
    checked_at: float = field(default_factory=time.time)
    disclosure_count: int = 0
    api_available: bool = True
    corp_code: str = ''
    message: str = ''

    @property
    def is_tradeable(self) -> bool:
        return self.risk_level != 'BLOCK'

    @property
    def signal_penalty(self) -> int:
        """신호 점수에서 차감할 패널티. CAUTION=15, BLOCK=100."""
        return 100 if self.risk_level == 'BLOCK' else (15 if self.risk_level == 'CAUTION' else 0)

    def summary(self) -> str:
        parts = [f"DART={self.risk_level}"]
        if self.block_keywords:
            parts.append(f"BLOCK={self.block_keywords[:2]}")
        if self.caution_keywords:
            parts.append(f"CAUTION={self.caution_keywords[:2]}")
        parts.append(f"공시{self.disclosure_count}건")
        return " | ".join(parts)


# ── 인메모리 캐시 ─────────────────────────────────────────────────────────────

_result_cache: dict[str, DartRiskResult] = {}
_corp_code_map: dict[str, str] = {}          # ticker(6자리) → corp_code


def _cache_fresh(r: DartRiskResult) -> bool:
    return (time.time() - r.checked_at) < _CACHE_TTL


# ── 기업코드 맵 ───────────────────────────────────────────────────────────────

def _get_corp_code_map(api_key: str) -> dict[str, str]:
    """DART 기업코드 ZIP 파일에서 stock_code → corp_code 맵을 구성한다."""
    global _corp_code_map
    if _corp_code_map:
        return _corp_code_map

    cache_file = Path(os.getenv("DART_CORP_CODE_CACHE", "/tmp/dart_corp_code.json"))
    if cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < _CORP_MAP_TTL:
        try:
            _corp_code_map = json.loads(cache_file.read_text())
            logger.debug("DART 기업코드 캐시 복원: %d종목", len(_corp_code_map))
            return _corp_code_map
        except Exception:
            pass

    try:
        url = f"{DART_API_BASE}/corpCode.xml?crtfc_key={api_key}"
        req = urllib.request.Request(url, headers={"User-Agent": "StockPredict/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()

        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            xml = zf.read(zf.namelist()[0]).decode("utf-8", errors="ignore")

        # XML 파싱 (ElementTree 없이 정규식으로)
        pattern = re.compile(
            r"<corp_code>(\d+)</corp_code>.*?<stock_code>(\s*\d+\s*)</stock_code>",
            re.DOTALL,
        )
        m: dict[str, str] = {}
        for corp_code, stock_code in pattern.findall(xml):
            sc = stock_code.strip().zfill(6)
            if sc:
                m[sc] = corp_code.strip()
        _corp_code_map = m

        try:
            cache_file.write_text(json.dumps(_corp_code_map))
        except Exception:
            pass

        logger.info("DART 기업코드 로드: %d종목", len(_corp_code_map))
    except Exception as e:
        logger.warning("DART 기업코드 로드 실패 — 필터 비활성화: %s", e)

    return _corp_code_map


# ── 공시 조회 ─────────────────────────────────────────────────────────────────

def _fetch_disclosures(corp_code: str, api_key: str, days: int) -> list[dict]:
    """DART에서 최근 N일 공시 목록을 가져온다."""
    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=days)
    params = {
        "crtfc_key": api_key,
        "corp_code": corp_code,
        "bgn_de": start_dt.strftime("%Y%m%d"),
        "end_de": end_dt.strftime("%Y%m%d"),
        "page_no": "1",
        "page_count": "40",
    }
    url = f"{DART_API_BASE}/list.json?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "StockPredict/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("status") != "000":
            return []
        return data.get("list", [])
    except Exception as e:
        logger.debug("DART 공시 조회 실패 [%s]: %s", corp_code, e)
        return []


# ── 키워드 분류 ───────────────────────────────────────────────────────────────

def _classify(disclosures: list[dict]) -> tuple[list[str], list[str], list[str]]:
    text = " ".join(d.get("report_nm", "") + " " + d.get("rm", "") for d in disclosures)
    blocks = [kw for kw in _BLOCK_PATTERNS if kw in text]
    cautions = [kw for kw in _CAUTION_PATTERNS if kw in text]
    positives = [kw for kw in _POSITIVE_PATTERNS if kw in text]
    return blocks, cautions, positives


# ── 공개 API ─────────────────────────────────────────────────────────────────

def check_dart_risk(ticker: str, api_key: str = "", days: int = 30) -> DartRiskResult:
    """
    단일 종목의 DART 공시 위험도를 분석한다.

    api_key가 비어 있으면 API 호출 없이 SAFE 반환.
    6시간 캐시로 반복 호출을 억제한다.
    """
    if not api_key:
        return DartRiskResult(
            ticker=ticker, risk_level="SAFE",
            api_available=False,
            message="DART API 키 미설정 — 필터 비활성",
        )

    cached = _result_cache.get(ticker)
    if cached and _cache_fresh(cached):
        return cached

    corp_map = _get_corp_code_map(api_key)
    corp_code = corp_map.get(ticker.zfill(6), "")
    if not corp_code:
        result = DartRiskResult(
            ticker=ticker, risk_level="SAFE",
            corp_code="", api_available=True,
            message="기업코드 미발견 (코스닥 소형주 또는 코드맵 오류)",
        )
        _result_cache[ticker] = result
        return result

    disclosures = _fetch_disclosures(corp_code, api_key, days)
    blocks, cautions, positives = _classify(disclosures)

    if blocks:
        level = "BLOCK"
        msg = f"매수 차단 키워드: {', '.join(blocks[:3])}"
    elif cautions:
        level = "CAUTION"
        msg = f"주의 키워드: {', '.join(cautions[:3])}"
    else:
        level = "SAFE"
        msg = f"위험 공시 없음 (조회 {len(disclosures)}건)"

    result = DartRiskResult(
        ticker=ticker,
        risk_level=level,
        block_keywords=blocks,
        caution_keywords=cautions,
        positive_keywords=positives,
        disclosure_count=len(disclosures),
        api_available=True,
        corp_code=corp_code,
        message=msg,
    )
    _result_cache[ticker] = result
    logger.info("[%s] DART %s | %s", ticker, level, msg)
    return result


def check_dart_risk_batch(
    tickers: list[str], api_key: str = "", days: int = 30
) -> dict[str, DartRiskResult]:
    """여러 종목의 DART 위험도를 순차 조회한다."""
    return {t: check_dart_risk(t, api_key, days) for t in tickers}
