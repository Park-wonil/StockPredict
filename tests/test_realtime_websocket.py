import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "trading_bot"
for path in (str(BOT), str(ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from src.api.kis_websocket import KISWebSocketClient
from src.core.event_store import EventStore
from main import _realtime_validation_result


class FakeKIS:
    is_paper = True

    def get_ws_approval_key(self):
        return "approval-key"


class KISWebSocketParsingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = EventStore(Path(self.tmp.name) / "events.sqlite3")
        self.ws = KISWebSocketClient(FakeKIS(), store=self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_trade_message_is_parsed_and_persisted(self):
        fields = [
            "005930", "101500", "72000", "2", "500", "0.70", "71800",
            "71500", "72500", "71000", "72100", "72000", "10", "123456",
            "8888000000",
        ]
        event = self.ws._parse_message("0|H0STCNT0|001|" + "^".join(fields))
        self.ws._persist_event(event)

        self.assertEqual(event["ticker"], "005930")
        self.assertEqual(event["trade"]["price"], 72000)
        self.assertEqual(event["trade"]["acc_volume"], 123456)

        rows = self.store.latest(event_type="realtime_trade")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payload"]["ticker"], "005930")

    def test_orderbook_message_is_parsed_and_persisted(self):
        fields = ["005930", "101501", ""] + [str(v) for v in range(72100, 72200, 10)]
        fields += [str(v) for v in range(72000, 71900, -10)]
        fields += [str(v) for v in range(100, 300, 10)]
        fields += ["1000", "1200"]

        event = self.ws._parse_message("0|H0STASP0|001|" + "^".join(fields))
        self.ws._persist_event(event)

        self.assertEqual(event["ticker"], "005930")
        self.assertGreater(event["orderbook"]["best_ask"], 0)
        self.assertGreater(event["orderbook"]["best_bid"], 0)

        rows = self.store.latest(event_type="realtime_orderbook")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payload"]["ticker"], "005930")

    def test_realtime_validation_result_passes_when_minimums_are_met(self):
        ok, reasons = _realtime_validation_result(
            {"trade": 2, "orderbook": 1},
            {"trade": 1, "orderbook": 1},
        )

        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_realtime_validation_result_fails_with_clear_reason(self):
        ok, reasons = _realtime_validation_result(
            {"trade": 0, "orderbook": 1},
            {"trade": 1, "orderbook": 1},
            error="timeout after 10s",
        )

        self.assertFalse(ok)
        self.assertIn("timeout after 10s", reasons)
        self.assertIn("trade events 0 < 1", reasons)


if __name__ == "__main__":
    unittest.main()
