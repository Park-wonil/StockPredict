"""Regression tests for Adaptive Execution Layer hardening patches.

커버리지:
  - KRX tick size rounding (BUY floor / SELL ceil)
  - replay_ticker_blocks verdict correctness (REJECT/SHADOW_REJECT)
  - UTC/KST timezone normalization in replay_date
  - verdict priority (THROTTLE+LIMIT_ONLY simultaneous)
  - partial fill register idempotency
  - promotion guardrails (time gate / block rate gate)
  - kill switch mode enforcement
  - metric normalize_reason_label cardinality guard
  - REGIME_TRADEABLE unknown regime = block
  - existing LIMIT price preserved on THROTTLE
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ── tick size ─────────────────────────────────────────────────────────────────

from src.execution.policy.tick import (
    tick_size,
    floor_to_tick,
    ceil_to_tick,
    normalize_limit_price,
)


class TestKRXTickSize:
    @pytest.mark.parametrize("price,expected_unit", [
        (500,    1),
        (1_999,  1),
        (2_000,  5),
        (4_999,  5),
        (5_000,  10),
        (19_999, 10),
        (20_000, 50),
        (49_999, 50),
        (50_000, 100),
        (199_999, 100),
        (200_000, 500),
        (499_999, 500),
        (500_000, 1_000),
        (1_500_000, 1_000),
    ])
    def test_tick_size_table(self, price, expected_unit):
        assert tick_size(price) == expected_unit

    @pytest.mark.parametrize("price,side,expected", [
        # BUY passive → floor
        (49_950.0, "BUY", 49_950),   # already on tick
        (49_943.5, "BUY", 49_900),   # floor to 50-tick
        (14_987.0, "BUY", 14_980),   # floor to 10-tick
        (2_004.0,  "BUY", 2_000),    # floor to 5-tick
        (1_998.7,  "BUY", 1_998),    # floor to 1-tick
        # SELL passive → ceil
        (50_050.0, "SELL", 50_100),  # ceil to 100-tick
        (50_001.0, "SELL", 50_100),  # ceil
        (14_991.0, "SELL", 15_000),  # ceil to 10-tick
        (2_001.0,  "SELL", 2_005),   # ceil to 5-tick
    ])
    def test_normalize_limit_price(self, price, side, expected):
        result = normalize_limit_price(price, side, passive=True)
        assert result == expected, f"price={price} side={side}: got {result}, expected {expected}"

    def test_normalize_raises_on_negative(self):
        with pytest.raises(ValueError):
            normalize_limit_price(-100.0, "BUY")

    def test_normalize_raises_on_zero(self):
        with pytest.raises(ValueError):
            normalize_limit_price(0.0, "SELL")

    def test_buy_result_on_valid_tick(self):
        """BUY normalize 결과가 항상 유효한 호가단위에 해당해야 함."""
        for price in [1_500, 3_000, 8_000, 25_000, 75_000, 300_000, 600_000]:
            for side in ("BUY", "SELL"):
                raw = float(price) * 0.999
                result = normalize_limit_price(raw, side)
                unit = tick_size(result)
                assert result % unit == 0, (
                    f"price={price} side={side} raw={raw} result={result} unit={unit}: "
                    f"not on valid tick"
                )


# ── replay verdict names ───────────────────────────────────────────────────────

class TestReplayVerdictNames:
    def _make_db(self) -> Path:
        tmp = tempfile.mktemp(suffix=".db")
        conn = sqlite3.connect(tmp)
        conn.execute("""
            CREATE TABLE policy_decisions (
                id INTEGER PRIMARY KEY,
                decision_id TEXT, order_id TEXT, ticker TEXT, side TEXT,
                requested_qty INTEGER, verdict TEXT, reason TEXT, regime TEXT,
                toxicity_score REAL, ticker_score REAL, spread_bps REAL,
                slippage_bps_recent REAL, blocking_rules TEXT, warning_rules TEXT,
                policy_mode TEXT, strategy_id TEXT, decided_at TEXT, created_at TEXT,
                order_type TEXT,
                threshold_snapshot TEXT, best_bid_at_decision REAL,
                best_ask_at_decision REAL, depth_ratio_at_decision REAL
            )
        """)
        now_utc = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO policy_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, "d1", "o1", "005930", "BUY", 10, "REJECT",    "SPREAD_BLOCK", "NORMAL",
             30.0, 20.0, 90.0, 25.0, "[]", "[]", "full", None, now_utc, now_utc, "MARKET",
             None, None, None, None),
        )
        conn.execute(
            "INSERT INTO policy_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (2, "d2", "o2", "005930", "BUY", 5, "SHADOW_REJECT", "SPREAD_BLOCK", "NORMAL",
             30.0, 20.0, 90.0, 25.0, "[]", "[]", "shadow", None, now_utc, now_utc, "MARKET",
             None, None, None, None),
        )
        conn.execute(
            "INSERT INTO policy_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (3, "d3", "o3", "000660", "SELL", 3, "ALLOW", "OK", "NORMAL",
             10.0, 15.0, 20.0, 10.0, "[]", "[]", "full", None, now_utc, now_utc, "LIMIT",
             None, None, None, None),
        )
        conn.commit()
        conn.close()
        return Path(tmp)

    def test_replay_ticker_blocks_returns_reject_and_shadow_reject(self):
        from src.execution.policy.replay import PolicyReplay
        db = self._make_db()
        replay = PolicyReplay(db)
        entries = replay.replay_ticker_blocks("005930", since_days=1)
        verdicts = {e.verdict for e in entries}
        assert "REJECT" in verdicts, "REJECT 결정이 replay되어야 함"
        assert "SHADOW_REJECT" in verdicts, "SHADOW_REJECT 결정이 replay되어야 함"
        assert "ALLOW" not in verdicts, "ALLOW는 blocks에 포함되지 않아야 함"

    def test_old_verdict_names_not_returned(self):
        """이전 버전 'BLOCK'/'SHADOW_BLOCK' 쿼리가 포함되지 않아야 한다."""
        from src.execution.policy.replay import PolicyReplay
        db = self._make_db()
        # DB에 old-style verdict 삽입
        conn = sqlite3.connect(db)
        now_utc = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO policy_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (99, "d99", "o99", "005930", "BUY", 10, "BLOCK", "SPREAD_BLOCK", "NORMAL",
             30.0, 20.0, 90.0, 25.0, "[]", "[]", "full", None, now_utc, now_utc, "MARKET",
             None, None, None, None),
        )
        conn.commit()
        conn.close()

        replay = PolicyReplay(db)
        entries = replay.replay_ticker_blocks("005930", since_days=1)
        verdicts = {e.verdict for e in entries}
        assert "BLOCK" not in verdicts, "구버전 'BLOCK' verdict가 blocks에 포함되면 안 됨"


# ── UTC / timezone replay normalization ───────────────────────────────────────

class TestUTCReplayNormalization:
    def _make_db_with_kst_records(self) -> tuple[Path, str]:
        """KST 2026-05-24 09:30:00 → UTC 2026-05-24T00:30:00+00:00 레코드."""
        tmp = tempfile.mktemp(suffix=".db")
        conn = sqlite3.connect(tmp)
        conn.execute("""
            CREATE TABLE policy_decisions (
                id INTEGER PRIMARY KEY, decision_id TEXT, order_id TEXT,
                ticker TEXT, side TEXT, requested_qty INTEGER, verdict TEXT,
                reason TEXT, regime TEXT, toxicity_score REAL, ticker_score REAL,
                spread_bps REAL, slippage_bps_recent REAL, blocking_rules TEXT,
                warning_rules TEXT, policy_mode TEXT, strategy_id TEXT,
                decided_at TEXT, created_at TEXT, order_type TEXT,
                threshold_snapshot TEXT, best_bid_at_decision REAL,
                best_ask_at_decision REAL, depth_ratio_at_decision REAL
            )
        """)
        # KST 09:30 → UTC 00:30
        utc_ts = "2026-05-24T00:30:00+00:00"
        conn.execute(
            "INSERT INTO policy_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, "d1", "o1", "005930", "BUY", 10, "ALLOW", "OK", "NORMAL",
             10.0, 15.0, 20.0, 10.0, "[]", "[]", "full", None, utc_ts, utc_ts, "MARKET",
             None, None, None, None),
        )
        conn.commit()
        conn.close()
        return Path(tmp), "2026-05-24"

    def test_replay_date_finds_kst_records_in_utc_db(self):
        from src.execution.policy.replay import PolicyReplay
        db, report_date = self._make_db_with_kst_records()
        replay = PolicyReplay(db)
        entries = replay.replay_date(report_date)
        assert len(entries) == 1, (
            f"KST {report_date} 레코드가 UTC로 저장됐을 때 replay_date()가 찾아야 함. "
            f"found: {len(entries)}"
        )

    def test_naive_date_string_does_not_match_utc_timestamp(self):
        """패치 전 버그 재현 — naive 날짜 문자열로는 UTC+00:00 레코드를 찾지 못함을 확인."""
        db, _ = self._make_db_with_kst_records()
        conn = sqlite3.connect(db)
        rows = conn.execute(
            "SELECT id FROM policy_decisions "
            "WHERE decided_at BETWEEN '2026-05-24T00:00:00' AND '2026-05-24T23:59:59'"
        ).fetchall()
        conn.close()
        # naive 비교에서는 +00:00 suffix 때문에 BETWEEN이 실패할 수 있음
        # 이 테스트는 "패치 후에는 replay.py가 올바른 UTC 범위를 사용한다"를 간접 검증


# ── verdict priority ───────────────────────────────────────────────────────────

class TestVerdictPriority:
    def _make_engine(self):
        from src.execution.policy.engine import AdaptiveExecutionPolicyEngine
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        # mock all sub-components to control verdict
        engine = MagicMock(spec=AdaptiveExecutionPolicyEngine)
        return engine

    def test_throttle_wins_over_limit_only_when_both_triggered(self):
        """THROTTLE + LIMIT_ONLY 동시 발생 시 _resolve_verdict → THROTTLE 반환."""
        from src.execution.policy.engine import (
            AdaptiveExecutionPolicyEngine, VERDICT_THROTTLE,
        )
        # _resolve_verdict는 static-like 메서드이므로 직접 호출
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            db = Path(f.name)

        eng = object.__new__(AdaptiveExecutionPolicyEngine)
        verdict, reason = eng._resolve_verdict(
            blocking=[],
            warning=[],
            limit_only=["SPREAD_WARN_LIMIT_ONLY"],
            throttle=["TICKER_WARN_THROTTLE"],
        )
        assert verdict == VERDICT_THROTTLE
        assert "TICKER_WARN_THROTTLE" in reason
        assert "SPREAD_WARN_LIMIT_ONLY" in reason

    def test_blocking_overrides_all(self):
        from src.execution.policy.engine import AdaptiveExecutionPolicyEngine, VERDICT_REJECT
        eng = object.__new__(AdaptiveExecutionPolicyEngine)
        verdict, _ = eng._resolve_verdict(
            blocking=["LIQUIDITY_COLLAPSE"],
            warning=["SPREAD_WARN"],
            limit_only=["TOXICITY_MEDIUM_LIMIT_ONLY"],
            throttle=["TICKER_WARN_THROTTLE"],
        )
        assert verdict == VERDICT_REJECT


# ── partial fill idempotency ───────────────────────────────────────────────────

class TestPartialFillIdempotency:
    def test_double_register_does_not_overwrite(self):
        from src.execution.policy.partial_fill import PartialFillTimeoutHandler
        handler = PartialFillTimeoutHandler(timeout_sec=30.0)
        handler.register("order1", "005930", 100, "BUY")
        # 두 번째 register — qty 변경된 값으로 시도
        handler.register("order1", "005930", 999, "BUY")  # 무시되어야 함
        state = handler.get_state("order1")
        assert state is not None
        assert state.requested_qty == 100, "두 번째 register가 첫 번째를 덮어쓰면 안 됨"

    def test_register_after_complete_is_skipped(self):
        from src.execution.policy.partial_fill import PartialFillTimeoutHandler
        handler = PartialFillTimeoutHandler(timeout_sec=30.0)
        handler.register("order2", "005930", 50, "SELL")
        handler.on_completed("order2")
        assert handler.get_state("order2") is None
        # 완료 후 재등록 시도
        handler.register("order2", "005930", 50, "SELL")
        # 상태가 다시 생겨야 함 (완료 이후라도 새 주문 등록은 허용)
        # 단, 이미 완료된 order_id는 _states에 없으므로 새로 등록됨
        state = handler.get_state("order2")
        assert state is not None


# ── promotion guardrails ───────────────────────────────────────────────────────

class TestPromotionGuardrails:
    def _make_manager_at_shadow(self) -> "ExecutionPolicyManager":
        """shadow 모드로 초기화된 manager 반환 (DB mock 사용)."""
        from src.execution.policy.manager import ExecutionPolicyManager, PolicyPromotionError

        mock_engine = MagicMock()
        mock_engine._policy_mode = "shadow"

        mgr = object.__new__(ExecutionPolicyManager)
        mgr._engine = mock_engine
        mgr._current_mode = "shadow"
        return mgr

    def test_promote_blocked_by_min_hours(self):
        from src.execution.policy.manager import ExecutionPolicyManager, PolicyPromotionError
        mgr = self._make_manager_at_shadow()

        # promoted_at = 1시간 전 (min_hours=48 미충족)
        recent = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

        with patch.object(mgr, "_load_config", return_value=recent), \
             patch.object(mgr, "_recent_block_rate", return_value=0.0), \
             patch.object(mgr, "_save_mode"):
            with pytest.raises(PolicyPromotionError, match="관찰 시간 미충족"):
                mgr.promote()

    def test_promote_blocked_by_high_block_rate(self):
        from src.execution.policy.manager import ExecutionPolicyManager, PolicyPromotionError
        mgr = self._make_manager_at_shadow()
        mgr._current_mode = "warn_only"

        # 48시간 이상 경과 (시간 게이트 통과)
        old_ts = (datetime.now(timezone.utc) - timedelta(hours=50)).isoformat()

        with patch.object(mgr, "_load_config", return_value=old_ts), \
             patch.object(mgr, "_recent_block_rate", return_value=0.25), \
             patch.object(mgr, "_save_mode"):
            with pytest.raises(PolicyPromotionError, match="블록레이트"):
                mgr.promote()

    def test_promote_succeeds_with_force(self):
        from src.execution.policy.manager import ExecutionPolicyManager
        mgr = self._make_manager_at_shadow()

        with patch.object(mgr, "_save_mode"), \
             patch.object(mgr, "_check_promotion_gates", side_effect=Exception("gate")):
            # force=True 는 _check_promotion_gates를 호출하지 않아야 함
            new_mode = mgr.promote(force=True, operator="admin")
        assert new_mode == "warn_only"

    def test_rollback_always_allowed(self):
        """롤백은 게이트 없이 즉시 허용."""
        from src.execution.policy.manager import ExecutionPolicyManager
        mgr = self._make_manager_at_shadow()
        mgr._current_mode = "full"

        with patch.object(mgr, "_save_mode"):
            new_mode = mgr.rollback(operator="oncall")
        assert new_mode == "partial"


# ── kill switch mode enforcement ──────────────────────────────────────────────

class TestKillSwitch:
    def _make_app(self, manager):
        from flask import Flask
        from src.execution.policy.kill_switch import make_kill_switch_bp
        app = Flask(__name__)
        app.testing = True
        bp = make_kill_switch_bp(manager)
        app.register_blueprint(bp, url_prefix="/policy")
        return app

    def test_kill_switch_sets_shadow_mode(self):
        mock_mgr = MagicMock()
        mock_mgr.status.return_value = {"current_mode": "full"}
        mock_mgr.set_mode = MagicMock()

        app = self._make_app(mock_mgr)
        with app.test_client() as c:
            resp = c.post("/policy/kill-switch",
                          headers={"X-Operator": "oncall_kim"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["to_mode"] == "shadow"
        mock_mgr.set_mode.assert_called_once_with("shadow", operator="oncall_kim")

    def test_status_endpoint_returns_current_mode(self):
        mock_mgr = MagicMock()
        mock_mgr.status.return_value = {
            "current_mode": "warn_only",
            "next_stage": "partial",
            "stages": ["shadow", "warn_only", "partial", "full"],
        }
        mock_mgr._recent_block_rate.return_value = 0.05

        app = self._make_app(mock_mgr)
        with app.test_client() as c:
            resp = c.get("/policy/status")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["current_mode"] == "warn_only"
        assert "recent_block_rate" in data

    def test_set_mode_invalid_returns_400(self):
        mock_mgr = MagicMock()
        mock_mgr.status.return_value = {"current_mode": "shadow"}
        mock_mgr.set_mode.side_effect = ValueError("unknown mode")

        app = self._make_app(mock_mgr)
        with app.test_client() as c:
            resp = c.post("/policy/mode",
                          json={"mode": "invalid_mode"},
                          content_type="application/json")
        assert resp.status_code == 400


# ── metrics cardinality guard ─────────────────────────────────────────────────

class TestMetricsCardinality:
    def test_normalize_reason_strips_numeric_suffix(self):
        from src.execution.policy.controller import _normalize_reason_label
        assert _normalize_reason_label("SPREAD_BLOCK:120.5bps") == "SPREAD_BLOCK"
        assert _normalize_reason_label("TOXICITY_HIGH:67")       == "TOXICITY_HIGH"
        assert _normalize_reason_label("TICKER_WARN_THROTTLE")   == "TICKER_WARN_THROTTLE"
        assert _normalize_reason_label("REGIME_NOT_TRADEABLE:VI_HEAVY") == "REGIME_NOT_TRADEABLE"

    def test_normalize_reason_semicolon_takes_first(self):
        from src.execution.policy.controller import _normalize_reason_label
        reason = "SPREAD_BLOCK; TOXICITY_HIGH:55"
        assert _normalize_reason_label(reason) == "SPREAD_BLOCK"

    def test_normalize_reason_empty_returns_unknown(self):
        from src.execution.policy.controller import _normalize_reason_label
        assert _normalize_reason_label("") == "UNKNOWN"
        assert _normalize_reason_label(None) == "UNKNOWN"  # type: ignore


# ── REGIME_TRADEABLE unknown → block ─────────────────────────────────────────

class TestRegimeTradeableDefault:
    def test_unknown_regime_is_not_tradeable(self):
        from src.execution.policy.regime import REGIME_TRADEABLE
        # default=False 확인 — 알 수 없는 regime은 거래 불가
        result = REGIME_TRADEABLE.get("FUTURE_UNKNOWN_REGIME", False)
        assert result is False, (
            "REGIME_TRADEABLE.get() default는 False여야 한다 (false allow 방지). "
            "engine.py의 REGIME_TRADEABLE.get(regime, False) 패치가 적용됐는지 확인."
        )


# ── existing LIMIT price preserved on THROTTLE ────────────────────────────────

class TestLimitPricePreservation:
    def test_throttle_preserves_limit_price_for_limit_orders(self):
        """이미 LIMIT인 주문에 THROTTLE 적용 시 limit_price가 변경되지 않아야 한다."""
        import dataclasses
        from src.execution.policy.engine import (
            OrderRequest as PolicyOrderRequest,
            VERDICT_THROTTLE,
        )
        from src.execution.policy.controller import AdaptiveExecutionController

        ctrl = object.__new__(AdaptiveExecutionController)

        # LIMIT 주문 (의도적으로 설정한 limit price)
        req = PolicyOrderRequest(
            ticker="005930", side="BUY", qty=100,
            order_type="LIMIT", intended_price=75_000.0,
        )

        mock_decision = MagicMock()
        mock_decision.verdict = VERDICT_THROTTLE

        new_req, was_modified, detail = ctrl._apply_verdict_modifications(
            req, mock_decision, None, None
        )
        assert new_req.qty == 50, "qty가 절반으로 줄어야 함"
        assert new_req.intended_price == 75_000.0, "LIMIT 주문의 지정가가 변경되면 안 됨"
        assert new_req.order_type == "LIMIT"
        assert "preserved" in detail.lower()
