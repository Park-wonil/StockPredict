"""성과 지표 계산: CAGR, MDD, Sharpe, Sortino, Win Rate, Profit Factor, Monte Carlo."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import List

from src.backtest.models import BacktestResult, DailySnapshot, Trade


@dataclass
class MonteCarloResult:
    """Monte Carlo 부트스트랩 검증 결과."""
    n_simulations: int
    total_trades: int
    # 최대낙폭 분포 백분위수
    mdd_p5: float    # 5th pct  (낙관적 시나리오)
    mdd_p25: float
    mdd_p50: float   # 중앙값
    mdd_p75: float
    mdd_p95: float   # 95th pct (극단적 비관 시나리오)
    # 최종 수익률 분포 백분위수
    return_p5: float
    return_p25: float
    return_p50: float
    return_p75: float
    return_p95: float
    # 전략 유의성 — 실제 순서로 달성한 수익률이 랜덤 분포에서 몇 %ile?
    actual_return_pct: float
    actual_return_percentile: float  # 높을수록 시계열 구조가 유리 (알파 존재 가능성)
    prob_positive: float             # 랜덤 순서에서 수익 발생 확률
    prob_outperform_actual: float    # 랜덤이 실제보다 좋을 확률 (낮을수록 전략 우월)


def monte_carlo_simulation(
    trades: List[Trade],
    *,
    n_sims: int = 5_000,
    initial_capital: float = 50_000_000,
) -> MonteCarloResult:
    """거래 순서를 무작위로 섞어 전략의 강건성을 검증한다.

    거래 결과 P&L(절대금액)을 n_sims회 무작위 순열로 재배치한 후
    각 순열의 MDD와 최종 수익률 분포를 계산한다.
    실제 순서보다 좋은 결과가 드물수록 시계열 알파가 있다는 의미.
    """
    if not trades or len(trades) < 5:
        zero = MonteCarloResult(
            n_simulations=0, total_trades=len(trades),
            mdd_p5=0.0, mdd_p25=0.0, mdd_p50=0.0, mdd_p75=0.0, mdd_p95=0.0,
            return_p5=0.0, return_p25=0.0, return_p50=0.0, return_p75=0.0, return_p95=0.0,
            actual_return_pct=0.0, actual_return_percentile=0.0,
            prob_positive=0.0, prob_outperform_actual=0.0,
        )
        return zero

    pnl_list = [t.pnl for t in trades]
    actual_return = (sum(pnl_list) / initial_capital) * 100

    sim_mdds: list[float] = []
    sim_returns: list[float] = []

    rng = random.Random(42)  # 재현 가능성
    for _ in range(n_sims):
        shuffled = pnl_list[:]
        rng.shuffle(shuffled)
        equity = initial_capital
        peak = equity
        max_dd = 0.0
        for pnl in shuffled:
            equity += pnl
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak * 100
            if dd > max_dd:
                max_dd = dd
        sim_mdds.append(max_dd)
        sim_returns.append((equity - initial_capital) / initial_capital * 100)

    sim_mdds.sort()
    sim_returns.sort()

    n = len(sim_mdds)

    def _pct(lst: list[float], p: float) -> float:
        idx = max(0, min(n - 1, int(p / 100 * n)))
        return round(lst[idx], 4)

    actual_pct = sum(1 for r in sim_returns if r <= actual_return) / n * 100
    prob_pos = sum(1 for r in sim_returns if r > 0) / n
    prob_out = sum(1 for r in sim_returns if r > actual_return) / n

    return MonteCarloResult(
        n_simulations=n_sims,
        total_trades=len(trades),
        mdd_p5=_pct(sim_mdds, 5),
        mdd_p25=_pct(sim_mdds, 25),
        mdd_p50=_pct(sim_mdds, 50),
        mdd_p75=_pct(sim_mdds, 75),
        mdd_p95=_pct(sim_mdds, 95),
        return_p5=_pct(sim_returns, 5),
        return_p25=_pct(sim_returns, 25),
        return_p50=_pct(sim_returns, 50),
        return_p75=_pct(sim_returns, 75),
        return_p95=_pct(sim_returns, 95),
        actual_return_pct=round(actual_return, 4),
        actual_return_percentile=round(actual_pct, 2),
        prob_positive=round(prob_pos, 4),
        prob_outperform_actual=round(prob_out, 4),
    )


def compute_metrics(result: BacktestResult) -> BacktestResult:
    snapshots = result.daily_snapshots
    trades = result.trades

    values = [s.portfolio_value for s in snapshots]
    daily_returns = _daily_returns(values)

    years = _years(result.start_date, result.end_date)

    result.total_return_pct = (
        (result.final_capital - result.initial_capital) / result.initial_capital * 100
    )
    result.cagr_pct = _cagr(result.initial_capital, result.final_capital, years)
    result.mdd_pct = _mdd(values)
    result.sharpe_ratio = _sharpe(daily_returns)
    result.sortino_ratio = _sortino(daily_returns)
    result.win_rate_pct = _win_rate(trades)
    result.profit_factor = _profit_factor(trades)
    result.expectancy_krw = _expectancy(trades)
    result.avg_trade_pnl_pct = _avg_trade_pnl_pct(trades)
    result.max_consecutive_losses = _max_consecutive_losses(trades)
    result.exposure_pct = _exposure(snapshots)

    return result


# ── 내부 계산 함수 ─────────────────────────────────────────────────────────────

def _daily_returns(values: List[float]) -> List[float]:
    returns = []
    for i in range(1, len(values)):
        if values[i - 1] > 0:
            returns.append((values[i] - values[i - 1]) / values[i - 1])
    return returns


def _years(start, end) -> float:
    days = (end - start).days
    return max(days / 365.25, 1 / 365.25)


def _cagr(initial: float, final: float, years: float) -> float:
    if initial <= 0 or final <= 0:
        return 0.0
    return ((final / initial) ** (1 / years) - 1) * 100


def _mdd(values: List[float]) -> float:
    if not values:
        return 0.0
    peak = values[0]
    max_drawdown = 0.0
    for v in values:
        if v > peak:
            peak = v
        dd = (peak - v) / peak * 100
        if dd > max_drawdown:
            max_drawdown = dd
    return max_drawdown


def _sharpe(daily_returns: List[float], risk_free_annual: float = 0.03) -> float:
    if len(daily_returns) < 2:
        return 0.0
    rf_daily = risk_free_annual / 252
    excess = [r - rf_daily for r in daily_returns]
    mean = sum(excess) / len(excess)
    variance = sum((r - mean) ** 2 for r in excess) / (len(excess) - 1)
    std = math.sqrt(variance)
    if std == 0:
        return 0.0
    return (mean / std) * math.sqrt(252)


def _sortino(daily_returns: List[float], risk_free_annual: float = 0.03) -> float:
    if len(daily_returns) < 2:
        return 0.0
    rf_daily = risk_free_annual / 252
    excess = [r - rf_daily for r in daily_returns]
    mean = sum(excess) / len(excess)
    downside = [r for r in excess if r < 0]
    if not downside:
        return 999.0  # 손실 없음
    downside_var = sum(r ** 2 for r in downside) / len(downside)
    downside_std = math.sqrt(downside_var)
    if downside_std == 0:
        return 0.0
    return (mean / downside_std) * math.sqrt(252)


def _win_rate(trades: List[Trade]) -> float:
    if not trades:
        return 0.0
    return sum(1 for t in trades if t.is_win) / len(trades) * 100


def _profit_factor(trades: List[Trade]) -> float:
    if not trades:
        return 0.0
    gross_profit = sum(t.pnl for t in trades if t.pnl > 0)
    gross_loss = abs(sum(t.pnl for t in trades if t.pnl < 0))
    if gross_profit <= 0:
        return 0.0
    if gross_loss == 0:
        return 999.0
    return gross_profit / gross_loss


def _expectancy(trades: List[Trade]) -> float:
    if not trades:
        return 0.0
    return sum(t.pnl for t in trades) / len(trades)


def _avg_trade_pnl_pct(trades: List[Trade]) -> float:
    if not trades:
        return 0.0
    return sum(t.pnl_pct for t in trades) / len(trades)


def _max_consecutive_losses(trades: List[Trade]) -> int:
    max_streak = 0
    streak = 0
    for t in trades:
        if not t.is_win:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0
    return max_streak


def _exposure(snapshots: List[DailySnapshot]) -> float:
    """포지션 보유 일수 / 전체 일수 × 100."""
    if not snapshots:
        return 0.0
    active = sum(1 for s in snapshots if s.open_positions > 0)
    return active / len(snapshots) * 100
