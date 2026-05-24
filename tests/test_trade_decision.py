from __future__ import annotations

import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "trading_bot"
for _p in (str(BOT), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.trading import build_trade_decision_packet


@dataclass
class FakeRisk:
    is_allowed: bool = True
    final_verdict: str = "APPROVED"
    blocking_checks: list[str] | None = None
    warning_checks: list[str] | None = None


@dataclass
class FakeSizing:
    recommended_qty: int
    reasons: list[str] | None = None
    warnings: list[str] | None = None


@dataclass
class FakeQuality:
    score: int
    grade: str = "B"
    action: str = "OK"
    reasons: list[str] | None = None
    warnings: list[str] | None = None


class TradeDecisionPacketTest(unittest.TestCase):
    def test_approve_good_candidate(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "name": "삼성전자", "factor_score": 80, "gap_pct": -3.0},
            requested_qty=10,
            current_qty=10,
            signal_confidence=85,
            signal_score=75,
            risk_assessment=FakeRisk(warning_checks=[]),
            execution_quality=FakeQuality(score=85),
            market_environment={"grade": "A", "score": 80},
        )

        self.assertEqual(packet.action, "APPROVE")
        self.assertTrue(packet.is_actionable)
        self.assertEqual(packet.final_qty, 10)

    def test_reduce_when_sizing_recommends_less(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "factor_score": 70},
            requested_qty=20,
            current_qty=20,
            signal_confidence=70,
            signal_score=65,
            risk_assessment=FakeRisk(warning_checks=[]),
            sizing_decision=FakeSizing(recommended_qty=8, warnings=["섹터 한도"]),
            execution_quality=FakeQuality(score=70),
        )

        self.assertEqual(packet.action, "REDUCE_SIZE")
        self.assertEqual(packet.final_qty, 8)
        self.assertIn("섹터 한도", packet.warnings)

    def test_block_when_risk_blocks(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "factor_score": 90},
            requested_qty=10,
            current_qty=10,
            signal_confidence=90,
            signal_score=80,
            risk_assessment=FakeRisk(
                is_allowed=False,
                final_verdict="BLOCKED",
                blocking_checks=["position_limit"],
            ),
            execution_quality=FakeQuality(score=90),
        )

        self.assertEqual(packet.action, "BLOCK")
        self.assertFalse(packet.is_actionable)
        self.assertIn("position_limit", packet.blockers)

    def test_block_when_quantity_zero(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "factor_score": 60},
            requested_qty=10,
            current_qty=0,
            risk_assessment=FakeRisk(warning_checks=[]),
        )

        self.assertEqual(packet.action, "BLOCK")
        self.assertIn("final_quantity_zero", packet.blockers)

    def test_defer_when_conviction_low(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "LOW", "factor_score": 10},
            requested_qty=10,
            current_qty=10,
            signal_confidence=20,
            signal_score=20,
            risk_assessment=FakeRisk(warning_checks=[]),
            execution_quality=FakeQuality(score=40, action="REDUCE_SIZE"),
            market_environment={"grade": "C", "score": 30},
        )

        self.assertEqual(packet.action, "DEFER")
        self.assertFalse(packet.is_actionable)

    def test_avoid_market_order_becomes_warning_not_block(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "factor_score": 70},
            requested_qty=10,
            current_qty=10,
            signal_confidence=70,
            signal_score=70,
            risk_assessment=FakeRisk(warning_checks=[]),
            execution_quality=FakeQuality(score=45, action="AVOID_MARKET_ORDER"),
        )

        self.assertIn("시장가 주문 품질 낮음", packet.warnings)
        self.assertIn(packet.action, {"APPROVE", "REDUCE_SIZE"})

    def test_as_dict_contains_audit_fields(self):
        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "name": "삼성전자", "factor": {"total_score": 65, "grade": "B"}},
            requested_qty=5,
            current_qty=5,
            risk_assessment=FakeRisk(warning_checks=[]),
        )
        data = packet.as_dict()

        self.assertEqual(data["ticker"], "005930")
        self.assertIn("evidence", data)
        self.assertIn("reasons", data)


if __name__ == "__main__":
    unittest.main()
