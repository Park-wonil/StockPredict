import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    # KIS API
    APP_KEY: str = os.getenv('KIS_APP_KEY', '')
    APP_SECRET: str = os.getenv('KIS_APP_SECRET', '')
    ACCOUNT_NO: str = os.getenv('KIS_ACCOUNT_NO', '')
    IS_PAPER: bool = os.getenv('KIS_IS_PAPER', 'true').lower() == 'true'

    # Strategy
    GAP_DOWN_THRESHOLD: float = float(os.getenv('GAP_DOWN_THRESHOLD', '-2.0'))
    RSI_PERIOD: int = int(os.getenv('RSI_PERIOD', '14'))
    RSI_BUY_THRESHOLD: float = float(os.getenv('RSI_BUY_THRESHOLD', '30'))
    TAKE_PROFIT_PCT: float = float(os.getenv('TAKE_PROFIT_PCT', '3.0'))
    STOP_LOSS_PCT: float = float(os.getenv('STOP_LOSS_PCT', '-2.0'))
    MAX_POSITIONS: int = int(os.getenv('MAX_POSITIONS', '5'))
    ORDER_AMOUNT: int = int(os.getenv('ORDER_AMOUNT', '1000000'))  # KRW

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
        missing = []
        if not self.APP_KEY:      missing.append('KIS_APP_KEY')
        if not self.APP_SECRET:   missing.append('KIS_APP_SECRET')
        if not self.ACCOUNT_NO:   missing.append('KIS_ACCOUNT_NO')
        if missing:
            raise EnvironmentError(f"환경변수 누락: {', '.join(missing)}")


cfg = Config()
