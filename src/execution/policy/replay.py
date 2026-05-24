"""PolicyReplay — 특정 주문이 왜 차단/경고됐는지 이력 조회.

fills / order_events / policy_decisions 를 order_id로 조인하여
결정 당시 context 재현.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from typing import Optional

_log = logging.getLogger("execution.policy.replay")


@dataclass
class PolicyReplayEntry:
    order_id: Optional[str]
    decision_id: str
    ticker: str
    side: str
    requested_qty: int
    verdict: str
    reason: str
    regime: str
    toxicity_score: Optional[float]
    ticker_score: Optional[float]
    spread_bps: Optional[float]
    slippage_bps_recent: Optional[float]
    blocking_rules: list[str]
    warning_rules: list[str]
    policy_mode: str
    decided_at: str
    fill_info: Optional[dict] = None      # fills 테이블 연계 (있으면)
    order_events: Optional[list] = None   # order_events 연계 (있으면)

    def explain(self) -> str:
        lines = [
            f"[REPLAY] order_id={self.order_id or 'N/A'}  decision={self.decision_id}",
            f"  ticker={self.ticker}  side={self.side}  qty={self.requested_qty}",
            f"  verdict={self.verdict}  mode={self.policy_mode}",
            f"  regime={self.regime}",
            f"  toxicity={self.toxicity_score}  ticker_score={self.ticker_score}",
            f"  spread={self.spread_bps}bps  slip_recent={self.slippage_bps_recent}bps",
            f"  blocking: {self.blocking_rules}",
            f"  warning:  {self.warning_rules}",
            f"  decided_at={self.decided_at}",
        ]
        if self.fill_info:
            lines.append(f"  fill: slippage={self.fill_info.get('slippage_bps')}bps "
                         f"fill_price={self.fill_info.get('fill_price')}")
        return "\n".join(lines)


class PolicyReplay:
    """policy_decisions 이력 재현."""

    def __init__(self, db_path: Path) -> None:
        self._db = db_path

    def replay_order(self, order_id: str) -> Optional[PolicyReplayEntry]:
        """특정 order_id의 정책 결정 + fill 이력 조회."""
        with self._db_conn() as conn:
            dec = conn.execute(
                """SELECT * FROM policy_decisions WHERE order_id = ?
                   ORDER BY decided_at DESC LIMIT 1""",
                (order_id,),
            ).fetchone()
            if not dec:
                _log.debug("[REPLAY] no decision found for order_id=%s", order_id)
                return None

            fill = conn.execute(
                "SELECT fill_price, fill_qty, slippage_bps FROM fills WHERE order_id = ? LIMIT 1",
                (order_id,),
            ).fetchone()
            events = conn.execute(
                "SELECT event_type, event_at, latency_ms FROM order_events WHERE order_id = ? ORDER BY event_at",
                (order_id,),
            ).fetchall()

        return self._build_entry(dec, fill=fill, events=events)

    def replay_ticker_blocks(
        self,
        ticker: str,
        *,
        since_days: int = 7,
        limit: int = 50,
    ) -> list[PolicyReplayEntry]:
        """특정 ticker의 최근 BLOCK/SHADOW_BLOCK 결정 목록."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat()
        with self._db_conn() as conn:
            rows = conn.execute(
                """SELECT * FROM policy_decisions
                   WHERE ticker = ? AND verdict IN ('BLOCK','SHADOW_BLOCK')
                     AND decided_at > ?
                   ORDER BY decided_at DESC LIMIT ?""",
                (ticker, cutoff, limit),
            ).fetchall()
        return [self._build_entry(r) for r in rows]

    def replay_date(
        self,
        report_date: Optional[str] = None,
        *,
        verdict_filter: Optional[str] = None,
        ticker: Optional[str] = None,
        limit: int = 200,
    ) -> list[PolicyReplayEntry]:
        """일별 정책 결정 목록."""
        if report_date is None:
            report_date = date.today().isoformat()
        date_start = f"{report_date}T00:00:00"
        date_end   = f"{report_date}T23:59:59"

        conditions = ["decided_at BETWEEN ? AND ?"]
        params: list = [date_start, date_end]
        if verdict_filter:
            conditions.append("verdict = ?")
            params.append(verdict_filter)
        if ticker:
            conditions.append("ticker = ?")
            params.append(ticker)
        params.append(limit)

        where = " AND ".join(conditions)
        with self._db_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM policy_decisions WHERE {where} ORDER BY decided_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._build_entry(r) for r in rows]

    # ── 내부 ──────────────────────────────────────────────────────────────────

    def _build_entry(self, dec, *, fill=None, events=None) -> PolicyReplayEntry:
        def _json_list(v) -> list:
            if not v:
                return []
            try:
                return json.loads(v)
            except Exception:
                return [str(v)]

        fill_info = None
        if fill:
            fill_info = {
                "fill_price": fill["fill_price"] if hasattr(fill, "__getitem__") else fill[0],
                "fill_qty":   fill["fill_qty"]   if hasattr(fill, "__getitem__") else fill[1],
                "slippage_bps": fill["slippage_bps"] if hasattr(fill, "__getitem__") else fill[2],
            }

        ev_list = None
        if events:
            ev_list = [
                {"event_type": e[0], "event_at": e[1], "latency_ms": e[2]}
                for e in events
            ]

        return PolicyReplayEntry(
            order_id=dec["order_id"],
            decision_id=dec["decision_id"],
            ticker=dec["ticker"],
            side=dec["side"],
            requested_qty=dec["requested_qty"],
            verdict=dec["verdict"],
            reason=dec["reason"] or "",
            regime=dec["regime"],
            toxicity_score=dec["toxicity_score"],
            ticker_score=dec["ticker_score"],
            spread_bps=dec["spread_bps"],
            slippage_bps_recent=dec["slippage_bps_recent"],
            blocking_rules=_json_list(dec["blocking_rules"]),
            warning_rules=_json_list(dec["warning_rules"]),
            policy_mode=dec["policy_mode"],
            decided_at=dec["decided_at"],
            fill_info=fill_info,
            order_events=ev_list,
        )

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
