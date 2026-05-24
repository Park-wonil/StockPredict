"""DailyAdaptivePolicyReport — 일별 정책 실적 리포트.

출력 항목:
  - threshold drift (warn/block threshold 일별 변화)
  - blocked ticker 랭킹
  - toxicity 빈도 분포
  - regime 전환 빈도
  - policy mode별 통계
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from typing import Optional

_log = logging.getLogger("execution.policy.report")


@dataclass
class DailyPolicyReport:
    report_date: str
    total_decisions: int
    blocked: int
    warned: int
    shadow_blocked: int
    allowed: int
    block_rate: float
    top_blocked_tickers: list[dict]         # [{ticker, count, top_reason}]
    toxicity_severity_dist: dict[str, int]  # {LOW/MEDIUM/HIGH/CRITICAL: count}
    regime_freq: dict[str, int]             # {regime: count}
    threshold_snapshot: Optional[dict]      # 마지막 calibration 값
    policy_mode: str
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def summary_text(self) -> str:
        lines = [
            f"=== Daily Execution Policy Report {self.report_date} ===",
            f"Mode: {self.policy_mode}",
            f"Decisions: {self.total_decisions}  Blocked={self.blocked}({self.block_rate:.1%})  "
            f"ShadowBlock={self.shadow_blocked}  Warned={self.warned}  Allowed={self.allowed}",
            "",
            "Top Blocked Tickers:",
        ]
        for t in self.top_blocked_tickers[:5]:
            lines.append(f"  {t['ticker']:12s}  count={t['count']:4d}  reason={t['top_reason']}")
        lines.append("")
        lines.append("Toxicity Severity:")
        for sev, cnt in self.toxicity_severity_dist.items():
            lines.append(f"  {sev:8s}: {cnt}")
        lines.append("")
        lines.append("Regime Frequency:")
        for regime, cnt in sorted(self.regime_freq.items(), key=lambda x: -x[1]):
            lines.append(f"  {regime:24s}: {cnt}")
        return "\n".join(lines)


class DailyAdaptivePolicyReport:
    """정책 DB에서 일별 집계 리포트 생성."""

    def __init__(self, db_path: Path) -> None:
        self._db = db_path

    def generate(self, report_date: Optional[str] = None) -> DailyPolicyReport:
        if report_date is None:
            report_date = date.today().isoformat()

        date_start = f"{report_date}T00:00:00"
        date_end   = f"{report_date}T23:59:59"

        with self._db_conn() as conn:
            decisions = self._query_decisions(conn, date_start, date_end)
            toxicity  = self._query_toxicity(conn, date_start, date_end)
            regimes   = self._query_regimes(conn, date_start, date_end)
            mode      = self._current_mode(conn)
            thresholds = self._last_thresholds(conn)

        total = len(decisions)
        blocked = sum(1 for d in decisions if d["verdict"] == "BLOCK")
        warned  = sum(1 for d in decisions if d["verdict"] == "WARN")
        shadow  = sum(1 for d in decisions if d["verdict"] == "SHADOW_BLOCK")
        allowed = sum(1 for d in decisions if d["verdict"] == "ALLOW")

        top_blocked = self._top_blocked_tickers(decisions)
        tox_dist    = self._toxicity_dist(toxicity)
        regime_freq = self._regime_frequency(regimes)

        return DailyPolicyReport(
            report_date=report_date,
            total_decisions=total,
            blocked=blocked,
            warned=warned,
            shadow_blocked=shadow,
            allowed=allowed,
            block_rate=blocked / max(total, 1),
            top_blocked_tickers=top_blocked,
            toxicity_severity_dist=tox_dist,
            regime_freq=regime_freq,
            threshold_snapshot=thresholds,
            policy_mode=mode or "unknown",
        )

    # ── 쿼리 ──────────────────────────────────────────────────────────────────

    def _query_decisions(self, conn, start: str, end: str) -> list[dict]:
        rows = conn.execute(
            """SELECT ticker, verdict, reason, regime, toxicity_score, blocking_rules
               FROM policy_decisions
               WHERE decided_at BETWEEN ? AND ?""",
            (start, end),
        ).fetchall()
        return [dict(r) for r in rows]

    def _query_toxicity(self, conn, start: str, end: str) -> list[dict]:
        rows = conn.execute(
            """SELECT ticker, severity, event_type
               FROM toxicity_events
               WHERE detected_at BETWEEN ? AND ?""",
            (start, end),
        ).fetchall()
        return [dict(r) for r in rows]

    def _query_regimes(self, conn, start: str, end: str) -> list[dict]:
        rows = conn.execute(
            """SELECT to_regime FROM regime_events
               WHERE detected_at BETWEEN ? AND ?""",
            (start, end),
        ).fetchall()
        return [dict(r) for r in rows]

    def _current_mode(self, conn) -> Optional[str]:
        row = conn.execute(
            "SELECT value FROM policy_config WHERE key = 'policy_mode'"
        ).fetchone()
        return row[0] if row else None

    def _last_thresholds(self, conn) -> Optional[dict]:
        try:
            row = conn.execute(
                """SELECT slippage_warn_bps, slippage_block_bps,
                          spread_warn_bps, spread_block_bps,
                          latency_warn_ms, latency_block_ms
                   FROM fills LIMIT 0"""
            ).fetchone()
        except Exception:
            pass
        # policy_config에서 최근 threshold 스냅샷 조회
        try:
            rows = conn.execute(
                "SELECT key, value FROM policy_config WHERE key LIKE 'threshold_%'"
            ).fetchall()
            return {r[0]: r[1] for r in rows} if rows else None
        except Exception:
            return None

    # ── 집계 ──────────────────────────────────────────────────────────────────

    def _top_blocked_tickers(self, decisions: list[dict]) -> list[dict]:
        from collections import Counter
        blocked = [d for d in decisions if d["verdict"] in ("BLOCK", "SHADOW_BLOCK")]
        count_by_ticker: Counter = Counter(d["ticker"] for d in blocked)
        reason_by_ticker: dict[str, str] = {}
        for d in blocked:
            ticker = d["ticker"]
            if ticker not in reason_by_ticker and d.get("blocking_rules"):
                try:
                    import json
                    rules = json.loads(d["blocking_rules"])
                    reason_by_ticker[ticker] = rules[0] if rules else d.get("reason", "")
                except Exception:
                    reason_by_ticker[ticker] = d.get("reason", "")
        return [
            {"ticker": t, "count": c, "top_reason": reason_by_ticker.get(t, "")}
            for t, c in count_by_ticker.most_common(10)
        ]

    def _toxicity_dist(self, toxicity: list[dict]) -> dict[str, int]:
        dist = {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}
        for t in toxicity:
            sev = t.get("severity", "LOW")
            if sev in dist:
                dist[sev] += 1
        return dist

    def _regime_frequency(self, regimes: list[dict]) -> dict[str, int]:
        freq: dict[str, int] = {}
        for r in regimes:
            regime = r.get("to_regime", "UNKNOWN")
            freq[regime] = freq.get(regime, 0) + 1
        return freq

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
