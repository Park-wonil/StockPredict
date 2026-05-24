"""Korean market session helpers used by scheduler and dashboard."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pytz

KST = pytz.timezone("Asia/Seoul")
BUY_START = time(9, 0)
BUY_END = time(15, 0)
MONITOR_END = time(15, 20)


@dataclass(frozen=True)
class MarketClock:
    now: str
    phase: str
    label: str
    is_buy_window: bool
    is_monitor_window: bool
    next_buy_start: str
    next_action: str


def build_market_clock(now: datetime | None = None) -> dict:
    current = _as_kst(now or datetime.now(KST))
    phase, label = _phase(current)
    next_start = _next_buy_start(current)
    return {
        "now": current.isoformat(timespec="seconds"),
        "phase": phase,
        "label": label,
        "is_buy_window": phase == "BUY_WINDOW",
        "is_monitor_window": _is_weekday(current.date()) and BUY_START <= current.time() <= MONITOR_END,
        "next_buy_start": next_start.isoformat(timespec="seconds"),
        "next_action": _next_action(phase, next_start),
    }


def is_buy_window(now: datetime | None = None) -> bool:
    return bool(build_market_clock(now)["is_buy_window"])


def _as_kst(value: datetime) -> datetime:
    if value.tzinfo is None:
        return KST.localize(value)
    return value.astimezone(KST)


def _phase(now: datetime) -> tuple[str, str]:
    if not _is_weekday(now.date()):
        return "CLOSED_DAY", "휴장일/주말"
    t = now.time()
    if t < BUY_START:
        return "PRE_OPEN", "장전"
    if BUY_START <= t <= BUY_END:
        return "BUY_WINDOW", "자동매수 가능"
    if BUY_END < t <= MONITOR_END:
        return "MONITOR_ONLY", "신규매수 종료, 보유종목 감시"
    return "AFTER_HOURS", "장마감 후"


def _next_buy_start(now: datetime) -> datetime:
    target_day = now.date()
    if _is_weekday(target_day) and now.time() < BUY_START:
        return _combine(target_day, BUY_START)
    target_day += timedelta(days=1)
    while not _is_weekday(target_day):
        target_day += timedelta(days=1)
    return _combine(target_day, BUY_START)


def _combine(day: date, value: time) -> datetime:
    return KST.localize(datetime.combine(day, value))


def _is_weekday(day: date) -> bool:
    return day.weekday() < 5


def _next_action(phase: str, next_start: datetime) -> str:
    if phase == "BUY_WINDOW":
        return "장중 후보를 즉시 리스크 평가 후 주문 가능"
    if phase == "MONITOR_ONLY":
        return "신규 매수는 중단하고 보유 포지션만 감시"
    return f"주문 없이 후보를 준비하고 {next_start.strftime('%Y-%m-%d %H:%M')} 장 시작 후 재검증"
