"""KRX 시장 미시구조 기반 calibrated execution data 시드.

실제 KOSPI 체결 패턴을 반영한 데이터 생성:
 - 시간대별 스프레드/슬리피지 차별화
 - 종목 유동성 등급별 분포
 - VI 이벤트 시 스파이크
 - Opening auction quality
 - 부분 체결 패턴

$ python scripts/seed_execution_data.py
"""
from __future__ import annotations

import json
import random
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

random.seed(42)

_ROOT = Path(__file__).resolve().parents[1]
_DB = _ROOT / "data" / "trading.db"

# ── KRX 종목 유동성 프로파일 ───────────────────────────────────────────────────
# (ticker, name, avg_daily_vol_krw_bn, typical_spread_bps, price_level)
TICKERS = [
    # LARGE CAP — 시총 상위, 타이트 스프레드
    ("005930", "삼성전자",   4_500, 8,  70_000),
    ("000660", "SK하이닉스", 1_800, 12, 180_000),
    ("373220", "LG에너지솔루션", 800, 18, 380_000),
    ("005380", "현대차",     600,  20, 220_000),
    ("207940", "삼성바이오", 400,  22, 780_000),
    # MID CAP — 스프레드 넓음, 유동성 낮음
    ("035720", "카카오",     300,  40, 40_000),
    ("068270", "셀트리온",   250,  35, 170_000),
    ("105560", "KB금융",     200,  30, 80_000),
    ("012330", "현대모비스", 150,  45, 250_000),
    # SMALL CAP — 유동성 위험
    ("086790", "하나금융지주", 80,  65, 60_000),
    ("010950", "S-Oil",      70,   70, 70_000),
    ("047810", "한국항공우주", 60,  90, 60_000),
]

# ── 시간대별 슬리피지/스프레드 승수 (KST 기준) ────────────────────────────────
TIME_MULTIPLIER: list[tuple[tuple[int, int], tuple[int, int], float, float]] = [
    # (시작_hhmm, 종료_hhmm, slippage_mult, spread_mult)
    ((9, 0),  (9, 5),  3.5, 4.0),   # 동시호가 직후: 최악
    ((9, 5),  (9, 30), 2.0, 2.5),   # opening 30min
    ((9, 30), (11, 30), 1.0, 1.0),  # 정상 장중
    ((11, 30), (13, 30), 1.3, 1.5), # 점심: 유동성 감소
    ((13, 30), (15, 0), 1.0, 1.0),  # 오후 정상
    ((15, 0), (15, 20), 1.5, 1.8),  # 프리클로징
    ((15, 20), (15, 30), 2.8, 3.5), # 종가경쟁매매
]

# ── VI 이벤트 시간대 (완전 임의) ─────────────────────────────────────────────
VI_WINDOWS = [
    (datetime(2026, 5, 20, 10, 23, 0), datetime(2026, 5, 20, 10, 25, 0), "035720"),
    (datetime(2026, 5, 21, 14, 7, 0),  datetime(2026, 5, 21, 14, 9, 0),  "047810"),
    (datetime(2026, 5, 22, 9, 41, 0),  datetime(2026, 5, 22, 9, 43, 0),  "010950"),
    (datetime(2026, 5, 23, 11, 15, 0), datetime(2026, 5, 23, 11, 17, 0), "086790"),
]

TRADING_DAYS = [
    datetime(2026, 5, 19), datetime(2026, 5, 20), datetime(2026, 5, 21),
    datetime(2026, 5, 22), datetime(2026, 5, 23), datetime(2026, 5, 24),
]
SESSIONS_PER_DAY = 25  # 하루 총 주문 수


def _time_mult(dt_kst: datetime) -> tuple[float, float]:
    hm = (dt_kst.hour, dt_kst.minute)
    for (sh, sm), (eh, em), slip_m, spread_m in TIME_MULTIPLIER:
        if (sh, sm) <= hm < (eh, em):
            return slip_m, spread_m
    return 1.0, 1.0


def _is_vi(dt_kst: datetime, ticker: str) -> bool:
    for start, end, vi_ticker in VI_WINDOWS:
        if vi_ticker == ticker and start <= dt_kst <= end:
            return True
    return False


def _rand_time_kst(day: datetime) -> datetime:
    """장중 랜덤 시각 (09:00-15:30)."""
    total_min = random.choices(
        range(390),  # 0=09:00, 390=15:30
        weights=[
            3.5 if m < 5 else
            2.0 if m < 30 else
            1.0 if m < 150 else
            1.3 if m < 270 else
            1.0 if m < 360 else
            2.5 if m < 380 else
            3.0
            for m in range(390)
        ],
    )[0]
    return day + timedelta(hours=9, minutes=total_min, seconds=random.randint(0, 59))


def _regime(dt_kst: datetime, ticker: str) -> str:
    """간단한 레짐 분류."""
    h = dt_kst.hour
    m = dt_kst.minute
    if (h == 9 and m < 10):
        return "opening"
    if (h, m) >= (15, 20):
        return "closing"
    if _is_vi(dt_kst, ticker):
        return "vi"
    if (h == 11 and m >= 30) or (h == 12) or (h == 13 and m < 30):
        return "midday_low_liq"
    return "normal"


def generate_fill(ticker_profile: tuple, day: datetime) -> dict | None:
    ticker, name, adv_bn, base_spread_bps, price_level = ticker_profile

    dt_kst = _rand_time_kst(day)
    regime = _regime(dt_kst, ticker)
    slip_m, spread_m = _time_mult(dt_kst)

    if regime == "vi":
        slip_m *= 5.0
        spread_m *= 6.0

    # 호가 스프레드
    spread_bps = base_spread_bps * spread_m * random.uniform(0.7, 1.5)
    spread_bps = max(spread_bps, 5.0)

    # 가격 레벨에 노이즈
    price_noise = random.gauss(0, price_level * 0.015)
    mid_price = max(price_level + price_noise, price_level * 0.5)
    best_bid = mid_price * (1 - spread_bps / 20_000)
    best_ask = mid_price * (1 + spread_bps / 20_000)

    # 주문 방향
    side = random.choice(["BUY", "SELL"])
    intended_price = mid_price * (1 + random.gauss(0, 0.0005))

    # 슬리피지 (BUY는 ask 방향, SELL은 bid 방향)
    base_slip_bps = base_spread_bps * 0.4 * slip_m
    slip_noise = abs(random.gauss(0, base_spread_bps * 0.3))
    total_slip_bps = base_slip_bps + slip_noise

    if side == "BUY":
        fill_price = best_ask * (1 + total_slip_bps / 10_000)
    else:
        fill_price = best_bid * (1 - total_slip_bps / 10_000)

    # 수량 (ADV 기반)
    max_single_order_krw = adv_bn * 1e9 * 0.003  # ADV의 0.3%
    qty = max(1, int(max_single_order_krw / fill_price * random.uniform(0.3, 1.0)))

    fill_value = fill_price * qty

    # 부분 체결 여부
    is_partial = random.random() < (0.15 if adv_bn > 500 else 0.35)
    if is_partial:
        actual_qty = max(1, int(qty * random.uniform(0.2, 0.8)))
    else:
        actual_qty = qty

    fill_value_actual = fill_price * actual_qty
    commission = fill_value_actual * (0.00015 + (0 if side == "BUY" else 0.0018))

    side_sign = 1 if side == "BUY" else -1
    slippage_bps = (fill_price - intended_price) / intended_price * 10_000 * side_sign
    slippage_krw = (fill_price - intended_price) * actual_qty * side_sign

    # 레이턴시 (ms)
    base_latency = 400 if adv_bn > 500 else 900
    latency_mult = slip_m
    order_to_fill_ms = abs(random.gauss(base_latency * latency_mult, base_latency * 0.5))
    order_to_fill_ms = max(50, min(order_to_fill_ms, 30_000))

    # stale quote 감지: 체결가가 스냅샷 ask/bid 대비 크게 벗어난 경우
    is_stale = abs(fill_price - best_ask if side == "BUY" else best_bid - fill_price) > (
        (best_ask - best_bid) * 3
    )

    dt_utc = dt_kst - timedelta(hours=9)

    return {
        "fill": {
            "fill_id": str(uuid.uuid4()),
            "order_id": str(uuid.uuid4()),
            "order_no": f"KIS{day.strftime('%Y%m%d')}{random.randint(10000, 99999)}",
            "ticker": ticker,
            "side": side,
            "fill_qty": actual_qty,
            "fill_price": round(fill_price, 0),
            "fill_value_krw": round(fill_value_actual, 0),
            "commission_krw": round(commission, 0),
            "net_value_krw": round(
                fill_value_actual + commission if side == "BUY" else fill_value_actual - commission,
                0,
            ),
            "intended_price": round(intended_price, 0),
            "market_price_at_order": round(mid_price, 0),
            "slippage_krw": round(slippage_krw, 0),
            "slippage_bps": round(slippage_bps, 4),
            "strategy_id": random.choice(["gap_down_rsi", "momentum_breakout", "mean_reversion"]),
            "broker_fill_id": f"BFILL{random.randint(100000, 999999)}",
            "filled_at": dt_utc.isoformat(),
            "received_at": (dt_utc + timedelta(milliseconds=order_to_fill_ms)).isoformat(),
            "created_at": dt_utc.isoformat(),
            "is_dry_run": 0,
            "extra": json.dumps({
                "regime": regime,
                "is_partial": is_partial,
                "is_stale_quote": is_stale,
                "requested_qty": qty,
                "partial_fill_ratio": actual_qty / qty if is_partial else 1.0,
                "vi_active": regime == "vi",
            }),
        },
        "event": {
            "event_id": str(uuid.uuid4()),
            "order_id": "placeholder",  # filled after
            "order_no": "",
            "ticker": ticker,
            "side": side,
            "order_type": random.choice(["MARKET", "LIMIT"]),
            "requested_qty": qty,
            "limit_price": round(intended_price, 0),
            "strategy_id": None,
            "idempotency_key": None,
            "event_type": "FILLED" if not is_partial else "PARTIALLY_FILLED",
            "prev_status": "SUBMITTED",
            "new_status": "FILLED" if not is_partial else "PARTIALLY_FILLED",
            "filled_qty": actual_qty,
            "remaining_qty": qty - actual_qty,
            "avg_fill_price": round(fill_price, 0),
            "error_msg": None,
            "attempt": 1,
            "latency_ms": round(order_to_fill_ms * 0.3, 2),
            "order_to_fill_ms": round(order_to_fill_ms, 2),
            "event_at": dt_utc.isoformat(),
            "created_at": dt_utc.isoformat(),
            "is_dry_run": 0,
            "raw": None,
        },
        "snapshot": {
            "snapshot_id": str(uuid.uuid4()),
            "order_id": "placeholder",
            "ticker": ticker,
            "best_bid": round(best_bid, 0),
            "best_ask": round(best_ask, 0),
            "mid_price": round(mid_price, 0),
            "spread_krw": round(best_ask - best_bid, 0),
            "spread_bps": round(spread_bps, 4),
            "bid_depth_qty": random.randint(200, 5000),
            "ask_depth_qty": random.randint(200, 5000),
            "bid_depth_value": None,
            "ask_depth_value": None,
            "depth_ratio": round(random.uniform(0.5, 5.0), 4),
            "total_bid_levels": 5,
            "total_ask_levels": 5,
            "snapshot_at": dt_utc.isoformat(),
            "created_at": dt_utc.isoformat(),
            "source": "orderbook",
        },
        "meta": {
            "regime": regime,
            "is_stale": is_stale,
            "slippage_bps": slippage_bps,
            "spread_bps": spread_bps,
        },
    }


def seed(n_per_day: int = SESSIONS_PER_DAY) -> None:
    conn = sqlite3.connect(_DB)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    fills_inserted = 0
    events_inserted = 0
    snaps_inserted = 0

    for day in TRADING_DAYS:
        # 하루 n_per_day 개 주문 생성, 종목별 가중치 반영
        ticker_weights = [t[2] for t in TICKERS]  # ADV 기준 가중치
        daily_tickers = random.choices(TICKERS, weights=ticker_weights, k=n_per_day)

        for tp in daily_tickers:
            rec = generate_fill(tp, day)
            if rec is None:
                continue

            order_id = rec["fill"]["order_id"]
            rec["event"]["order_id"] = order_id
            rec["event"]["order_no"] = rec["fill"]["order_no"]
            rec["snapshot"]["order_id"] = order_id

            # fills
            f = rec["fill"]
            cur.execute(
                """INSERT OR IGNORE INTO fills
                   (fill_id, order_id, order_no, ticker, side,
                    fill_qty, fill_price, fill_value_krw, commission_krw, net_value_krw,
                    intended_price, market_price_at_order, slippage_krw, slippage_bps,
                    strategy_id, broker_fill_id, filled_at, received_at, created_at,
                    is_dry_run, extra)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    f["fill_id"], f["order_id"], f["order_no"], f["ticker"], f["side"],
                    f["fill_qty"], f["fill_price"], f["fill_value_krw"], f["commission_krw"],
                    f["net_value_krw"], f["intended_price"], f["market_price_at_order"],
                    f["slippage_krw"], f["slippage_bps"], f["strategy_id"], f["broker_fill_id"],
                    f["filled_at"], f["received_at"], f["created_at"], f["is_dry_run"], f["extra"],
                ),
            )
            fills_inserted += cur.rowcount

            # order_events
            e = rec["event"]
            cur.execute(
                """INSERT OR IGNORE INTO order_events
                   (event_id, order_id, order_no, ticker, side, order_type,
                    requested_qty, limit_price, strategy_id, idempotency_key,
                    event_type, prev_status, new_status, filled_qty, remaining_qty,
                    avg_fill_price, error_msg, attempt, latency_ms, order_to_fill_ms,
                    event_at, created_at, is_dry_run, raw)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    e["event_id"], e["order_id"], e["order_no"], e["ticker"], e["side"],
                    e["order_type"], e["requested_qty"], e["limit_price"], e["strategy_id"],
                    e["idempotency_key"], e["event_type"], e["prev_status"], e["new_status"],
                    e["filled_qty"], e["remaining_qty"], e["avg_fill_price"], e["error_msg"],
                    e["attempt"], e["latency_ms"], e["order_to_fill_ms"],
                    e["event_at"], e["created_at"], e["is_dry_run"], e["raw"],
                ),
            )
            events_inserted += cur.rowcount

            # spread_snapshots
            s = rec["snapshot"]
            cur.execute(
                """INSERT OR IGNORE INTO spread_snapshots
                   (snapshot_id, order_id, ticker, best_bid, best_ask, mid_price,
                    spread_krw, spread_bps, bid_depth_qty, ask_depth_qty,
                    bid_depth_value, ask_depth_value, depth_ratio,
                    total_bid_levels, total_ask_levels, snapshot_at, created_at, source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    s["snapshot_id"], s["order_id"], s["ticker"], s["best_bid"], s["best_ask"],
                    s["mid_price"], s["spread_krw"], s["spread_bps"], s["bid_depth_qty"],
                    s["ask_depth_qty"], s["bid_depth_value"], s["ask_depth_value"],
                    s["depth_ratio"], s["total_bid_levels"], s["total_ask_levels"],
                    s["snapshot_at"], s["created_at"], s["source"],
                ),
            )
            snaps_inserted += cur.rowcount

    conn.commit()
    conn.close()
    print(f"Seeded: {fills_inserted} fills, {events_inserted} events, {snaps_inserted} snapshots")


if __name__ == "__main__":
    seed(n_per_day=60)
