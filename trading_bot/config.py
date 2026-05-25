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
    ORDER_AMOUNT: int = int(os.getenv('ORDER_AMOUNT', '1000000'))  # KRW (fixed 모드 전용)

    # ── 동적 주문 금액 (포트폴리오 비율 기반) ───────────────────────────────
    # ORDER_AMOUNT_MODE='dynamic' 이면 ORDER_AMOUNT 대신 포트폴리오 % 기반으로 결정.
    # 실제 매수 금액 = clamp(portfolio × DYNAMIC_ORDER_MAX_PCT%, MIN_KRW, MAX_KRW)
    ORDER_AMOUNT_MODE: str = os.getenv('ORDER_AMOUNT_MODE', 'dynamic')
    DYNAMIC_ORDER_MAX_PCT: float = float(os.getenv('DYNAMIC_ORDER_MAX_PCT', '20.0'))  # 포트폴리오 대비 최대 비율
    DYNAMIC_ORDER_MIN_KRW: int = int(os.getenv('DYNAMIC_ORDER_MIN_KRW', '300000'))   # 최소 주문 금액
    DYNAMIC_ORDER_MAX_KRW: int = int(os.getenv('DYNAMIC_ORDER_MAX_KRW', '5000000'))  # 최대 주문 금액

    # ── 신호 강도 기반 주문 금액 스케일링 ───────────────────────────────────
    # 팩터품질(35%) + 기술신호(35%) + 전략신뢰도(30%) 복합 conviction → max_order_krw ±조정
    # composite 0.0 → MIN_MULT배, composite 1.0 → MAX_MULT배
    SIGNAL_SIZING_ENABLED: bool = os.getenv('SIGNAL_SIZING_ENABLED', 'true').lower() == 'true'
    SIGNAL_SIZING_MIN_MULT: float = float(os.getenv('SIGNAL_SIZING_MIN_MULT', '0.6'))
    SIGNAL_SIZING_MAX_MULT: float = float(os.getenv('SIGNAL_SIZING_MAX_MULT', '1.4'))

    # ── DART 공시 위험 필터 ─────────────────────────────────────────────────
    # 유상증자/횡령/부도 등 펀더멘탈 손상 공시 탐지 → 매수 차단 또는 신호 패널티
    DART_FILTER_ENABLED: bool = os.getenv('DART_FILTER_ENABLED', 'true').lower() == 'true'
    DART_API_KEY: str = os.getenv('DART_API_KEY', '')
    DART_LOOKBACK_DAYS: int = int(os.getenv('DART_LOOKBACK_DAYS', '30'))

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

    # ── 로컬 팩터 점수화 ─────────────────────────────────────────────────────
    # 가격·거래량·선택적 재무지표 기반으로 후보의 가치/퀄리티/모멘텀/유동성을 점수화한다.
    # 기본값은 매수 차단이 아니라 후보 랭킹 보정이다.
    USE_FACTOR_SCORING: bool = os.getenv('USE_FACTOR_SCORING', 'true').lower() == 'true'
    FACTOR_SCORE_WEIGHT: float = float(os.getenv('FACTOR_SCORE_WEIGHT', '0.15'))
    MIN_FACTOR_SCORE: int = int(os.getenv('MIN_FACTOR_SCORE', '30'))
    FACTOR_BLOCK_BELOW_MIN: bool = os.getenv('FACTOR_BLOCK_BELOW_MIN', 'false').lower() == 'true'

    # ── 포트폴리오 비중·체결 품질 ───────────────────────────────────────────
    USE_PORTFOLIO_SIZING: bool = os.getenv('USE_PORTFOLIO_SIZING', 'true').lower() == 'true'
    SIZING_MAX_SINGLE_POSITION_PCT: float = float(os.getenv('SIZING_MAX_SINGLE_POSITION_PCT', '5.0'))
    SIZING_MAX_SECTOR_PCT: float = float(os.getenv('SIZING_MAX_SECTOR_PCT', '20.0'))
    SIZING_MAX_ORDER_CASH_PCT: float = float(os.getenv('SIZING_MAX_ORDER_CASH_PCT', '20.0'))
    SIZING_MAX_ORDER_VOLUME_RATIO: float = float(os.getenv('SIZING_MAX_ORDER_VOLUME_RATIO', '0.03'))
    USE_EXECUTION_QUALITY: bool = os.getenv('USE_EXECUTION_QUALITY', 'true').lower() == 'true'
    EXECUTION_QUALITY_REDUCE_BELOW: int = int(os.getenv('EXECUTION_QUALITY_REDUCE_BELOW', '50'))
    EXECUTION_QUALITY_REDUCE_MULT: float = float(os.getenv('EXECUTION_QUALITY_REDUCE_MULT', '0.50'))

    # ── 데이터 품질 게이트 ─────────────────────────────────────────────────
    # 후보 스냅샷/가격/거래대금 이상 여부를 주문 전 로컬에서 검증한다.
    USE_DATA_QUALITY_GUARD: bool = os.getenv('USE_DATA_QUALITY_GUARD', 'true').lower() == 'true'
    DATA_MAX_STALENESS_MIN: float = float(os.getenv('DATA_MAX_STALENESS_MIN', '20'))
    DATA_MIN_TRADING_VALUE_KRW: float = float(os.getenv('DATA_MIN_TRADING_VALUE_KRW', '300000000'))

    # ── Kelly Criterion 포지션 사이징 ────────────────────────────────────────
    # 과거 거래 이력 기반 Half-Kelly 산출. 최소 거래 수 미달 시 기본값 사용
    KELLY_MIN_TRADES: int = int(os.getenv('KELLY_MIN_TRADES', '10'))
    KELLY_FRACTION_DEFAULT: float = float(os.getenv('KELLY_FRACTION_DEFAULT', '0.25'))
    KELLY_MAX_FRACTION: float = float(os.getenv('KELLY_MAX_FRACTION', '0.40'))

    # ── 지정가 진입 (슬리피지 최소화) ──────────────────────────────────────
    # 갭다운 시초가 직후 매수를 지정가로 제출해 불리한 체결 방지.
    # 스캔 시점 현재가 대비 LIMIT_ENTRY_DISCOUNT_PCT% 낮은 가격으로 주문.
    # 0.0 = 현재가 그대로, 0.2 = 0.2% 아래 (더 인내심 있는 진입)
    USE_LIMIT_ORDER_ENTRY: bool = os.getenv('USE_LIMIT_ORDER_ENTRY', 'true').lower() == 'true'
    LIMIT_ENTRY_DISCOUNT_PCT: float = float(os.getenv('LIMIT_ENTRY_DISCOUNT_PCT', '0.1'))

    # ── RSI 임계값 유연 조정 (신호 품질 기반) ───────────────────────────────
    # 신호 점수가 높을수록 RSI 기준을 완화 → 좋은 갭다운에 더 진입 가능
    # 신호 점수가 낮을수록 RSI 기준 강화 → 불확실한 갭다운 차단
    RSI_FLEXIBLE_THRESHOLD: bool = os.getenv('RSI_FLEXIBLE_THRESHOLD', 'true').lower() == 'true'
    RSI_HIGH_SCORE_BONUS: float = float(os.getenv('RSI_HIGH_SCORE_BONUS', '5.0'))   # 고점수 시 RSI +5 완화
    RSI_HIGH_SCORE_MIN: int = int(os.getenv('RSI_HIGH_SCORE_MIN', '70'))             # 완화 적용 점수 기준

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
    # 자동매수 직전 유료 LLM 확인은 기본 비활성/자문형이다.
    # 실제 주문 결정권은 로컬 퀀트·리스크·체결품질 게이트가 가진다.
    USE_AI_TRADE_CONFIRM: bool = os.getenv('USE_AI_TRADE_CONFIRM', 'false').lower() == 'true'
    AI_TRADE_CONFIRM_CAN_BLOCK: bool = os.getenv('AI_TRADE_CONFIRM_CAN_BLOCK', 'false').lower() == 'true'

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
