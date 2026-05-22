"""KIS account mode helpers.

The dashboard and execution layer must make paper trading and real trading
visibly different.  This module centralizes labels, colors, endpoints, and the
final real-trading guard flag.
"""
from __future__ import annotations

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class KISMode:
    key: str
    label: str
    description: str
    base_url: str
    websocket_url: str
    app_key_env: str
    app_secret_env: str
    account_env: str
    allow_real_trading: bool
    theme: str
    accent: str

    @property
    def is_paper(self) -> bool:
        return self.key == "paper"

    @property
    def trading_enabled(self) -> bool:
        return self.is_paper or self.allow_real_trading


PAPER_MODE = KISMode(
    key="paper",
    label="모의투자",
    description="실제 주문 전 검증용 환경",
    base_url="https://openapivts.koreainvestment.com:29443",
    websocket_url="ws://ops.koreainvestment.com:31000",
    app_key_env="KIS_PAPER_APP_KEY",
    app_secret_env="KIS_PAPER_APP_SECRET",
    account_env="KIS_PAPER_ACCOUNT_NO",
    allow_real_trading=True,
    theme="#0f766e",
    accent="#14b8a6",
)

REAL_MODE = KISMode(
    key="real",
    label="실전투자",
    description="실계좌 주문 환경, 별도 안전장치 필요",
    base_url="https://openapi.koreainvestment.com:9443",
    websocket_url="ws://ops.koreainvestment.com:21000",
    app_key_env="KIS_REAL_APP_KEY",
    app_secret_env="KIS_REAL_APP_SECRET",
    account_env="KIS_REAL_ACCOUNT_NO",
    allow_real_trading=os.getenv("KIS_ALLOW_REAL_TRADING", "false").lower() == "true",
    theme="#991b1b",
    accent="#ef4444",
)


def resolve_mode(is_paper: bool | None = None) -> KISMode:
    if is_paper is None:
        is_paper = os.getenv("KIS_IS_PAPER", "true").lower() == "true"
    return PAPER_MODE if is_paper else REAL_MODE
