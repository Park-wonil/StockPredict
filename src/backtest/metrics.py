"""성과 지표 계산: CAGR, MDD, Sharpe, Sortino, CVaR, Calmar, Omega, Monte Carlo."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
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
    # CVaR 분포 (시뮬레이션 경로별 CVaR 95% 기준)
    cvar_p50: float = 0.0            # Monte Carlo CVaR 중앙값 (%)
    cvar_p95: float = 0.0            # Monte Carlo CVaR 95th pct — 극단 시나리오 (%)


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
    sim_cvars: list[float] = []  # 경로별 일별 수익률 CVaR 95%

    rng = random.Random(42)  # 재현 가능성
    for _ in range(n_sims):
        shuffled = pnl_list[:]
        rng.shuffle(shuffled)
        equity = initial_capital
        peak = equity
        max_dd = 0.0
        daily_path_returns: list[float] = []
        for pnl in shuffled:
            r = pnl / max(equity, 1.0)
            daily_path_returns.append(r)
            equity += pnl
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak * 100
            if dd > max_dd:
                max_dd = dd
        sim_mdds.append(max_dd)
        sim_returns.append((equity - initial_capital) / initial_capital * 100)
        # CVaR 95%: 최악 5% 수익률의 평균
        if daily_path_returns:
            sorted_r = sorted(daily_path_returns)
            tail_n = max(1, int(0.05 * len(sorted_r)))
            sim_cvars.append(-sum(sorted_r[:tail_n]) / tail_n * 100)
        else:
            sim_cvars.append(0.0)

    sim_mdds.sort()
    sim_returns.sort()
    sim_cvars.sort()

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
        cvar_p50=_pct(sim_cvars, 50),
        cvar_p95=_pct(sim_cvars, 95),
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

    # 고급 리스크 지표
    _, cvar = compute_cvar(daily_returns)
    result.cvar_pct = cvar
    result.calmar_ratio = compute_calmar_ratio(result.cagr_pct or 0.0, result.mdd_pct or 0.0)
    result.omega_ratio = compute_omega_ratio(daily_returns)

    return result


# ── 고급 리스크 지표 ─────────────────────────────────────────────────────────────

def compute_cvar(
    daily_returns: List[float],
    *,
    confidence: float = 0.95,
) -> tuple:
    """
    Historical VaR 와 CVaR(Expected Shortfall)를 계산한다.

    Args:
        daily_returns: 일별 수익률 리스트 (소수 단위, 예: 0.01 = 1% 수익).
        confidence:    신뢰수준 (기본 0.95 = 95%).

    Returns:
        (var_pct, cvar_pct) — 두 값 모두 양수 표시 손실(%단위).
        예: (2.5, 4.1) → VaR 95%=2.5%, CVaR 95%=4.1%.
        데이터 부족(<10개)이면 (0.0, 0.0) 반환.
    """
    if len(daily_returns) < 10:
        return (0.0, 0.0)

    sorted_r = sorted(daily_returns)
    tail_n = max(1, int((1.0 - confidence) * len(sorted_r)))

    var_raw = -sorted_r[tail_n - 1]
    tail = sorted_r[:tail_n]
    cvar_raw = -sum(tail) / len(tail)

    return (round(var_raw * 100, 4), round(cvar_raw * 100, 4))


def compute_calmar_ratio(cagr_pct: float, mdd_pct: float) -> float:
    """Calmar Ratio = CAGR / MDD. MDD 0이면 0 반환."""
    if mdd_pct <= 0:
        return 0.0
    return round(cagr_pct / mdd_pct, 4)


def compute_omega_ratio(
    daily_returns: List[float],
    threshold: float = 0.0,
) -> float:
    """
    Omega Ratio = Σmax(r−t,0) / Σmax(t−r,0).

    threshold=0.0 이면 손익분기 기준. 1.0 초과 시 임계 초과 수익이 미달 손실보다 많음.
    """
    if not daily_returns:
        return 0.0
    gains = sum(max(r - threshold, 0.0) for r in daily_returns)
    losses = sum(max(threshold - r, 0.0) for r in daily_returns)
    if losses < 1e-15:
        return 999.0 if gains > 0 else 1.0
    return round(gains / losses, 4)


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
