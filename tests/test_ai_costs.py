import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "trading_bot"
for path in (str(BOT), str(ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from src.ai.costs import (  # noqa: E402
    AICallProfile,
    build_cost_plan,
    build_recommended_profiles,
    estimate_profile_cost,
    should_allow_ai_call,
)


class AICostEstimationTest(unittest.TestCase):
    def test_profile_cost_uses_input_output_and_cache(self):
        line = estimate_profile_cost(
            AICallProfile(
                name="test",
                model="gpt-5.5",
                daily_calls=10,
                input_tokens_per_call=1000,
                output_tokens_per_call=100,
                cached_input_ratio=0.5,
            ),
            trading_days=20,
        )

        self.assertEqual(line.monthly_calls, 200)
        self.assertEqual(line.monthly_input_tokens, 200_000)
        self.assertEqual(line.monthly_cached_input_tokens, 100_000)
        self.assertGreater(line.estimated_cost_usd, 0)

    def test_recommended_plan_keeps_frontier_calls_to_finalists(self):
        profiles = build_recommended_profiles(
            universe_size=300,
            finalist_calls_per_day=5,
            screening_model="gpt-5.4-mini",
            finalist_model="gpt-5.5",
        )

        self.assertEqual(profiles[1].daily_calls, 30)
        self.assertEqual(profiles[2].daily_calls, 5)
        self.assertEqual(profiles[2].model, "gpt-5.5")

    def test_cost_plan_ok_under_reasonable_budget(self):
        plan = build_cost_plan(
            monthly_budget_usd=100,
            trading_days=20,
            universe_size=300,
            finalist_calls_per_day=5,
        )

        self.assertEqual(plan.status, "OK")
        self.assertLess(plan.estimated_monthly_cost_usd, 100)

    def test_cost_plan_blocks_when_budget_exceeded(self):
        plan = build_cost_plan(
            monthly_budget_usd=5,
            trading_days=20,
            universe_size=300,
            finalist_calls_per_day=10,
        )

        self.assertEqual(plan.status, "BLOCK")

    def test_budget_guard_blocks_after_spend_exceeds_budget(self):
        plan = build_cost_plan(
            monthly_budget_usd=50,
            trading_days=20,
            universe_size=300,
            finalist_calls_per_day=5,
        )

        allowed, reason = should_allow_ai_call(plan, spent_month_to_date_usd=51)

        self.assertFalse(allowed)
        self.assertIn("초과", reason)

    def test_unknown_model_rejected(self):
        with self.assertRaises(ValueError):
            estimate_profile_cost(
                AICallProfile("bad", "unknown-model", 1, 1, 1),
                trading_days=20,
            )


if __name__ == "__main__":
    unittest.main()
