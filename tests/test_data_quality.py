import unittest
from datetime import datetime, timedelta

from src.trading import evaluate_candidate_data_quality, build_trade_decision_packet


class DataQualityGuardTest(unittest.TestCase):
    def test_fresh_candidate_is_tradeable(self):
        now = datetime(2026, 5, 22, 10, 0, 0)
        report = evaluate_candidate_data_quality(
            {
                "ticker": "005930",
                "prev_close": 10000,
                "open": 9700,
                "trading_value": 5_000_000_000,
                "price_source": "kis",
                "screened_at": (now - timedelta(minutes=3)).isoformat(),
            },
            current_price=9800,
            now=now,
        )

        self.assertTrue(report.is_tradeable)
        self.assertEqual(report.action, "OK")
        self.assertGreaterEqual(report.score, 90)

    def test_stale_candidate_blocks(self):
        now = datetime(2026, 5, 22, 10, 30, 0)
        report = evaluate_candidate_data_quality(
            {
                "ticker": "005930",
                "prev_close": 10000,
                "open": 9700,
                "trading_value": 5_000_000_000,
                "price_source": "kis",
                "screened_at": (now - timedelta(minutes=45)).isoformat(),
            },
            current_price=9800,
            now=now,
            max_age_minutes=20,
        )

        self.assertFalse(report.is_tradeable)
        self.assertEqual(report.action, "BLOCK")
        self.assertTrue(any("지연" in b for b in report.blockers))

    def test_missing_timestamp_warns_but_does_not_block(self):
        report = evaluate_candidate_data_quality(
            {
                "ticker": "005930",
                "prev_close": 10000,
                "open": 9700,
                "trading_value": 5_000_000_000,
                "price_source": "kis",
            },
            current_price=9800,
            now=datetime(2026, 5, 22, 10, 0, 0),
        )

        self.assertTrue(report.is_tradeable)
        self.assertEqual(report.action, "WARN")
        self.assertIn("후보 스냅샷 시각 없음", report.warnings)

    def test_trade_decision_blocks_stale_data_quality(self):
        now = datetime(2026, 5, 22, 10, 30, 0)
        report = evaluate_candidate_data_quality(
            {
                "ticker": "005930",
                "prev_close": 10000,
                "open": 9700,
                "trading_value": 5_000_000_000,
                "price_source": "kis",
                "screened_at": (now - timedelta(minutes=45)).isoformat(),
            },
            current_price=9800,
            now=now,
            max_age_minutes=20,
        )

        packet = build_trade_decision_packet(
            candidate={"ticker": "005930", "name": "삼성전자"},
            requested_qty=10,
            current_qty=10,
            signal_confidence=80,
            signal_score=80,
            data_quality=report,
        )

        self.assertEqual(packet.action, "BLOCK")
        self.assertFalse(packet.is_actionable)
        self.assertTrue(any("지연" in b for b in packet.blockers))


if __name__ == "__main__":
    unittest.main()
