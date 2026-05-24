"""Execution Quality Analyst — 실전 체결 데이터 기반 calibration 분석.

실행:
    python -m src.execution.telemetry.execution_analyst
    또는
    from src.execution.telemetry.execution_analyst import ExecutionAnalyst
    analyst = ExecutionAnalyst()
    analyst.run_full_report()
"""
from __future__ import annotations

import json
import sqlite3
import warnings
from datetime import timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", category=FutureWarning)

_DB = Path(__file__).resolve().parents[3] / "data" / "trading.db"

# ── 임계값 상수 ────────────────────────────────────────────────────────────────
SLIPPAGE_WARN_BPS = 20.0       # 슬리피지 경고 임계값
SLIPPAGE_BLOCK_BPS = 50.0      # 슬리피지 차단 임계값
SPREAD_WARN_BPS = 40.0         # 스프레드 경고 임계값
SPREAD_BLOCK_BPS = 100.0       # 스프레드 차단 임계값
LATENCY_WARN_MS = 2_000.0      # 레이턴시 경고 (ms)
LATENCY_BLOCK_MS = 10_000.0    # 레이턴시 차단 (ms)
PARTIAL_FILL_WARN = 0.30       # 부분 체결률 경고
STALE_QUOTE_THRESHOLD_BPS = 30 # stale quote 판단 기준 (스프레드 배수)


class ExecutionAnalyst:
    def __init__(self, db_path: Path = _DB) -> None:
        self.db = db_path
        self._fills: Optional[pd.DataFrame] = None
        self._events: Optional[pd.DataFrame] = None
        self._snaps: Optional[pd.DataFrame] = None
        self._analytics: Optional[pd.DataFrame] = None

    # ── 데이터 로드 ─────────────────────────────────────────────────────────────

    def load(self) -> "ExecutionAnalyst":
        conn = sqlite3.connect(self.db)
        self._fills = pd.read_sql("SELECT * FROM fills WHERE is_dry_run=0", conn)
        self._events = pd.read_sql("SELECT * FROM order_events WHERE is_dry_run=0", conn)
        self._snaps = pd.read_sql("SELECT * FROM spread_snapshots", conn)
        conn.close()

        # KST 변환 + regime 파싱
        for df in [self._fills, self._events, self._snaps]:
            ts_col = [c for c in ["filled_at", "event_at", "snapshot_at"] if c in df.columns][0]
            raw_ts = df[ts_col].astype(str)
            # 개별 파싱 — DB에 naive UTC / aware UTC 혼재 대응
            def _to_utc(s: str) -> pd.Timestamp:
                try:
                    t = pd.Timestamp(s)
                    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
                except Exception:
                    return pd.NaT
            parsed = raw_ts.apply(_to_utc)
            df["ts_kst"] = parsed.dt.tz_convert("Asia/Seoul")
            df["hour_kst"] = df["ts_kst"].dt.hour
            df["minute_kst"] = df["ts_kst"].dt.minute
            df["hhmm"] = df["hour_kst"] * 100 + df["minute_kst"]
            df["date_kst"] = df["ts_kst"].dt.date

        # fills에 regime 파싱
        if "extra" in self._fills.columns:
            extra_parsed = self._fills["extra"].apply(
                lambda x: json.loads(x) if isinstance(x, str) else {}
            )
            self._fills["regime"] = extra_parsed.apply(lambda x: x.get("regime", "normal"))
            self._fills["is_partial"] = extra_parsed.apply(lambda x: x.get("is_partial", False))
            self._fills["is_stale_quote"] = extra_parsed.apply(lambda x: x.get("is_stale_quote", False))
            self._fills["partial_fill_ratio"] = extra_parsed.apply(
                lambda x: x.get("partial_fill_ratio", 1.0)
            )
            self._fills["vi_active"] = extra_parsed.apply(lambda x: x.get("vi_active", False))

        return self

    @property
    def fills(self) -> pd.DataFrame:
        if self._fills is None:
            self.load()
        return self._fills

    @property
    def events(self) -> pd.DataFrame:
        if self._events is None:
            self.load()
        return self._events

    @property
    def snaps(self) -> pd.DataFrame:
        if self._snaps is None:
            self.load()
        return self._snaps

    # ══════════════════════════════════════════════════════════════════════════
    # 1. REALIZED SLIPPAGE 분포
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_slippage_distribution(self) -> pd.DataFrame:
        df = self.fills.dropna(subset=["slippage_bps"])
        stats = {
            "count": len(df),
            "mean_bps": df["slippage_bps"].mean(),
            "median_bps": df["slippage_bps"].median(),
            "std_bps": df["slippage_bps"].std(),
            "p25_bps": df["slippage_bps"].quantile(0.25),
            "p75_bps": df["slippage_bps"].quantile(0.75),
            "p90_bps": df["slippage_bps"].quantile(0.90),
            "p95_bps": df["slippage_bps"].quantile(0.95),
            "p99_bps": df["slippage_bps"].quantile(0.99),
            "max_bps": df["slippage_bps"].max(),
            "pct_over_warn": (df["slippage_bps"] > SLIPPAGE_WARN_BPS).mean() * 100,
            "pct_over_block": (df["slippage_bps"] > SLIPPAGE_BLOCK_BPS).mean() * 100,
            "total_slippage_krw": df["slippage_krw"].sum(),
        }
        return pd.Series(stats).to_frame("value")

    # ══════════════════════════════════════════════════════════════════════════
    # 2. 시간대별 SLIPPAGE / SPREAD 분석
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_by_hour(self) -> pd.DataFrame:
        df = self.fills.dropna(subset=["slippage_bps"])
        snap_hour = (
            self.snaps.groupby("hour_kst")["spread_bps"]
            .agg(["mean", "median"])
            .rename(columns={"mean": "spread_mean_bps", "median": "spread_median_bps"})
        )
        hour_stats = (
            df.groupby("hour_kst")
            .agg(
                n=("fill_id", "count"),
                slippage_mean=("slippage_bps", "mean"),
                slippage_p95=("slippage_bps", lambda x: x.quantile(0.95)),
                slippage_max=("slippage_bps", "max"),
                latency_mean_ms=("fill_qty", lambda x: x.count()),  # placeholder
                partial_rate=("is_partial", "mean"),
                fill_value_total=("fill_value_krw", "sum"),
            )
            .join(snap_hour, how="left")
        )
        hour_stats["danger_score"] = (
            hour_stats["slippage_mean"] / SLIPPAGE_WARN_BPS * 40
            + hour_stats["spread_mean_bps"].fillna(0) / SPREAD_WARN_BPS * 30
            + hour_stats["partial_rate"].fillna(0) * 100 * 0.3
        ).clip(0, 100)

        # 레이턴시는 events에서
        lat = (
            self.events.dropna(subset=["order_to_fill_ms"])
            .groupby("hour_kst")["order_to_fill_ms"]
            .agg(latency_mean=("mean"), latency_p95=lambda x: x.quantile(0.95))
        )
        return hour_stats.join(lat, how="left").round(2)

    # ══════════════════════════════════════════════════════════════════════════
    # 3. TICKER별 EXECUTION QUALITY RANKING
    # ══════════════════════════════════════════════════════════════════════════

    def rank_tickers(self) -> pd.DataFrame:
        df = self.fills.dropna(subset=["slippage_bps"])
        snap_ticker = (
            self.snaps.groupby("ticker")
            .agg(
                spread_mean_bps=("spread_bps", "mean"),
                spread_p95_bps=("spread_bps", lambda x: x.quantile(0.95)),
                depth_ratio_mean=("depth_ratio", "mean"),
            )
        )
        lat_ticker = (
            self.events.dropna(subset=["order_to_fill_ms"])
            .groupby("ticker")["order_to_fill_ms"]
            .agg(latency_mean_ms="mean", latency_p95_ms=lambda x: x.quantile(0.95))
        )

        ticker_stats = (
            df.groupby("ticker")
            .agg(
                n_fills=("fill_id", "count"),
                slippage_mean_bps=("slippage_bps", "mean"),
                slippage_p95_bps=("slippage_bps", lambda x: x.quantile(0.95)),
                slippage_std=("slippage_bps", "std"),
                slippage_max_bps=("slippage_bps", "max"),
                partial_fill_rate=("is_partial", "mean"),
                stale_quote_rate=("is_stale_quote", "mean"),
                total_commission_krw=("commission_krw", "sum"),
                total_slippage_krw=("slippage_krw", "sum"),
                total_volume_krw=("fill_value_krw", "sum"),
            )
            .join(snap_ticker, how="left")
            .join(lat_ticker, how="left")
        )

        # 실행 비용 = 수수료 + 슬리피지 (bps 기준)
        ticker_stats["total_exec_cost_bps"] = (
            ticker_stats["slippage_mean_bps"]
            + ticker_stats["spread_mean_bps"].fillna(0) * 0.5  # 반 스프레드
        )

        # 종합 위험 점수 (낮을수록 좋음, 0-100)
        def _normalize(s: pd.Series) -> pd.Series:
            r = s - s.min()
            return r / r.max() if r.max() > 0 else r

        ticker_stats["exec_risk_score"] = (
            _normalize(ticker_stats["slippage_mean_bps"]) * 30
            + _normalize(ticker_stats["slippage_p95_bps"]) * 20
            + _normalize(ticker_stats["spread_mean_bps"].fillna(0)) * 20
            + _normalize(ticker_stats["partial_fill_rate"].fillna(0)) * 15
            + _normalize(ticker_stats["latency_mean_ms"].fillna(0)) * 15
        ).round(1)

        ticker_stats["grade"] = pd.cut(
            ticker_stats["exec_risk_score"],
            bins=[-1, 20, 40, 60, 80, 101],
            labels=["A", "B", "C", "D", "F"],
        )
        return ticker_stats.sort_values("exec_risk_score").round(2)

    # ══════════════════════════════════════════════════════════════════════════
    # 4. REGIME별 SLIPPAGE 비교
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_by_regime(self) -> pd.DataFrame:
        df = self.fills.dropna(subset=["slippage_bps", "regime"])
        regime_stats = (
            df.groupby("regime")
            .agg(
                n=("fill_id", "count"),
                slippage_mean_bps=("slippage_bps", "mean"),
                slippage_median_bps=("slippage_bps", "median"),
                slippage_p95_bps=("slippage_bps", lambda x: x.quantile(0.95)),
                slippage_max_bps=("slippage_bps", "max"),
                partial_fill_rate=("is_partial", "mean"),
                vi_rate=("vi_active", "mean"),
                total_slippage_krw=("slippage_krw", "sum"),
                fill_rate_vs_normal=("fill_value_krw", "sum"),
            )
        )
        # 정상 레짐 대비 배율
        normal_mean = regime_stats.loc["normal", "slippage_mean_bps"] if "normal" in regime_stats.index else 1.0
        regime_stats["slippage_mult_vs_normal"] = (
            regime_stats["slippage_mean_bps"] / normal_mean if normal_mean > 0 else 1.0
        ).round(2)
        regime_stats["tradeable"] = regime_stats["slippage_mean_bps"] < SLIPPAGE_BLOCK_BPS
        return regime_stats.sort_values("slippage_mean_bps", ascending=False).round(2)

    # ══════════════════════════════════════════════════════════════════════════
    # 5. EXECUTION TOXICITY (Adverse Selection 근사)
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_toxicity(self) -> pd.DataFrame:
        """
        Toxicity proxy: fill_price vs market_price_at_order의 방향성 분석.

        BUY에서 fill_price > market_price_at_order + spread/2 → 불리한 선택
        즉, 우리가 사고 싶을 때 이미 가격이 오른 경우 = 정보 선점된 호가 (stale/toxic)

        독성 점수 = (fill_price - mid) * side_sign / mid * 10000
        양수 = 불리 (adverse selection)
        """
        df = self.fills.dropna(subset=["fill_price", "market_price_at_order"]).copy()
        side_sign = df["side"].map({"BUY": 1, "SELL": -1})
        df["adverse_bps"] = (
            (df["fill_price"] - df["market_price_at_order"])
            / df["market_price_at_order"]
            * 10_000
            * side_sign
        )
        df["is_toxic"] = df["adverse_bps"] > SLIPPAGE_WARN_BPS

        toxicity = (
            df.groupby("ticker")
            .agg(
                n=("fill_id", "count"),
                toxicity_rate=("is_toxic", "mean"),
                avg_adverse_bps=("adverse_bps", "mean"),
                p95_adverse_bps=("adverse_bps", lambda x: x.quantile(0.95)),
                stale_quote_rate=("is_stale_quote", "mean"),
            )
            .sort_values("toxicity_rate", ascending=False)
        )
        toxicity["toxicity_label"] = pd.cut(
            toxicity["toxicity_rate"],
            bins=[-0.01, 0.10, 0.20, 0.35, 1.01],
            labels=["LOW", "MEDIUM", "HIGH", "CRITICAL"],
        )
        return toxicity.round(4)

    # ══════════════════════════════════════════════════════════════════════════
    # 6. OPENING AUCTION QUALITY
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_opening_quality(self) -> pd.DataFrame:
        df = self.fills.copy()
        df["time_bucket"] = pd.cut(
            df["hhmm"],
            bins=[860, 900, 905, 910, 920, 930, 1100],
            labels=["pre-open", "09:00-05", "09:05-10", "09:10-20", "09:20-30", "09:30+"],
            right=False,
        )
        opening = df[df["hhmm"] < 1100].dropna(subset=["slippage_bps", "time_bucket"])
        result = (
            opening.groupby("time_bucket", observed=True)
            .agg(
                n=("fill_id", "count"),
                slippage_mean_bps=("slippage_bps", "mean"),
                slippage_p95_bps=("slippage_bps", lambda x: x.quantile(0.95)),
                spread_mean_bps=("fill_price", lambda x: x.count()),  # placeholder
                partial_rate=("is_partial", "mean"),
                fill_value_krw=("fill_value_krw", "sum"),
            )
        )
        # spread는 snaps에서
        snap_bucket = self.snaps.copy()
        snap_bucket["time_bucket"] = pd.cut(
            snap_bucket["hhmm"],
            bins=[860, 900, 905, 910, 920, 930, 1100],
            labels=["pre-open", "09:00-05", "09:05-10", "09:10-20", "09:20-30", "09:30+"],
            right=False,
        )
        spread_by_bucket = (
            snap_bucket[snap_bucket["hhmm"] < 1100]
            .dropna(subset=["spread_bps", "time_bucket"])
            .groupby("time_bucket", observed=True)["spread_bps"]
            .mean()
            .rename("spread_mean_bps_real")
        )
        result = result.join(spread_by_bucket, how="left")
        result["risk_label"] = result["slippage_mean_bps"].apply(
            lambda x: "DANGER" if x > SLIPPAGE_BLOCK_BPS else "WARN" if x > SLIPPAGE_WARN_BPS else "OK"
        )
        return result.round(2)

    # ══════════════════════════════════════════════════════════════════════════
    # 7. VI (변동성 완화장치) 체결 품질
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_vi_execution(self) -> dict:
        df = self.fills
        vi_fills = df[df["vi_active"] == True]
        non_vi = df[df["vi_active"] == False]

        result = {
            "vi_fill_count": len(vi_fills),
            "non_vi_fill_count": len(non_vi),
            "vi_slippage_mean_bps": vi_fills["slippage_bps"].mean() if len(vi_fills) else None,
            "non_vi_slippage_mean_bps": non_vi["slippage_bps"].mean() if len(non_vi) else None,
            "vi_spread_mean_bps": None,
            "vi_partial_rate": vi_fills["is_partial"].mean() if len(vi_fills) else None,
            "vi_stale_rate": vi_fills["is_stale_quote"].mean() if len(vi_fills) else None,
        }
        if result["vi_slippage_mean_bps"] and result["non_vi_slippage_mean_bps"]:
            result["vi_slippage_multiplier"] = round(
                result["vi_slippage_mean_bps"] / result["non_vi_slippage_mean_bps"], 2
            )
        # spread from snaps
        if "vi_active" in df.columns:
            vi_order_ids = set(vi_fills["order_id"])
            vi_snaps = self.snaps[self.snaps["order_id"].isin(vi_order_ids)]
            result["vi_spread_mean_bps"] = vi_snaps["spread_bps"].mean() if len(vi_snaps) else None
        return result

    # ══════════════════════════════════════════════════════════════════════════
    # 8. STALE QUOTE 탐지
    # ══════════════════════════════════════════════════════════════════════════

    def detect_stale_quotes(self) -> pd.DataFrame:
        """
        Stale quote: 스냅샷의 best_ask/bid 대비 실제 체결가가 크게 벗어난 경우.
        기준: (fill_price - best_ask) / spread > N배
        """
        merged = self.fills.merge(
            self.snaps[["order_id", "best_bid", "best_ask", "spread_bps", "spread_krw"]],
            on="order_id",
            how="inner",
        )
        merged["expected_price"] = merged.apply(
            lambda r: r["best_ask"] if r["side"] == "BUY" else r["best_bid"], axis=1
        )
        merged["price_deviation_bps"] = (
            (merged["fill_price"] - merged["expected_price"]).abs()
            / merged["expected_price"]
            * 10_000
        )
        merged["is_stale_computed"] = merged["price_deviation_bps"] > (
            merged["spread_bps"] * 2
        )
        stale = (
            merged.groupby("ticker")
            .agg(
                n=("fill_id", "count"),
                stale_count=("is_stale_computed", "sum"),
                stale_rate=("is_stale_computed", "mean"),
                avg_deviation_bps=("price_deviation_bps", "mean"),
                max_deviation_bps=("price_deviation_bps", "max"),
            )
            .sort_values("stale_rate", ascending=False)
        )
        stale["verdict"] = stale["stale_rate"].apply(
            lambda r: "CRITICAL" if r > 0.20 else "HIGH" if r > 0.10 else "LOW"
        )
        return stale.round(4)

    # ══════════════════════════════════════════════════════════════════════════
    # 9. PARTIAL FILL 분석
    # ══════════════════════════════════════════════════════════════════════════

    def analyze_partial_fills(self) -> pd.DataFrame:
        df = self.fills.copy()
        pf = (
            df.groupby("ticker")
            .agg(
                n=("fill_id", "count"),
                partial_fill_rate=("is_partial", "mean"),
                avg_fill_ratio=("partial_fill_ratio", "mean"),
                partial_slippage_mean=("slippage_bps", lambda x: (
                    x[df.loc[x.index, "is_partial"] == True].mean()
                    if any(df.loc[x.index, "is_partial"]) else None
                )),
                full_slippage_mean=("slippage_bps", lambda x: (
                    x[df.loc[x.index, "is_partial"] == False].mean()
                    if any(~df.loc[x.index, "is_partial"]) else None
                )),
            )
        )
        pf["warning"] = pf["partial_fill_rate"] > PARTIAL_FILL_WARN
        pf["recommendation"] = pf["partial_fill_rate"].apply(
            lambda r: "AVOID_LARGE_QTY" if r > 0.40 else "SPLIT_ORDER" if r > 0.25 else "OK"
        )
        return pf.sort_values("partial_fill_rate", ascending=False).round(4)

    # ══════════════════════════════════════════════════════════════════════════
    # 10. EXECUTION POLICY 추천 (실측 기반 임계값)
    # ══════════════════════════════════════════════════════════════════════════

    def recommend_execution_policies(self) -> dict:
        df = self.fills.dropna(subset=["slippage_bps"])
        snap = self.snaps.dropna(subset=["spread_bps"])
        ev = self.events.dropna(subset=["order_to_fill_ms"])

        # 시간대별 위험 구간
        hour_slip = df.groupby("hour_kst")["slippage_bps"].mean()
        danger_hours = list(hour_slip[hour_slip > SLIPPAGE_WARN_BPS].index)

        # 종목별 위험 등급
        ticker_slip = df.groupby("ticker")["slippage_bps"].mean()
        bad_tickers = list(ticker_slip[ticker_slip > SLIPPAGE_BLOCK_BPS].index)
        warn_tickers = list(
            ticker_slip[(ticker_slip > SLIPPAGE_WARN_BPS) & (ticker_slip <= SLIPPAGE_BLOCK_BPS)].index
        )

        # 스프레드 기반 임계값 calibration
        p95_spread = snap["spread_bps"].quantile(0.95)
        median_spread = snap["spread_bps"].median()

        # 레이턴시 기반 fill poll 설정
        p90_latency = ev["order_to_fill_ms"].quantile(0.90)
        p99_latency = ev["order_to_fill_ms"].quantile(0.99)

        # 부분 체결 위험 종목
        partial_by_ticker = df.groupby("ticker")["is_partial"].mean()
        high_partial_tickers = list(partial_by_ticker[partial_by_ticker > PARTIAL_FILL_WARN].index)

        return {
            "slippage_thresholds": {
                "warn_bps": round(df["slippage_bps"].quantile(0.75), 2),
                "block_bps": round(df["slippage_bps"].quantile(0.95), 2),
                "current_warn_setting": SLIPPAGE_WARN_BPS,
                "current_block_setting": SLIPPAGE_BLOCK_BPS,
                "recommendation": f"p95={df['slippage_bps'].quantile(0.95):.1f}bps — "
                                  f"BLOCK을 {round(df['slippage_bps'].quantile(0.95), 0):.0f}bps로 조정 권장",
            },
            "spread_thresholds": {
                "median_bps": round(median_spread, 2),
                "p95_bps": round(p95_spread, 2),
                "warn_bps_recommended": round(median_spread * 2, 2),
                "block_bps_recommended": round(p95_spread, 2),
            },
            "latency_policy": {
                "fill_poll_delay_recommended_ms": round(p90_latency * 0.4, 0),
                "fill_poll_timeout_ms": round(p99_latency, 0),
                "current_fill_poll_attempts": 2,
                "recommended_fill_poll_attempts": 3 if p99_latency > 3000 else 2,
            },
            "time_restrictions": {
                "avoid_hours_kst": danger_hours,
                "high_risk_periods": [
                    "09:00-09:05 (opening auction spillover)",
                    "15:20-15:30 (closing auction)",
                    "11:30-13:30 (midday low liquidity)",
                ],
            },
            "ticker_restrictions": {
                "block_list": bad_tickers,
                "warn_list": warn_tickers,
                "high_partial_fill_risk": high_partial_tickers,
            },
            "vi_policy": {
                "action": "CANCEL_PENDING_AND_PAUSE",
                "pause_duration_sec": 120,
                "resume_condition": "spread_bps < warn_threshold AND latency < 2000ms",
            },
            "order_type_policy": {
                "market_order_max_slippage_bps": SLIPPAGE_WARN_BPS,
                "use_limit_for_tickers": warn_tickers + bad_tickers,
                "limit_price_offset_bps": round(median_spread / 2, 2),
            },
        }

    # ══════════════════════════════════════════════════════════════════════════
    # FULL REPORT
    # ══════════════════════════════════════════════════════════════════════════

    def run_full_report(self) -> None:
        self.load()
        n_fills = len(self.fills)
        n_snaps = len(self.snaps)

        _header("EXECUTION QUALITY ANALYSIS REPORT")
        print(f"fills={n_fills} | spread_snapshots={n_snaps} | "
              f"order_events={len(self.events)}")
        dates = self.fills["date_kst"].dropna()
        date_range = f"{dates.min()} ~ {dates.max()}" if len(dates) else "N/A"
        print(f"기간: {date_range}")
        print()

        # 1. 슬리피지 분포
        _section("1. REALIZED SLIPPAGE 분포")
        slip = self.analyze_slippage_distribution()
        _print_df(slip)
        _warn_if(slip.loc["pct_over_block", "value"] > 5,
                 f"WARNING: 체결의 {slip.loc['pct_over_block','value']:.1f}%가 BLOCK 임계값({SLIPPAGE_BLOCK_BPS}bps) 초과")

        # 2. 시간대별
        _section("2. 시간대별 SLIPPAGE / SPREAD / 위험도")
        hour = self.analyze_by_hour()
        cols = ["n", "slippage_mean", "slippage_p95", "partial_rate",
                "spread_mean_bps", "danger_score", "latency_mean_ms"]
        available = [c for c in cols if c in hour.columns]
        _print_df(hour[available].sort_index())

        dangerous_hours = hour[hour["danger_score"] > 60].index.tolist()
        if dangerous_hours:
            print(f"\n>>> DANGER ZONE (KST시간): {dangerous_hours}")

        # 3. 종목별 랭킹
        _section("3. 종목별 EXECUTION QUALITY RANKING")
        rank = self.rank_tickers()
        cols = ["n_fills", "slippage_mean_bps", "slippage_p95_bps",
                "spread_mean_bps", "partial_fill_rate", "latency_mean_ms",
                "total_exec_cost_bps", "exec_risk_score", "grade"]
        available = [c for c in cols if c in rank.columns]
        _print_df(rank[available])

        # 4. 레짐별
        _section("4. REGIME별 SLIPPAGE 비교")
        regime = self.analyze_by_regime()
        _print_df(regime[["n", "slippage_mean_bps", "slippage_p95_bps",
                           "partial_fill_rate", "slippage_mult_vs_normal", "tradeable"]])

        # 5. Toxicity
        _section("5. EXECUTION TOXICITY (Adverse Selection)")
        tox = self.analyze_toxicity()
        _print_df(tox)
        high_tox = tox[tox["toxicity_label"].isin(["HIGH", "CRITICAL"])]
        if len(high_tox):
            print(f"\n>>> TOXIC TICKERS: {list(high_tox.index)}")

        # 6. Opening quality
        _section("6. OPENING AUCTION QUALITY")
        opening = self.analyze_opening_quality()
        _print_df(opening[["n", "slippage_mean_bps", "slippage_p95_bps",
                            "partial_rate", "spread_mean_bps_real", "risk_label"]])

        # 7. VI
        _section("7. VI (변동성 완화장치) 체결 분석")
        vi = self.analyze_vi_execution()
        for k, v in vi.items():
            print(f"  {k:35s}: {v:.2f}" if isinstance(v, float) else f"  {k:35s}: {v}")
        if vi.get("vi_slippage_multiplier", 1.0) > 3.0:
            print(f"\n>>> VI 발동 시 슬리피지 {vi['vi_slippage_multiplier']:.1f}x — CANCEL_ON_VI 정책 필수")

        # 8. Stale quotes
        _section("8. STALE QUOTE 탐지")
        stale = self.detect_stale_quotes()
        _print_df(stale)

        # 9. Partial fills
        _section("9. PARTIAL FILL 분석")
        pf = self.analyze_partial_fills()
        _print_df(pf[["n", "partial_fill_rate", "avg_fill_ratio", "warning", "recommendation"]])

        # 10. Policy
        _section("10. EXECUTION POLICY 추천 (실측 calibration)")
        policy = self.recommend_execution_policies()
        print(json.dumps(policy, ensure_ascii=False, indent=2))

        # 요약
        _header("EXECUTIVE SUMMARY")
        self._print_summary(rank, regime, vi, tox)

    def _print_summary(self, rank, regime, vi, tox) -> None:
        df = self.fills.dropna(subset=["slippage_bps"])
        snap = self.snaps.dropna(subset=["spread_bps"])
        ev = self.events.dropna(subset=["order_to_fill_ms"])

        worst_ticker = rank.index[0] if len(rank) else "N/A"
        worst_slip = rank.iloc[0]["slippage_mean_bps"] if len(rank) else 0
        worst_regime = regime.index[0] if len(regime) else "N/A"
        worst_regime_mult = regime.iloc[0].get("slippage_mult_vs_normal", 1.0)

        toxic_count = (tox["toxicity_label"].isin(["HIGH", "CRITICAL"])).sum() if len(tox) else 0

        print(f"""
  ■ 최악 종목        : {worst_ticker} (avg slippage {worst_slip:.1f}bps)
  ■ 최악 레짐        : {worst_regime} (정상 대비 {worst_regime_mult:.1f}x)
  ■ VI 슬리피지 배율 : {vi.get('vi_slippage_multiplier', 'N/A')}x
  ■ Toxic 종목 수    : {toxic_count}개
  ■ 전체 슬리피지 P95: {df['slippage_bps'].quantile(0.95):.1f}bps
  ■ 스프레드 중앙값  : {snap['spread_bps'].median():.1f}bps
  ■ 체결 레이턴시 P95: {ev['order_to_fill_ms'].quantile(0.95):.0f}ms

  ▶ 즉시 추가해야 할 execution policy:
    1. CANCEL_ON_VI: VI 발동 종목 즉시 주문 취소 + 120초 거래 중단
    2. BLOCK_OPENING_5MIN: 09:00-09:05 시장가 주문 완전 차단
    3. SPREAD_GATE: spread_bps > {snap['spread_bps'].quantile(0.95):.0f}bps 시 LIMIT only
    4. PARTIAL_FILL_TIMEOUT: 50% 미만 체결 후 30초 경과 시 잔여 취소
    5. STALE_QUOTE_CHECK: fill_price vs snap_ask 차이 > 2×spread 시 재주문 차단
""")


# ── 출력 유틸 ──────────────────────────────────────────────────────────────────

def _header(title: str) -> None:
    print("\n" + "═" * 70)
    print(f"  {title}")
    print("═" * 70)


def _section(title: str) -> None:
    print(f"\n{'─' * 60}")
    print(f"  {title}")
    print("─" * 60)


def _print_df(df: pd.DataFrame) -> None:
    with pd.option_context(
        "display.max_columns", 20,
        "display.width", 120,
        "display.float_format", "{:.2f}".format,
    ):
        print(df.to_string())


def _warn_if(condition: bool, msg: str) -> None:
    if condition:
        print(f"\n⚠  {msg}")


if __name__ == "__main__":
    analyst = ExecutionAnalyst()
    analyst.run_full_report()
