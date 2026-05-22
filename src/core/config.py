from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
import os

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    # ── Anthropic ─────────────────────────────────────────────────────────
    anthropic_api_key: str = field(
        default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", "")
    )

    # ── KIS API (한국투자증권) ────────────────────────────────────────────
    kis_appkey: Optional[str] = field(
        default_factory=lambda: os.getenv("KIS_APPKEY") or None
    )
    kis_appsecret: Optional[str] = field(
        default_factory=lambda: os.getenv("KIS_APPSECRET") or None
    )
    kis_account_no: Optional[str] = field(
        default_factory=lambda: os.getenv("KIS_ACCOUNT_NO") or None
    )
    kis_paper_trading: bool = field(
        default_factory=lambda: os.getenv("KIS_PAPER_TRADING", "true").lower() == "true"
    )

    # ── DART API (금융감독원 전자공시) ────────────────────────────────────
    dart_api_key: Optional[str] = field(
        default_factory=lambda: os.getenv("DART_API_KEY") or None
    )

    # ── 캐시 ──────────────────────────────────────────────────────────────
    cache_dir: Path = field(
        default_factory=lambda: Path(os.getenv("CACHE_DIR", ".cache"))
    )
    cache_ttl_price_seconds: int = 14_400      # 4시간
    cache_ttl_fundamentals_seconds: int = 86_400  # 24시간
    cache_ttl_company_seconds: int = 604_800   # 7일

    # ── 로깅 ──────────────────────────────────────────────────────────────
    log_level: str = field(
        default_factory=lambda: os.getenv("LOG_LEVEL", "WARNING").upper()
    )

    # ── 리스크 기본값 (보수적) ────────────────────────────────────────────
    max_single_position_pct: float = 0.05   # 단일 종목 최대 5%
    max_sector_exposure_pct: float = 0.20   # 섹터 최대 20%
    max_daily_drawdown_pct: float = 0.02    # 일일 최대 손실 2%
    emergency_stop_drawdown_pct: float = 0.05  # 비상정지 5%

    @property
    def has_kis(self) -> bool:
        return bool(self.kis_appkey and self.kis_appsecret and self.kis_account_no)

    @property
    def has_dart(self) -> bool:
        return bool(self.dart_api_key)

    @property
    def has_anthropic(self) -> bool:
        return bool(self.anthropic_api_key)


# 전역 싱글톤
config = Config()
