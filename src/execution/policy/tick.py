"""KRXTickSizeEngine — KRX 호가단위 기반 지정가 정규화.

KRX 호가단위표 (2019년 통합 이후 KOSPI/KOSDAQ 동일):
  가격대             호가단위
  2,000 미만          1원
  2,000 ~ 4,999       5원
  5,000 ~ 19,999     10원
  20,000 ~ 49,999    50원
  50,000 ~ 199,999  100원
  200,000 ~ 499,999 500원
  500,000 이상     1,000원

BUY passive limit : floor  (매수가 초과 방지)
SELL passive limit: ceiling (매도가 하회 방지)

KIS API는 호가단위 불일치 주문을 즉시 거부하므로
MARKET→LIMIT 변환 시 반드시 이 모듈을 통과해야 한다.
"""
from __future__ import annotations

from typing import Literal

# (가격 하한, 호가단위) — 내림차순 정렬
_TICK_TABLE: list[tuple[int, int]] = [
    (500_000, 1_000),
    (200_000,   500),
    ( 50_000,   100),
    ( 20_000,    50),
    (  5_000,    10),
    (  2_000,     5),
    (      0,     1),
]


def tick_size(price: float) -> int:
    """주어진 가격에 해당하는 KRX 호가단위 반환."""
    p = int(price)
    for threshold, unit in _TICK_TABLE:
        if p >= threshold:
            return unit
    return 1


def floor_to_tick(price: float) -> int:
    """가격을 호가단위 기준으로 내림."""
    unit = tick_size(price)
    return (int(price) // unit) * unit


def ceil_to_tick(price: float) -> int:
    """가격을 호가단위 기준으로 올림."""
    unit = tick_size(price)
    q, r = divmod(int(price), unit)
    return q * unit if r == 0 else (q + 1) * unit


def round_to_tick(price: float) -> int:
    """가격을 호가단위 기준으로 반올림 (closest tick)."""
    unit = tick_size(price)
    return round(price / unit) * unit


def normalize_limit_price(
    price: float,
    side: Literal["BUY", "SELL"],
    *,
    passive: bool = True,
) -> int:
    """
    passive=True  (기본): BUY → floor, SELL → ceil  (지정가가 시장에서 멀어지는 방향)
    passive=False        : BUY → ceil,  SELL → floor (즉시 체결 방향)

    반환: 양의 정수 (KRX 제출 가격)
    """
    if price <= 0:
        raise ValueError(f"limit price must be positive, got {price}")

    if passive:
        result = floor_to_tick(price) if side == "BUY" else ceil_to_tick(price)
    else:
        result = ceil_to_tick(price) if side == "BUY" else floor_to_tick(price)

    return max(result, tick_size(price))  # 0원 주문 방지
