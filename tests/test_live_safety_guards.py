from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trading_bot"))


def test_krx_substitute_holiday_is_closed() -> None:
    from src.market.clock import KST, build_market_clock

    dt = KST.localize(datetime(2026, 5, 25, 9, 30))
    clock = build_market_clock(dt)
    assert clock["is_trading_day"] is False
    assert clock["is_buy_window"] is False
    assert clock["is_monitor_window"] is False
    assert clock["next_buy_start"].startswith("2026-05-26T09:00:00")


def test_slack_notifier_retries_failed_delivery(tmp_path, monkeypatch) -> None:
    import src.notifications.slack_notifier as slack_mod

    monkeypatch.setattr(slack_mod, "_DB_PATH", tmp_path / "slack.sqlite3")
    notifier = slack_mod.SlackNotifier("", "#test", max_attempts=3)
    notifier._client = object()
    attempts = {"count": 0}

    def flaky_send(_text: str) -> bool:
        attempts["count"] += 1
        return attempts["count"] >= 2

    notifier._send_once = flaky_send
    assert notifier.send("buy alert") is False
    assert notifier.flush_pending() is True
    assert attempts["count"] == 2

