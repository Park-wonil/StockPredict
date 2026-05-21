"""
한국투자증권 KIS Developers API 클라이언트
https://apiportal.koreainvestment.com
"""
import time
import requests
import pandas as pd
from datetime import datetime, timedelta
from typing import Optional
import logging

logger = logging.getLogger(__name__)


class KISClient:
    REAL_BASE = "https://openapi.koreainvestment.com:9443"
    PAPER_BASE = "https://openapivts.koreainvestment.com:29443"

    # TR IDs: real vs paper
    _TR = {
        'buy':     ('TTTC0802U', 'VTTC0802U'),
        'sell':    ('TTTC0801U', 'VTTC0801U'),
        'balance': ('TTTC8434R', 'VTTC8434R'),
        'ccld':    ('TTTC8001R', 'VTTC8001R'),
    }

    def __init__(self, app_key: str, app_secret: str, account_no: str, is_paper: bool = True):
        self.app_key = app_key
        self.app_secret = app_secret
        # account_no: "XXXXXXXX-XX" → split
        parts = account_no.split('-')
        self.acct_no = parts[0]
        self.acct_prod_cd = parts[1] if len(parts) > 1 else '01'
        self.is_paper = is_paper
        self.base_url = self.PAPER_BASE if is_paper else self.REAL_BASE

        self._token: Optional[str] = None
        self._token_expiry: Optional[datetime] = None

    # ── Token ────────────────────────────────────────────────────────────────

    @property
    def token(self) -> str:
        if not self._token or datetime.now() >= (self._token_expiry or datetime.min):
            self._refresh_token()
        return self._token  # type: ignore

    def _refresh_token(self):
        resp = requests.post(
            f"{self.base_url}/oauth2/tokenP",
            json={
                "grant_type": "client_credentials",
                "appkey": self.app_key,
                "appsecret": self.app_secret,
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = data['access_token']
        expires_in = int(data.get('expires_in', 86400))
        self._token_expiry = datetime.now() + timedelta(seconds=expires_in - 3600)
        logger.info("KIS 토큰 갱신 완료 (만료: %s)", self._token_expiry.strftime('%H:%M'))

    def _get_hashkey(self, body: dict) -> str:
        try:
            resp = requests.post(
                f"{self.base_url}/uapi/hashkey",
                headers={
                    "Content-Type": "application/json",
                    "appkey": self.app_key,
                    "appsecret": self.app_secret,
                },
                json=body,
                timeout=5,
            )
            return resp.json().get('HASH', '')
        except Exception:
            return ''

    def _headers(self, tr_id: str, **extra) -> dict:
        h = {
            "Content-Type": "application/json; charset=utf-8",
            "authorization": f"Bearer {self.token}",
            "appkey": self.app_key,
            "appsecret": self.app_secret,
            "tr_id": tr_id,
            "custtype": "P",
        }
        h.update(extra)
        return h

    def _tr_id(self, key: str) -> str:
        real, paper = self._TR[key]
        return paper if self.is_paper else real

    # ── Market Data ──────────────────────────────────────────────────────────

    def get_market_cap_ranking(self, top_n: int = 30) -> list[dict]:
        """시가총액 상위 종목 조회 (KOSPI)"""
        try:
            resp = requests.get(
                f"{self.base_url}/uapi/domestic-stock/v1/ranking/market-cap",
                headers=self._headers('FHPST01710000'),
                params={
                    "fid_cond_mrkt_div_code": "J",
                    "fid_cond_scr_div_code": "20171",
                    "fid_input_iscd": "0001",
                    "fid_div_cls_code": "0",
                    "fid_blng_cls_code": "0",
                    "fid_trgt_cls_code": "111111111",
                    "fid_trgt_exls_cls_code": "000000",
                    "fid_input_price_1": "",
                    "fid_input_price_2": "",
                    "fid_vol_cnt": "",
                    "fid_input_date_1": "",
                },
                timeout=10,
            )
            data = resp.json()
            return data.get('output', [])[:top_n]
        except Exception as e:
            logger.warning("시총 API 조회 실패: %s", e)
            return []

    def get_price(self, ticker: str) -> dict:
        """현재가 및 전일 대비 정보 조회"""
        resp = requests.get(
            f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-price",
            headers=self._headers('FHKST01010100'),
            params={
                "fid_cond_mrkt_div_code": "J",
                "fid_input_iscd": ticker,
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        out = data.get('output', {})
        return {
            'ticker': ticker,
            'current': int(out.get('stck_prpr', 0) or 0),
            'open':    int(out.get('stck_oprc', 0) or 0),
            'high':    int(out.get('stck_hgpr', 0) or 0),
            'low':     int(out.get('stck_lwpr', 0) or 0),
            'prev_close': int(out.get('stck_sdpr', 0) or 0),
            'change_rate': float(out.get('prdy_ctrt', 0) or 0),
            'volume':  int(out.get('acml_vol', 0) or 0),
            'name':    out.get('hts_kor_isnm', ticker),
        }

    def get_minute_bars(self, ticker: str, end_time: str = '153000') -> pd.DataFrame:
        """
        분봉 데이터 조회 (최대 30개 봉, 역순으로 반환 → 정순 정렬)
        end_time: 'HHMMSS' 형식
        """
        resp = requests.get(
            f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice",
            headers=self._headers('FHKST03010200'),
            params={
                "fid_etc_cls_code": "0",
                "fid_cond_mrkt_div_code": "J",
                "fid_input_iscd": ticker,
                "fid_input_hour_1": end_time,
                "fid_pw_data_incu_yn": "N",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        output2 = data.get('output2', [])
        if not output2:
            return pd.DataFrame()

        rows = []
        for bar in output2:
            t = bar.get('stck_cntg_hour', '')
            rows.append({
                'time': t,
                'open':   int(bar.get('stck_oprc', 0) or 0),
                'high':   int(bar.get('stck_hgpr', 0) or 0),
                'low':    int(bar.get('stck_lwpr', 0) or 0),
                'close':  int(bar.get('stck_prpr', 0) or 0),
                'volume': int(bar.get('cntg_vol', 0) or 0),
            })

        df = pd.DataFrame(rows)
        df = df[df['close'] > 0]
        return df.iloc[::-1].reset_index(drop=True)  # 시간순 정렬

    def get_daily_bars(self, ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
        """
        일봉 데이터 조회
        start_date / end_date: 'YYYYMMDD'
        """
        resp = requests.get(
            f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-daily-chartprice",
            headers=self._headers('FHKST03010100'),
            params={
                "fid_cond_mrkt_div_code": "J",
                "fid_input_iscd": ticker,
                "fid_input_date_1": start_date,
                "fid_input_date_2": end_date,
                "fid_period_div_code": "D",
                "fid_org_adj_prc": "0",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        output2 = data.get('output2', [])
        rows = [{
            'date':   bar['stck_bsop_date'],
            'open':   int(bar.get('stck_oprc', 0) or 0),
            'high':   int(bar.get('stck_hgpr', 0) or 0),
            'low':    int(bar.get('stck_lwpr', 0) or 0),
            'close':  int(bar.get('stck_clpr', 0) or 0),
            'volume': int(bar.get('acml_vol', 0) or 0),
        } for bar in output2 if bar.get('stck_clpr')]
        df = pd.DataFrame(rows)
        if not df.empty:
            df = df.sort_values('date').reset_index(drop=True)
        return df

    # ── Trading ──────────────────────────────────────────────────────────────

    def place_order(self, ticker: str, qty: int, price: int, is_buy: bool) -> dict:
        """
        현금 주문 (시장가 or 지정가)
        price=0 → 시장가, price>0 → 지정가
        """
        ord_dvsn = '01' if price == 0 else '00'   # 01=시장가, 00=지정가
        body = {
            "CANO": self.acct_no,
            "ACNT_PRDT_CD": self.acct_prod_cd,
            "PDNO": ticker,
            "ORD_DVSN": ord_dvsn,
            "ORD_QTY": str(qty),
            "ORD_UNPR": str(price),
        }
        hashkey = self._get_hashkey(body)
        tr_key = 'buy' if is_buy else 'sell'
        resp = requests.post(
            f"{self.base_url}/uapi/domestic-stock/v1/trading/order-cash",
            headers=self._headers(self._tr_id(tr_key), hashkey=hashkey),
            json=body,
            timeout=10,
        )
        resp.raise_for_status()
        result = resp.json()
        if result.get('rt_cd') != '0':
            raise RuntimeError(f"주문 실패: {result.get('msg1', '')}")
        output = result.get('output', {})
        logger.info(
            "[%s] %s %s주 → 주문번호 %s",
            '매수' if is_buy else '매도', ticker, qty, output.get('ODNO', '?')
        )
        return output

    def get_balance(self) -> dict:
        """잔고 조회 — 예수금 및 보유 종목 반환"""
        resp = requests.get(
            f"{self.base_url}/uapi/domestic-stock/v1/trading/inquire-balance",
            headers=self._headers(self._tr_id('balance')),
            params={
                "CANO": self.acct_no,
                "ACNT_PRDT_CD": self.acct_prod_cd,
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "N",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "01",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()

        positions = []
        for item in data.get('output1', []):
            qty = int(item.get('hldg_qty', 0) or 0)
            if qty > 0:
                positions.append({
                    'ticker': item.get('pdno', ''),
                    'name': item.get('prdt_name', ''),
                    'qty': qty,
                    'avg_price': float(item.get('pchs_avg_pric', 0) or 0),
                    'current_price': int(item.get('prpr', 0) or 0),
                    'eval_profit': float(item.get('evlu_pfls_amt', 0) or 0),
                })

        summary = data.get('output2', [{}])[0]
        return {
            'cash': int(summary.get('dnca_tot_amt', 0) or 0),
            'total_eval': int(summary.get('tot_evlu_amt', 0) or 0),
            'total_profit': float(summary.get('evlu_pfls_smtl_amt', 0) or 0),
            'positions': positions,
        }
