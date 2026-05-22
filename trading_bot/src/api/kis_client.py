"""
한국투자증권 KIS Developers API 클라이언트
https://apiportal.koreainvestment.com
"""
import json
import time
import requests
import pandas as pd
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
import logging
from src.core import EventStore

logger = logging.getLogger(__name__)

_TOKEN_CACHE_DIR = Path(__file__).resolve().parent.parent.parent  # trading_bot/


class KISClient:
    REAL_BASE = "https://openapi.koreainvestment.com:9443"
    PAPER_BASE = "https://openapivts.koreainvestment.com:29443"

    # TR IDs: real vs paper
    _TR = {
        'buy':     ('TTTC0012U', 'VTTC0012U'),
        'sell':    ('TTTC0011U', 'VTTC0011U'),
        'balance': ('TTTC8434R', 'VTTC8434R'),
        'ccld':    ('TTTC0081R', 'VTTC0081R'),
        'psbl_order': ('TTTC8908R', 'VTTC8908R'),
        'cancel':  ('TTTC0803U', 'VTTC0803U'),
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
        self._last_request_at: float = 0.0
        self.min_request_interval_sec = 0.12
        self.events = EventStore()
        # 토큰 캐시 파일: 모의/실전 구분
        _suffix = "paper" if is_paper else "real"
        self._token_cache_file = _TOKEN_CACHE_DIR / f".kis_token_{_suffix}.json"
        self._load_cached_token()

    def _load_cached_token(self):
        """파일 캐시에서 유효한 토큰 로드."""
        try:
            if not self._token_cache_file.exists():
                return
            data = json.loads(self._token_cache_file.read_text())
            expiry = datetime.fromisoformat(data['expiry'])
            if datetime.now() < expiry - timedelta(minutes=10):
                self._token = data['access_token']
                self._token_expiry = expiry
                logger.info("KIS 캐시 토큰 로드 (만료: %s)", expiry.strftime('%H:%M'))
        except Exception:
            pass

    def _save_cached_token(self):
        """토큰을 파일에 캐시 저장."""
        try:
            self._token_cache_file.write_text(json.dumps({
                'access_token': self._token,
                'expiry': self._token_expiry.isoformat(),  # type: ignore
            }))
        except Exception:
            pass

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
        expired_str = data.get('access_token_token_expired', '')
        if expired_str:
            self._token_expiry = datetime.strptime(expired_str, "%Y-%m-%d %H:%M:%S")
        else:
            self._token_expiry = datetime.now() + timedelta(hours=23)
        logger.info("KIS 토큰 갱신 완료 (만료: %s)", self._token_expiry.strftime('%H:%M'))
        self._save_cached_token()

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

    def _request(self, method: str, path: str, *, headers: dict, retries: int = 2, **kwargs) -> dict:
        url = f"{self.base_url}{path}"
        last_error = None

        for attempt in range(1, retries + 2):
            elapsed = time.monotonic() - self._last_request_at
            if elapsed < self.min_request_interval_sec:
                time.sleep(self.min_request_interval_sec - elapsed)

            try:
                resp = requests.request(method, url, headers=headers, timeout=10, **kwargs)
                self._last_request_at = time.monotonic()
                resp.raise_for_status()
                data = resp.json()
                if data.get('rt_cd') == '0' or 'rt_cd' not in data:
                    return data

                msg_cd = str(data.get('msg_cd', ''))
                msg = str(data.get('msg1', ''))
                if msg_cd == 'EGW00201' and attempt <= retries:
                    sleep_sec = min(1.5, 0.4 * attempt)
                    logger.warning("KIS API rate limit: %s — %.1fs 후 재시도", msg, sleep_sec)
                    time.sleep(sleep_sec)
                    continue
                self.events.append(
                    "api_error",
                    "KISClient._request",
                    {"method": method, "path": path, "msg_cd": msg_cd, "message": msg},
                    severity="ERROR",
                )
                raise RuntimeError(f"KIS API 오류 [{msg_cd}]: {msg}")
            except Exception as e:
                last_error = e
                if attempt <= retries:
                    time.sleep(0.3 * attempt)
                    continue
                raise

        raise RuntimeError(f"KIS API 요청 실패: {last_error}")

    # ── Market Data ──────────────────────────────────────────────────────────

    def get_market_cap_ranking(self, top_n: int = 30, market: str = "KOSPI") -> list[dict]:
        """시가총액 상위 종목 조회 (TR: FHPST01740000).

        market: 'KOSPI' (0001) 또는 'KOSDAQ' (1001)
        """
        iscd = "1001" if market.upper() == "KOSDAQ" else "0001"
        try:
            data = self._request(
                "GET",
                "/uapi/domestic-stock/v1/ranking/market-cap",
                headers=self._headers('FHPST01740000'),
                params={
                    "fid_cond_mrkt_div_code": "J",
                    "fid_cond_scr_div_code": "20174",
                    "fid_div_cls_code": "0",
                    "fid_input_iscd": iscd,
                    "fid_trgt_cls_code": "0",
                    "fid_trgt_exls_cls_code": "0",
                    "fid_input_price_1": "",
                    "fid_input_price_2": "",
                    "fid_vol_cnt": "",
                },
            )
            return data.get('output', [])[:top_n]
        except Exception as e:
            logger.warning("시총 API 조회 실패 (%s): %s", market, e)
            return []

    def get_price(self, ticker: str) -> dict:
        """현재가 및 전일 대비 정보 조회"""
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-price",
            headers=self._headers('FHKST01010100'),
            params={
                "fid_cond_mrkt_div_code": "J",
                "fid_input_iscd": ticker,
            },
        )
        out = data.get('output', {})
        price = {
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
        self.events.append(
            "market_tick",
            "KISClient.get_price",
            {
                "ticker": ticker,
                "name": price["name"],
                "current": price["current"],
                "open": price["open"],
                "prev_close": price["prev_close"],
                "change_rate": price["change_rate"],
                "volume": price["volume"],
            },
            severity="INFO",
        )
        return price

    def get_minute_bars(self, ticker: str, end_time: str = '153000') -> pd.DataFrame:
        """
        분봉 데이터 조회 (최대 30개 봉, 역순으로 반환 → 정순 정렬)
        end_time: 'HHMMSS' 형식
        """
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice",
            headers=self._headers('FHKST03010200'),
            params={
                "fid_etc_cls_code": "0",
                "fid_cond_mrkt_div_code": "J",
                "fid_input_iscd": ticker,
                "fid_input_hour_1": end_time,
                "fid_pw_data_incu_yn": "N",
            },
        )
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
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-daily-chartprice",
            headers=self._headers('FHKST03010100'),
            params={
                "fid_cond_mrkt_div_code": "J",
                "fid_input_iscd": ticker,
                "fid_input_date_1": start_date,
                "fid_input_date_2": end_date,
                "fid_period_div_code": "D",
                "fid_org_adj_prc": "0",
            },
        )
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
            "EXCG_ID_DVSN_CD": "KRX",
            "SLL_TYPE": "",
            "CNDT_PRIC": "",
        }
        hashkey = self._get_hashkey(body)
        tr_key = 'buy' if is_buy else 'sell'
        result = self._request(
            "POST",
            "/uapi/domestic-stock/v1/trading/order-cash",
            headers=self._headers(self._tr_id(tr_key), hashkey=hashkey),
            json=body,
            retries=1,
        )
        output = result.get('output', {})
        logger.info(
            "[%s] %s %s주 → 주문번호 %s",
            '매수' if is_buy else '매도', ticker, qty, output.get('ODNO', '?')
        )
        self.events.append(
            "broker_order",
            "KISClient.place_order",
            {
                "ticker": ticker,
                "side": "BUY" if is_buy else "SELL",
                "qty": qty,
                "price": price,
                "order_no": output.get('ODNO') or output.get('odno') or '',
                "is_paper": self.is_paper,
            },
            severity="INFO",
        )
        return output

    def cancel_order(self, order_no: str, ticker: str = "", qty: int = 0) -> dict:
        """미체결 주문 취소.

        qty=0이면 전량 취소 요청. KIS는 원주문번호 기준으로 취소한다.
        """
        body = {
            "CANO": self.acct_no,
            "ACNT_PRDT_CD": self.acct_prod_cd,
            "KRX_FWDG_ORD_ORGNO": "",
            "ORGN_ODNO": str(order_no),
            "ORD_DVSN": "01",
            "RVSE_CNCL_DVSN_CD": "02",
            "ORD_QTY": str(qty or 0),
            "ORD_UNPR": "0",
            "QTY_ALL_ORD_YN": "Y" if not qty else "N",
            "ALGO_NO": "",
        }
        hashkey = self._get_hashkey(body)
        result = self._request(
            "POST",
            "/uapi/domestic-stock/v1/trading/order-rvsecncl",
            headers=self._headers(self._tr_id('cancel'), hashkey=hashkey),
            json=body,
            retries=1,
        )
        output = result.get('output', {})
        logger.info("[취소] %s order_no=%s qty=%s", ticker or "-", order_no, qty or "ALL")
        self.events.append(
            "broker_order_cancel",
            "KISClient.cancel_order",
            {
                "ticker": ticker,
                "order_no": order_no,
                "qty": qty,
                "is_paper": self.is_paper,
                "output": output,
            },
            severity="INFO",
        )
        return output

    def get_order_executions(
        self,
        order_no: str,
        ticker: str = "",
        side: str = "",
        date: Optional[str] = None,
    ) -> dict:
        """
        주문 체결 내역 조회.

        KIS 응답 필드명은 계좌/모드별로 조금씩 다를 수 있어 raw items도 함께 반환한다.
        반환:
          {
            order_no, ticker, ordered_qty, filled_qty, remaining_qty,
            avg_fill_price, status, raw
          }
        """
        query_date = date or datetime.now().strftime('%Y%m%d')
        side_code = '02' if side.upper() == 'BUY' else '01' if side.upper() == 'SELL' else '00'

        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/trading/inquire-daily-ccld",
            headers=self._headers(self._tr_id('ccld')),
            params={
                "CANO": self.acct_no,
                "ACNT_PRDT_CD": self.acct_prod_cd,
                "INQR_STRT_DT": query_date,
                "INQR_END_DT": query_date,
                "SLL_BUY_DVSN_CD": side_code,
                "PDNO": ticker,
                "CCLD_DVSN": "00",
                "INQR_DVSN": "00",
                "INQR_DVSN_3": "00",
                "ORD_GNO_BRNO": "",
                "ODNO": order_no,
                "INQR_DVSN_1": "",
                "EXCG_ID_DVSN_CD": "KRX",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
        )
        items = data.get('output1') or data.get('output') or []
        if isinstance(items, dict):
            items = [items]

        matched = [
            item for item in items
            if not order_no or str(item.get('odno') or item.get('ODNO') or '') == str(order_no)
        ]
        rows = matched or items

        ordered_qty = 0
        filled_qty = 0
        remaining_qty = 0
        fill_value = 0.0

        for item in rows:
            order_qty = _to_int(
                item.get('ord_qty') or item.get('ORD_QTY') or item.get('tot_ccld_qty')
            )
            filled = _to_int(
                item.get('tot_ccld_qty') or item.get('ccld_qty') or item.get('CCLD_QTY')
            )
            remaining = _to_int(
                item.get('rmn_qty') or item.get('nccs_qty') or item.get('NCCS_QTY')
            )
            avg_price = _to_float(
                item.get('avg_prvs') or item.get('avg_ccld_pric') or
                item.get('ccld_pric') or item.get('CCLD_PRIC')
            )

            ordered_qty = max(ordered_qty, order_qty)
            filled_qty += filled
            remaining_qty += remaining
            if filled > 0 and avg_price > 0:
                fill_value += filled * avg_price

        avg_fill_price = fill_value / filled_qty if filled_qty > 0 else 0.0
        if remaining_qty <= 0 and ordered_qty > filled_qty:
            remaining_qty = max(ordered_qty - filled_qty, 0)

        if filled_qty <= 0:
            status = 'SUBMITTED'
        elif remaining_qty > 0:
            status = 'PARTIALLY_FILLED'
        else:
            status = 'FILLED'

        return {
            'order_no': order_no,
            'ticker': ticker,
            'ordered_qty': ordered_qty,
            'filled_qty': filled_qty,
            'remaining_qty': remaining_qty,
            'avg_fill_price': avg_fill_price,
            'status': status,
            'raw': rows,
        }

    def get_balance(self) -> dict:
        """잔고 조회 — 예수금 및 보유 종목 반환"""
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/trading/inquire-balance",
            headers=self._headers(self._tr_id('balance')),
            params={
                "CANO": self.acct_no,
                "ACNT_PRDT_CD": self.acct_prod_cd,
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "00",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
        )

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

    def get_buyable(self, ticker: str, price: int = 0, order_type: str = "01") -> dict:
        """
        매수가능 조회. 공식 샘플 기준 시장가는 ORD_DVSN=01로 가능수량을 확인한다.
        """
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/trading/inquire-psbl-order",
            headers=self._headers(self._tr_id('psbl_order')),
            params={
                "CANO": self.acct_no,
                "ACNT_PRDT_CD": self.acct_prod_cd,
                "PDNO": ticker,
                "ORD_UNPR": str(price),
                "ORD_DVSN": order_type,
                "CMA_EVLU_AMT_ICLD_YN": "N",
                "OVRS_ICLD_YN": "N",
            },
        )
        out = data.get('output', {})
        return {
            'ticker': ticker,
            'max_buy_amount': _to_int(out.get('max_buy_amt')),
            'max_buy_qty': _to_int(out.get('max_buy_qty')),
            'cash_buy_amount': _to_int(out.get('nrcvb_buy_amt')),
            'cash_buy_qty': _to_int(out.get('nrcvb_buy_qty')),
            'raw': out,
        }

    def get_vi_status(self, ticker: str, date: Optional[str] = None) -> dict:
        """변동성완화장치(VI) 현황 조회."""
        query_date = date or datetime.now().strftime('%Y%m%d')
        data = self._request(
            "GET",
            "/uapi/domestic-stock/v1/quotations/inquire-vi-status",
            headers=self._headers('FHPST01390000'),
            params={
                "FID_DIV_CLS_CODE": "0",
                "FID_COND_SCR_DIV_CODE": "20139",
                "FID_MRKT_CLS_CODE": "0",
                "FID_INPUT_ISCD": ticker,
                "FID_RANK_SORT_CLS_CODE": "0",
                "FID_INPUT_DATE_1": query_date,
                "FID_TRGT_CLS_CODE": "",
                "FID_TRGT_EXLS_CLS_CODE": "",
            },
        )
        rows = data.get('output') or []
        if isinstance(rows, dict):
            rows = [rows]
        matched = [
            row for row in rows
            if str(row.get('stck_shrn_iscd') or row.get('mksc_shrn_iscd') or row.get('pdno') or '') == ticker
        ]
        return {
            'ticker': ticker,
            'is_vi': bool(matched),
            'rows': matched or rows,
            'raw': data,
        }

    def get_ws_approval_key(self) -> str:
        """WebSocket 접속키(approval_key) 발급."""
        data = self._request(
            "POST",
            "/oauth2/Approval",
            headers={"Content-Type": "application/json; charset=utf-8"},
            json={
                "grant_type": "client_credentials",
                "appkey": self.app_key,
                "secretkey": self.app_secret,
            },
            retries=1,
        )
        return data.get('approval_key', '')


def _to_int(value) -> int:
    try:
        return int(float(str(value).replace(',', '').strip() or 0))
    except Exception:
        return 0


def _to_float(value) -> float:
    try:
        return float(str(value).replace(',', '').strip() or 0)
    except Exception:
        return 0.0
