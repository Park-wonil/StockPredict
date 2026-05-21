"""09:00 갭다운 스크리너 — KOSPI 시총 상위 30종목 중 갭다운 후보 필터링"""
import logging
from datetime import datetime
from config import cfg

logger = logging.getLogger(__name__)


class GapDownScreener:
    def __init__(self, kis_client):
        self.client = kis_client

    def get_universe(self) -> list[str]:
        """
        KOSPI 시총 상위 30 종목 코드 반환.
        API 조회 성공 시 API 결과, 실패 시 config의 하드코딩 목록 사용.
        """
        api_result = self.client.get_market_cap_ranking(top_n=30)
        if api_result:
            tickers = [item.get('mksc_shrn_iscd', '').strip() for item in api_result]
            tickers = [t for t in tickers if t]
            if tickers:
                logger.info("시총 상위 API 조회 성공: %d종목", len(tickers))
                return tickers

        logger.info("시총 API 실패 → config 폴백 목록 사용 (%d종목)", len(cfg.KOSPI_TOP30))
        return list(cfg.KOSPI_TOP30)

    def screen(self, threshold_pct: float = -2.0) -> list[dict]:
        """
        갭다운 종목 스크리닝.
        threshold_pct: 갭다운 임계값 (기본 -2.0%)
        반환: 후보 종목 리스트 [{ticker, name, prev_close, open, gap_pct}, ...]
        """
        candidates = []
        universe = self.get_universe()
        logger.info("스크리닝 시작: %d종목", len(universe))

        for ticker in universe:
            try:
                info = self.client.get_price(ticker)
                prev_close = info['prev_close']
                open_price = info['open']

                if prev_close <= 0 or open_price <= 0:
                    continue

                gap_pct = (open_price - prev_close) / prev_close * 100

                if gap_pct <= threshold_pct:
                    candidates.append({
                        'ticker': ticker,
                        'name': info['name'],
                        'prev_close': prev_close,
                        'open': open_price,
                        'gap_pct': round(gap_pct, 2),
                        'screened_at': datetime.now().isoformat(),
                    })
                    logger.info(
                        "[후보] %s(%s) 전일종가=%d 시가=%d 갭=%.2f%%",
                        info['name'], ticker, prev_close, open_price, gap_pct
                    )

            except Exception as e:
                logger.warning("[%s] 가격 조회 실패: %s", ticker, e)

        candidates.sort(key=lambda x: x['gap_pct'])
        logger.info("갭다운 후보: %d종목 (임계값 %.1f%%)", len(candidates), threshold_pct)
        return candidates
