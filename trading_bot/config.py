import os
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).with_name('.env'))


class Config:
    # KIS API
    IS_PAPER: bool = os.getenv('KIS_IS_PAPER', 'true').lower() == 'true'
    _MODE_PREFIX: str = 'KIS_PAPER' if IS_PAPER else 'KIS_REAL'

    # Preferred split credentials. Legacy KIS_APP_* variables remain as fallback.
    APP_KEY: str = os.getenv(f'{_MODE_PREFIX}_APP_KEY') or os.getenv('KIS_APP_KEY', '')
    APP_SECRET: str = os.getenv(f'{_MODE_PREFIX}_APP_SECRET') or os.getenv('KIS_APP_SECRET', '')
    ACCOUNT_NO: str = os.getenv(f'{_MODE_PREFIX}_ACCOUNT_NO') or os.getenv('KIS_ACCOUNT_NO', '')
    MODE_NAME: str = '모의투자' if IS_PAPER else '실전투자'
    ALLOW_REAL_TRADING: bool = os.getenv('KIS_ALLOW_REAL_TRADING', 'false').lower() == 'true'

    # Strategy
    GAP_DOWN_THRESHOLD: float = float(os.getenv('GAP_DOWN_THRESHOLD', '-2.0'))
    RSI_PERIOD: int = int(os.getenv('RSI_PERIOD', '14'))
    RSI_BUY_THRESHOLD: float = float(os.getenv('RSI_BUY_THRESHOLD', '30'))
    TAKE_PROFIT_PCT: float = float(os.getenv('TAKE_PROFIT_PCT', '3.0'))
    STOP_LOSS_PCT: float = float(os.getenv('STOP_LOSS_PCT', '-2.0'))
    MAX_POSITIONS: int = int(os.getenv('MAX_POSITIONS', '5'))
    ORDER_AMOUNT: int = int(os.getenv('ORDER_AMOUNT', '1000000'))  # KRW

    # ── 전문가 리스크·포지션 파라미터 ──────────────────────────────────────
    # ATR 기반 동적 손절: stop = 매수가 - ATR × ATR_STOP_MULT
    ATR_PERIOD: int = int(os.getenv('ATR_PERIOD', '14'))
    ATR_STOP_MULT: float = float(os.getenv('ATR_STOP_MULT', '1.5'))
    # 트레일링 스탑 활성화 기준 수익률 (%)
    TRAIL_ACTIVATE_PCT: float = float(os.getenv('TRAIL_ACTIVATE_PCT', '2.0'))
    # 1회 트레이드 리스크 한도 = 포트폴리오 × RISK_PER_TRADE_PCT%
    RISK_PER_TRADE_PCT: float = float(os.getenv('RISK_PER_TRADE_PCT', '1.0'))
    # 거래량 필터: 오늘 거래량 ≥ 20일 평균 × MIN_VOLUME_RATIO
    MIN_VOLUME_RATIO: float = float(os.getenv('MIN_VOLUME_RATIO', '1.2'))
    # 섹터 중복 제거: 섹터당 최대 N개
    MAX_SECTOR_STOCKS: int = int(os.getenv('MAX_SECTOR_STOCKS', '1'))

    # ── 부분 익절 (2단계 트랜치 청산) ───────────────────────────────────────
    # 1차 익절: 매수가 + ATR × ATR_TP1_MULT 도달 시 포지션 50% 청산
    # 이후 손절가를 손익분기점으로 이동, 나머지는 트레일링 스탑으로 운용
    ATR_TP1_MULT: float = float(os.getenv('ATR_TP1_MULT', '1.5'))   # 손절폭과 동일 → 1:1 R:R 보장
    ATR_TP2_MULT: float = float(os.getenv('ATR_TP2_MULT', '3.0'))   # 2차: entry + 3×ATR (트레일링이 먼저면 무시)
    TRANCHE1_RATIO: float = float(os.getenv('TRANCHE1_RATIO', '0.5'))  # 1차 청산 비율 (50%)

    # ── 신호 품질 게이트 ─────────────────────────────────────────────────────
    # 복합 신호 점수 0-100. 이 값 미만이면 매수 스킵
    MIN_SIGNAL_SCORE: int = int(os.getenv('MIN_SIGNAL_SCORE', '20'))

    # ── Kelly Criterion 포지션 사이징 ────────────────────────────────────────
    # 과거 거래 이력 기반 Half-Kelly 산출. 최소 거래 수 미달 시 기본값 사용
    KELLY_MIN_TRADES: int = int(os.getenv('KELLY_MIN_TRADES', '10'))
    KELLY_FRACTION_DEFAULT: float = float(os.getenv('KELLY_FRACTION_DEFAULT', '0.25'))
    KELLY_MAX_FRACTION: float = float(os.getenv('KELLY_MAX_FRACTION', '0.40'))

    # ── 장중 시간 스탑 ───────────────────────────────────────────────────────
    # 매수 후 N시간 이내에 손익분기 미달성 시 청산 (당일 내 손실 방치 방지)
    TIME_STOP_HOURS: float = float(os.getenv('TIME_STOP_HOURS', '3.5'))
    TIME_STOP_MIN_LOSS_PCT: float = float(os.getenv('TIME_STOP_MIN_LOSS_PCT', '-0.5'))

    # AI cost controls
    UNIVERSE_NAME: str = os.getenv('UNIVERSE_NAME', 'KRX_TRADING_VALUE_TOP300')
    UNIVERSE_SIZE: int = int(os.getenv('UNIVERSE_SIZE', '300'))
    AI_MAX_ANALYSES_PER_DAY: int = int(os.getenv('AI_MAX_ANALYSES_PER_DAY', '5'))
    AI_REANALYZE_COOLDOWN_MIN: int = int(os.getenv('AI_REANALYZE_COOLDOWN_MIN', '240'))
    AI_REQUIRE_STRATEGY_CANDIDATE: bool = (
        os.getenv('AI_REQUIRE_STRATEGY_CANDIDATE', 'true').lower() == 'true'
    )

    # Google Sheets
    GOOGLE_CREDENTIALS_FILE: str = os.getenv('GOOGLE_CREDENTIALS_FILE', 'credentials.json')
    GOOGLE_SHEET_ID: str = os.getenv('GOOGLE_SHEET_ID', '')

    # Slack
    SLACK_BOT_TOKEN: str = os.getenv('SLACK_BOT_TOKEN', '')
    SLACK_CHANNEL: str = os.getenv('SLACK_CHANNEL', '#trading-alerts')

    # KOSPI 시가총액 상위 30 종목 (API 조회 실패 시 폴백용 — 분기별 확인 권장)
    KOSPI_TOP30 = [
        '005930',  # 삼성전자
        '000660',  # SK하이닉스
        '207940',  # 삼성바이오로직스
        '005380',  # 현대차
        '000270',  # 기아
        '068270',  # 셀트리온
        '105560',  # KB금융
        '055550',  # 신한지주
        '012330',  # 현대모비스
        '003550',  # LG
        '066570',  # LG전자
        '028260',  # 삼성물산
        '051910',  # LG화학
        '035420',  # NAVER
        '035720',  # 카카오
        '009150',  # 삼성전기
        '096770',  # SK이노베이션
        '032830',  # 삼성생명
        '017670',  # SK텔레콤
        '030200',  # KT
        '010950',  # S-Oil
        '034730',  # SK
        '086790',  # 하나금융지주
        '006400',  # 삼성SDI
        '018260',  # 삼성에스디에스
        '003670',  # 포스코퓨처엠
        '011200',  # HMM
        '000810',  # 삼성화재
        '033780',  # KT&G
        '316140',  # 우리금융지주
    ]

    def validate(self):
        """Validate only the currently selected KIS mode.

        The project is paper-trading first.  Real-trading credentials may be
        empty while ``KIS_IS_PAPER=true``.
        """
        missing = []
        if not self.APP_KEY:      missing.append(f'{self._MODE_PREFIX}_APP_KEY')
        if not self.APP_SECRET:   missing.append(f'{self._MODE_PREFIX}_APP_SECRET')
        if not self.ACCOUNT_NO:   missing.append(f'{self._MODE_PREFIX}_ACCOUNT_NO')
        if not self.IS_PAPER and not self.ALLOW_REAL_TRADING:
            missing.append('KIS_ALLOW_REAL_TRADING=true')
        if missing:
            raise EnvironmentError(
                f"{self.MODE_NAME} 모드 환경변수 누락: {', '.join(missing)} "
                "(기존 KIS_APP_KEY / KIS_APP_SECRET / KIS_ACCOUNT_NO도 임시 호환됩니다)"
            )

    def validate_paper(self):
        missing = []
        if not os.getenv('KIS_PAPER_APP_KEY') and not os.getenv('KIS_APP_KEY'):
            missing.append('KIS_PAPER_APP_KEY')
        if not os.getenv('KIS_PAPER_APP_SECRET') and not os.getenv('KIS_APP_SECRET'):
            missing.append('KIS_PAPER_APP_SECRET')
        if not os.getenv('KIS_PAPER_ACCOUNT_NO') and not os.getenv('KIS_ACCOUNT_NO'):
            missing.append('KIS_PAPER_ACCOUNT_NO')
        if missing:
            raise EnvironmentError(f"모의투자 환경변수 누락: {', '.join(missing)}")


cfg = Config()
