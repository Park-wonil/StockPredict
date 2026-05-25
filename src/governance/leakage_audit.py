"""LeakageAudit — research leakage 자동 감지.

검사 항목:
  1. LOOKAHEAD       — strategy가 as_of 이후 데이터를 실제로 참조하는가
  2. FUTURE_LEAK     — feature 값이 미래 수익률과 lag-0 상관이 lag-1보다 강한가
  3. TIMESTAMP_LEAK  — 신호 생성 시점 vs 신호 사용 시점 불일치
  4. SURVIVORSHIP    — 현재 유니버스가 역사적 구성과 다른가 (하드코딩 top-N 탐지)
  5. FEATURE_CONTAM  — feature 행렬이 next-day return을 과도하게 예측하는가

설계:
  - strategy는 AbstractStrategy 인터페이스(generate_signals(ticker, ohlcv, as_of))를 따른다
  - 모든 결과는 LeakageFinding 리스트로 반환 — DB 저장은 외부에서 처리
  - 통계 임계값은 conservative: false negative보다 false positive를 허용
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Optional

import pandas as pd


@dataclass
class LeakageFinding:
    check_type: str       # LOOKAHEAD | FUTURE_LEAK | TIMESTAMP_LEAK | SURVIVORSHIP | FEATURE_CONTAM
    severity: str         # INFO | WARNING | CRITICAL
    detail: str
    ticker: Optional[str] = None
    metric: Optional[float] = None


class LeakageAudit:
    """백테스트 leakage 자동 감사기.

    사용법:
        audit = LeakageAudit()
        findings = audit.check_lookahead(strategy, "005930", ohlcv_df, as_of=date(2024,1,15))
        findings += audit.check_feature_contamination(feature_df, next_day_returns)
        critical = [f for f in findings if f.severity == "CRITICAL"]
        if critical:
            raise RuntimeError("leakage detected — backtest invalid")
    """

    def __init__(
        self,
        lookahead_window_days: int = 5,
        contamination_threshold: float = 0.10,
        survivorship_listing_days_threshold: int = 30,
    ) -> None:
        self._lookahead_window = lookahead_window_days
        self._contam_threshold = contamination_threshold
        self._surv_threshold = survivorship_listing_days_threshold

    def check_lookahead(
        self,
        strategy: Any,                    # AbstractStrategy
        ticker: str,
        ohlcv: pd.DataFrame,              # columns: date, open, high, low, close, volume
        as_of: date,
    ) -> list[LeakageFinding]:
        """strategy가 as_of 이후 데이터를 참조하는지 확인.

        방법:
          1. ohlcv를 as_of까지만 자른 뒤 generate_signals → signal_clean
          2. ohlcv에 합성 미래 데이터(as_of+1..+window)를 추가한 뒤 → signal_poisoned
          3. signal_clean != signal_poisoned → 전진 데이터 참조 확인
        """
        findings = []
        df_clean = ohlcv[ohlcv["date"] <= as_of].copy()
        if df_clean.empty:
            return findings

        try:
            signal_clean = strategy.generate_signals(ticker, df_clean, as_of)
        except Exception as e:
            findings.append(LeakageFinding(
                check_type="LOOKAHEAD",
                severity="WARNING",
                ticker=ticker,
                detail=f"strategy raised exception on clean data: {e}",
            ))
            return findings

        # 합성 미래 데이터 추가 (마지막 행 기준 동일 OHLCV, 날짜만 미래)
        future_rows = []
        last_row = ohlcv.iloc[-1] if not ohlcv.empty else df_clean.iloc[-1]
        for i in range(1, self._lookahead_window + 1):
            future_date = as_of + timedelta(days=i)
            future_rows.append({
                "date": future_date,
                "open":   last_row["open"]  * (1 + i * 0.003),
                "high":   last_row["high"]  * (1 + i * 0.005),
                "low":    last_row["low"]   * (1 - i * 0.002),
                "close":  last_row["close"] * (1 + i * 0.004),
                "volume": last_row["volume"],
            })
        df_poisoned = pd.concat([ohlcv, pd.DataFrame(future_rows)], ignore_index=True)
        df_poisoned["date"] = pd.to_datetime(df_poisoned["date"]).dt.date

        try:
            signal_poisoned = strategy.generate_signals(ticker, df_poisoned, as_of)
        except Exception:
            return findings  # exception on poisoned data is not necessarily leakage

        if signal_clean != signal_poisoned:
            findings.append(LeakageFinding(
                check_type="LOOKAHEAD",
                severity="CRITICAL",
                ticker=ticker,
                detail=(
                    f"signal changes when future data appended: "
                    f"clean={signal_clean!r} poisoned={signal_poisoned!r} — "
                    f"strategy reads beyond as_of={as_of}"
                ),
            ))
        return findings

    def check_future_leak(
        self,
        signal_series: pd.Series,       # index: date, values: signal (-1/0/1 or float)
        return_series: pd.Series,        # index: date, values: next-day returns
        correlation_excess_threshold: float = 0.05,
    ) -> list[LeakageFinding]:
        """신호와 미래 수익률의 lag-0 vs lag-1 상관 비교.

        lag-0: signal[t] vs return[t] (당일 수익률 — leakage 의심)
        lag-1: signal[t] vs return[t+1] (다음 날 수익률 — 정상적인 예측력)
        lag-0 상관이 lag-1보다 유의미하게 크면 미래 데이터를 참조한 것.
        """
        findings = []
        aligned = pd.DataFrame({"signal": signal_series, "ret": return_series}).dropna()
        if len(aligned) < 20:
            return findings

        corr_lag0 = aligned["signal"].corr(aligned["ret"])
        # lag-1: signal[t] vs return[t+1]
        aligned2 = pd.DataFrame({
            "signal": signal_series,
            "ret_next": return_series.shift(-1),
        }).dropna()
        corr_lag1 = aligned2["signal"].corr(aligned2["ret_next"]) if len(aligned2) >= 20 else 0.0

        excess = corr_lag0 - corr_lag1
        if excess > correlation_excess_threshold + 0.15:
            findings.append(LeakageFinding(
                check_type="FUTURE_LEAK",
                severity="CRITICAL",
                detail=(
                    f"lag-0 corr={corr_lag0:.3f} vs lag-1 corr={corr_lag1:.3f} "
                    f"excess={excess:.3f} > {correlation_excess_threshold+0.15:.3f} — "
                    "signal contains same-day return information"
                ),
                metric=excess,
            ))
        elif excess > correlation_excess_threshold:
            findings.append(LeakageFinding(
                check_type="FUTURE_LEAK",
                severity="WARNING",
                detail=(
                    f"lag-0 corr={corr_lag0:.3f} slightly exceeds lag-1 corr={corr_lag1:.3f} "
                    f"excess={excess:.3f} — investigate signal computation"
                ),
                metric=excess,
            ))
        return findings

    def check_timestamp_leakage(
        self,
        signal_df: pd.DataFrame,        # columns: signal_date, use_date (when signal is acted on)
        required_lag_days: int = 1,
    ) -> list[LeakageFinding]:
        """신호 생성 날짜와 신호 사용 날짜 간 lag 검증.

        signal_date: 신호 계산에 사용된 데이터의 최신 날짜
        use_date:    신호가 실제 매매에 사용된 날짜
        required_lag_days: 최소 1거래일 이상 간격 필요
        """
        findings = []
        if signal_df.empty:
            return findings
        violations = signal_df[
            (signal_df["use_date"] - signal_df["signal_date"]).dt.days < required_lag_days
        ]
        if len(violations) == 0:
            return findings
        ratio = len(violations) / max(len(signal_df), 1)
        severity = "CRITICAL" if ratio > 0.05 else "WARNING"
        findings.append(LeakageFinding(
            check_type="TIMESTAMP_LEAK",
            severity=severity,
            detail=(
                f"{len(violations)}/{len(signal_df)} signals ({ratio:.1%}) used "
                f"within {required_lag_days} day(s) of signal_date — "
                "look-ahead in trade execution timing"
            ),
            metric=ratio,
        ))
        return findings

    def check_survivorship_bias(
        self,
        universe_tickers: list[str],
        backtest_start: date,
        ticker_listing_dates: Optional[dict[str, date]] = None,
    ) -> list[LeakageFinding]:
        """유니버스 구성이 역사적으로 가능했는지 검사.

        ticker_listing_dates: {ticker: first_available_date} — 없으면 휴리스틱만 적용
        KOSPI_TOP30 하드코딩 탐지: 모든 종목이 현재 유니버스면 survivorship bias 경고.
        """
        findings = []

        # 현재 코드의 _KOSPI_TOP30 하드코딩 탐지
        _KNOWN_CURRENT_TOP30 = {
            "005930", "000660", "207940", "005380", "000270",
            "068270", "105560", "055550", "012330", "003550",
            "066570", "028260", "051910", "035420", "035720",
            "009150", "096770", "032830", "017670", "030200",
        }
        overlap = len(set(universe_tickers) & _KNOWN_CURRENT_TOP30)
        if overlap >= 15 and backtest_start < date(2020, 1, 1):
            findings.append(LeakageFinding(
                check_type="SURVIVORSHIP",
                severity="WARNING",
                detail=(
                    f"{overlap} tickers overlap with current KOSPI_TOP30 hardcoded list — "
                    f"backtest_start={backtest_start} predates some listings; "
                    "use point-in-time constituent data"
                ),
                metric=float(overlap),
            ))

        # listing date 검사
        if ticker_listing_dates:
            late_listed = [
                t for t in universe_tickers
                if ticker_listing_dates.get(t, backtest_start) > backtest_start +
                   timedelta(days=self._surv_threshold)
            ]
            if late_listed:
                findings.append(LeakageFinding(
                    check_type="SURVIVORSHIP",
                    severity="CRITICAL",
                    detail=(
                        f"{len(late_listed)} tickers listed >{self._surv_threshold} days "
                        f"after backtest_start={backtest_start}: {late_listed[:5]!r}"
                    ),
                    metric=float(len(late_listed)),
                ))
        return findings

    def check_feature_contamination(
        self,
        features: pd.DataFrame,         # index: date, columns: feature names
        next_day_returns: pd.Series,     # index: date, values: t+1 daily return
    ) -> list[LeakageFinding]:
        """feature가 미래 수익률 정보를 포함하는지 검사.

        contamination signal: corr(feature[t], return[t]) >> corr(feature[t-1], return[t])
        — feature가 같은 날 수익률과 lag-0 상관이 강하면 당일 종가 등이 feature에 혼입된 것
        """
        findings = []
        for col in features.columns:
            feat = features[col].dropna()
            aligned = pd.DataFrame({
                "f": feat,
                "r_today": next_day_returns,       # same-day return (contamination check)
                "r_next":  next_day_returns.shift(-1),  # next-day return (legitimate prediction)
            }).dropna()
            if len(aligned) < 20:
                continue

            corr_today = aligned["f"].corr(aligned["r_today"])
            corr_next  = aligned["f"].corr(aligned["r_next"])

            if not (math.isfinite(corr_today) and math.isfinite(corr_next)):
                continue

            # contamination: feature correlates with CURRENT return more than NEXT return
            excess = abs(corr_today) - abs(corr_next)
            if excess > self._contam_threshold + 0.15:
                findings.append(LeakageFinding(
                    check_type="FEATURE_CONTAM",
                    severity="CRITICAL",
                    detail=(
                        f"feature '{col}': |corr_today|={abs(corr_today):.3f} >> "
                        f"|corr_next|={abs(corr_next):.3f} excess={excess:.3f} — "
                        "feature likely incorporates same-day close price"
                    ),
                    metric=excess,
                ))
            elif excess > self._contam_threshold:
                findings.append(LeakageFinding(
                    check_type="FEATURE_CONTAM",
                    severity="WARNING",
                    detail=(
                        f"feature '{col}': |corr_today|={abs(corr_today):.3f} > "
                        f"|corr_next|={abs(corr_next):.3f} excess={excess:.3f}"
                    ),
                    metric=excess,
                ))
        return findings

    def run_full_audit(
        self,
        strategy: Any,
        ticker: str,
        ohlcv: pd.DataFrame,
        as_of: date,
        features: Optional[pd.DataFrame] = None,
        next_day_returns: Optional[pd.Series] = None,
        universe_tickers: Optional[list[str]] = None,
        backtest_start: Optional[date] = None,
        ticker_listing_dates: Optional[dict[str, date]] = None,
    ) -> list[LeakageFinding]:
        """전체 leakage 감사 실행 (lookahead + survivorship + contamination)."""
        findings = self.check_lookahead(strategy, ticker, ohlcv, as_of)
        if universe_tickers and backtest_start:
            findings += self.check_survivorship_bias(
                universe_tickers, backtest_start, ticker_listing_dates
            )
        if features is not None and next_day_returns is not None:
            findings += self.check_feature_contamination(features, next_day_returns)
        return findings
