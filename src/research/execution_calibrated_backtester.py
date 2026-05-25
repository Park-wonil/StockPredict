"""ExecutionCalibratedBacktester — 실측 execution truth로 보정된 백테스터.

현재 BacktestEngine 한계:
  - slippage_pct=0.05% 고정 (실측: ticker마다 10~130bps 범위)
  - 100% 즉시 체결 가정 (실측: 72% 완전체결, 28% 부분/취소)
  - 체결 지연 없음 (실측: 평균 1.8s, VI 때 5s+)
  - policy reject 없음 (실측: VI_HEAVY 55% 거부)
  - 스프레드 비용 없음

이 클래스는 BacktestEngine.run_from_ohlcv()를 래핑하지 않고
독자적으로 시뮬레이션 루프를 구현해 위 모든 보정을 적용한다.

보정 파이프라인:
  1. 신호 생성 → 2. policy reject 적용 → 3. partial fill 시뮬레이션
  4. latency jitter + price drift 적용 → 5. realized slippage 적용
  6. spread cost 적용 → 7. toxicity check (regime에 따른 추가 슬리피지)

결과: CalibratedBacktestResult (BacktestResult 확장)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional

import pandas as pd

from src.backtest.engine import BacktestEngine, _fetch_ohlcv
from src.backtest.metrics import compute_metrics
from src.backtest.models import BacktestResult, DailySnapshot, Trade
from src.research.realized_slippage_model import RealizedSlippageModel
from src.research.partial_fill_simulator import PartialFillSimulator
from src.research.toxicity_aware_execution_simulator import ToxicityAwareExecutionSimulator
from src.research.event_timing_replay_engine import EventTimingReplayEngine

_log = logging.getLogger("research.execution_calibrated_backtester")


@dataclass
class CalibrationStats:
    """백테스트 실행 중 보정 통계."""
    total_signals: int = 0
    rejected_signals: int = 0
    partial_fills: int = 0
    full_fills: int = 0
    avg_slippage_bps: float = 0.0
    avg_latency_sec: float = 0.0
    toxicity_events: int = 0   # EXTREME/HIGH toxicity 체결

    @property
    def reject_rate(self) -> float:
        return self.rejected_signals / max(self.total_signals, 1)

    @property
    def partial_fill_rate(self) -> float:
        filled = self.partial_fills + self.full_fills
        return self.partial_fills / max(filled, 1)


@dataclass
class CalibratedBacktestResult:
    raw_result: BacktestResult          # 보정 전 원본
    calibrated_result: BacktestResult   # 보정 후
    calibration_stats: CalibrationStats
    slippage_model_summary: dict = field(default_factory=dict)
    partial_fill_stats: dict = field(default_factory=dict)

    def summary(self) -> str:
        r = self.calibrated_result
        s = self.calibration_stats
        raw = self.raw_result
        lines = [
            "=== Calibrated Backtest Result ===",
            f"기간: {r.start_date} ~ {r.end_date}",
            "",
            "[보정 전] 수익률: {:.2f}%  Sharpe: {:.3f}".format(
                raw.total_return_pct or 0, raw.sharpe_ratio or 0
            ),
            "[보정 후] 수익률: {:.2f}%  Sharpe: {:.3f}".format(
                r.total_return_pct or 0, r.sharpe_ratio or 0
            ),
            "",
            f"Signal: {s.total_signals}건  거부: {s.rejected_signals}건 ({s.reject_rate:.1%})",
            f"완전체결: {s.full_fills}건  부분체결: {s.partial_fills}건 ({s.partial_fill_rate:.1%})",
            f"평균슬리피지: {s.avg_slippage_bps:.1f}bps  평균지연: {s.avg_latency_sec:.2f}s",
            f"독성이벤트: {s.toxicity_events}건",
        ]
        return "\n".join(lines)


class ExecutionCalibratedBacktester:
    """실측 execution reality를 백테스트에 직접 연결.

    사용법:
        slippage_model = RealizedSlippageModel()
        slippage_model.calibrate()
        partial_sim = PartialFillSimulator(seed=42)
        partial_sim.calibrate()

        backtester = ExecutionCalibratedBacktester(
            engine=BacktestEngine(),
            slippage_model=slippage_model,
            partial_fill_sim=partial_sim,
        )
        result = backtester.run(start_date, end_date, regime="NORMAL")
    """

    def __init__(
        self,
        engine: BacktestEngine,
        *,
        slippage_model: Optional[RealizedSlippageModel] = None,
        partial_fill_sim: Optional[PartialFillSimulator] = None,
        toxicity_sim: Optional[ToxicityAwareExecutionSimulator] = None,
        timing_engine: Optional[EventTimingReplayEngine] = None,
        slippage_percentile: int = 50,    # p50 기본 (p95 = stress test)
        apply_reject: bool = True,        # policy reject 시뮬레이션 여부
    ) -> None:
        self._engine = engine
        self._slippage = slippage_model or RealizedSlippageModel()
        self._partial = partial_fill_sim or PartialFillSimulator()
        self._toxicity = toxicity_sim or ToxicityAwareExecutionSimulator()
        self._timing = timing_engine or EventTimingReplayEngine()
        self._slip_pct = slippage_percentile
        self._apply_reject = apply_reject

    def run(
        self,
        start_date: date,
        end_date: date,
        *,
        regime: str = "NORMAL",
        daily_vol_pct: float = 2.0,
        adv_map: Optional[Dict[str, float]] = None,  # ticker → ADV KRW
    ) -> CalibratedBacktestResult:
        """보정된 백테스트 실행.

        Args:
            regime: 백테스트 기간 대표 레짐 (rolling 적용 시 date→regime map 확장 예정)
            daily_vol_pct: 일중 변동성 (%) — 가격 드리프트 추정용
            adv_map: ticker별 ADV KRW (없으면 partial fill ADV 조정 생략)
        """
        # 먼저 원본 BacktestEngine으로 신호/가격 데이터를 준비
        data_start = (start_date - timedelta(days=60)).strftime("%Y%m%d")
        data_end = end_date.strftime("%Y%m%d")
        ohlcv_map: Dict[str, pd.DataFrame] = {}
        for ticker in self._engine.tickers:
            df = _fetch_ohlcv(ticker, data_start, data_end)
            if not df.empty:
                ohlcv_map[ticker] = df

        # 원본 실행 (보정 전)
        raw_result = self._engine.run_from_ohlcv(ohlcv_map, start_date, end_date)

        # 보정 루프
        return self._run_calibrated(
            ohlcv_map, start_date, end_date,
            regime=regime, daily_vol_pct=daily_vol_pct,
            adv_map=adv_map or {}, raw_result=raw_result,
        )

    def _run_calibrated(
        self,
        ohlcv_map: Dict[str, pd.DataFrame],
        start_date: date,
        end_date: date,
        *,
        regime: str,
        daily_vol_pct: float,
        adv_map: Dict[str, float],
        raw_result: BacktestResult,
    ) -> CalibratedBacktestResult:
        stats = CalibrationStats()
        strategy = self._engine.strategy
        cash = self._engine.initial_capital
        open_positions: Dict[str, tuple] = {}
        trades: List[Trade] = []
        snapshots: List[DailySnapshot] = []
        slip_accumulator: list[float] = []
        lat_accumulator: list[float] = []

        trading_days = sorted({
            d for df in ohlcv_map.values() for d in df["date"]
            if start_date <= d <= end_date
        })

        for today in trading_days:
            daily_pnl = 0.0

            # 기존 포지션 청산 (slippage 적용)
            closed_tickers = []
            for ticker, (entry_price, qty, entry_date) in open_positions.items():
                df = ohlcv_map.get(ticker)
                if df is None:
                    continue
                day_row = df[df["date"] == today]
                if day_row.empty:
                    continue

                exit_p_raw, reason = strategy.exit_price(entry_price, day_row.iloc[0])
                # 매도 슬리피지
                exit_slip_bps = self._slippage.sample_slippage(
                    ticker, side="SELL", regime=regime, percentile=self._slip_pct
                )
                # 매도는 슬리피지가 불리 방향 (가격 하락)
                exit_p = exit_p_raw * (1 - exit_slip_bps / 10_000)

                buy_fee = self._engine._buy_fee(entry_price * qty)
                sell_fee = self._engine._sell_fee(exit_p * qty)
                proceeds = exit_p * qty - sell_fee
                pnl = proceeds - entry_price * qty - buy_fee
                daily_pnl += pnl
                cash += proceeds
                trades.append(Trade(
                    ticker=ticker, entry_date=entry_date, exit_date=today,
                    entry_price=entry_price, exit_price=exit_p,
                    quantity=qty, exit_reason=reason, fee=buy_fee + sell_fee,
                ))
                closed_tickers.append(ticker)
            for t in closed_tickers:
                del open_positions[t]

            # 신규 진입 (보정 파이프라인 적용)
            slots = self._engine.max_positions - len(open_positions)
            if slots > 0:
                candidates = []
                for ticker, df in ohlcv_map.items():
                    if ticker in open_positions:
                        continue
                    signal = strategy.generate_signals(ticker, df, today)
                    if signal != "BUY":
                        continue
                    today_row = df[df["date"] == today]
                    if today_row.empty:
                        continue
                    gap_pct = self._engine._gap_pct(df, today)
                    candidates.append((gap_pct, ticker, today_row.iloc[0]["open"]))
                candidates.sort(key=lambda x: x[0])

                for gap_pct, ticker, open_price in candidates[:slots]:
                    if cash < self._engine.order_amount * 0.5:
                        break
                    stats.total_signals += 1

                    # 1. Toxicity check (regime 기반 reject + slippage 보정)
                    order_value = self._engine.order_amount
                    adv_krw = adv_map.get(ticker, 5e9)
                    tox = self._toxicity.simulate(
                        ticker, "BUY", int(order_value / max(open_price, 1)),
                        order_value_krw=order_value, adv_krw=adv_krw,
                        regime=regime, daily_vol_pct=daily_vol_pct,
                    )
                    if tox.rejected and self._apply_reject:
                        stats.rejected_signals += 1
                        continue
                    if tox.toxicity_level in ("EXTREME", "HIGH"):
                        stats.toxicity_events += 1

                    # 2. timing jitter
                    timing = self._timing.replay_with_timing(
                        ticker, "BUY", regime=regime, daily_vol_pct=daily_vol_pct
                    )
                    lat_accumulator.append(timing.simulated_delay_sec)

                    # 3. realized slippage
                    slip_bps = (
                        self._slippage.sample_slippage(
                            ticker, side="BUY", regime=regime, percentile=self._slip_pct
                        )
                        + tox.spread_cost_bps
                        + timing.price_drift_bps
                    )
                    slip_accumulator.append(slip_bps)

                    # 4. entry price with calibrated slippage
                    entry_p = open_price * (1 + slip_bps / 10_000)

                    # 5. partial fill simulation
                    partial = self._partial.simulate(
                        int(order_value / max(entry_p, 1)),
                        adv_krw=adv_krw, order_value_krw=order_value, regime=regime,
                    )
                    actual_qty = partial.filled_qty
                    if actual_qty <= 0:
                        stats.rejected_signals += 1
                        continue

                    if partial.fill_rate < 1.0:
                        stats.partial_fills += 1
                    else:
                        stats.full_fills += 1

                    cost = entry_p * actual_qty + self._engine._buy_fee(entry_p * actual_qty)
                    if cost > cash:
                        continue
                    cash -= cost
                    open_positions[ticker] = (entry_p, actual_qty, today)

            # 스냅샷
            position_value = sum(
                self._engine._current_price(ohlcv_map.get(t), today) * qty
                for t, (_, qty, _) in open_positions.items()
            )
            snapshots.append(DailySnapshot(
                date=today, portfolio_value=cash + position_value,
                cash=cash, open_positions=len(open_positions), daily_pnl=daily_pnl,
            ))

        # 미청산 강제 청산
        if open_positions and snapshots:
            last_day = trading_days[-1]
            for ticker, (entry_p, qty, entry_date) in open_positions.items():
                df = ohlcv_map.get(ticker)
                last_close = self._engine._current_price(df, last_day) if df else entry_p
                buy_fee = self._engine._buy_fee(entry_p * qty)
                sell_fee = self._engine._sell_fee(last_close * qty)
                cash += last_close * qty - sell_fee
                trades.append(Trade(
                    ticker=ticker, entry_date=entry_date, exit_date=last_day,
                    entry_price=entry_p, exit_price=last_close,
                    quantity=qty, exit_reason="eod_forced", fee=buy_fee + sell_fee,
                ))

        # 최종 stats
        stats.avg_slippage_bps = (
            sum(slip_accumulator) / len(slip_accumulator) if slip_accumulator else 0.0
        )
        stats.avg_latency_sec = (
            sum(lat_accumulator) / len(lat_accumulator) if lat_accumulator else 0.0
        )

        calibrated_result = BacktestResult(
            strategy_name=f"{raw_result.strategy_name}[calibrated]",
            start_date=start_date, end_date=end_date,
            initial_capital=self._engine.initial_capital,
            final_capital=cash, trades=trades, daily_snapshots=snapshots,
        )
        compute_metrics(calibrated_result)

        return CalibratedBacktestResult(
            raw_result=raw_result,
            calibrated_result=calibrated_result,
            calibration_stats=stats,
            slippage_model_summary=self._slippage.summary(),
            partial_fill_stats=self._partial.stats(),
        )
