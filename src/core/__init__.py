"""
core/ — 시스템 기반 레이어
  config.py   : 환경 변수 / 설정 단일 진입점
  logger.py   : 중앙화된 로깅 팩토리
  events.py   : 인터모듈 이벤트 버스 (계획)
  db.py       : 거래 이력 / 포트폴리오 상태 영속성 (계획)
"""
from pathlib import Path

_bot_core = Path(__file__).resolve().parents[2] / "trading_bot" / "src" / "core"
if _bot_core.exists():
    __path__.append(str(_bot_core))

from .config import config
from .db import TradeDB, db
from .event_store import EventRecord, EventStore
from .logger import get_logger

__all__ = ["config", "db", "get_logger", "TradeDB", "EventStore", "EventRecord"]
