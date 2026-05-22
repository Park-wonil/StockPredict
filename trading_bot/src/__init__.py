"""Trading bot package.

The bot keeps its own modules under ``trading_bot/src`` while the main project
owns shared modules such as ``src.risk``.  Extending ``__path__`` lets imports
like ``src.strategy`` resolve locally and ``src.risk`` resolve from the project
root without copying code.
"""
from pathlib import Path

_root_src = Path(__file__).resolve().parents[2] / "src"
if _root_src.exists():
    __path__.append(str(_root_src))
