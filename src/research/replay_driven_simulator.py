"""ReplayDrivenSimulator — broker_event_journal replay 기반 결정론적 시뮬레이션.

원칙:
  같은 journal 데이터 → 같은 시뮬레이션 결과 (determinism)

동작:
  1. broker_event_journal에서 날짜 범위 이벤트 로드
  2. ticker·date별 실제 fill 이벤트 인덱스 생성
  3. 전략 신호가 발생하면 당일 실제 fill 존재 시 → 실제 가격 사용
     실제 fill 없으면 → 낙관적 가정 적용 (시가)
  4. fill이 있는 것 = 실제로 주문이 들어간 날 → "signal alignment"

이 시뮬레이터는 전략 신호와 실제 체결의 alignment를 검증하는 데 사용한다.
"오늘 신호가 나왔을 때 실제로 체결된 건 있었나?"

사용법:
    sim = ReplayDrivenSimulator(start="2026-01-01", end="2026-05-24")
    result = sim.run(strategy, ohlcv_map)
"""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from src.backtest.models import BacktestResult, DailySnapshot, Trade
from src.backtest.metrics import compute_metrics

_log = logging.getLogger("research.replay_driven_simulator")
_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"


@dataclass(frozen=True)
class JournalFill:
    seq_id: int
    order_no: str
    ticker: str
    side: str
    filled_qty: int
    avg_fill_price: float
    journaled_at: str
    is_backfill: bool


@dataclass
class ReplaySimResult:
    """replay 기반 시뮬레이션 결과."""
    backtest_result: BacktestResult
    signal_dates: int            # 전략 신호 발생 건수
    journal_matched: int         # 실제 fill이 있는 날 신호와 매칭된 건수
    journal_unmatched: int       # 신호는 있지만 실제 fill 없는 건수 (signal leakage)
    fill_price_diff_bps: list[float]  # matched 신호에서 실제 vs 시가 가격 차이

    @property
    def match_rate(self) -> float:
        return self.journal_matched / max(self.signal_dates, 1)

    def summary(self) -> str:
        avg_diff = (
            sum(self.fill_price_diff_bps) / len(self.fill_price_diff_bps)
            if self.fill_price_diff_bps else 0.0
        )
        return (
            f"[REPLAY] signal={self.signal_dates} matched={self.journal_matched} "
            f"({self.match_rate:.1%}) unmatched={self.journal_unmatched} "
            f"avg_price_diff={avg_diff:.1f}bps"
        )


class ReplayDrivenSimulator:
    """broker_event_journal replay → 결정론적 시뮬레이션.

    Args:
        start_date: 재생 시작일 (YYYY-MM-DD)
        end_date:   재생 종료일
        use_real_price: True이면 journal fill 가격을, False이면 시가를 사용
    """

    def __init__(
        self,
        start_date: str,
        end_date: str,
        *,
        db_path: Path = _DB_PATH,
        use_real_price: bool = True,
    ) -> None:
        self._start = start_date
        self._end = end_date
        self._db_path = db_path
        self._use_real_price = use_real_price
        self._journal_index: Optional[dict[tuple[str, str], list[JournalFill]]] = None

    def load_journal(self) -> int:
        """날짜 범위 journal 로드 → ticker·date 인덱스 생성."""
        fills = list(self._query_journal())
        index: dict[tuple[str, str], list[JournalFill]] = {}
        for f in fills:
            date_str = f.journaled_at[:10]
            key = (f.ticker, date_str)
            index.setdefault(key, []).append(f)
        self._journal_index = index
        _log.info("[REPLAY] journal 로드 %d건 (ticker×date %d조합)", len(fills), len(index))
        return len(fills)

    def run(
        self,
        strategy,
        ohlcv_map: Dict[str, "pd.DataFrame"],
        *,
        initial_capital: float = 10_000_000,
        order_amount: float = 1_000_000,
        max_positions: int = 5,
        commission_pct: float = 0.015,
        tax_pct: float = 0.18,
    ) -> ReplaySimResult:
        """전략 신호 + journal fill 매칭 시뮬레이션."""
        if self._journal_index is None:
            self.load_journal()

        start = date.fromisoformat(self._start)
        end = date.fromisoformat(self._end)
        trading_days = sorted({
            d for df in ohlcv_map.values()
            for d in df["date"] if start <= d <= end
        })

        cash = initial_capital
        open_positions: Dict[str, tuple] = {}
        trades: List[Trade] = []
        snapshots: List[DailySnapshot] = []
        signal_dates = 0
        journal_matched = 0
        journal_unmatched = 0
        price_diffs: list[float] = []

        def buy_fee(v): return v * commission_pct / 100
        def sell_fee(v): return v * (commission_pct + tax_pct) / 100

        for today in trading_days:
            daily_pnl = 0.0
            # 청산
            closed = []
            for ticker, (entry_p, qty, entry_date) in open_positions.items():
                df = ohlcv_map.get(ticker)
                if df is None:
                    continue
                row = df[df["date"] == today]
                if row.empty:
                    continue
                exit_p, reason = strategy.exit_price(entry_p, row.iloc[0])
                pnl = (exit_p - entry_p) * qty - buy_fee(entry_p * qty) - sell_fee(exit_p * qty)
                daily_pnl += pnl
                cash += exit_p * qty - sell_fee(exit_p * qty)
                trades.append(Trade(
                    ticker=ticker, entry_date=entry_date, exit_date=today,
                    entry_price=entry_p, exit_price=exit_p, quantity=qty,
                    exit_reason=reason, fee=buy_fee(entry_p * qty) + sell_fee(exit_p * qty),
                ))
                closed.append(ticker)
            for t in closed:
                del open_positions[t]

            # 진입
            slots = max_positions - len(open_positions)
            if slots > 0:
                for ticker, df in ohlcv_map.items():
                    if ticker in open_positions or slots <= 0:
                        continue
                    sig = strategy.generate_signals(ticker, df, today)
                    if sig != "BUY":
                        continue
                    today_row = df[df["date"] == today]
                    if today_row.empty:
                        continue
                    signal_dates += 1
                    open_price = float(today_row.iloc[0]["open"])

                    # journal lookup
                    date_str = today.isoformat()
                    journal_fills = (self._journal_index or {}).get((ticker, date_str), [])
                    buy_fills = [f for f in journal_fills if f.side == "BUY"]

                    if buy_fills and self._use_real_price:
                        # 실제 fill 가격 사용
                        real_fill = buy_fills[0]
                        entry_p = real_fill.avg_fill_price
                        diff_bps = (entry_p - open_price) / open_price * 10_000
                        price_diffs.append(diff_bps)
                        journal_matched += 1
                    else:
                        # 시가 fallback
                        entry_p = open_price
                        if not buy_fills:
                            journal_unmatched += 1

                    qty = max(1, int(order_amount / max(entry_p, 1)))
                    cost = entry_p * qty + buy_fee(entry_p * qty)
                    if cost > cash:
                        continue
                    cash -= cost
                    open_positions[ticker] = (entry_p, qty, today)
                    slots -= 1

            # 스냅샷
            pos_val = sum(
                float(ohlcv_map[t][ohlcv_map[t]["date"] <= today].iloc[-1]["close"]) * qty
                for t, (_, qty, _) in open_positions.items()
                if t in ohlcv_map and not ohlcv_map[t][ohlcv_map[t]["date"] <= today].empty
            )
            snapshots.append(DailySnapshot(
                date=today, portfolio_value=cash + pos_val,
                cash=cash, open_positions=len(open_positions), daily_pnl=daily_pnl,
            ))

        bt_result = BacktestResult(
            strategy_name=f"{strategy.name}[replay_driven]",
            start_date=start, end_date=end,
            initial_capital=initial_capital, final_capital=cash,
            trades=trades, daily_snapshots=snapshots,
        )
        compute_metrics(bt_result)

        return ReplaySimResult(
            backtest_result=bt_result,
            signal_dates=signal_dates,
            journal_matched=journal_matched,
            journal_unmatched=journal_unmatched,
            fill_price_diff_bps=price_diffs,
        )

    def _query_journal(self) -> Iterator[JournalFill]:
        start_iso = f"{self._start}T00:00:00"
        end_iso = f"{self._end}T23:59:59.999999"
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT seq_id, order_no, ticker, side, filled_qty, avg_fill_price, "
                    "journaled_at, is_backfill FROM broker_event_journal "
                    "WHERE journaled_at >= ? AND journaled_at <= ? "
                    "AND event_type IN ('FILL', 'PARTIAL_FILL') "
                    "ORDER BY seq_id",
                    (start_iso, end_iso),
                ).fetchall()
        except Exception as e:
            _log.warning("[REPLAY] journal 쿼리 실패: %s", e)
            return
        for row in rows:
            yield JournalFill(
                seq_id=row[0], order_no=row[1], ticker=row[2], side=row[3],
                filled_qty=row[4], avg_fill_price=row[5],
                journaled_at=row[6], is_backfill=bool(row[7]),
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn
