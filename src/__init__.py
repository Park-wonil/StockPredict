"""Shared project package.

The repository also contains trading-bot modules under ``trading_bot/src``.
When tests import the root ``src`` package first, extending ``__path__`` keeps
imports such as ``src.api`` and ``src.strategy`` resolvable without depending on
test discovery order.
"""
from pathlib import Path

_bot_src = Path(__file__).resolve().parents[1] / "trading_bot" / "src"
if _bot_src.exists():
    __path__.append(str(_bot_src))
