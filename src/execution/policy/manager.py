"""ExecutionPolicyManager — shadow → warn_only → partial → full 단계별 배포.

정책 모드 관리 + DB 설정 영속화 + 롤백 지원.
정책 모드는 DB의 policy_config 테이블에 저장되어 재시작 후에도 유지.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy import text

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

# promote() 블록 레이트 게이트 — 최근 24h 중 이 비율 초과 시 승격 거부
_MAX_BLOCK_RATE_FOR_PROMOTE = 0.20   # 20%
_BLOCK_RATE_WINDOW_HOURS    = 24


class PolicyPromotionError(RuntimeError):
    """promote() 최소 조건 미충족 시 raise."""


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

    def promote(
        self,
        target_mode: Optional[str] = None,
        *,
        operator: str = "system",
        force: bool = False,
    ) -> str:
        """다음 단계로 승격. force=True 없이는 최소 관찰 시간 + 블록레이트 게이트 적용."""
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

        if not force:
            self._check_promotion_gates()

        old_mode = self._current_mode
        self._current_mode = new_mode
        self._engine.set_mode(new_mode)
        self._save_mode(new_mode, operator=operator)
        _log.warning(
            "[MANAGER] *** PROMOTED %s → %s *** operator=%s force=%s",
            old_mode, new_mode, operator, force,
        )
        return new_mode

    def rollback(self, *, operator: str = "system") -> str:
        """이전 단계로 롤백 — 게이트 없음 (긴급 후퇴는 즉시 허용)."""
        idx = _ROLLOUT_STAGES.index(self._current_mode)
        if idx == 0:
            _log.info("[MANAGER] already at initial stage: %s", self._current_mode)
            return self._current_mode
        new_mode = _ROLLOUT_STAGES[idx - 1]
        old_mode = self._current_mode
        self._current_mode = new_mode
        self._engine.set_mode(new_mode)
        self._save_mode(new_mode, operator=operator)
        _log.warning("[MANAGER] *** ROLLBACK %s → %s *** operator=%s", old_mode, new_mode, operator)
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

    def set_mode(self, mode: str, *, operator: str = "system") -> None:
        """직접 모드 설정 (운영 긴급 변경용 — 게이트 없음)."""
        if mode not in _ROLLOUT_STAGES:
            raise ValueError(f"unknown mode: {mode}")
        old_mode = self._current_mode
        self._current_mode = mode
        self._engine.set_mode(mode)
        self._save_mode(mode, operator=operator)
        _log.critical(
            "[MANAGER] EMERGENCY MODE CHANGE %s → %s by operator=%s",
            old_mode, mode, operator,
        )

    # ── DB ────────────────────────────────────────────────────────────────────

    def _load_mode_from_db(self) -> str:
        mode = self._load_config(_CONFIG_KEY_MODE)
        if mode and mode in _ROLLOUT_STAGES:
            return mode
        return "shadow"  # 기본값

    def _check_promotion_gates(self) -> None:
        """최소 관찰 시간 + 블록레이트 게이트 — 미충족 시 PolicyPromotionError raise."""
        min_hours = _MIN_HOURS_PER_STAGE.get(self._current_mode, 0)
        if min_hours > 0:
            promoted_at_str = self._load_config(_CONFIG_KEY_PROMOTED_AT)
            if promoted_at_str:
                try:
                    promoted_at = datetime.fromisoformat(promoted_at_str)
                    if promoted_at.tzinfo is None:
                        promoted_at = promoted_at.replace(tzinfo=timezone.utc)
                    elapsed_h = (
                        datetime.now(timezone.utc) - promoted_at
                    ).total_seconds() / 3600
                    if elapsed_h < min_hours:
                        raise PolicyPromotionError(
                            f"현재 단계 '{self._current_mode}' 최소 관찰 시간 미충족: "
                            f"{elapsed_h:.1f}h / {min_hours}h 필요. "
                            f"강제 승격: promote(..., force=True)"
                        )
                except PolicyPromotionError:
                    raise
                except Exception as e:
                    _log.warning("[MANAGER] promotion time check failed: %s", e)

        block_rate = self._recent_block_rate()
        if block_rate > _MAX_BLOCK_RATE_FOR_PROMOTE:
            raise PolicyPromotionError(
                f"최근 {_BLOCK_RATE_WINDOW_HOURS}h 블록레이트 {block_rate:.1%} "
                f"> 허용치 {_MAX_BLOCK_RATE_FOR_PROMOTE:.0%}. "
                f"블록 원인을 먼저 해소하거나 force=True 사용."
            )

    def _recent_block_rate(self) -> float:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=_BLOCK_RATE_WINDOW_HOURS)
        ).isoformat()
        try:
            with SessionLocal() as sess:
                total = sess.execute(
                    text("SELECT COUNT(*) FROM policy_decisions WHERE decided_at >= :c"),
                    {"c": cutoff},
                ).scalar() or 0
                blocked = sess.execute(
                    text(
                        "SELECT COUNT(*) FROM policy_decisions "
                        "WHERE decided_at >= :c AND verdict IN ('REJECT','SHADOW_REJECT')"
                    ),
                    {"c": cutoff},
                ).scalar() or 0
            return blocked / total if total > 0 else 0.0
        except Exception as e:
            _log.debug("[MANAGER] block_rate query failed: %s", e)
            return 0.0

    def _save_mode(self, mode: str, *, operator: str = "system") -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._upsert_config(_CONFIG_KEY_MODE, mode, now)
        self._upsert_config(_CONFIG_KEY_PROMOTED_AT, now, now)
        self._upsert_config("policy_last_operator", operator, now)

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
