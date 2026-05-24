"""ExecutionPolicyManager — shadow → warn_only → partial → full 단계별 배포.

정책 모드 관리 + DB 설정 영속화 + 롤백 지원.
정책 모드는 DB의 policy_config 테이블에 저장되어 재시작 후에도 유지.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from src.execution.policy.engine import AdaptiveExecutionPolicyEngine
from src.execution.telemetry.db import SessionLocal
from src.execution.policy.models import PolicyConfig

_log = logging.getLogger("execution.policy.manager")

# 배포 단계 순서
_ROLLOUT_STAGES = ("shadow", "warn_only", "partial", "full")

# 각 단계별 최소 관찰 시간 (시간 단위) — 실제 운영에서 체크용
_MIN_HOURS_PER_STAGE = {
    "shadow":    48,   # 2일
    "warn_only": 24,
    "partial":   24,
    "full":       0,
}

_CONFIG_KEY_MODE        = "policy_mode"
_CONFIG_KEY_PROMOTED_AT = "policy_promoted_at"


class ExecutionPolicyManager:
    """AdaptiveExecutionPolicyEngine 의 정책 모드 생명주기 관리.

    사용 예::

        manager = ExecutionPolicyManager(engine)
        manager.promote("warn_only")
        manager.status()
    """

    def __init__(self, engine: AdaptiveExecutionPolicyEngine) -> None:
        self._engine = engine
        self._current_mode = self._load_mode_from_db()
        self._engine.set_mode(self._current_mode)
        _log.info("[MANAGER] initialized mode=%s", self._current_mode)

    # ── 공개 API ───────────────────────────────────────────────────────────────

    def promote(self, target_mode: Optional[str] = None) -> str:
        """다음 단계로 승격 (혹은 지정 모드로 이동)."""
        if target_mode:
            if target_mode not in _ROLLOUT_STAGES:
                raise ValueError(f"unknown mode: {target_mode}. valid={_ROLLOUT_STAGES}")
            new_mode = target_mode
        else:
            idx = _ROLLOUT_STAGES.index(self._current_mode)
            if idx + 1 >= len(_ROLLOUT_STAGES):
                _log.info("[MANAGER] already at final stage: %s", self._current_mode)
                return self._current_mode
            new_mode = _ROLLOUT_STAGES[idx + 1]

        old_mode = self._current_mode
        self._current_mode = new_mode
        self._engine.set_mode(new_mode)
        self._save_mode(new_mode)
        _log.warning("[MANAGER] *** PROMOTED %s → %s ***", old_mode, new_mode)
        return new_mode

    def rollback(self) -> str:
        """이전 단계로 롤백."""
        idx = _ROLLOUT_STAGES.index(self._current_mode)
        if idx == 0:
            _log.info("[MANAGER] already at initial stage: %s", self._current_mode)
            return self._current_mode
        new_mode = _ROLLOUT_STAGES[idx - 1]
        old_mode = self._current_mode
        self._current_mode = new_mode
        self._engine.set_mode(new_mode)
        self._save_mode(new_mode)
        _log.warning("[MANAGER] *** ROLLBACK %s → %s ***", old_mode, new_mode)
        return new_mode

    def status(self) -> dict:
        idx = _ROLLOUT_STAGES.index(self._current_mode)
        next_stage = _ROLLOUT_STAGES[idx + 1] if idx + 1 < len(_ROLLOUT_STAGES) else None
        promoted_at = self._load_config(_CONFIG_KEY_PROMOTED_AT)
        return {
            "current_mode": self._current_mode,
            "next_stage": next_stage,
            "min_hours_before_promote": _MIN_HOURS_PER_STAGE.get(self._current_mode, 0),
            "promoted_at": promoted_at,
            "stages": list(_ROLLOUT_STAGES),
        }

    def set_mode(self, mode: str) -> None:
        """직접 모드 설정 (운영 긴급 변경용)."""
        if mode not in _ROLLOUT_STAGES:
            raise ValueError(f"unknown mode: {mode}")
        self._current_mode = mode
        self._engine.set_mode(mode)
        self._save_mode(mode)

    # ── DB ────────────────────────────────────────────────────────────────────

    def _load_mode_from_db(self) -> str:
        mode = self._load_config(_CONFIG_KEY_MODE)
        if mode and mode in _ROLLOUT_STAGES:
            return mode
        return "shadow"  # 기본값

    def _save_mode(self, mode: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._upsert_config(_CONFIG_KEY_MODE, mode, now)
        self._upsert_config(_CONFIG_KEY_PROMOTED_AT, now, now)

    def _load_config(self, key: str) -> Optional[str]:
        try:
            with SessionLocal() as sess:
                row = sess.query(PolicyConfig).filter_by(key=key).first()
                return row.value if row else None
        except Exception as e:
            _log.debug("[MANAGER] config load failed key=%s: %s", key, e)
            return None

    def _upsert_config(self, key: str, value: str, now: str) -> None:
        try:
            with SessionLocal() as sess:
                row = sess.query(PolicyConfig).filter_by(key=key).first()
                if row:
                    row.value = value
                    row.updated_at = now
                else:
                    sess.add(PolicyConfig(key=key, value=value, updated_at=now))
                sess.commit()
        except Exception as e:
            _log.debug("[MANAGER] config upsert failed key=%s: %s", key, e)
