from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "trading_bot"
for _p in (str(BOT), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.market.factors import FactorScore, rank_with_factor_scores, score_candidate_factors


def _bars(start: float = 10_000, step: float = 20, days: int = 90, volume: int = 100_000) -> pd.DataFrame:
    closes = [start + i * step for i in range(days)]
    return pd.DataFrame({
        "open": [c * 0.995 for c in closes],
        "high": [c * 1.02 for c in closes],
        "low": [c * 0.98 for c in closes],
        "close": closes,
        "volume": [volume + i * 100 for i in range(days)],
    })


class FactorScoringTest(unittest.TestCase):
    def test_score_has_required_fields(self):
        score = score_candidate_factors(
            {"ticker": "005930", "volume_ratio": 2.0, "today_volume": 100_000, "current": 70_000},
            _bars(),
        )

        self.assertIsInstance(score, FactorScore)
        self.assertGreaterEqual(score.total_score, 0)
        self.assertLessEqual(score.total_score, 100)
        self.assertIn(score.grade, {"A", "B", "C", "D", "F"})
        self.assertTrue(score.reasons)

    def test_good_fundamentals_improve_value_score(self):
        weak = score_candidate_factors(
            {"ticker": "000001", "volume_ratio": 1.0, "per": 30, "pbr": 3.0, "roe": 2},
            _bars(),
        )
        strong = score_candidate_factors(
            {"ticker": "000002", "volume_ratio": 1.0, "per": 7, "pbr": 0.7, "roe": 18},
            _bars(),
        )

        self.assertGreater(strong.value_score, weak.value_score)
        self.assertGreater(strong.total_score, weak.total_score)

    def test_risky_downtrend_gets_penalty(self):
        safe = score_candidate_factors(
            {"ticker": "100000", "volume_ratio": 2.0, "today_volume": 200_000, "current": 10_000},
            _bars(start=10_000, step=15),
        )
        risky = score_candidate_factors(
            {"ticker": "200000", "volume_ratio": 0.5, "today_volume": 10_000, "current": 5_000},
            _bars(start=20_000, step=-120),
        )

        self.assertGreater(safe.total_score, risky.total_score)
        self.assertGreater(risky.risk_penalty, 0)
        self.assertTrue(risky.warnings)

    def test_empty_bars_returns_conservative_score(self):
        score = score_candidate_factors({"ticker": "005930"}, pd.DataFrame())

        self.assertGreaterEqual(score.total_score, 0)
        self.assertLessEqual(score.total_score, 100)
        self.assertTrue(score.warnings)

    def test_as_dict_is_json_shape(self):
        score = score_candidate_factors(
            {"ticker": "005930", "volume_ratio": 2.0},
            _bars(),
        ).as_dict()

        self.assertIn("total_score", score)
        self.assertIn("metrics", score)
        self.assertIsInstance(score["reasons"], list)

    def test_rank_with_factor_scores(self):
        low = {"ticker": "LOW", "factor": FactorScore(30, "F", 30, 30, 30, 30, 0)}
        high = {"ticker": "HIGH", "factor": FactorScore(80, "A", 80, 80, 80, 80, 0)}

        ranked = rank_with_factor_scores([low, high])

        self.assertEqual(ranked[0]["ticker"], "HIGH")
        self.assertEqual(ranked[0]["factor_score"], 80)


if __name__ == "__main__":
    unittest.main()
