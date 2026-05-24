import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytz

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "trading_bot"
for path in (str(BOT), str(ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from src.core.event_store import EventStore
from src.execution import ExecutionEngine, OrderRequest
from src.market.clock import build_market_clock
from src.risk import PortfolioState, RiskContext, RiskEngine, TradeRequest
from src.strategy.trader import Trader, _classify_event_payload
from src.trading.models import MarketRegime, StrategySignal


KST = pytz.timezone("Asia/Seoul")


def volatile_price_history(length=80, base=10000):
    return [
        base + ((idx % 8) - 4) * 80 + idx * 2
        for idx in range(length)
    ]


class FakeKIS:
    is_paper = True

    def __init__(self):
        self.orders = []
        self.cancelled = []
        self.execution_status = "FILLED"
        self.partial_fill_qty = None

    def get_price(self, ticker):
        return {
            "ticker": ticker,
            "name": "테스트",
            "current": 10000,
            "open": 9800,
            "prev_close": 10200,
            "volume": 200000,
            "change_rate": -1.96,
        }

    def get_balance(self):
        return {
            "cash": 50_000_000,
            "total_eval": 50_000_000,
            "total_profit": 0.0,
            "positions": [],
        }

    def get_daily_bars(self, ticker, start_date, end_date):
        closes = volatile_price_history(40)
        return pd.DataFrame({
            "date": [f"202605{i + 1:02d}" for i in range(40)],
            "open": closes,
            "high": [v + 100 for v in closes],
            "low": [v - 100 for v in closes],
            "close": closes,
            "volume": [1_000_000] * 40,
        })

    def get_vi_status(self, ticker):
        return {"ticker": ticker, "is_vi": False, "rows": []}

    def get_market_cap_ranking(self, top_n=30, market="KOSPI"):
        if market == "KOSDAQ":
            return [{"stck_shrn_iscd": "035720"}][:top_n]
        return [
            {"stck_shrn_iscd": "005930"},
            {"mksc_shrn_iscd": "000660"},
        ][:top_n]

    def get_buyable(self, ticker, price=0, order_type="01"):
        return {"cash_buy_qty": 10_000, "max_buy_qty": 10_000}

    def place_order(self, ticker, qty, price, is_buy):
        order_no = f"T{len(self.orders) + 1:04d}"
        self.orders.append({
            "ticker": ticker,
            "qty": qty,
            "price": price,
            "is_buy": is_buy,
            "order_no": order_no,
        })
        return {"ODNO": order_no}

    def get_order_executions(self, order_no, ticker="", side="", date=None):
        qty = next((o["qty"] for o in self.orders if o["order_no"] == order_no), 0)
        if self.execution_status == "SUBMITTED":
            filled = 0
            remaining = qty
            status = "SUBMITTED"
        elif self.execution_status == "PARTIALLY_FILLED":
            filled = self.partial_fill_qty if self.partial_fill_qty is not None else max(qty // 2, 1)
            remaining = max(qty - filled, 0)
            status = "PARTIALLY_FILLED"
        else:
            filled = qty
            remaining = 0
            status = "FILLED"
        return {
            "order_no": order_no,
            "ticker": ticker,
            "ordered_qty": qty,
            "filled_qty": filled,
            "remaining_qty": remaining,
            "avg_fill_price": 10000.0,
            "status": status,
            "raw": [],
        }

    def cancel_order(self, order_no, ticker="", qty=0):
        self.cancelled.append({"order_no": order_no, "ticker": ticker, "qty": qty})
        return {"ODNO": order_no, "cancelled_qty": qty}


def _buy_candidate():
    now = datetime.now().isoformat()
    return {
        "ticker": "005930",
        "name": "삼성전자",
        "prev_close": 10000,
        "open": 9800,
        "current": 10000,
        "gap_pct": -3.0,
        "volume_ratio": 2.0,
        "sector": "반도체",
        "atr": 100,
        "screened_at": now,
        "risk_timestamp": KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
    }


def _buy_signal():
    return StrategySignal(
        ticker="005930",
        signal="BUY",
        strategy_name="test",
        confidence=80,
        entry_price=9800,
        take_profit_price=10300,
        stop_loss_price=9600,
        regime="BULL",
        indicators={"rsi_threshold": 30.0},
        notes=["test"],
    )


class TradingValidationTest(unittest.TestCase):
    def test_event_payload_classifier_marks_dangerous_disclosure_high(self):
        level, tags = _classify_event_payload({
            "ticker": "005930",
            "title": "대규모 유상증자 및 적자전환 공시",
        })

        self.assertEqual(level, "HIGH")
        self.assertTrue({"financing_stress", "earnings_shock"}.intersection(tags))

    def test_screener_uses_batched_universe_snapshot_before_kis(self):
        from src.strategy.screener import GapDownScreener

        fake_kis = FakeKIS()
        screener = GapDownScreener(fake_kis)
        screener._universe_rows = {
            "005930": {
                "ticker": "005930",
                "name": "삼성전자",
                "prev_close": 10000,
                "open": 9700,
                "close": 9800,
                "volume": 300000,
            }
        }

        snap = screener._price_snapshot("005930")

        self.assertEqual(snap["source"], "pykrx_batch")
        self.assertEqual(snap["open"], 9700)

    def test_screener_falls_back_to_kis_ranking_when_krx_universe_empty(self):
        from src.strategy.screener import GapDownScreener

        fake_kis = FakeKIS()
        screener = GapDownScreener(fake_kis)

        with patch("src.market.get_trading_value_top_universe", return_value=[]):
            tickers = screener.get_universe()

        self.assertEqual(tickers, ["005930", "000660", "035720"])

    def test_trading_value_universe_negative_result_is_cached(self):
        import src.market.universe as universe

        with tempfile.TemporaryDirectory() as tmp:
            old_cache_file = universe._CACHE_FILE
            universe._CACHE_FILE = Path(tmp) / "universe_cache.json"
            universe._cache = {}
            universe._cache_until = datetime.min
            universe._last_good_rows = {}
            try:
                with patch("src.market.universe._fetch_ranked_rows", return_value=[]) as fetch:
                    first = universe.get_trading_value_top_universe(300)
                    second = universe.get_trading_value_top_universe(300)
            finally:
                universe._CACHE_FILE = old_cache_file
                universe._cache = {}
                universe._cache_until = datetime.min
                universe._last_good_rows = {}

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(fetch.call_count, 1)

    def test_trading_value_universe_uses_disk_cache_as_membership_only(self):
        import src.market.universe as universe

        rows = [{
            "ticker": "005930",
            "name": "삼성전자",
            "market": "KOSPI",
            "trading_value": 1000000,
            "open": 9700,
            "close": 9800,
            "prev_close": 10000,
            "volume": 300000,
            "as_of": "20260522",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            old_cache_file = universe._CACHE_FILE
            universe._CACHE_FILE = Path(tmp) / "universe_cache.json"
            universe._cache = {}
            universe._cache_until = datetime.min
            universe._last_good_rows = {}
            try:
                universe._save_disk_cache(300, rows)
                with patch("src.market.universe._fetch_ranked_rows", return_value=[]):
                    restored = universe.get_trading_value_top_universe(300)
            finally:
                universe._CACHE_FILE = old_cache_file
                universe._cache = {}
                universe._cache_until = datetime.min
                universe._last_good_rows = {}

        self.assertEqual(restored[0]["ticker"], "005930")
        self.assertTrue(restored[0]["price_snapshot_stale"])

    def test_stale_universe_row_uses_kis_realtime_price(self):
        from src.strategy.screener import GapDownScreener

        fake_kis = FakeKIS()
        screener = GapDownScreener(fake_kis)
        screener._universe_rows = {
            "005930": {
                "ticker": "005930",
                "name": "삼성전자",
                "prev_close": 10000,
                "open": 9700,
                "close": 9800,
                "volume": 300000,
                "price_snapshot_stale": True,
            }
        }

        snap = screener._price_snapshot("005930")

        self.assertEqual(snap["source"], "kis_realtime")
        self.assertEqual(snap["open"], 9800)

    def test_execution_engine_cancels_unfilled_order(self):
        fake_kis = FakeKIS()
        fake_kis.execution_status = "SUBMITTED"
        engine = ExecutionEngine(fake_kis, fill_poll_attempts=1)

        result = engine.submit_order(OrderRequest(
            ticker="005930",
            side="BUY",
            quantity=10,
            strategy_id="test",
        ))

        self.assertEqual(result.status, "CANCELLED")
        self.assertEqual(result.filled_quantity, 0)
        self.assertEqual(fake_kis.cancelled[0]["qty"], 10)

    def test_trader_does_not_create_position_without_fill(self):
        fake_kis = FakeKIS()
        fake_kis.execution_status = "SUBMITTED"
        trader = Trader(fake_kis, dry_run=False)
        with tempfile.TemporaryDirectory() as tmp:
            trader.events = EventStore(Path(tmp) / "events.sqlite3")
            trader.execution.audit.log_dir = Path(tmp) / "logs"
            candidate = _buy_candidate()
            regime = MarketRegime(
                regime="BULL",
                kospi_change_20d=3.0,
                kospi_above_ma60=True,
                ma20_above_ma60=True,
                note="test bull",
            )
            signal = _buy_signal()

            with patch("src.trading.engine.detect_regime", return_value=regime), \
                 patch.object(trader.strategy_engine, "generate_signals", return_value=[signal]), \
                 patch("src.strategy.trader.build_rsi_series", return_value=(20.0, 20)):
                bought = trader.evaluate_and_buy([candidate])

        self.assertEqual(bought, [])
        self.assertEqual(trader.positions, [])
        self.assertEqual(fake_kis.cancelled[0]["ticker"], "005930")

    def test_trader_tracks_only_partial_fill_quantity(self):
        fake_kis = FakeKIS()
        fake_kis.execution_status = "PARTIALLY_FILLED"
        fake_kis.partial_fill_qty = 7
        trader = Trader(fake_kis, dry_run=False)
        with tempfile.TemporaryDirectory() as tmp:
            trader.events = EventStore(Path(tmp) / "events.sqlite3")
            trader.execution.audit.log_dir = Path(tmp) / "logs"
            candidate = _buy_candidate()
            regime = MarketRegime(
                regime="BULL",
                kospi_change_20d=3.0,
                kospi_above_ma60=True,
                ma20_above_ma60=True,
                note="test bull",
            )
            signal = _buy_signal()

            with patch("src.trading.engine.detect_regime", return_value=regime), \
                 patch.object(trader.strategy_engine, "generate_signals", return_value=[signal]), \
                 patch("src.strategy.trader.build_rsi_series", return_value=(20.0, 20)):
                bought = trader.evaluate_and_buy([candidate])

        self.assertEqual(len(bought), 1)
        self.assertEqual(bought[0].qty, 7)
        self.assertTrue(fake_kis.cancelled)

    def test_trader_loads_recent_event_risk_from_event_store(self):
        fake_kis = FakeKIS()
        trader = Trader(fake_kis, dry_run=True)
        with tempfile.TemporaryDirectory() as tmp:
            trader.events = EventStore(Path(tmp) / "events.sqlite3")
            trader.events.append(
                "disclosure_event",
                "test",
                {"ticker": "005930", "title": "감사의견 비적정 관련 풍문"},
            )

            risk = trader._event_risk_for("005930", {})

        self.assertEqual(risk["level"], "HIGH")
        self.assertEqual(risk["source"], "disclosure_event")

    def test_trader_records_buy_skip_reason_when_strategy_has_no_signal(self):
        fake_kis = FakeKIS()
        trader = Trader(fake_kis, dry_run=False)
        with tempfile.TemporaryDirectory() as tmp:
            trader.events = EventStore(Path(tmp) / "events.sqlite3")
            candidate = _buy_candidate()
            candidate["_bars"] = pd.DataFrame({"close": [10000, 9900, 9800]})
            candidate["_indicators"] = {"ok": True, "rsi": 20.0, "signal_score": 100}
            regime = MarketRegime(
                regime="BULL",
                kospi_change_20d=3.0,
                kospi_above_ma60=True,
                ma20_above_ma60=True,
                note="test bull",
            )

            with patch("src.trading.engine.detect_regime", return_value=regime), \
                 patch.object(trader.strategy_engine, "generate_signals", return_value=[]):
                bought = trader.evaluate_and_buy([candidate])

            skips = trader.events.latest(limit=1, event_type="buy_skip")

        self.assertEqual(bought, [])
        self.assertEqual(skips[0]["payload"]["ticker"], "005930")
        self.assertEqual(skips[0]["payload"]["reason"], "strategy_no_signal")

    def test_dashboard_buy_blocking_reason_prefers_latest_skip(self):
        from src.dashboard.state import _buy_blocking_reason

        reason = _buy_blocking_reason(
            {
                "id": 1,
                "event_type": "strategy_signal",
                "payload": {"candidate_count": 1},
                "created_at": "2026-05-22T10:00:00",
            },
            {
                "id": 3,
                "event_type": "buy_skip",
                "payload": {"ticker": "005930", "reason": "risk_blocked"},
            },
            {
                "id": 2,
                "event_type": "risk_assessment",
                "payload": {"allowed": False, "summary": "old risk block"},
            },
            None,
        )

        self.assertEqual(reason, "005930 매수 스킵: risk_blocked")

    def test_dashboard_buy_blocking_reason_detects_after_hours_scan_only(self):
        from src.dashboard.state import _buy_blocking_reason

        reason = _buy_blocking_reason(
            {
                "id": 10,
                "event_type": "strategy_signal",
                "created_at": "2026-05-22T20:24:03",
                "payload": {"candidate_count": 9},
            },
            None,
            None,
            None,
        )

        self.assertEqual(reason, "후보는 생성됐지만 매수 가능 시간대 밖의 스캔")

    def test_market_clock_marks_after_hours_and_next_buy_window(self):
        clock = build_market_clock(KST.localize(datetime(2026, 5, 22, 20, 24, 0)))

        self.assertEqual(clock["phase"], "AFTER_HOURS")
        self.assertFalse(clock["is_buy_window"])
        self.assertIn("2026-05-25T09:00:00", clock["next_buy_start"])

    def test_dashboard_buy_blocking_reason_reports_offhours_plan(self):
        from src.dashboard.state import _buy_blocking_reason

        signal = {
            "id": 1,
            "event_type": "strategy_signal",
            "created_at": "2026-05-22T20:24:03",
            "payload": {"candidate_count": 9},
        }
        plan = {
            "id": 2,
            "event_type": "offhours_plan",
            "created_at": "2026-05-22T20:30:00",
            "payload": {"candidate_count": 9, "next_buy_start": "2026-05-25T09:00:00+09:00"},
        }

        reason = _buy_blocking_reason(signal, None, None, None, None, None, None, plan)

        self.assertIn("장외 준비 완료", reason)
        self.assertIn("후보 9개", reason)

    def test_dashboard_buy_blocking_reason_reports_trade_decision(self):
        from src.dashboard.state import _buy_blocking_reason

        signal = {
            "id": 1,
            "event_type": "strategy_signal",
            "created_at": "2026-05-22T10:00:00",
            "payload": {"candidate_count": 1},
        }
        decision = {
            "id": 4,
            "event_type": "trade_decision",
            "created_at": "2026-05-22T10:01:00",
            "payload": {
                "ticker": "005930",
                "action": "REDUCE_SIZE",
                "is_actionable": True,
                "final_qty": 3,
                "conviction_score": 72,
            },
        }

        reason = _buy_blocking_reason(
            signal,
            None,
            None,
            None,
            latest_trade_decision=decision,
        )

        self.assertIn("005930 최종 의사결정 REDUCE_SIZE", reason)
        self.assertIn("3주", reason)

    def test_quant_maturity_requires_real_validation_artifact_for_expert_target(self):
        from src.dashboard import state as dashboard_state

        original = dashboard_state._has_non_dry_validation_artifact
        try:
            dashboard_state._has_non_dry_validation_artifact = lambda: False
            maturity = dashboard_state._quant_maturity(
                counts={"strategy_signal": 1, "trade_decision": 1},
                latest_kis_check={"payload": {"ok": True}},
                latest_ws_status={"event_type": "websocket_connected"},
            )
            self.assertLess(maturity["code_maturity_pct"], 95)
            self.assertIn("walkforward_montecarlo_validation", maturity["missing"])

            dashboard_state._has_non_dry_validation_artifact = lambda: True
            maturity = dashboard_state._quant_maturity(
                counts={"strategy_signal": 1, "trade_decision": 1},
                latest_kis_check={"payload": {"ok": True}},
                latest_ws_status={"event_type": "websocket_connected"},
            )
            self.assertGreaterEqual(maturity["code_maturity_pct"], 95)
            self.assertGreaterEqual(maturity["target_code_maturity_pct"], 95)
            self.assertIn("퀀트 전문가급", maturity["phase"])
        finally:
            dashboard_state._has_non_dry_validation_artifact = original

    def test_trader_news_digest_uses_counts_not_ai_text_for_risk(self):
        fake_kis = FakeKIS()
        trader = Trader(fake_kis, dry_run=True)
        digest = {
            "total": 8,
            "bull_count": 1,
            "bear_count": 6,
            "overall_sentiment": "bear",
            "ai_summary": "요약 문장",
            "ai_available": True,
            "ai_model": "claude-3-5-haiku-latest",
            "ai_error": None,
        }

        with patch("src.market.news_digest.build_news_digest", return_value=digest):
            factors = trader._news_digest_factors()

        self.assertEqual(factors["news_bear_count"], 6)
        self.assertEqual(factors["news_overall_sentiment"], "bear")
        self.assertNotIn("ai_summary", factors)

    def test_risk_engine_approves_normal_market_order(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=10,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
        )

        assessment = engine.evaluate(ctx)

        self.assertTrue(assessment.is_allowed, assessment.summary())
        self.assertIn(assessment.final_verdict, ("APPROVED", "WARNED"))

    def test_risk_engine_blocks_oversized_single_position(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=1000,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
        )

        assessment = engine.evaluate(ctx)

        self.assertFalse(assessment.is_allowed)
        self.assertIn("position_limit", assessment.blocking_checks)

    def test_risk_engine_blocks_high_event_risk(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=10,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
            professional_factors={
                "gap_pct": -3.0,
                "volume_ratio": 2.0,
                "event_risk_level": "HIGH",
                "event_tags": ["earnings_shock"],
            },
        )

        assessment = engine.evaluate(ctx)

        self.assertFalse(assessment.is_allowed)
        self.assertIn("professional_factors", assessment.blocking_checks)

    def test_risk_engine_warns_on_bearish_economic_news(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=10,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
            professional_factors={
                "gap_pct": -3.0,
                "volume_ratio": 2.0,
                "event_risk_level": "LOW",
                "news_overall_sentiment": "bear",
                "news_total": 10,
                "news_bear_count": 6,
            },
        )

        assessment = engine.evaluate(ctx)

        self.assertTrue(assessment.is_allowed)
        self.assertIn("professional_factors", assessment.warning_checks)

    def test_risk_engine_blocks_wide_orderbook_spread(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=10,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
            professional_factors={
                "gap_pct": -3.0,
                "volume_ratio": 2.0,
                "orderbook_spread_pct": 1.0,
                "event_risk_level": "LOW",
            },
        )

        assessment = engine.evaluate(ctx)

        self.assertFalse(assessment.is_allowed)
        self.assertIn("professional_factors", assessment.blocking_checks)

    def test_risk_engine_blocks_gap_too_large_vs_atr(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=10,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
            professional_factors={
                "gap_pct": -5.0,
                "volume_ratio": 2.0,
                "gap_atr_ratio": 3.5,
                "event_risk_level": "LOW",
            },
        )

        assessment = engine.evaluate(ctx)

        self.assertFalse(assessment.is_allowed)
        self.assertIn("professional_factors", assessment.blocking_checks)

    def test_risk_engine_blocks_strong_bear_market_environment(self):
        engine = RiskEngine()
        ctx = RiskContext(
            request=TradeRequest(
                ticker="005930",
                action="BUY",
                quantity=10,
                price=10000,
                sector="반도체",
            ),
            portfolio=PortfolioState(total_value=50_000_000, cash=50_000_000),
            timestamp=KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            price_history=volatile_price_history(),
            avg_daily_volume=1_000_000,
            avg_daily_volume_krw=10_000_000_000,
            prev_close=10000,
            index_change_pct=0.2,
            vi_status={"is_vi": False},
            professional_factors={
                "gap_pct": -3.0,
                "volume_ratio": 2.0,
                "event_risk_level": "LOW",
                "market_overall_key": "STRONG_BEAR",
                "vix": 32.0,
                "usd_krw": 1420,
            },
        )

        assessment = engine.evaluate(ctx)

        self.assertFalse(assessment.is_allowed)
        self.assertIn("professional_factors", assessment.blocking_checks)

    def test_candidate_flow_places_paper_order_after_rsi_and_risk_pass(self):
        fake_kis = FakeKIS()
        trader = Trader(fake_kis, dry_run=False)
        with tempfile.TemporaryDirectory() as tmp:
            trader.events = EventStore(Path(tmp) / "events.sqlite3")
            trader.execution.audit.log_dir = Path(tmp) / "logs"

            candidate = {
                "ticker": "005930",
                "name": "삼성전자",
                "prev_close": 10000,
                "open": 9800,
                "current": 10000,
                "gap_pct": -3.0,
                "volume_ratio": 2.0,
                "sector": "반도체",
                "atr": 100,
                "screened_at": datetime.now().isoformat(),
                "risk_timestamp": KST.localize(datetime(2026, 5, 22, 10, 0, 0)),
            }
            regime = MarketRegime(
                regime="BULL",
                kospi_change_20d=3.0,
                kospi_above_ma60=True,
                ma20_above_ma60=True,
                note="test bull",
            )
            signal = StrategySignal(
                ticker="005930",
                signal="BUY",
                strategy_name="test",
                confidence=80,
                entry_price=9800,
                take_profit_price=10300,
                stop_loss_price=9600,
                regime="BULL",
                indicators={"rsi_threshold": 30.0},
                notes=["test"],
            )

            with patch("src.trading.engine.detect_regime", return_value=regime), \
                 patch.object(trader.strategy_engine, "generate_signals", return_value=[signal]), \
                 patch("src.strategy.trader.build_rsi_series", return_value=(20.0, 20)):
                bought = trader.evaluate_and_buy([candidate])

            self.assertEqual(len(bought), 1)
            self.assertEqual(len(fake_kis.orders), 1)
            self.assertEqual(fake_kis.orders[0]["ticker"], "005930")

    def test_default_flow_does_not_call_ai_trade_confirm(self):
        fake_kis = FakeKIS()
        trader = Trader(fake_kis, dry_run=False)
        with tempfile.TemporaryDirectory() as tmp:
            trader.events = EventStore(Path(tmp) / "events.sqlite3")
            trader.execution.audit.log_dir = Path(tmp) / "logs"
            regime = MarketRegime(
                regime="BULL",
                kospi_change_20d=3.0,
                kospi_above_ma60=True,
                ma20_above_ma60=True,
                note="test bull",
            )

            with patch("src.trading.engine.detect_regime", return_value=regime), \
                 patch.object(trader.strategy_engine, "generate_signals", return_value=[_buy_signal()]), \
                 patch("src.strategy.trader.build_rsi_series", return_value=(20.0, 20)), \
                 patch("src.market.environment.ai_trade_confirm") as ai_confirm:
                bought = trader.evaluate_and_buy([_buy_candidate()])

            self.assertEqual(len(bought), 1)
            ai_confirm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
