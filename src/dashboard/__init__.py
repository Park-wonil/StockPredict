"""dashboard/ — 보고서 생성, 실시간 모니터링 UI, 손익 시각화."""
from pathlib import Path

_bot_dashboard = Path(__file__).resolve().parents[2] / "trading_bot" / "src" / "dashboard"
if _bot_dashboard.exists():
    __path__.append(str(_bot_dashboard))
