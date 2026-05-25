"""브로커 체결 대사 — 내부 fills vs broker 체결 내역 비교.

KIS API의 체결 조회 결과와 내부 fills 테이블을 비교해
누락/중복/가격 불일치를 감지한다.

사용법:
    recon = BrokerReconciliation(broker)
    result = recon.reconcile_date("2026-05-24")
    if result.has_discrepancy:
        alert(result.summary())
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.execution.telemetry.db import get_engine

_log = logging.getLogger("execution.telemetry.reconciliation")

_PRICE_TOLERANCE = 1.0   # 원 단위 허용 오차 (호가 단위 반올림)
_QTY_TOLERANCE = 0       # 수량은 정확히 일치해야 함


@dataclass
class ReconciliationItem:
    order_no: str
    ticker: str
    side: str
    internal_qty: int
    broker_qty: int
    internal_price: float
    broker_price: float
    discrepancy_type: str   # 'MISSING_INTERNAL'|'MISSING_BROKER'|'QTY_MISMATCH'|'PRICE_MISMATCH'
    detail: str = ""


@dataclass
class ReconciliationResult:
    date_str: str
    checked_at: str
    internal_count: int
    broker_count: int
    matched: int
    discrepancies: list[ReconciliationItem] = field(default_factory=list)

    @property
    def has_discrepancy(self) -> bool:
        return len(self.discrepancies) > 0

    def summary(self) -> str:
        lines = [
            f"[RECONCILIATION] {self.date_str}",
            f"  내부={self.internal_count} 브로커={self.broker_count} 매칭={self.matched}",
        ]
        for d in self.discrepancies:
            lines.append(f"  [{d.discrepancy_type}] {d.order_no} {d.ticker} {d.side} {d.detail}")
        return "\n".join(lines)


class BrokerReconciliation:
    """KIS broker API와 내부 fills 대사.

    Authority model:
      Broker is the single source of truth for executed quantities.
      Internal fills table is the working record.
      When they diverge, broker wins — use apply_broker_truth() to repair.
    """

    def __init__(self, broker: Any) -> None:
        self.broker = broker

    def reconcile_date(self, date_str: str) -> ReconciliationResult:
        """지정 날짜의 전체 체결 대사. KIS 체결 조회 API 필요."""
        internal = self._load_internal(date_str)
        broker = self._load_broker(date_str)
        return self._compare(date_str, internal, broker)

    def apply_broker_truth(
        self,
        result: ReconciliationResult,
        *,
        dry_run: bool = True,
    ) -> int:
        """Broker truth 기준으로 내부 fills를 수정.

        MISSING_INTERNAL 항목에 대해 synthetic fill 레코드를 삽입.
        dry_run=True(기본값): 실행하지 않고 수정 대상 수만 반환.
        dry_run=False: 실제 INSERT 실행 — 운영자가 수동으로 호출해야 함.

        반환값: 수정 대상 건수.
        """
        missing_internal = [
            d for d in result.discrepancies
            if d.discrepancy_type == "MISSING_INTERNAL" and d.broker_qty > 0
        ]
        if dry_run:
            if missing_internal:
                _log.warning(
                    "[RECON-REPAIR] dry_run: %d MISSING_INTERNAL items would be inserted",
                    len(missing_internal),
                )
            return len(missing_internal)

        inserted = 0
        engine = get_engine()
        now = datetime.now(timezone.utc).isoformat()
        for disc in missing_internal:
            try:
                with engine.begin() as conn:
                    conn.execute(
                        text("""
                            INSERT INTO fills
                            (fill_id, order_id, order_no, ticker, side,
                             fill_qty, fill_price, fill_value_krw, commission_krw,
                             net_value_krw, filled_at, received_at, created_at,
                             is_dry_run, extra)
                            VALUES
                            (:fill_id, :order_id, :order_no, :ticker, :side,
                             :fill_qty, :fill_price, :fill_value, :commission,
                             :net_value, :filled_at, :received_at, :created_at,
                             0, :extra)
                        """),
                        {
                            "fill_id":     f"RECON-{disc.order_no}-{inserted}",
                            "order_id":    f"RECON-{disc.order_no}",
                            "order_no":    disc.order_no,
                            "ticker":      disc.ticker,
                            "side":        disc.side,
                            "fill_qty":    disc.broker_qty,
                            "fill_price":  disc.broker_price,
                            "fill_value":  disc.broker_qty * disc.broker_price,
                            "commission":  0.0,
                            "net_value":   disc.broker_qty * disc.broker_price,
                            "filled_at":   now,
                            "received_at": now,
                            "created_at":  now,
                            "extra":       '{"source":"broker_reconciliation"}',
                        },
                    )
                _log.critical(
                    "[RECON-REPAIR] synthetic fill inserted: %s %s %s qty=%d price=%.0f",
                    disc.order_no, disc.ticker, disc.side,
                    disc.broker_qty, disc.broker_price,
                )
                inserted += 1
            except Exception as e:
                _log.error(
                    "[RECON-REPAIR] insert failed %s: %s", disc.order_no, e
                )
        return inserted

    def reconcile_order(self, order_no: str) -> ReconciliationResult:
        """단일 주문번호 대사."""
        internal = self._load_internal_by_order_no(order_no)
        broker = self._load_broker_order(order_no)
        return self._compare(order_no, internal, broker)

    def _load_internal(self, date_str: str) -> dict[str, dict]:
        """fills 테이블에서 날짜별 체결 로드. order_no 기준 집계."""
        engine = get_engine()
        with engine.connect() as conn:
            rows = conn.execute(
                text("""
                    SELECT order_no, ticker, side,
                           SUM(fill_qty) as total_qty,
                           SUM(fill_value_krw) / SUM(fill_qty) as avg_price
                    FROM fills
                    WHERE filled_at LIKE :date_prefix
                      AND order_no IS NOT NULL
                      AND is_dry_run = 0
                    GROUP BY order_no, ticker, side
                """),
                {"date_prefix": f"{date_str}%"},
            ).fetchall()
        return {
            r[0]: {
                "order_no": r[0],
                "ticker": r[1],
                "side": r[2],
                "qty": int(r[3]),
                "price": float(r[4]) if r[4] else 0.0,
            }
            for r in rows if r[0]
        }

    def _load_internal_by_order_no(self, order_no: str) -> dict[str, dict]:
        engine = get_engine()
        with engine.connect() as conn:
            rows = conn.execute(
                text("""
                    SELECT order_no, ticker, side,
                           SUM(fill_qty), SUM(fill_value_krw)/SUM(fill_qty)
                    FROM fills WHERE order_no=:ono AND is_dry_run=0
                    GROUP BY order_no, ticker, side
                """),
                {"ono": order_no},
            ).fetchall()
        return {
            r[0]: {"order_no": r[0], "ticker": r[1], "side": r[2],
                   "qty": int(r[3]), "price": float(r[4] or 0)}
            for r in rows if r[0]
        }

    def _load_broker(self, date_str: str) -> dict[str, dict]:
        """KIS API 당일 체결 조회. broker에 get_filled_orders 메서드가 있어야 함."""
        if not hasattr(self.broker, "get_filled_orders"):
            _log.warning("[RECON] broker.get_filled_orders 미구현 — broker 조회 스킵")
            return {}
        try:
            orders = self.broker.get_filled_orders(date=date_str)
        except Exception as e:
            _log.error("[RECON] broker 체결 조회 실패: %s", e)
            return {}
        result = {}
        for o in orders:
            ono = str(o.get("ODNO") or o.get("odno") or "")
            if not ono:
                continue
            result[ono] = {
                "order_no": ono,
                "ticker": str(o.get("PDNO") or o.get("pdno") or ""),
                "side": "BUY" if str(o.get("SLL_BUY_DVSN_CD") or "2") == "2" else "SELL",
                "qty": int(o.get("TOT_CCLD_QTY") or 0),
                "price": float(o.get("AVG_PRVS") or 0),
            }
        return result

    def _load_broker_order(self, order_no: str) -> dict[str, dict]:
        if not hasattr(self.broker, "get_order_executions"):
            return {}
        try:
            data = self.broker.get_order_executions(order_no)
            return {order_no: {
                "order_no": order_no,
                "ticker": data.get("ticker", ""),
                "side": data.get("side", ""),
                "qty": int(data.get("filled_qty") or 0),
                "price": float(data.get("avg_fill_price") or 0),
            }}
        except Exception as e:
            _log.warning("[RECON] get_order_executions 실패: %s", e)
            return {}

    def _compare(
        self,
        label: str,
        internal: dict[str, dict],
        broker: dict[str, dict],
    ) -> ReconciliationResult:
        discrepancies = []
        matched = 0

        for ono, b in broker.items():
            i = internal.get(ono)
            if i is None:
                discrepancies.append(ReconciliationItem(
                    order_no=ono, ticker=b["ticker"], side=b["side"],
                    internal_qty=0, broker_qty=b["qty"],
                    internal_price=0, broker_price=b["price"],
                    discrepancy_type="MISSING_INTERNAL",
                    detail=f"브로커에만 존재 qty={b['qty']} price={b['price']:.0f}",
                ))
                continue

            qty_ok = abs(i["qty"] - b["qty"]) <= _QTY_TOLERANCE
            price_ok = abs(i["price"] - b["price"]) <= _PRICE_TOLERANCE

            if not qty_ok:
                discrepancies.append(ReconciliationItem(
                    order_no=ono, ticker=b["ticker"], side=b["side"],
                    internal_qty=i["qty"], broker_qty=b["qty"],
                    internal_price=i["price"], broker_price=b["price"],
                    discrepancy_type="QTY_MISMATCH",
                    detail=f"내부={i['qty']} 브로커={b['qty']}",
                ))
            elif not price_ok:
                discrepancies.append(ReconciliationItem(
                    order_no=ono, ticker=b["ticker"], side=b["side"],
                    internal_qty=i["qty"], broker_qty=b["qty"],
                    internal_price=i["price"], broker_price=b["price"],
                    discrepancy_type="PRICE_MISMATCH",
                    detail=f"내부={i['price']:.0f} 브로커={b['price']:.0f}",
                ))
            else:
                matched += 1

        for ono, i in internal.items():
            if ono not in broker and broker:
                discrepancies.append(ReconciliationItem(
                    order_no=ono, ticker=i["ticker"], side=i["side"],
                    internal_qty=i["qty"], broker_qty=0,
                    internal_price=i["price"], broker_price=0,
                    discrepancy_type="MISSING_BROKER",
                    detail=f"내부에만 존재 qty={i['qty']} price={i['price']:.0f}",
                ))

        result = ReconciliationResult(
            date_str=label,
            checked_at=datetime.now(timezone.utc).isoformat(),
            internal_count=len(internal),
            broker_count=len(broker),
            matched=matched,
            discrepancies=discrepancies,
        )
        if result.has_discrepancy:
            _log.warning(result.summary())
        else:
            _log.info("[RECON] %s — 대사 이상 없음 (matched=%d)", label, matched)
        return result
