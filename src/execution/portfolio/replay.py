"""PortfolioReplayLayer — persist portfolio risk decisions + reconstruct historical exposure."""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Optional

from src.execution.portfolio.models import (
    ExposureSnapshot, PortfolioOrderContext, PortfolioRiskVerdict,
)

_log = logging.getLogger("execution.portfolio.replay")

_KST = timezone(timedelta(hours=9))

_DDL = """
CREATE TABLE IF NOT EXISTS portfolio_risk_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL UNIQUE,
    order_id        TEXT,
    ticker          TEXT NOT NULL,
    side            TEXT NOT NULL,
    qty             INTEGER NOT NULL,
    order_value     REAL NOT NULL,
    sector          TEXT,
    strategy_id     TEXT,
    regime          TEXT NOT NULL DEFAULT 'NORMAL',
    verdict         TEXT NOT NULL,
    reason          TEXT,
    blocking_checks TEXT,
    warning_checks  TEXT,
    throttle_qty    INTEGER,
    gross_exposure_pct REAL,
    net_exposure_pct   REAL,
    largest_ticker_pct REAL,
    largest_sector_pct REAL,
    pending_value      REAL,
    snapshot        TEXT,
    decided_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pre_ticker
    ON portfolio_risk_events(ticker, decided_at);
CREATE INDEX IF NOT EXISTS idx_pre_verdict
    ON portfolio_risk_events(verdict, decided_at);
CREATE INDEX IF NOT EXISTS idx_pre_decided
    ON portfolio_risk_events(decided_at);
"""


class PortfolioReplayLayer:
    """Append-only persistence + historical exposure reconstruction.

    Schema lives in data/trading.db alongside the policy_decisions table.
    WAL mode is inherited from the existing connection pragmas.
    """

    def __init__(self, db_path: Path) -> None:
        self._db = db_path
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        try:
            with self._conn() as conn:
                conn.executescript(_DDL)
        except Exception as e:
            _log.error("[PORTFOLIO-REPLAY] schema init failed: %s", e)

    # ── write ─────────────────────────────────────────────────────────────────

    def persist(
        self,
        ctx: PortfolioOrderContext,
        verdict: PortfolioRiskVerdict,
        regime: str = "NORMAL",
    ) -> str:
        event_id = str(uuid.uuid4())
        snapshot = verdict.snapshot

        row = {
            "event_id":           event_id,
            "order_id":           ctx.order_id,
            "ticker":             ctx.ticker,
            "side":               ctx.side,
            "qty":                ctx.qty,
            "order_value":        ctx.order_value,
            "sector":             ctx.sector,
            "strategy_id":        ctx.strategy_id,
            "regime":             regime,
            "verdict":            verdict.verdict,
            "reason":             verdict.reason,
            "blocking_checks":    json.dumps(verdict.blocking_checks),
            "warning_checks":     json.dumps(verdict.warning_checks),
            "throttle_qty":       verdict.throttle_qty,
            "gross_exposure_pct": snapshot.gross_exposure_pct,
            "net_exposure_pct":   snapshot.net_exposure_pct,
            "largest_ticker_pct": snapshot.largest_ticker_pct,
            "largest_sector_pct": snapshot.largest_sector_pct,
            "pending_value":      snapshot.pending_value,
            "snapshot":           json.dumps({
                "ts":                 snapshot.ts,
                "portfolio_value":    snapshot.portfolio_value,
                "gross_exposure_pct": snapshot.gross_exposure_pct,
                "net_exposure_pct":   snapshot.net_exposure_pct,
                "sector_breakdown":   snapshot.sector_breakdown,
                "ticker_breakdown":   snapshot.ticker_breakdown,
                "pending_count":      snapshot.pending_count,
                "liquidity_at_risk":  snapshot.liquidity_at_risk_pct,
            }),
            "decided_at":         verdict.decided_at,
        }

        try:
            with self._conn() as conn:
                conn.execute(
                    """INSERT INTO portfolio_risk_events
                       (event_id, order_id, ticker, side, qty, order_value, sector,
                        strategy_id, regime, verdict, reason, blocking_checks,
                        warning_checks, throttle_qty, gross_exposure_pct,
                        net_exposure_pct, largest_ticker_pct, largest_sector_pct,
                        pending_value, snapshot, decided_at)
                       VALUES
                       (:event_id, :order_id, :ticker, :side, :qty, :order_value, :sector,
                        :strategy_id, :regime, :verdict, :reason, :blocking_checks,
                        :warning_checks, :throttle_qty, :gross_exposure_pct,
                        :net_exposure_pct, :largest_ticker_pct, :largest_sector_pct,
                        :pending_value, :snapshot, :decided_at)""",
                    row,
                )
                conn.commit()
        except Exception as e:
            _log.error("[PORTFOLIO-REPLAY] persist failed: %s", e)

        return event_id

    # ── read ──────────────────────────────────────────────────────────────────

    def query_ticker(
        self,
        ticker: str,
        *,
        since_days: int = 7,
        verdict_filter: Optional[str] = None,
        limit: int = 100,
    ) -> List[dict]:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=since_days)
        ).isoformat()
        params: list = [ticker, cutoff]
        extra = ""
        if verdict_filter:
            extra = "AND verdict = ?"
            params.append(verdict_filter)
        params.append(limit)
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    f"""SELECT * FROM portfolio_risk_events
                        WHERE ticker = ? AND decided_at >= ?
                        {extra}
                        ORDER BY decided_at DESC LIMIT ?""",
                    params,
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[PORTFOLIO-REPLAY] query_ticker failed: %s", e)
            return []

    def query_date(
        self,
        report_date: Optional[str] = None,
        *,
        verdict_filter: Optional[str] = None,
        ticker: Optional[str] = None,
        limit: int = 200,
    ) -> List[dict]:
        if report_date is None:
            report_date = datetime.now(_KST).strftime("%Y-%m-%d")

        kst_start = datetime.fromisoformat(f"{report_date}T00:00:00").replace(tzinfo=_KST)
        kst_end   = datetime.fromisoformat(f"{report_date}T23:59:59").replace(tzinfo=_KST)
        utc_start = kst_start.astimezone(timezone.utc).isoformat()
        utc_end   = kst_end.astimezone(timezone.utc).isoformat()

        conditions = ["decided_at >= ? AND decided_at <= ?"]
        params: list = [utc_start, utc_end]
        if verdict_filter:
            conditions.append("verdict = ?")
            params.append(verdict_filter)
        if ticker:
            conditions.append("ticker = ?")
            params.append(ticker)
        params.append(limit)

        where = " AND ".join(conditions)
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    f"""SELECT * FROM portfolio_risk_events
                        WHERE {where}
                        ORDER BY decided_at DESC LIMIT ?""",
                    params,
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[PORTFOLIO-REPLAY] query_date failed: %s", e)
            return []

    def recent_exposure_snapshots(self, *, limit: int = 48) -> List[dict]:
        """Latest N snapshots for dashboard timeline."""
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT decided_at, gross_exposure_pct, net_exposure_pct,
                              largest_ticker_pct, largest_sector_pct, pending_value
                       FROM portfolio_risk_events
                       ORDER BY decided_at DESC LIMIT ?""",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[PORTFOLIO-REPLAY] snapshot query failed: %s", e)
            return []

    # ── internal ─────────────────────────────────────────────────────────────

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            yield conn
        finally:
            conn.close()
