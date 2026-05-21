import yfinance as yf
import pandas as pd
import numpy as np


class KoreanStockFetcher:
    SUFFIXES = ['.KS', '.KQ', '']

    def __init__(self, ticker: str):
        self.ticker = ticker.upper().strip()
        self.yf_ticker = None
        self.suffix = '.KS'
        self._detect_market()

    def _detect_market(self):
        for suffix in self.SUFFIXES:
            candidate = f"{self.ticker}{suffix}"
            try:
                t = yf.Ticker(candidate)
                info = t.info
                if info and (
                    info.get('regularMarketPrice') or
                    info.get('currentPrice') or
                    info.get('previousClose')
                ):
                    self.yf_ticker = t
                    self.suffix = suffix
                    return
            except Exception:
                continue
        self.yf_ticker = yf.Ticker(f"{self.ticker}.KS")
        self.suffix = '.KS'

    def get_all_data(self) -> dict:
        return {
            'ticker': self.ticker,
            'suffix': self.suffix,
            'full_ticker': f"{self.ticker}{self.suffix}",
            'info': self._get_info(),
            'income_statement': self._get_income_statement(),
            'balance_sheet': self._get_balance_sheet(),
            'cash_flow': self._get_cash_flow(),
            'price_history': self._get_price_history(),
        }

    def _get_info(self) -> dict:
        try:
            return self.yf_ticker.info or {}
        except Exception:
            return {}

    def _get_income_statement(self) -> dict:
        try:
            return {
                'annual': self._df_to_dict(self.yf_ticker.financials),
                'quarterly': self._df_to_dict(self.yf_ticker.quarterly_financials),
            }
        except Exception:
            return {'annual': {}, 'quarterly': {}}

    def _get_balance_sheet(self) -> dict:
        try:
            return {
                'annual': self._df_to_dict(self.yf_ticker.balance_sheet),
                'quarterly': self._df_to_dict(self.yf_ticker.quarterly_balance_sheet),
            }
        except Exception:
            return {'annual': {}, 'quarterly': {}}

    def _get_cash_flow(self) -> dict:
        try:
            return {
                'annual': self._df_to_dict(self.yf_ticker.cashflow),
                'quarterly': self._df_to_dict(self.yf_ticker.quarterly_cashflow),
            }
        except Exception:
            return {'annual': {}, 'quarterly': {}}

    def _get_price_history(self) -> dict:
        try:
            hist = self.yf_ticker.history(period='2y')
            if hist.empty:
                return {}
            closes = hist['Close']
            return {
                'current': float(closes.iloc[-1]),
                'high_52w': float(closes.tail(252).max()),
                'low_52w': float(closes.tail(252).min()),
                'change_1m': self._pct_change(closes, 21),
                'change_3m': self._pct_change(closes, 63),
                'change_1y': self._pct_change(closes, 252),
                'volume_avg_20d': float(hist['Volume'].tail(20).mean()),
            }
        except Exception:
            return {}

    def _pct_change(self, series, periods: int):
        try:
            if len(series) > periods:
                return float((series.iloc[-1] / series.iloc[-periods] - 1) * 100)
        except Exception:
            pass
        return None

    def _df_to_dict(self, df) -> dict:
        if df is None or (hasattr(df, 'empty') and df.empty):
            return {}
        result = {}
        for col in df.columns:
            col_key = col.date().isoformat() if hasattr(col, 'date') else str(col)
            result[col_key] = {}
            for idx in df.index:
                val = df.loc[idx, col]
                if pd.notna(val):
                    result[col_key][str(idx)] = float(val)
        return result
