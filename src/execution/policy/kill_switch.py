"""RuntimeKillSwitch — HTTP 긴급 정책 비활성화 endpoint.

등록 방법:
    from src.execution.policy.kill_switch import make_kill_switch_bp
    bp = make_kill_switch_bp(policy_manager)
    app.register_blueprint(bp, url_prefix="/policy")

엔드포인트:
    POST /policy/kill-switch          → shadow 모드로 즉시 강제 전환
    POST /policy/mode                 → 모드 직접 설정 (body: {"mode": "warn_only"})
    GET  /policy/status               → 현재 모드 + 최근 블록 레이트 조회
    POST /policy/promote              → 다음 단계 승격 (게이트 적용)
    POST /policy/rollback             → 이전 단계 롤백 (즉시 허용)

보안: X-Operator 헤더로 운영자 신원 기록 (인증 미구현 — 내부망 전제).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from flask import Blueprint, jsonify, request

_log = logging.getLogger("execution.policy.kill_switch")


def make_kill_switch_bp(policy_manager: Any) -> Blueprint:
    """policy_manager 주입 후 Blueprint 반환."""
    bp = Blueprint("policy_kill_switch", __name__)

    def _operator() -> str:
        return (
            request.headers.get("X-Operator")
            or request.remote_addr
            or "unknown"
        )

    def _audit(action: str, detail: str, operator: str) -> None:
        _log.critical(
            "[KILL-SWITCH] action=%s operator=%s detail=%s ts=%s",
            action, operator, detail,
            datetime.now(timezone.utc).isoformat(),
        )

    @bp.post("/kill-switch")
    def emergency_disable():
        """즉시 shadow 모드로 강제 전환 — 게이트 없음."""
        op = _operator()
        try:
            old_mode = policy_manager.status()["current_mode"]
            policy_manager.set_mode("shadow", operator=op)
            _audit("KILL_SWITCH", f"{old_mode}→shadow", op)
            return jsonify({
                "ok": True,
                "action": "kill_switch",
                "from_mode": old_mode,
                "to_mode": "shadow",
                "operator": op,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            _log.error("[KILL-SWITCH] failed: %s", e)
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.post("/mode")
    def set_mode():
        """모드 직접 설정. body: {"mode": "warn_only"}"""
        op = _operator()
        body = request.get_json(silent=True) or {}
        mode = body.get("mode", "")
        if not mode:
            return jsonify({"ok": False, "error": "mode required"}), 400
        try:
            old_mode = policy_manager.status()["current_mode"]
            policy_manager.set_mode(mode, operator=op)
            _audit("SET_MODE", f"{old_mode}→{mode}", op)
            return jsonify({
                "ok": True,
                "from_mode": old_mode,
                "to_mode": mode,
                "operator": op,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        except Exception as e:
            _log.error("[KILL-SWITCH] set_mode failed: %s", e)
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.get("/status")
    def get_status():
        """현재 policy 상태 조회."""
        try:
            status = policy_manager.status()
            block_rate = policy_manager._recent_block_rate()
            return jsonify({
                **status,
                "recent_block_rate": round(block_rate, 4),
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.post("/promote")
    def promote():
        """다음 단계 승격 — promote() 게이트 적용. force=true로 우회 가능."""
        op = _operator()
        body = request.get_json(silent=True) or {}
        force = bool(body.get("force", False))
        target = body.get("target_mode")
        try:
            old_mode = policy_manager.status()["current_mode"]
            new_mode = policy_manager.promote(
                target, operator=op, force=force
            )
            _audit("PROMOTE", f"{old_mode}→{new_mode} force={force}", op)
            return jsonify({
                "ok": True,
                "from_mode": old_mode,
                "to_mode": new_mode,
                "force": force,
                "operator": op,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 400

    @bp.post("/rollback")
    def rollback():
        """이전 단계 즉시 롤백 — 게이트 없음."""
        op = _operator()
        try:
            old_mode = policy_manager.status()["current_mode"]
            new_mode = policy_manager.rollback(operator=op)
            _audit("ROLLBACK", f"{old_mode}→{new_mode}", op)
            return jsonify({
                "ok": True,
                "from_mode": old_mode,
                "to_mode": new_mode,
                "operator": op,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    return bp
