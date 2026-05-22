"""
섹터 로테이션 감지.

WICS 섹터별 20일/5일 모멘텀을 비교해 자금 유입·유출 섹터를 식별한다.
pykrx의 업종별 시가총액 데이터를 활용하며 실패 시 빈 결과를 반환한다.

결과 구조:
  {
    "rotating_in":  [{"sector": "반도체", "momentum_20d": 8.2, "momentum_5d": 3.1}, ...],
    "rotating_out": [{"sector": "건설",   "momentum_20d": -5.1, "momentum_5d": -2.3}, ...],
    "neutral":      [...],
    "as_of":        "2026-05-23",
    "cached":       False,
  }

섹터 모멘텀 = 20일 수익률 - 5일 수익률 (음수면 최근 가속 약화, 양수면 가속 강화)
rotating_in  : 20일 수익률 > +2% AND (20d > 5d or 5d > 0)
rotating_out : 20일 수익률 < -2% OR (5d < -1.5%)
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

# WICS 대분류 섹터 코드 → KRX 업종 인덱스 코드 (pykrx)
# pykrx 인덱스 코드: KRX 업종지수 (WICS 아님, KRX 산업분류)
_KRX_SECTOR_INDICES: dict[str, str] = {
    "반도체":    "1028",
    "IT하드웨어": "1035",
    "디스플레이": "1030",
    "자동차":    "1017",
    "화학":      "1011",
    "철강/금속": "1010",
    "금융":      "1021",
    "에너지":    "1002",
    "건강관리":  "1006",
    "건설":      "1018",
    "유통":      "1019",
    "음식료":    "1004",
    "통신":      "1020",
}

_MOMENTUM_IN_THRESHOLD_20D  = 2.0    # 20일 수익률 +2% 이상이면 유입 후보
_MOMENTUM_OUT_THRESHOLD_20D = -2.0   # 20일 수익률 -2% 이하면 유출 후보
_MOMENTUM_OUT_THRESHOLD_5D  = -1.5   # 최근 5일 -1.5% 이하면 유출 강화


def detect_sector_rotation(*, as_of: date | None = None) -> dict[str, Any]:
    """섹터 로테이션 신호를 감지해 반환한다."""
    today = as_of or date.today()
    result: dict[str, Any] = {
        "rotating_in": [],
        "rotating_out": [],
        "neutral": [],
        "as_of": today.isoformat(),
        "cached": False,
        "error": None,
    }

    try:
        sector_perf = _fetch_sector_performance(today)
    except Exception as exc:
        logger.warning("섹터 로테이션 데이터 조회 실패: %s", exc)
        result["error"] = str(exc)
        return result

    for sector, perf in sector_perf.items():
        ret_20d = perf.get("return_20d", 0.0)
        ret_5d  = perf.get("return_5d",  0.0)
        momentum = ret_20d - ret_5d  # 양수 = 최근 모멘텀 가속

        entry = {
            "sector":       sector,
            "return_20d":   round(ret_20d, 2),
            "return_5d":    round(ret_5d,  2),
            "momentum":     round(momentum, 2),
        }

        if ret_20d >= _MOMENTUM_IN_THRESHOLD_20D and ret_5d > -1.0:
            result["rotating_in"].append(entry)
        elif ret_20d <= _MOMENTUM_OUT_THRESHOLD_20D or ret_5d <= _MOMENTUM_OUT_THRESHOLD_5D:
            result["rotating_out"].append(entry)
        else:
            result["neutral"].append(entry)

    result["rotating_in"].sort(key=lambda x: x["return_20d"], reverse=True)
    result["rotating_out"].sort(key=lambda x: x["return_20d"])

    if result["rotating_in"] or result["rotating_out"]:
        logger.info(
            "섹터 로테이션 감지 | 유입:%d 유출:%d 중립:%d",
            len(result["rotating_in"]),
            len(result["rotating_out"]),
            len(result["neutral"]),
        )

    return result


def _fetch_sector_performance(today: date) -> dict[str, dict[str, float]]:
    """KRX 업종 인덱스에서 섹터별 20일/5일 수익률을 조회한다."""
    from pykrx import stock as krx

    end_str   = today.strftime("%Y%m%d")
    start_str = (today - timedelta(days=35)).strftime("%Y%m%d")  # 20영업일 확보용 여유

    perf: dict[str, dict[str, float]] = {}
    for sector, idx_code in _KRX_SECTOR_INDICES.items():
        try:
            df = krx.get_index_ohlcv_by_date(start_str, end_str, idx_code)
            if df is None or df.empty or len(df) < 5:
                continue
            df = df.sort_index()
            closes = list(df["종가"] if "종가" in df.columns else df.iloc[:, 3])

            latest = closes[-1]
            c5  = closes[-6]  if len(closes) >= 6  else closes[0]
            c20 = closes[-21] if len(closes) >= 21 else closes[0]

            if latest <= 0 or c5 <= 0 or c20 <= 0:
                continue

            perf[sector] = {
                "return_20d": (latest - c20) / c20 * 100,
                "return_5d":  (latest - c5)  / c5  * 100,
            }
        except Exception as exc:
            logger.debug("[%s] 섹터 인덱스 조회 실패 (건너뜀): %s", sector, exc)

    return perf


def sector_rotation_score(sector: str, rotation_result: dict[str, Any]) -> float:
    """후보 종목의 섹터에 대한 로테이션 점수를 반환한다.

    유입 섹터: +0.05 (스코어 보너스)
    유출 섹터: -0.07 (스코어 페널티)
    중립/미확인: 0.0
    """
    if not sector:
        return 0.0
    for entry in rotation_result.get("rotating_in", []):
        if entry["sector"] in sector or sector in entry["sector"]:
            return 0.05
    for entry in rotation_result.get("rotating_out", []):
        if entry["sector"] in sector or sector in entry["sector"]:
            return -0.07
    return 0.0
