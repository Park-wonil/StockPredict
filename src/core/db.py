"""
거래 이력 및 포트폴리오 상태 영속성 — SQLite.

테이블:
  trades        — 체결된 거래 이력
  portfolio     — 일별 포트폴리오 스냅샷
  risk_events   — 리스크 엔진 차단/경고 이력
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Generator, List, Optional

from src.core.logger import get_logger

_log = get_logger("core.db")

_DEFAULT_DB = Path("data/trading.db")


class TradeDB:
    def __init__(self, db_path: Path = _DEFAULT_DB) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS trades (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at    TEXT NOT NULL,
                    ticker        TEXT NOT NULL,
                    side          TEXT NOT NULL,
                    quantity      INTEGER NOT NULL,
                    entry_price   REAL NOT NULL,
                    exit_price    REAL,
                    exit_reason   TEXT,
                    order_no      TEXT,
                    strategy_id   TEXT,
                    pnl_krw       REAL,
                    pnl_pct       REAL,
                    entry_at      TEXT,
                    exit_at       TEXT,
                    dry_run       INTEGER DEFAULT 0,
                    extra         TEXT
                );

                CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_at   TEXT NOT NULL,
                    total_value   REAL NOT NULL,
                    cash          REAL NOT NULL,
                    invested      REAL NOT NULL,
                    today_pnl_krw REAL NOT NULL,
                    today_pnl_pct REAL NOT NULL,
                    positions     TEXT,
                    peak_value    REAL
                );

                CREATE TABLE IF NOT EXISTS risk_events (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at    TEXT NOT NULL,
                    ticker        TEXT NOT NULL,
                    action        TEXT NOT NULL,
                    verdict       TEXT NOT NULL,
                    blocking      TEXT,
                    warnings      TEXT,
                    summary       TEXT
                );
            """)

    # ── Trades ────────────────────────────────────────────────────────────────

    def record_trade(
        self,
        *,
        ticker: str,
        side: str,
        quantity: int,
        entry_price: float,
        order_no: str = "",
        strategy_id: str = "default",
        dry_run: bool = False,
        entry_at: Optional[datetime] = None,
        extra: Optional[dict] = None,
    ) -> int:
        now = datetime.now().isoformat()
        with self._conn() as conn:
            cur = conn.execute(
                """INSERT INTO trades
                   (created_at, ticker, side, quantity, entry_price,
                    order_no, strategy_id, dry_run, entry_at, extra)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    now, ticker, side, quantity, entry_price,
                    order_no, strategy_id, int(dry_run),
                    (entry_at or datetime.now()).isoformat(),
                    json.dumps(extra or {}, ensure_ascii=False),
                ),
            )
            return cur.lastrowid  # type: ignore

    def close_trade(
        self,
        trade_id: int,
        *,
        exit_price: float,
        exit_reason: str,
        exit_at: Optional[datetime] = None,
    ) -> None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT entry_price, quantity FROM trades WHERE id=?", (trade_id,)
            ).fetchone()
            if not row:
                _log.warning("trade_id=%d 없음", trade_id)
                return
            entry = row["entry_price"]
            qty = row["quantity"]
            pnl_krw = (exit_price - entry) * qty
            pnl_pct = (exit_price - entry) / entry * 100 if entry else 0
            conn.execute(
                """UPDATE trades SET exit_price=?, exit_reason=?,
                   exit_at=?, pnl_krw=?, pnl_pct=? WHERE id=?""",
                (
                    exit_price, exit_reason,
                    (exit_at or datetime.now()).isoformat(),
                    round(pnl_krw, 2), round(pnl_pct, 4), trade_id,
                ),
            )

    def recent_trades(self, limit: int = 50) -> List[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def today_pnl(self) -> float:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(pnl_krw),0) as total FROM trades "
                "WHERE exit_at LIKE ? AND pnl_krw IS NOT NULL",
                (f"{today}%",),
            ).fetchone()
            return float(row["total"]) if row else 0.0

    def consecutive_losses(self) -> int:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT pnl_krw FROM trades WHERE pnl_krw IS NOT NULL "
                "ORDER BY id DESC LIMIT 20"
            ).fetchall()
        streak = 0
        for r in rows:
            if r["pnl_krw"] < 0:
                streak += 1
            else:
                break
        return streak

    # ── Portfolio snapshots ───────────────────────────────────────────────────

    def save_snapshot(
        self,
        *,
        total_value: float,
        cash: float,
        invested: float,
        today_pnl_krw: float,
        today_pnl_pct: float,
        positions: Optional[dict] = None,
        peak_value: float = 0.0,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO portfolio_snapshots
                   (snapshot_at, total_value, cash, invested,
                    today_pnl_krw, today_pnl_pct, positions, peak_value)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    datetime.now().isoformat(),
                    total_value, cash, invested,
                    today_pnl_krw, today_pnl_pct,
                    json.dumps(positions or {}, ensure_ascii=False),
                    peak_value,
                ),
            )

    # ── Risk events ───────────────────────────────────────────────────────────

    def record_risk_event(
        self,
        *,
        ticker: str,
        action: str,
        verdict: str,
        blocking: List[str],
        warnings: List[str],
        summary: str,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO risk_events
                   (created_at, ticker, action, verdict, blocking, warnings, summary)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    datetime.now().isoformat(), ticker, action, verdict,
                    ",".join(blocking), ",".join(warnings), summary,
                ),
            )


# 싱글톤
db = TradeDB()
