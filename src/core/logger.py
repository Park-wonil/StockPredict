import logging
import sys
from typing import Optional

_initialized: set[str] = set()


def get_logger(name: str, level: Optional[str] = None) -> logging.Logger:
    """
    모든 모듈은 이 함수로 로거를 획득한다.
    이름 규칙: 'stockpredict.<module>' (예: 'stockpredict.market.pykrx')
    """
    from .config import config

    full_name = f"stockpredict.{name}"
    logger = logging.getLogger(full_name)

    if full_name not in _initialized:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(name)s] %(levelname)s: %(message)s",
                datefmt="%H:%M:%S",
            )
        )
        logger.addHandler(handler)
        logger.propagate = False
        _initialized.add(full_name)

    resolved_level = level or config.log_level
    logger.setLevel(getattr(logging, resolved_level, logging.WARNING))
    return logger
