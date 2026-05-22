"""
백테스트 엔진.

pykrx로 과거 일봉을 내려받아 전략을 시뮬레이션한다.
한 종목에 동시에 두 번 진입하지 않는다 (포지션 당 1종목 1회).
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Dict, List, Optional

import pandas as pd

from src.backtest.metrics import compute_metrics
from src.backtest.models import BacktestResult, DailySnapshot, Trade
from src.backtest.strategy import AbstractStrategy, GapDownRSIStrategy
from src.core.logger import get_logger

_log = get_logger("backtest.engine")

_KOSPI_TOP30 = [
    "005930", "000660", "207940", "005380", "000270",
    "068270", "105560", "055550", "012330", "003550",
    "066570", "028260", "051910", "035420", "035720",
    "009150", "096770", "032830", "017670", "030200",
    "010950", "034730", "086790", "006400", "018260",
    "003670", "011200", "000810", "033780", "316140",
]


def _fetch_ohlcv(ticker: str, start: str, end: str) -> pd.DataFrame:
    """pykrx로 일봉 OHLCV 조회. 실패 시 빈 DataFrame 반환."""
    try:
        from pykrx import stock as krx
        df = krx.get_market_ohlcv_by_date(start, end, ticker)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.reset_index()
        # 컬럼 정규화 (한글 / 영문 혼용 대응)
        col_map = {
            "날짜": "date", "시가": "open", "고가": "high",
            "저가": "low", "종가": "close", "거래량": "volume",
            "Date": "date", "Open": "open", "High": "high",
            "Low": "low", "Close": "close", "Volume": "volume",
        }
        df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
        df["date"] = pd.to_datetime(df["date"]).dt.date
        df = df[["date", "open", "high", "low", "close", "volume"]].dropna()
        return df.sort_values("date").reset_index(drop=True)
    except Exception as e:
        _log.warning("[%s] OHLCV 조회 실패: %s", ticker, e)
        return pd.DataFrame()


class BacktestEngine:
    def __init__(
        self,
        strategy: Optional[AbstractStrategy] = None,
        initial_capital: float = 10_000_000,
        order_amount: float = 1_000_000,
        max_positions: int = 5,
        tickers: Optional[List[str]] = None,
        slippage_pct: float = 0.05,
        commission_pct: float = 0.015,  # 편도 증권사 수수료
        tax_pct: float = 0.18,          # 증권거래세 (매도 시만 부과)
    ) -> None:
        self.strategy = strategy or GapDownRSIStrategy()
        self.initial_capital = initial_capital
        self.order_amount = order_amount
        self.max_positions = max_positions
        self.tickers = tickers or _KOSPI_TOP30
        self.slippage_pct = slippage_pct
        self.commission_pct = commission_pct
        self.tax_pct = tax_pct

    def _buy_fee(self, value: float) -> float:
        return value * self.commission_pct / 100

    def _sell_fee(self, value: float) -> float:
        return value * (self.commission_pct + self.tax_pct) / 100

    def run(self, start_date: date, end_date: date) -> BacktestResult:
        _log.info(
            "백테스트 시작 | 전략=%s | %s ~ %s | 초기자본=%.0f원 | 수수료=%.3f%% 거래세=%.2f%%",
            self.strategy.name, start_date, end_date, self.initial_capital,
            self.commission_pct, self.tax_pct,
        )

        # 데이터 로드 (start보다 RSI 계산 여유분 60일 전부터)
        data_start = (start_date - timedelta(days=60)).strftime("%Y%m%d")
        data_end = end_date.strftime("%Y%m%d")

        _log.info("OHLCV 데이터 로드 중 (%d종목)...", len(self.tickers))
        ohlcv_map: Dict[str, pd.DataFrame] = {}
        for ticker in self.tickers:
            df = _fetch_ohlcv(ticker, data_start, data_end)
            if not df.empty:
                ohlcv_map[ticker] = df
        _log.info("데이터 로드 완료: %d/%d종목", len(ohlcv_map), len(self.tickers))

        return self.run_from_ohlcv(ohlcv_map, start_date, end_date)

    def run_from_ohlcv(
        self,
        ohlcv_map: Dict[str, pd.DataFrame],
        start_date: date,
        end_date: date,
    ) -> BacktestResult:
        """Run the backtest from preloaded OHLCV data.

        This is used by parameter optimization so each ticker's history is
        downloaded once and reused across many strategy combinations.
        """
        _log.info(
            "백테스트 실행 | 전략=%s | %s ~ %s | 종목=%d",
            self.strategy.name, start_date, end_date, len(ohlcv_map),
        )

        # 거래일 목록
        trading_days = self._trading_days(ohlcv_map, start_date, end_date)
        _log.info("거래일 수: %d일", len(trading_days))

        cash = self.initial_capital
        # {ticker: (entry_price, quantity, entry_date)}
        open_positions: Dict[str, tuple] = {}
        trades: List[Trade] = []
        snapshots: List[DailySnapshot] = []

        for today in trading_days:
            daily_pnl = 0.0

            # ── 기존 포지션 청산 판단 ──────────────────────────────────────
            closed_tickers = []
            for ticker, (entry_price, qty, entry_date) in open_positions.items():
                df = ohlcv_map.get(ticker)
                if df is None:
                    continue
                day_row = df[df["date"] == today]
                if day_row.empty:
                    continue
                exit_p, reason = self.strategy.exit_price(entry_price, day_row.iloc[0])
                buy_fee = self._buy_fee(entry_price * qty)
                sell_fee = self._sell_fee(exit_p * qty)
                proceeds = exit_p * qty - sell_fee
                pnl = proceeds - entry_price * qty - buy_fee
                daily_pnl += pnl
                cash += proceeds
                trades.append(Trade(
                    ticker=ticker,
                    entry_date=entry_date,
                    exit_date=today,
                    entry_price=entry_price,
                    exit_price=exit_p,
                    quantity=qty,
                    exit_reason=reason,
                    fee=buy_fee + sell_fee,
                ))
                closed_tickers.append(ticker)
                _log.debug(
                    "[%s] %s 청산 | 진입=%.0f 청산=%.0f PnL=%+.0f원",
                    today, ticker, entry_price, exit_p, pnl,
                )
            for t in closed_tickers:
                del open_positions[t]

            # ── 신규 진입 ──────────────────────────────────────────────────
            slots = self.max_positions - len(open_positions)
            if slots > 0:
                candidates = []
                for ticker, df in ohlcv_map.items():
                    if ticker in open_positions:
                        continue
                    signal = self.strategy.generate_signals(ticker, df, today)
                    if signal == "BUY":
                        today_row = df[df["date"] == today]
                        if today_row.empty:
                            continue
                        gap_pct = self._gap_pct(df, today)
                        candidates.append((gap_pct, ticker, today_row.iloc[0]["open"]))

                # 갭 큰 순으로 정렬
                candidates.sort(key=lambda x: x[0])

                for gap_pct, ticker, open_price in candidates[:slots]:
                    if cash < self.order_amount * 0.5:
                        break
                    entry_p = open_price * (1 + self.slippage_pct / 100)
                    qty = max(1, int(self.order_amount / entry_p))
                    cost = entry_p * qty + self._buy_fee(entry_p * qty)
                    if cost > cash:
                        continue
                    cash -= cost
                    open_positions[ticker] = (entry_p, qty, today)
                    _log.debug(
                        "[%s] %s 진입 | 갭=%.1f%% | 가격=%.0f | %d주",
                        today, ticker, gap_pct, entry_p, qty,
                    )

            # ── 스냅샷 ─────────────────────────────────────────────────────
            position_value = sum(
                self._current_price(ohlcv_map[t], today) * qty
                for t, (_, qty, _) in open_positions.items()
                if t in ohlcv_map
            )
            total_value = cash + position_value
            snapshots.append(DailySnapshot(
                date=today,
                portfolio_value=total_value,
                cash=cash,
                open_positions=len(open_positions),
                daily_pnl=daily_pnl,
            ))

        # 마지막 날 미청산 포지션 강제 청산
        if open_positions and snapshots:
            last_day = trading_days[-1]
            for ticker, (entry_p, qty, entry_date) in open_positions.items():
                df = ohlcv_map.get(ticker)
                last_close = self._current_price(df, last_day) if df is not None else entry_p
                buy_fee = self._buy_fee(entry_p * qty)
                sell_fee = self._sell_fee(last_close * qty)
                cash += last_close * qty - sell_fee
                trades.append(Trade(
                    ticker=ticker,
                    entry_date=entry_date,
                    exit_date=last_day,
                    entry_price=entry_p,
                    exit_price=last_close,
                    quantity=qty,
                    exit_reason="eod_forced",
                    fee=buy_fee + sell_fee,
                ))

        result = BacktestResult(
            strategy_name=self.strategy.name,
            start_date=start_date,
            end_date=end_date,
            initial_capital=self.initial_capital,
            final_capital=cash,
            trades=trades,
            daily_snapshots=snapshots,
        )
        compute_metrics(result)

        _log.info("백테스트 완료 | %d회 거래 | 최종자본=%.0f원", len(trades), cash)
        return result

    def _trading_days(
        self,
        ohlcv_map: Dict[str, pd.DataFrame],
        start: date,
        end: date,
    ) -> List[date]:
        days: set[date] = set()
        for df in ohlcv_map.values():
            for d in df["date"]:
                if start <= d <= end:
                    days.add(d)
        return sorted(days)

    def _gap_pct(self, df: pd.DataFrame, today: date) -> float:
        prev = df[df["date"] < today]
        if prev.empty:
            return 0.0
        prev_close = prev.iloc[-1]["close"]
        today_open = df[df["date"] == today].iloc[0]["open"]
        if prev_close <= 0:
            return 0.0
        return (today_open - prev_close) / prev_close * 100

    def _current_price(self, df: Optional[pd.DataFrame], today: date) -> float:
        if df is None or df.empty:
            return 0.0
        row = df[df["date"] <= today]
        if row.empty:
            return 0.0
        return float(row.iloc[-1]["close"])
