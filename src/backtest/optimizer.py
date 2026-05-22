"""Parameter optimization for the Korean gapdown RSI strategy."""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from itertools import product
from pathlib import Path
from typing import Iterable

import pandas as pd

from src.backtest.engine import BacktestEngine, _fetch_ohlcv
from src.backtest.strategy import GapDownRSIQuantStrategy, GapDownRSIStrategy
from src.core.logger import get_logger

_log = get_logger("backtest.optimizer")


@dataclass(frozen=True)
class OptimizationParams:
    gap_threshold_pct: float
    rsi_buy_threshold: float
    take_profit_pct: float
    stop_loss_pct: float


@dataclass
class OptimizationRow:
    rank: int
    score: float
    params: OptimizationParams
    total_return_pct: float
    cagr_pct: float
    mdd_pct: float
    sharpe_ratio: float
    profit_factor: float
    win_rate_pct: float
    expectancy_krw: float
    total_trades: int
    exposure_pct: float
    max_consecutive_losses: int


@dataclass
class WalkForwardRow:
    window: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    train_score: float
    params: OptimizationParams
    test_total_return_pct: float
    test_cagr_pct: float
    test_mdd_pct: float
    test_sharpe_ratio: float
    test_profit_factor: float
    test_win_rate_pct: float
    test_expectancy_krw: float
    test_total_trades: int


@dataclass
class WalkForwardSummary:
    """워크포워드 검증 종합 통계 — 전략 강건성 평가."""
    windows: int
    profitable_windows: int
    robustness_score: float      # 수익 창출 윈도우 비율 (0~1)
    avg_test_return_pct: float
    avg_test_sharpe: float
    avg_test_mdd_pct: float
    total_test_trades: int
    most_common_gap: float       # 학습구간에서 가장 자주 선택된 gap 파라미터
    most_common_rsi: float       # 학습구간에서 가장 자주 선택된 RSI 임계값
    param_stability_pct: float   # 가장 빈번한 파라미터 쌍이 차지하는 비율 (0~1)
    avg_train_score: float       # 학습구간 평균 점수 (과최적화 판단 기준)
    train_test_correlation: float  # 학습/검증 수익률 상관계수 (양수=전략 일관성)


def compute_walk_forward_summary(rows: list[WalkForwardRow]) -> WalkForwardSummary:
    """WalkForwardRow 목록에서 강건성 통계를 계산한다."""
    if not rows:
        return WalkForwardSummary(
            windows=0, profitable_windows=0, robustness_score=0.0,
            avg_test_return_pct=0.0, avg_test_sharpe=0.0, avg_test_mdd_pct=0.0,
            total_test_trades=0, most_common_gap=0.0, most_common_rsi=0.0,
            param_stability_pct=0.0, avg_train_score=0.0, train_test_correlation=0.0,
        )

    profitable = [r for r in rows if r.test_total_return_pct > 0]
    avg_ret = sum(r.test_total_return_pct for r in rows) / len(rows)
    avg_sharpe = sum(r.test_sharpe_ratio for r in rows) / len(rows)
    avg_mdd = sum(r.test_mdd_pct for r in rows) / len(rows)
    total_trades = sum(r.test_total_trades for r in rows)
    avg_train = sum(r.train_score for r in rows) / len(rows)

    # 파라미터 안정성 — (gap, rsi) 쌍의 최빈값
    from collections import Counter
    param_pairs = Counter((r.params.gap_threshold_pct, r.params.rsi_buy_threshold) for r in rows)
    (best_gap, best_rsi), best_count = param_pairs.most_common(1)[0]
    param_stability = best_count / len(rows)

    # 학습/검증 수익률 상관계수 (과최적화 탐지: 음수면 과적합 의심)
    train_rets = [r.train_score for r in rows]
    test_rets = [r.test_total_return_pct for r in rows]
    try:
        import statistics
        if len(rows) >= 3:
            cov = statistics.covariance(train_rets, test_rets)
            sd_train = statistics.stdev(train_rets)
            sd_test = statistics.stdev(test_rets)
            corr = cov / (sd_train * sd_test) if sd_train > 0 and sd_test > 0 else 0.0
        else:
            corr = 0.0
    except Exception:
        corr = 0.0

    return WalkForwardSummary(
        windows=len(rows),
        profitable_windows=len(profitable),
        robustness_score=round(len(profitable) / len(rows), 3),
        avg_test_return_pct=round(avg_ret, 4),
        avg_test_sharpe=round(avg_sharpe, 4),
        avg_test_mdd_pct=round(avg_mdd, 4),
        total_test_trades=total_trades,
        most_common_gap=best_gap,
        most_common_rsi=best_rsi,
        param_stability_pct=round(param_stability, 3),
        avg_train_score=round(avg_train, 4),
        train_test_correlation=round(corr, 4),
    )


def optimize_gapdown_rsi(
    tickers: list[str],
    start_date: date,
    end_date: date,
    *,
    output_dir: Path | str = "reports/quant",
    initial_capital: float = 50_000_000,
    order_amount: float = 1_000_000,
    max_positions: int = 5,
    min_trades: int = 20,
    gap_grid: Iterable[float] = (-1.0, -1.5, -2.0, -2.5, -3.0),
    rsi_grid: Iterable[float] = (25.0, 30.0, 35.0, 40.0),
    take_profit_grid: Iterable[float] = (2.0, 3.0, 4.0),
    stop_loss_grid: Iterable[float] = (1.5, 2.0, 2.5),
    strategy_cls: type | None = None,
) -> list[OptimizationRow]:
    """Run a grid search and persist ranked results.

    strategy_cls: None → GapDownRSIStrategy (기본), GapDownRSIQuantStrategy → 퀀트 다중지표 전략.
    The score deliberately penalizes drawdown and too-few trades.
    """
    StrategyCls = strategy_cls or GapDownRSIStrategy
    strategy_name = getattr(StrategyCls, "name", StrategyCls.__name__)

    tickers = [str(t).zfill(6) for t in tickers if str(t).strip()]
    ohlcv_map = _load_ohlcv_once(tickers, start_date, end_date)
    rows: list[OptimizationRow] = []

    combos = list(product(gap_grid, rsi_grid, take_profit_grid, stop_loss_grid))
    _log.info("파라미터 최적화 시작 | 전략=%s | 조합=%d | 종목=%d",
              strategy_name, len(combos), len(ohlcv_map))

    for gap, rsi, tp, sl in combos:
        strategy = StrategyCls(
            gap_threshold_pct=float(gap),
            rsi_buy_threshold=float(rsi),
            take_profit_pct=float(tp),
            stop_loss_pct=float(sl),
        )
        engine = BacktestEngine(
            strategy=strategy,
            initial_capital=initial_capital,
            order_amount=order_amount,
            max_positions=max_positions,
            tickers=tickers,
        )
        result = engine.run_from_ohlcv(ohlcv_map, start_date, end_date)
        params = OptimizationParams(
            gap_threshold_pct=float(gap),
            rsi_buy_threshold=float(rsi),
            take_profit_pct=float(tp),
            stop_loss_pct=float(sl),
        )
        rows.append(
            OptimizationRow(
                rank=0,
                score=_score_result(result, min_trades=min_trades),
                params=params,
                total_return_pct=float(result.total_return_pct or 0.0),
                cagr_pct=float(result.cagr_pct or 0.0),
                mdd_pct=float(result.mdd_pct or 0.0),
                sharpe_ratio=float(result.sharpe_ratio or 0.0),
                profit_factor=float(result.profit_factor or 0.0),
                win_rate_pct=float(result.win_rate_pct or 0.0),
                expectancy_krw=float(result.expectancy_krw or 0.0),
                total_trades=result.total_trades,
                exposure_pct=float(result.exposure_pct or 0.0),
                max_consecutive_losses=int(result.max_consecutive_losses or 0),
            )
        )

    rows.sort(key=lambda r: r.score, reverse=True)
    for idx, row in enumerate(rows, start=1):
        row.rank = idx
    _write_results(rows, Path(output_dir), start_date, end_date, len(ohlcv_map),
                   strategy_name=strategy_name)
    return rows


def walk_forward_gapdown_rsi(
    tickers: list[str],
    start_date: date,
    end_date: date,
    *,
    output_dir: Path | str = "reports/quant",
    initial_capital: float = 50_000_000,
    order_amount: float = 1_000_000,
    max_positions: int = 5,
    train_days: int = 180,
    test_days: int = 30,
    min_trades: int = 10,
    gap_grid: Iterable[float] = (-1.0, -1.5, -2.0, -2.5, -3.0),
    rsi_grid: Iterable[float] = (25.0, 30.0, 35.0, 40.0),
    take_profit_grid: Iterable[float] = (2.0, 3.0, 4.0),
    stop_loss_grid: Iterable[float] = (1.5, 2.0, 2.5),
    strategy_cls: type | None = None,
) -> tuple[list[WalkForwardRow], WalkForwardSummary]:
    """Walk-forward validation for the gapdown RSI strategy.

    Returns (rows, summary). summary contains robustness score and parameter stability.
    strategy_cls: None → GapDownRSIStrategy, GapDownRSIQuantStrategy → 퀀트 다중지표.
    """
    StrategyCls = strategy_cls or GapDownRSIStrategy
    strategy_name = getattr(StrategyCls, "name", StrategyCls.__name__)
    tickers = [str(t).zfill(6) for t in tickers if str(t).strip()]
    ohlcv_map = _load_ohlcv_once(tickers, start_date, end_date)
    combos = list(product(gap_grid, rsi_grid, take_profit_grid, stop_loss_grid))
    _log.info("워크포워드 검증 시작 | 전략=%s | 조합=%d | train=%dd test=%dd",
              strategy_name, len(combos), train_days, test_days)
    rows: list[WalkForwardRow] = []

    train_start = start_date
    window = 1
    while True:
        train_end = train_start + timedelta(days=train_days)
        test_start = train_end + timedelta(days=1)
        test_end = min(test_start + timedelta(days=test_days - 1), end_date)
        if test_start > end_date:
            break

        best_row: OptimizationRow | None = None
        for gap, rsi, tp, sl in combos:
            result = _run_params(
                ohlcv_map,
                train_start,
                train_end,
                gap=float(gap),
                rsi=float(rsi),
                tp=float(tp),
                sl=float(sl),
                initial_capital=initial_capital,
                order_amount=order_amount,
                max_positions=max_positions,
                tickers=tickers,
                strategy_cls=StrategyCls,
            )
            row = _result_to_row(
                result,
                OptimizationParams(float(gap), float(rsi), float(tp), float(sl)),
                min_trades=min_trades,
            )
            if best_row is None or row.score > best_row.score:
                best_row = row

        if best_row is None:
            break
        if best_row.total_trades <= 0:
            _log.warning(
                "워크포워드 %d 스킵 | train=%s~%s | 학습구간 거래 0건",
                window, train_start, train_end,
            )
            window += 1
            train_start = train_start + timedelta(days=test_days)
            continue

        p = best_row.params
        test_result = _run_params(
            ohlcv_map,
            test_start,
            test_end,
            gap=p.gap_threshold_pct,
            rsi=p.rsi_buy_threshold,
            tp=p.take_profit_pct,
            sl=p.stop_loss_pct,
            initial_capital=initial_capital,
            order_amount=order_amount,
            max_positions=max_positions,
            tickers=tickers,
            strategy_cls=StrategyCls,
        )
        rows.append(
            WalkForwardRow(
                window=window,
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
                train_score=best_row.score,
                params=p,
                test_total_return_pct=float(test_result.total_return_pct or 0.0),
                test_cagr_pct=float(test_result.cagr_pct or 0.0),
                test_mdd_pct=float(test_result.mdd_pct or 0.0),
                test_sharpe_ratio=float(test_result.sharpe_ratio or 0.0),
                test_profit_factor=float(test_result.profit_factor or 0.0),
                test_win_rate_pct=float(test_result.win_rate_pct or 0.0),
                test_expectancy_krw=float(test_result.expectancy_krw or 0.0),
                test_total_trades=test_result.total_trades,
            )
        )
        _log.info(
            "워크포워드 %d | train=%s~%s test=%s~%s | gap=%.1f RSI=%.0f TP=%.1f SL=%.1f | test_return=%+.2f%% trades=%d",
            window,
            train_start,
            train_end,
            test_start,
            test_end,
            p.gap_threshold_pct,
            p.rsi_buy_threshold,
            p.take_profit_pct,
            p.stop_loss_pct,
            test_result.total_return_pct or 0.0,
            test_result.total_trades,
        )

        window += 1
        train_start = train_start + timedelta(days=test_days)

    summary = compute_walk_forward_summary(rows)
    _log.info(
        "워크포워드 완료 | 윈도우=%d | 강건성=%.0f%% | 파라미터안정성=%.0f%% | "
        "avg_return=%+.2f%% | train_test_corr=%.2f",
        summary.windows,
        summary.robustness_score * 100,
        summary.param_stability_pct * 100,
        summary.avg_test_return_pct,
        summary.train_test_correlation,
    )
    _write_walk_forward_results(rows, Path(output_dir), start_date, end_date, len(ohlcv_map),
                                summary=summary, strategy_name=strategy_name)
    return rows, summary


def _run_params(
    ohlcv_map: dict[str, pd.DataFrame],
    start_date: date,
    end_date: date,
    *,
    gap: float,
    rsi: float,
    tp: float,
    sl: float,
    initial_capital: float,
    order_amount: float,
    max_positions: int,
    tickers: list[str],
    strategy_cls: type | None = None,
):
    StrategyCls = strategy_cls or GapDownRSIStrategy
    strategy = StrategyCls(
        gap_threshold_pct=gap,
        rsi_buy_threshold=rsi,
        take_profit_pct=tp,
        stop_loss_pct=sl,
    )
    engine = BacktestEngine(
        strategy=strategy,
        initial_capital=initial_capital,
        order_amount=order_amount,
        max_positions=max_positions,
        tickers=tickers,
    )
    return engine.run_from_ohlcv(ohlcv_map, start_date, end_date)


def _result_to_row(
    result,
    params: OptimizationParams,
    *,
    min_trades: int,
) -> OptimizationRow:
    return OptimizationRow(
        rank=0,
        score=_score_result(result, min_trades=min_trades),
        params=params,
        total_return_pct=float(result.total_return_pct or 0.0),
        cagr_pct=float(result.cagr_pct or 0.0),
        mdd_pct=float(result.mdd_pct or 0.0),
        sharpe_ratio=float(result.sharpe_ratio or 0.0),
        profit_factor=float(result.profit_factor or 0.0),
        win_rate_pct=float(result.win_rate_pct or 0.0),
        expectancy_krw=float(result.expectancy_krw or 0.0),
        total_trades=result.total_trades,
        exposure_pct=float(result.exposure_pct or 0.0),
        max_consecutive_losses=int(result.max_consecutive_losses or 0),
    )


def _load_ohlcv_once(
    tickers: list[str],
    start_date: date,
    end_date: date,
) -> dict[str, pd.DataFrame]:
    data_start = (start_date - timedelta(days=80)).strftime("%Y%m%d")
    data_end = end_date.strftime("%Y%m%d")
    ohlcv_map: dict[str, pd.DataFrame] = {}
    for ticker in tickers:
        df = _fetch_ohlcv(ticker, data_start, data_end)
        if not df.empty:
            ohlcv_map[ticker] = df
    _log.info("OHLCV 로드 완료: %d/%d종목", len(ohlcv_map), len(tickers))
    return ohlcv_map


def _score_result(result, *, min_trades: int) -> float:
    if result.total_trades <= 0:
        return -9999.0
    trade_penalty = max(0, min_trades - result.total_trades) * 2.0
    drawdown = float(result.mdd_pct or 0.0)
    sharpe = float(result.sharpe_ratio or 0.0)
    pf = min(float(result.profit_factor or 0.0), 5.0)
    cagr = float(result.cagr_pct or 0.0)
    expectancy = float(result.expectancy_krw or 0.0) / 10_000
    return round(cagr + sharpe * 5 + pf * 3 + expectancy - drawdown * 1.5 - trade_penalty, 4)


def _write_results(
    rows: list[OptimizationRow],
    output_dir: Path,
    start_date: date,
    end_date: date,
    loaded_tickers: int,
    *,
    strategy_name: str = "gapdown_rsi",
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{start_date:%Y%m%d}_{end_date:%Y%m%d}"
    safe_name = strategy_name.replace(" ", "_").replace("(", "").replace(")", "")
    csv_path = output_dir / f"{safe_name}_optimization_{stamp}.csv"
    json_path = output_dir / f"{safe_name}_optimization_{stamp}.json"

    flat_rows = []
    for row in rows:
        item = asdict(row)
        params = item.pop("params")
        flat_rows.append({**item, **params})

    if flat_rows:
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(flat_rows[0].keys()))
            writer.writeheader()
            writer.writerows(flat_rows)

    payload = {
        "strategy": strategy_name,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "loaded_tickers": loaded_tickers,
        "top": flat_rows[:20],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _log.info("최적화 결과 저장: %s / %s", csv_path, json_path)


def _write_walk_forward_results(
    rows: list[WalkForwardRow],
    output_dir: Path,
    start_date: date,
    end_date: date,
    loaded_tickers: int,
    *,
    summary: WalkForwardSummary | None = None,
    strategy_name: str = "gapdown_rsi",
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{start_date:%Y%m%d}_{end_date:%Y%m%d}"
    safe_name = strategy_name.replace(" ", "_").replace("(", "").replace(")", "")
    csv_path = output_dir / f"{safe_name}_walkforward_{stamp}.csv"
    json_path = output_dir / f"{safe_name}_walkforward_{stamp}.json"

    flat_rows = []
    for row in rows:
        item = asdict(row)
        params = item.pop("params")
        flat_rows.append({**item, **params})

    if flat_rows:
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(flat_rows[0].keys()))
            writer.writeheader()
            writer.writerows(flat_rows)

    summary_dict = asdict(summary) if summary else {}
    payload = {
        "strategy": strategy_name,
        "mode": "walk_forward",
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "loaded_tickers": loaded_tickers,
        "summary": summary_dict,
        "rows": flat_rows,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    _log.info("워크포워드 결과 저장: %s / %s", csv_path, json_path)
