"""Small logging facade compatible with the shared project modules."""
from __future__ import annotations

import logging
import os
import sys

_initialized: set[str] = set()


def get_logger(name: str, level: str | None = None) -> logging.Logger:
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

    resolved = (level or os.getenv("LOG_LEVEL", "WARNING")).upper()
    logger.setLevel(getattr(logging, resolved, logging.WARNING))
    return logger
