"""integrations/ — 구현 예정."""
from pathlib import Path

_bot_integrations = Path(__file__).resolve().parents[2] / "trading_bot" / "src" / "integrations"
if _bot_integrations.exists():
    __path__.append(str(_bot_integrations))
