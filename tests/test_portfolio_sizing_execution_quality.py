from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "trading_bot"
for _p in (str(BOT), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.execution import estimate_execution_quality
from src.portfolio import size_candidate_position
from src.risk import PortfolioState, Position


def _portfolio(**kwargs) -> PortfolioState:
    return PortfolioState(
        total_value=kwargs.get("total_value", 50_000_000),
        cash=kwargs.get("cash", 50_000_000),
        positions=kwargs.get("positions", {}),
    )


class PortfolioSizingTest(unittest.TestCase):
    def test_high_factor_allows_larger_quantity_than_low_factor(self):
        p = _portfolio()
        high = size_candidate_position(
            {"ticker": "HIGH", "factor_score": 85, "screener_signal_score": 80},
            p,
            current_price=10_000,
            requested_qty=300,
        )
        low = size_candidate_position(
            {"ticker": "LOW", "factor_score": 25, "screener_signal_score": 20},
            p,
            current_price=10_000,
            requested_qty=300,
        )

        self.assertGreater(high.recommended_qty, low.recommended_qty)
        self.assertGreater(high.target_position_pct, low.target_position_pct)

    def test_existing_position_reduces_available_quantity(self):
        p = _portfolio(positions={
            "005930": Position("005930", quantity=200, avg_price=10_000, current_price=10_000)
        })

        decision = size_candidate_position(
            {"ticker": "005930", "factor_score": 90},
            p,
            current_price=10_000,
            requested_qty=200,
            max_single_position_pct=5,
        )

        self.assertLess(decision.recommended_qty, 200)
        self.assertTrue(decision.is_reduced)

    def test_sector_cap_reduces_quantity(self):
        p = _portfolio(positions={
            "000660": Position("000660", quantity=900, avg_price=10_000, current_price=10_000, sector="반도체")
        })

        decision = size_candidate_position(
            {"ticker": "005930", "sector": "반도체", "factor_score": 90},
            p,
            current_price=10_000,
            requested_qty=300,
            max_sector_pct=20,
        )

        self.assertLess(decision.recommended_qty, 300)
        self.assertTrue(any("섹터" in w for w in decision.warnings))

    def test_liquidity_cap_reduces_quantity(self):
        p = _portfolio()

        decision = size_candidate_position(
            {"ticker": "ILLIQ", "factor_score": 90, "avg_daily_volume_krw": 20_000_000},
            p,
            current_price=10_000,
            requested_qty=300,
            max_order_volume_ratio=0.03,
        )

        self.assertLessEqual(decision.recommended_qty, 60)
        self.assertTrue(any("유동성" in w for w in decision.warnings))

    def test_missing_factor_does_not_block(self):
        p = _portfolio()

        decision = size_candidate_position(
            {"ticker": "MISS"},
            p,
            current_price=10_000,
            requested_qty=100,
        )

        self.assertGreater(decision.recommended_qty, 0)
        self.assertTrue(decision.warnings)

    def test_invalid_price_returns_zero(self):
        decision = size_candidate_position(
            {"ticker": "BAD"},
            _portfolio(),
            current_price=0,
            requested_qty=100,
        )

        self.assertEqual(decision.recommended_qty, 0)


class ExecutionQualityTest(unittest.TestCase):
    def test_good_orderbook_scores_ok(self):
        quality = estimate_execution_quality(
            current_price=10_000,
            quantity=10,
            avg_daily_volume_krw=10_000_000_000,
            volume_ratio=2.5,
            orderbook={
                "best_bid": 9_990,
                "best_ask": 10_000,
                "ask_sizes": [1000, 800, 500],
            },
        )

        self.assertGreaterEqual(quality.score, 70)
        self.assertEqual(quality.action, "OK")

    def test_wide_spread_and_poor_depth_warns(self):
        quality = estimate_execution_quality(
            current_price=10_000,
            quantity=1000,
            avg_daily_volume_krw=20_000_000,
            volume_ratio=0.5,
            orderbook={
                "best_bid": 9_900,
                "best_ask": 10_100,
                "ask_sizes": [100],
            },
        )

        self.assertLess(quality.score, 50)
        self.assertIn(quality.action, {"REDUCE_SIZE", "AVOID_MARKET_ORDER"})
        self.assertTrue(quality.warnings)

    def test_missing_orderbook_still_returns_score(self):
        quality = estimate_execution_quality(
            current_price=10_000,
            quantity=10,
            avg_daily_volume_krw=1_000_000_000,
            orderbook=None,
        )

        self.assertGreater(quality.score, 0)
        self.assertTrue(quality.warnings)

    def test_invalid_order_blocks_quality(self):
        quality = estimate_execution_quality(
            current_price=0,
            quantity=10,
        )

        self.assertEqual(quality.action, "BLOCK")
        self.assertEqual(quality.score, 0)


if __name__ == "__main__":
    unittest.main()
