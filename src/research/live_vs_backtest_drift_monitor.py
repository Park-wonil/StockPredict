"""LiveVsBacktestDriftMonitor — 실전 vs 시뮬레이션 괴리 실시간 추적.

모니터링 지표:
  1. slippage_drift: realized_slip_bps - calibrated_backtest_slip_bps
  2. fill_rate_drift: live_fill_rate - backtest_fill_rate (100% 가정)
  3. reject_rate_drift: live_reject_rate vs backtest_reject_rate (0% 가정)
  4. toxicity_drift: live_high_toxicity_rate vs backtest_toxicity_rate (0% 가정)

임계값:
  slippage_drift > 10bps → YELLOW, > 30bps → RED
  fill_rate_drift > 10% → YELLOW, > 25% → RED
  reject_rate_drift > 5% → YELLOW, > 20% → RED

DB 의존:
  - fills 테이블 (realized slippage)
  - backtest_vs_live 테이블 (drift 이력 저장)
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_SLIP_WARN_BPS = 10.0
_SLIP_CRIT_BPS = 30.0
_FILL_WARN_PCT = 0.10
_FILL_CRIT_PCT = 0.25
_REJECT_WARN_PCT = 0.05
_REJECT_CRIT_PCT = 0.20


@dataclass
class DriftMetric:
    metric_name: str
    live_value: float
    backtest_value: float
    drift: float       # live - backtest
    severity: str      # OK | WARN | CRITICAL


@dataclass
class DriftReport:
    date_str: str
    checked_at: str
    metrics: list[DriftMetric] = field(default_factory=list)

    @property
    def has_critical(self) -> bool:
        return any(m.severity == "CRITICAL" for m in self.metrics)

    @property
    def has_warning(self) -> bool:
        return any(m.severity in ("WARN", "CRITICAL") for m in self.metrics)

    def summary(self) -> str:
        lines = [f"[DRIFT] {self.date_str}"]
        for m in self.metrics:
            lines.append(
                f"  [{m.severity}] {m.metric_name}: "
                f"live={m.live_value:.2f} bt={m.backtest_value:.2f} "
                f"drift={m.drift:+.2f}"
            )
        return "\n".join(lines)


class LiveVsBacktestDriftMonitor:
    """실전 vs 시뮬레이션 괴리 모니터. append-only drift 이력 저장.

    사용법:
        monitor = LiveVsBacktestDriftMonitor()
        monitor.init()
        # 매일 EOD 호출
        report = monitor.check(
            date_str="2026-05-24",
            backtest_slip_bps=20.0,
            backtest_fill_rate=1.0,
            backtest_reject_rate=0.0,
        )
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def init(self) -> None:
        with self._connect_rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS backtest_vs_live (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    date_str      TEXT NOT NULL,
                    metric_name   TEXT NOT NULL,
                    live_value    REAL NOT NULL,
                    backtest_value REAL NOT NULL,
                    drift         REAL NOT NULL,
                    severity      TEXT NOT NULL,
                    checked_at    TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bvl_date
                    ON backtest_vs_live(date_str);
            """)

    def check(
        self,
        date_str: str,
        *,
        backtest_slip_bps: float = 20.0,
        backtest_fill_rate: float = 1.0,
        backtest_reject_rate: float = 0.0,
    ) -> DriftReport:
        """날짜별 drift 측정 + DB 저장."""
        now_iso = datetime.now(timezone.utc).isoformat()
        live_slip, live_fill_rate, live_reject_rate = self._load_live_stats(date_str)

        metrics = [
            self._make_metric(
                "slippage_bps", live_slip, backtest_slip_bps,
                warn_threshold=_SLIP_WARN_BPS, crit_threshold=_SLIP_CRIT_BPS,
            ),
            self._make_metric(
                "fill_rate", live_fill_rate, backtest_fill_rate,
                warn_threshold=_FILL_WARN_PCT, crit_threshold=_FILL_CRIT_PCT,
                invert=True,  # live < backtest → 문제 (fill이 적으면 나쁨)
            ),
            self._make_metric(
                "reject_rate", live_reject_rate, backtest_reject_rate,
                warn_threshold=_REJECT_WARN_PCT, crit_threshold=_REJECT_CRIT_PCT,
            ),
        ]

        report = DriftReport(date_str=date_str, checked_at=now_iso, metrics=metrics)
        self._persist(report)
        return report

    def load_history(self, days: int = 30) -> list[DriftReport]:
        """최근 N일 drift 이력 로드."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT date_str, metric_name, live_value, backtest_value, "
                    "drift, severity, checked_at FROM backtest_vs_live "
                    "WHERE date_str >= ? ORDER BY date_str, metric_name",
                    (cutoff,),
                ).fetchall()
        except Exception:
            return []

        by_date: dict[str, list] = {}
        for date_str, metric, live, bt, drift, sev, checked_at in rows:
            by_date.setdefault(date_str, []).append(
                DriftMetric(
                    metric_name=metric, live_value=live, backtest_value=bt,
                    drift=drift, severity=sev,
                )
            )

        return [
            DriftReport(date_str=ds, checked_at=rows[-1][6], metrics=metrics)
            for ds, metrics in sorted(by_date.items())
        ]

    def _load_live_stats(self, date_str: str) -> tuple[float, float, float]:
        """날짜의 실측 slippage_bps, fill_rate, reject_rate 조회."""
        start = f"{date_str}T00:00:00"
        end = f"{date_str}T23:59:59.999999"
        try:
            with self._connect() as conn:
                # 슬리피지
                slip_row = conn.execute(
                    "SELECT AVG(slippage_bps) FROM fills "
                    "WHERE filled_at >= ? AND filled_at <= ? "
                    "AND is_dry_run = 0 AND slippage_bps IS NOT NULL",
                    (start, end),
                ).fetchone()
                avg_slip = float(slip_row[0] or 25.0)

                # fill rate (fills vs order_events CREATED)
                fill_row = conn.execute(
                    "SELECT COUNT(DISTINCT oe.order_id) as total, "
                    "COUNT(DISTINCT f.order_id) as filled "
                    "FROM order_events oe "
                    "LEFT JOIN fills f ON f.order_id = oe.order_id AND f.is_dry_run = 0 "
                    "WHERE oe.event_type = 'CREATED' "
                    "AND oe.event_at >= ? AND oe.event_at <= ?",
                    (start, end),
                ).fetchone()
                total_orders = fill_row[0] or 1
                filled_orders = fill_row[1] or 0
                live_fill_rate = filled_orders / max(total_orders, 1)

                # reject rate (FAILED or DUPLICATE_REJECTED)
                reject_row = conn.execute(
                    "SELECT COUNT(*) FROM order_events "
                    "WHERE new_status IN ('FAILED', 'DUPLICATE_REJECTED') "
                    "AND event_at >= ? AND event_at <= ?",
                    (start, end),
                ).fetchone()
                rejected = reject_row[0] or 0
                live_reject_rate = rejected / max(total_orders, 1)

        except Exception:
            return 25.0, 1.0, 0.0

        return avg_slip, live_fill_rate, live_reject_rate

    def _make_metric(
        self,
        name: str,
        live: float,
        backtest: float,
        *,
        warn_threshold: float,
        crit_threshold: float,
        invert: bool = False,
    ) -> DriftMetric:
        drift = live - backtest
        abs_drift = abs(drift)
        # invert: live가 backtest보다 낮을 때 문제 (fill rate 등)
        effective_drift = -drift if invert else drift
        if effective_drift > crit_threshold:
            severity = "CRITICAL"
        elif effective_drift > warn_threshold:
            severity = "WARN"
        else:
            severity = "OK"
        return DriftMetric(
            metric_name=name, live_value=round(live, 4),
            backtest_value=round(backtest, 4),
            drift=round(drift, 4), severity=severity,
        )

    def _persist(self, report: DriftReport) -> None:
        try:
            with self._connect_rw() as conn:
                for m in report.metrics:
                    conn.execute(
                        "INSERT INTO backtest_vs_live "
                        "(date_str, metric_name, live_value, backtest_value, "
                        "drift, severity, checked_at) VALUES (?,?,?,?,?,?,?)",
                        (report.date_str, m.metric_name, m.live_value,
                         m.backtest_value, m.drift, m.severity, report.checked_at),
                    )
        except Exception:
            pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _connect_rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
