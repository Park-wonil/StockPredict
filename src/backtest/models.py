"""백테스트 데이터 모델."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional


@dataclass
class Trade:
    ticker: str
    entry_date: date
    exit_date: date
    entry_price: float
    exit_price: float
    quantity: int
    exit_reason: str  # "take_profit" | "stop_loss" | "eod" | "eod_forced"
    fee: float = 0.0  # 매수 수수료 + 매도 수수료 + 거래세 합계 (KRW)

    @property
    def pnl(self) -> float:
        return (self.exit_price - self.entry_price) * self.quantity - self.fee

    @property
    def pnl_pct(self) -> float:
        cost = self.entry_price * self.quantity
        if cost == 0:
            return 0.0
        return self.pnl / cost * 100

    @property
    def is_win(self) -> bool:
        return self.pnl > 0


@dataclass
class DailySnapshot:
    date: date
    portfolio_value: float
    cash: float
    open_positions: int
    daily_pnl: float


@dataclass
class BacktestResult:
    strategy_name: str
    start_date: date
    end_date: date
    initial_capital: float
    final_capital: float
    trades: List[Trade]
    daily_snapshots: List[DailySnapshot]

    # ── 성과 지표 (metrics.py에서 채워짐) ────────────────────────────────
    cagr_pct: Optional[float] = None
    mdd_pct: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    sortino_ratio: Optional[float] = None
    win_rate_pct: Optional[float] = None
    profit_factor: Optional[float] = None
    expectancy_krw: Optional[float] = None
    total_return_pct: Optional[float] = None
    exposure_pct: Optional[float] = None
    avg_trade_pnl_pct: Optional[float] = None
    max_consecutive_losses: Optional[int] = None
    # ── 고급 리스크 지표 (compute_metrics에서 채워짐) ─────────────────────────
    cvar_pct: Optional[float] = None          # CVaR 95% (Expected Shortfall), 양수 = 손실
    calmar_ratio: Optional[float] = None      # CAGR / MDD
    omega_ratio: Optional[float] = None       # Ω(0) — 손익분기 초과 수익 비율

    @property
    def total_trades(self) -> int:
        return len(self.trades)

    @property
    def winning_trades(self) -> int:
        return sum(1 for t in self.trades if t.is_win)

    @property
    def losing_trades(self) -> int:
        return self.total_trades - self.winning_trades

    def summary(self) -> str:
        lines = [
            f"전략: {self.strategy_name}",
            f"기간: {self.start_date} ~ {self.end_date}",
            f"초기자본: {self.initial_capital:,.0f}원 → 최종: {self.final_capital:,.0f}원",
            f"총 수익률:   {self.total_return_pct:+.2f}%",
            f"CAGR:        {self.cagr_pct:+.2f}%",
            f"MDD:         {self.mdd_pct:.2f}%",
            f"Sharpe:      {self.sharpe_ratio:.3f}",
            f"Sortino:     {self.sortino_ratio:.3f}",
            f"승률:        {self.win_rate_pct:.1f}%  ({self.winning_trades}승 {self.losing_trades}패)",
            f"Profit Factor: {self.profit_factor:.2f}",
            f"기대값:      {self.expectancy_krw:+,.0f}원/거래",
            f"최대연속손실: {self.max_consecutive_losses}회",
            f"시장노출도:  {self.exposure_pct:.1f}%",
            f"총 거래:     {self.total_trades}회",
        ]
        return "\n".join(lines)
