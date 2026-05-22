"""
파일 기반 캐시 — JSON 직렬화, TTL 지원.
외부 의존성 없음(표준 라이브러리만 사용).
"""
import json
import time
from pathlib import Path
from typing import Any, Optional

from src.core import config, get_logger

_log = get_logger("market.cache")


class DataCache:
    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self._dir = (cache_dir or config.cache_dir) / "market"
        self._dir.mkdir(parents=True, exist_ok=True)

    # ── Public API ─────────────────────────────────────────────────────────

    def get(self, key: str, ttl: int) -> Optional[Any]:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - raw["ts"]
            if age > ttl:
                _log.debug("캐시 만료: %s (age=%.0fs > ttl=%ds)", key, age, ttl)
                path.unlink(missing_ok=True)
                return None
            _log.debug("캐시 히트: %s (age=%.0fs)", key, age)
            return raw["data"]
        except Exception as e:
            _log.warning("캐시 읽기 오류 [%s]: %s", key, e)
            return None

    def set(self, key: str, data: Any) -> None:
        path = self._path(key)
        try:
            path.write_text(
                json.dumps({"ts": time.time(), "data": data}, ensure_ascii=False),
                encoding="utf-8",
            )
            _log.debug("캐시 저장: %s", key)
        except Exception as e:
            _log.warning("캐시 쓰기 오류 [%s]: %s", key, e)

    def invalidate(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def invalidate_ticker(self, ticker: str) -> None:
        patterns = [f"{ticker}_*.json", f"*_{ticker}_*.json"]
        count = 0
        for pattern in patterns:
            for p in self._dir.glob(pattern):
                p.unlink(missing_ok=True)
                count += 1
        _log.info("캐시 무효화: %s (%d 파일)", ticker, count)

    # ── Helpers ────────────────────────────────────────────────────────────

    def _path(self, key: str) -> Path:
        safe = key.replace("/", "_").replace(":", "_")
        return self._dir / f"{safe}.json"


# 모듈 수준 싱글톤
cache = DataCache()
