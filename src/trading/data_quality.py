"""Candidate data quality checks for pre-trade decisions.

The guard is intentionally local and deterministic.  It does not fetch data;
it only validates the snapshot already used by the strategy so a stale or
malformed candidate cannot silently become an order.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal


DataQualityAction = Literal["OK", "WARN", "BLOCK"]


@dataclass(frozen=True)
class DataQualityReport:
    ticker: str
    score: int
    action: DataQualityAction
    age_minutes: float | None = None
    source: str | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    @property
    def is_tradeable(self) -> bool:
        return self.action != "BLOCK"

    def as_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "score": self.score,
            "action": self.action,
            "age_minutes": self.age_minutes,
            "source": self.source,
            "is_tradeable": self.is_tradeable,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "blockers": list(self.blockers),
        }


def evaluate_candidate_data_quality(
    candidate: dict[str, Any],
    *,
    current_price: float | int | None,
    now: datetime | None = None,
    max_age_minutes: float = 20.0,
    min_trading_value_krw: float = 300_000_000,
) -> DataQualityReport:
    ticker = str(candidate.get("ticker") or "")
    reasons: list[str] = []
    warnings: list[str] = []
    blockers: list[str] = []
    score = 100

    price = _to_float(current_price)
    if price is None or price <= 0:
        blockers.append("current_price_invalid")
        score -= 60

    prev_close = _to_float(candidate.get("prev_close"))
    open_price = _to_float(candidate.get("open"))
    if prev_close is not None and prev_close <= 0:
        blockers.append("prev_close_invalid")
        score -= 35
    if open_price is not None and open_price <= 0:
        blockers.append("open_price_invalid")
        score -= 35

    if price and open_price and open_price > 0:
        move_from_open = abs(price / open_price - 1.0) * 100
        if move_from_open >= 12:
            warnings.append(f"시초가 대비 변동 과다 {move_from_open:.1f}%")
            score -= 15

    age_minutes = _snapshot_age_minutes(candidate, now=now)
    if age_minutes is None:
        warnings.append("후보 스냅샷 시각 없음")
        score -= 10
    elif age_minutes > max_age_minutes:
        blockers.append(f"후보 스냅샷 지연 {age_minutes:.1f}분")
        score -= 45
    else:
        reasons.append(f"후보 스냅샷 {age_minutes:.1f}분 전")

    trading_value = _to_float(candidate.get("trading_value") or candidate.get("avg_daily_volume_krw"))
    if trading_value is None:
        warnings.append("거래대금 기준 없음")
        score -= 8
    elif trading_value < min_trading_value_krw:
        warnings.append(f"거래대금 낮음 {trading_value:,.0f}원")
        score -= 12

    source = candidate.get("price_source") or candidate.get("source")
    if not source:
        warnings.append("가격 출처 없음")
        score -= 5

    score = int(max(0, min(100, score)))
    if blockers:
        action: DataQualityAction = "BLOCK"
    elif warnings:
        action = "WARN"
    else:
        action = "OK"

    return DataQualityReport(
        ticker=ticker,
        score=score,
        action=action,
        age_minutes=age_minutes,
        source=str(source) if source else None,
        reasons=_dedupe(reasons),
        warnings=_dedupe(warnings),
        blockers=_dedupe(blockers),
    )


def _snapshot_age_minutes(candidate: dict[str, Any], *, now: datetime | None) -> float | None:
    value = (
        candidate.get("screened_at")
        or candidate.get("price_timestamp")
        or candidate.get("fetched_at")
        or candidate.get("updated_at")
    )
    stamped = _parse_dt(value)
    if stamped is None:
        return None
    current = now or datetime.now(tz=stamped.tzinfo)
    if stamped.tzinfo is None and current.tzinfo is not None:
        current = current.replace(tzinfo=None)
    if stamped.tzinfo is not None and current.tzinfo is None:
        current = current.replace(tzinfo=stamped.tzinfo)
    return max(0.0, (current - stamped).total_seconds() / 60.0)


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in ("%Y%m%d%H%M%S", "%Y%m%d", "%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            if fmt == "%H:%M:%S":
                today = datetime.now(timezone.utc).date()
                parsed = datetime.combine(today, parsed.time())
            return parsed
        except ValueError:
            continue
    return None


def _to_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out
