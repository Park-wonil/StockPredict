"""Build tradable Korean stock universes for automated screening."""
from __future__ import annotations

import logging
import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_cache: dict[str, Any] = {}
_cache_until: datetime = datetime.min
_TTL = timedelta(minutes=30)
_FAILURE_TTL = timedelta(minutes=15)
_last_good_rows: dict[int, list[dict[str, Any]]] = {}
_CACHE_FILE = Path(__file__).resolve().parents[2] / "data" / "universe_cache.json"
_DISK_CACHE_MAX_AGE = timedelta(days=7)

_EXCLUDED_NAME_PARTS = (
    "스팩",
    "SPAC",
    "리츠",
    "인프라",
    "우선주",
)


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


def get_trading_value_top_universe(top_n: int = 300) -> list[dict[str, Any]]:
    """KOSPI+KOSDAQ ordinary-stock universe ranked by trading value.

    Returns rows shaped like:
    ``{"ticker": "005930", "name": "삼성전자", "market": "KOSPI",
    "trading_value": 123456789}``.
    """
    global _cache, _cache_until
    top_n = max(1, int(top_n))
    cache_key = f"trading_value_top:{top_n}"
    if datetime.now() < _cache_until and cache_key in _cache:
        return list(_cache[cache_key])

    rows = _fetch_ranked_rows(top_n)
    if rows:
        _cache[cache_key] = rows
        _last_good_rows[top_n] = rows
        _save_disk_cache(top_n, rows)
        _cache_until = datetime.now() + _TTL
        return rows

    stale_rows = _last_good_rows.get(top_n)
    if stale_rows:
        logger.warning(
            "KRX 거래대금 유니버스 신규 조회 실패 → 마지막 성공 유니버스 재사용: %d종목",
            len(stale_rows),
        )
        _cache[cache_key] = stale_rows
        _cache_until = datetime.now() + _FAILURE_TTL
        return list(stale_rows)

    disk_rows = _load_disk_cache(top_n)
    if disk_rows:
        logger.warning(
            "KRX 거래대금 유니버스 신규 조회 실패 → 디스크 캐시 유니버스 재사용: %d종목",
            len(disk_rows),
        )
        _cache[cache_key] = disk_rows
        _last_good_rows[top_n] = disk_rows
        _cache_until = datetime.now() + _FAILURE_TTL
        return list(disk_rows)

    _cache[cache_key] = []
    _cache_until = datetime.now() + _FAILURE_TTL
    return rows


def _fetch_ranked_rows(top_n: int) -> list[dict[str, Any]]:
    try:
        from pykrx import stock as krx
    except Exception as exc:
        logger.warning("pykrx import 실패 — 거래대금 유니버스 사용 불가: %s", exc)
        return []

    for day in _recent_days():
        rows = _fetch_by_ohlcv(krx, day) or _fetch_by_cap(krx, day)
        if rows:
            rows.sort(key=lambda r: r["trading_value"], reverse=True)
            ranked = rows[:top_n]
            logger.info(
                "KRX 거래대금 상위 유니버스 생성: %d종목 | 기준일=%s",
                len(ranked), day,
            )
            return ranked

    logger.warning("KRX 거래대금 상위 유니버스 생성 실패: 최근 거래일 데이터 없음")
    return []


def _fetch_by_ohlcv(krx, day: str) -> list[dict[str, Any]]:
    """1차 시도: get_market_ohlcv_by_ticker — 거래대금 직접 포함."""
    rows: list[dict[str, Any]] = []
    for market in ("KOSPI", "KOSDAQ"):
        try:
            with _quiet_pykrx_logging():
                df = krx.get_market_ohlcv_by_ticker(day, market=market)
        except Exception as exc:
            logger.debug("OHLCV 벌크 조회 실패 %s[%s]: %s", market, day, exc)
            continue
        if df is None or df.empty:
            continue

        trading_value_col = _first_col(df, ("거래대금", "TradingValue", "value"))
        open_col  = _first_col(df, ("시가", "Open", "open"))
        high_col  = _first_col(df, ("고가", "High", "high"))
        low_col   = _first_col(df, ("저가", "Low", "low"))
        close_col = _first_col(df, ("종가", "Close", "close"))
        volume_col = _first_col(df, ("거래량", "Volume", "volume"))
        change_col = _first_col(df, ("등락률", "Change", "change_pct"))
        if trading_value_col is None:
            continue

        for ticker, row in df.iterrows():
            ticker = str(ticker).zfill(6)
            name = _safe_name(krx, ticker)
            if _is_excluded_name(name):
                continue
            trading_value = _to_float(row.get(trading_value_col))
            if trading_value is None or trading_value <= 0:
                continue
            close      = _to_float(row.get(close_col))  if close_col  else None
            volume     = _to_float(row.get(volume_col)) if volume_col else None
            open_price = _to_float(row.get(open_col))   if open_col   else None
            high       = _to_float(row.get(high_col))   if high_col   else None
            low        = _to_float(row.get(low_col))    if low_col    else None
            change_pct = _to_float(row.get(change_col)) if change_col else None
            rows.append({
                "ticker": ticker, "name": name or ticker, "market": market,
                "trading_value": trading_value, "open": open_price,
                "high": high, "low": low, "close": close,
                "volume": volume, "change_pct": change_pct,
                "prev_close": _prev_close_from_change(close, change_pct),
                "as_of": day,
            })
    return rows


def _fetch_by_cap(krx, day: str) -> list[dict[str, Any]]:
    """2차 시도: get_market_cap_by_ticker — 시가총액 기준 정렬 (거래대금 대용)."""
    rows: list[dict[str, Any]] = []
    for market in ("KOSPI", "KOSDAQ"):
        try:
            with _quiet_pykrx_logging():
                df = krx.get_market_cap_by_ticker(day, market=market)
        except Exception as exc:
            logger.debug("시총 벌크 조회 실패 %s[%s]: %s", market, day, exc)
            continue
        if df is None or df.empty:
            continue

        cap_col    = _first_col(df, ("시가총액", "Marcap", "MarketCap"))
        vol_col    = _first_col(df, ("거래량", "Volume", "volume"))
        tvol_col   = _first_col(df, ("거래대금", "TradingValue"))
        close_col  = _first_col(df, ("종가", "Close", "close"))
        if cap_col is None:
            continue

        for ticker, row in df.iterrows():
            ticker = str(ticker).zfill(6)
            name = _safe_name(krx, ticker)
            if _is_excluded_name(name):
                continue
            cap = _to_float(row.get(cap_col))
            if cap is None or cap <= 0:
                continue
            tv  = _to_float(row.get(tvol_col)) if tvol_col else None
            vol = _to_float(row.get(vol_col))  if vol_col  else None
            close = _to_float(row.get(close_col)) if close_col else None
            rows.append({
                "ticker": ticker, "name": name or ticker, "market": market,
                "trading_value": tv if tv else cap,  # 거래대금 없으면 시총 대용
                "open": None, "high": None, "low": None,
                "close": close, "volume": vol,
                "change_pct": None, "prev_close": None,
                "as_of": day,
            })
    return rows


def _recent_days(lookback: int = 10) -> list[str]:
    today = date.today()
    return [
        (today - timedelta(days=offset)).strftime("%Y%m%d")
        for offset in range(lookback)
    ]


def _first_col(df, candidates: tuple[str, ...]) -> str | None:
    for col in candidates:
        if col in df.columns:
            return col
    return None


def _safe_name(krx, ticker: str) -> str:
    try:
        return str(krx.get_market_ticker_name(ticker) or ticker)
    except Exception:
        return ticker


def _is_excluded_name(name: str) -> bool:
    upper_name = name.upper()
    if any(part.upper() in upper_name for part in _EXCLUDED_NAME_PARTS):
        return True
    if upper_name.endswith(("우", "우B", "우C", "1우", "2우", "3우")):
        return True
    return False


def _to_float(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _prev_close_from_change(close: float | None, change_pct: float | None) -> float | None:
    if close is None or close <= 0 or change_pct is None:
        return None
    divisor = 1 + change_pct / 100
    if divisor <= 0:
        return None
    return close / divisor


def _save_disk_cache(top_n: int, rows: list[dict[str, Any]]) -> None:
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "top_n": top_n,
            "rows": rows,
        }
        _CACHE_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.debug("유니버스 디스크 캐시 저장 실패: %s", exc)


def _load_disk_cache(top_n: int) -> list[dict[str, Any]]:
    try:
        if not _CACHE_FILE.exists():
            return []
        payload = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        saved_at = datetime.fromisoformat(str(payload.get("saved_at", "")))
        if datetime.now() - saved_at > _DISK_CACHE_MAX_AGE:
            return []
        rows = payload.get("rows") or []
        if not isinstance(rows, list):
            return []

        restored: list[dict[str, Any]] = []
        for row in rows[:top_n]:
            if not isinstance(row, dict) or not row.get("ticker"):
                continue
            restored.append({
                **row,
                "universe_cache_source": "disk",
                "price_snapshot_stale": True,
                "cache_saved_at": payload.get("saved_at"),
            })
        return restored
    except Exception as exc:
        logger.debug("유니버스 디스크 캐시 로드 실패: %s", exc)
        return []
