"""Slack 알림 with persistent retry queue."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "slack_alerts.sqlite3"


class SlackNotifier:
    def __init__(self, token: str, channel: str, *, max_attempts: int = 5):
        self.channel = channel
        self.max_attempts = max_attempts
        self._client = None
        self._db_path = _DB_PATH
        self._init_queue()
        if token:
            try:
                from slack_sdk import WebClient
                self._client = WebClient(token=token)
                logger.info("Slack 연결 완료 (채널: %s)", channel)
            except Exception as e:
                logger.warning("Slack 초기화 실패, 알림 비활성화: %s", e)

    def send(self, text: str) -> bool:
        alert_id = self._enqueue(text)
        if self._alert_state(alert_id) == "DELIVERED":
            return True
        return self.flush_pending(target_alert_id=alert_id)

    def flush_pending(self, *, target_alert_id: str | None = None) -> bool:
        if not self._client:
            logger.debug("Slack 클라이언트 없음 — pending 알림 유지")
            return False

        delivered_target = False
        rows = self._pending_rows()
        for row in rows:
            alert_id, text, attempts = row["alert_id"], row["text"], int(row["attempts"])
            if attempts >= self.max_attempts:
                self._mark_escalated(alert_id, "max attempts exceeded")
                logger.error("Slack 알림 escalation | alert_id=%s text=%s", alert_id, text[:80])
                continue
            ok = self._send_once(text)
            self._mark_attempt(alert_id, ok)
            if ok and alert_id == target_alert_id:
                delivered_target = True

        return delivered_target if target_alert_id else True

    def detect_missing_trade_alerts(self) -> list[str]:
        """Detect order events without a queued/delivered Slack trade alert."""
        missing: list[str] = []
        events_db = Path(__file__).resolve().parents[2] / "data" / "trading_bot.sqlite3"
        if not events_db.exists():
            return missing
        try:
            with sqlite3.connect(events_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT payload_json FROM events
                    WHERE event_type='order'
                    ORDER BY id DESC LIMIT 500
                    """
                ).fetchall()
        except Exception as exc:
            logger.debug("Slack 누락 탐지 이벤트 조회 실패: %s", exc)
            return missing

        import json

        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                continue
            side = payload.get("side")
            order_no = payload.get("order_no")
            if side not in {"BUY", "SELL"} or not order_no:
                continue
            dedup_hint = f"{side}:{order_no}"
            if not self._has_alert_containing(dedup_hint):
                missing.append(str(order_no))
        return sorted(set(missing))

    def _send_once(self, text: str) -> bool:
        try:
            self._client.chat_postMessage(channel=self.channel, text=text)
            return True
        except Exception as e:
            logger.warning("Slack 전송 실패, retry queue 유지: %s", e)
            return False

    def _init_queue(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS slack_alert_queue (
                    alert_id TEXT PRIMARY KEY,
                    dedup_key TEXT NOT NULL UNIQUE,
                    text TEXT NOT NULL,
                    state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    last_attempt_at TEXT,
                    delivered_at TEXT,
                    escalation_reason TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_slack_alert_state "
                "ON slack_alert_queue(state, created_at)"
            )

    def _enqueue(self, text: str) -> str:
        dedup_key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        alert_id = dedup_key[:24]
        now = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO slack_alert_queue
                (alert_id,dedup_key,text,state,attempts,created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (alert_id, dedup_key, text, "PENDING", 0, now),
            )
            row = conn.execute(
                "SELECT alert_id FROM slack_alert_queue WHERE dedup_key=?",
                (dedup_key,),
            ).fetchone()
        return str(row[0]) if row else alert_id

    def _pending_rows(self) -> list[sqlite3.Row]:
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(
                """
                SELECT alert_id,text,attempts FROM slack_alert_queue
                WHERE state IN ('PENDING','FAILED')
                ORDER BY created_at ASC LIMIT 100
                """
            ).fetchall()

    def _mark_attempt(self, alert_id: str, delivered: bool) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE slack_alert_queue
                SET attempts=attempts+1,state=?,last_attempt_at=?,delivered_at=?
                WHERE alert_id=?
                """,
                ("DELIVERED" if delivered else "FAILED", now, now if delivered else None, alert_id),
            )

    def _mark_escalated(self, alert_id: str, reason: str) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "UPDATE slack_alert_queue SET state='ESCALATED', escalation_reason=? WHERE alert_id=?",
                (reason, alert_id),
            )

    def _has_alert_containing(self, needle: str) -> bool:
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT 1 FROM slack_alert_queue
                WHERE text LIKE ? AND state IN ('PENDING','FAILED','DELIVERED')
                LIMIT 1
                """,
                (f"%{needle}%",),
            ).fetchone()
        return row is not None

    def _alert_state(self, alert_id: str) -> str | None:
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT state FROM slack_alert_queue WHERE alert_id=?",
                (alert_id,),
            ).fetchone()
        return str(row[0]) if row else None

    def send_daily_report(self, summary: dict) -> bool:
        trades = summary['trades']
        wins = summary['wins']
        losses = summary['losses']
        win_rate = summary['win_rate']
        total_pnl = summary['total_pnl']
        date_str = summary['date']

        sign = '+' if total_pnl >= 0 else ''
        emoji = '📈' if total_pnl >= 0 else '📉'

        reason_kr_map = {
            'take_profit': '익절',
            'stop_loss': '손절',
            'trail_stop': '트레일스탑',
            'time_stop': '시간스탑',
            'breakeven_stop': '손익분기스탑',
            'tp1_partial': '1차익절',
            'eod': '장마감',
        }

        lines = [
            f"{emoji} *{date_str} 자동매매 일일 리포트*",
            f"━━━━━━━━━━━━━━━━━━━━━━",
            f"총 거래: {trades}건  |  승: {wins}  패: {losses}  승률: {win_rate:.0f}%",
            f"*일일 손익: {sign}{total_pnl:,}원*",
            f"━━━━━━━━━━━━━━━━━━━━━━",
        ]

        # 청산된 포지션 상세
        positions = summary.get('positions', [])
        tp1_count = sum(1 for p in positions if getattr(p, 'tranche1_sold', False))
        if tp1_count:
            lines.append(f"2트랜치 익절: {tp1_count}건")

        for pos in positions:
            if pos.exit_price:
                pnl = pos.pnl_amount(pos.exit_price)
                pnl_pct = pos.pnl_pct(pos.exit_price)
                reason_kr = reason_kr_map.get(pos.exit_reason or '', pos.exit_reason or '-')
                em = '✅' if pnl > 0 else '❌'
                sig = f" 신호={getattr(pos, 'signal_score', 0)}" if getattr(pos, 'signal_score', 0) else ""
                pos52 = getattr(pos, 'position_52w', None)
                pos52_str = f" 52w:{pos52*100:.0f}%" if pos52 is not None else ""
                lines.append(
                    f"{em} {pos.name}({pos.ticker}) | {pnl_pct:+.1f}% ({pnl:+,}원) | {reason_kr}{sig}{pos52_str}"
                )

        # 미청산 포지션 (EOD 미처리된 경우)
        open_positions = [p for p in positions if p.is_open]
        if open_positions:
            lines.append(f"\n미청산 포지션: {len(open_positions)}개")
            for pos in open_positions:
                hold_h = pos.hold_hours()
                status = "1차익절완료" if getattr(pos, 'tranche1_sold', False) else "보유중"
                trail_str = " 트레일활성" if getattr(pos, 'trail_stop', None) else ""
                pos52 = getattr(pos, 'position_52w', None)
                pos52_str = f" 52w:{pos52*100:.0f}%" if pos52 is not None else ""
                lines.append(
                    f"  • {pos.name}({pos.ticker}) | RSI={pos.rsi_at_buy:.0f} | {status}{trail_str} | {hold_h:.1f}h{pos52_str}"
                )

        lines.append(f"\n_Powered by StockPredict AutoTrader · {datetime.now().strftime('%H:%M')}_")
        return self.send('\n'.join(lines))
