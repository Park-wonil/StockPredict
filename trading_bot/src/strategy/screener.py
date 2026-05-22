"""
09:00 갭다운 스크리너 — 전문 트레이더 기준 적용
필터: 갭다운 + 거래량 급증 확인 + 섹터 중복 제거 + 복합 점수 정렬
"""
import logging
from datetime import datetime
from config import cfg
from src.core import EventStore
from src.strategy.indicators import (
    _fetch_ohlcv_pykrx,
    build_atr_and_volume_from_bars,
    build_signal_indicators,
)

logger = logging.getLogger(__name__)

# KOSPI 시총 상위 30 섹터 맵 — 동일 섹터 중복 매수 방지
_UNKNOWN_SECTOR = "미분류"
_dynamic_sector_cache: dict[str, str] = {}      # ticker → sector (당일 캐시)
_dynamic_sector_loaded: bool = False             # 당일 로드 완료 여부

_SECTOR_MAP: dict[str, str] = {
    '005930': '반도체',    # 삼성전자
    '000660': '반도체',    # SK하이닉스
    '207940': '바이오',    # 삼성바이오로직스
    '005380': '자동차',    # 현대차
    '000270': '자동차',    # 기아
    '068270': '바이오',    # 셀트리온
    '105560': '금융',      # KB금융
    '055550': '금융',      # 신한지주
    '012330': '자동차',    # 현대모비스
    '003550': '지주',      # LG
    '066570': '전자',      # LG전자
    '028260': '지주',      # 삼성물산
    '051910': '화학',      # LG화학
    '035420': 'IT',        # NAVER
    '035720': 'IT',        # 카카오
    '009150': '전자부품',  # 삼성전기
    '096770': '에너지',    # SK이노베이션
    '032830': '금융',      # 삼성생명
    '017670': '통신',      # SK텔레콤
    '030200': '통신',      # KT
    '010950': '에너지',    # S-Oil
    '034730': '지주',      # SK
    '086790': '금융',      # 하나금융지주
    '006400': '2차전지',   # 삼성SDI
    '018260': 'IT',        # 삼성에스디에스
    '003670': '2차전지',   # 포스코퓨처엠
    '011200': '해운',      # HMM
    '000810': '금융',      # 삼성화재
    '033780': '담배',      # KT&G
    '316140': '금융',      # 우리금융지주
}


def _load_dynamic_sectors() -> dict[str, str]:
    """pykrx 업종 분류 로드 (당일 1회 캐싱). 실패 시 빈 dict 반환.

    반환 형태: {ticker: 업종명}
    pykrx 컬럼: index=종목코드, columns=['종목명', '업종명', '종가', ...]
    """
    global _dynamic_sector_cache, _dynamic_sector_loaded
    if _dynamic_sector_loaded:
        return _dynamic_sector_cache
    _dynamic_sector_loaded = True
    try:
        from pykrx import stock as krx
        from datetime import date, timedelta
        result: dict[str, str] = {}
        # 주말·공휴일 대비: 오늘/어제/그제 중 데이터 있는 날 사용
        for delta in (0, 1, 2, 3):
            day = (date.today() - timedelta(days=delta)).strftime("%Y%m%d")
            for market in ("KOSPI", "KOSDAQ"):
                try:
                    df = krx.get_market_sector_classifications(day, market)
                    if df is None or df.empty:
                        continue
                    # index = 종목코드, 컬럼 중 업종명 찾기
                    sector_col = next(
                        (c for c in df.columns if "업종" in str(c) or "sector" in str(c).lower()),
                        None,
                    )
                    if sector_col is None:
                        continue
                    for idx, row in df.iterrows():
                        ticker = str(idx).strip().zfill(6)
                        sector = str(row[sector_col]).strip() or _UNKNOWN_SECTOR
                        result[ticker] = sector
                except Exception as _e:
                    logger.debug("pykrx 섹터 조회 실패 (%s/%s): %s", market, day, _e)
            if result:
                logger.info("pykrx 업종 맵 로드: %d종목 (%s 기준)", len(result), day)
                break
        _dynamic_sector_cache = result
    except Exception as e:
        logger.debug("동적 섹터 맵 로드 실패: %s", e)
    return _dynamic_sector_cache


def _get_sector(ticker: str) -> str:
    """정적 맵 → 동적 맵 → 미분류 순서로 섹터 조회."""
    if ticker in _SECTOR_MAP:
        return _SECTOR_MAP[ticker]
    dyn = _load_dynamic_sectors()
    return dyn.get(ticker, _UNKNOWN_SECTOR)


class GapDownScreener:
    def __init__(self, kis_client):
        self.client = kis_client
        self.events = EventStore()
        self._universe_rows: dict[str, dict] = {}

    def get_universe(self) -> list[str]:
        """Screening universe. Default: KOSPI+KOSDAQ trading-value top N."""
        self._universe_rows = {}
        if cfg.UNIVERSE_NAME == "KRX_TRADING_VALUE_TOP300":
            try:
                from src.market import get_trading_value_top_universe
                rows = get_trading_value_top_universe(top_n=cfg.UNIVERSE_SIZE)
                self._universe_rows = {
                    str(row["ticker"]): row
                    for row in rows
                    if row.get("ticker")
                }
                tickers = [row["ticker"] for row in rows if row.get("ticker")]
                if tickers:
                    logger.info(
                        "거래대금 상위 유니버스 사용: %d종목 (KOSPI+KOSDAQ)",
                        len(tickers),
                    )
                    return tickers
                logger.info("거래대금 상위 유니버스 빈 결과 → KIS 시총 API 폴백")
            except Exception as e:
                logger.warning("거래대금 상위 유니버스 생성 실패: %s", e)

        # KIS API 폴백: KOSPI + KOSDAQ 각각 조회 후 합산 (중복 제거)
        seen: set[str] = set()
        combined: list[str] = []
        per_market_limit = max(30, min(100, (cfg.UNIVERSE_SIZE + 1) // 2))
        for market in ("KOSPI", "KOSDAQ"):
            try:
                api_result = self.client.get_market_cap_ranking(top_n=per_market_limit, market=market)
                for item in api_result:
                    t = _ranking_ticker(item)
                    if t and t not in seen:
                        seen.add(t)
                        combined.append(t)
            except Exception as e:
                logger.warning("KIS 시총 API 조회 실패 (%s): %s", market, e)

        if combined:
            logger.info("시총 상위 API 조회 성공: %d종목 (KOSPI+KOSDAQ)", len(combined))
            return combined

        logger.info("유니버스 조회 실패 → config 폴백 목록 사용 (%d종목)", len(cfg.KOSPI_TOP30))
        return list(cfg.KOSPI_TOP30)

    def screen(self, threshold_pct: float = -2.0) -> list[dict]:
        """
        전문 트레이더 기준 갭다운 스크리닝.

        1단계: 갭다운 필터 (시초가 갭 ≤ threshold_pct)
        2단계: 거래량 확인 (오늘 거래량 ≥ 20일 평균 × MIN_VOLUME_RATIO)
               → 거래량/ATR 결측은 투자 불가 데이터로 보고 패스
        3단계: ATR 계산 → 후보별 손절 가격, 포지션 크기 기준 제공
        4단계: 복합 점수 정렬 (갭 크기 30% + 거래량 40% + 신호 30%) + 섹터 로테이션 보정
        5단계: 섹터 중복 제거 (섹터당 최대 MAX_SECTOR_STOCKS개)
        """
        universe = self.get_universe()
        logger.info("스크리닝 시작: %d종목 | 갭다운 임계값 %.1f%%", len(universe), threshold_pct)

        # ── 섹터 로테이션 선행 조회 (1회, 전체 후보에 공유) ────────────────────
        rotation_result: dict = {}
        try:
            from src.market.sector_rotation import detect_sector_rotation
            rotation_result = detect_sector_rotation()
        except Exception as _rot_err:
            logger.debug("섹터 로테이션 조회 생략: %s", _rot_err)
        reject_reasons: dict[str, int] = {}
        reject_examples: list[dict] = []

        # ── 1단계: 갭다운 필터 ────────────────────────────────────────────────
        gap_candidates: list[dict] = []
        for ticker in universe:
            try:
                info = self._price_snapshot(ticker)
                prev_close = info['prev_close']
                open_price = info['open']
                if prev_close <= 0 or open_price <= 0:
                    _record_reject(
                        reject_reasons,
                        reject_examples,
                        ticker,
                        "invalid_price",
                        {"prev_close": prev_close, "open": open_price},
                    )
                    continue
                gap_pct = (open_price - prev_close) / prev_close * 100
                if gap_pct > threshold_pct:
                    _record_reject(
                        reject_reasons,
                        reject_examples,
                        ticker,
                        "gap_not_deep_enough",
                        {"gap_pct": round(gap_pct, 2), "threshold_pct": threshold_pct},
                    )
                    continue
                gap_candidates.append({
                    'ticker': ticker,
                    'name': info['name'],
                    'prev_close': prev_close,
                    'open': open_price,
                    'current': info['current'],
                    'today_volume': info.get('volume', 0),
                    'gap_pct': round(gap_pct, 2),
                    'sector': _get_sector(ticker),
                    'universe_name': cfg.UNIVERSE_NAME,
                    'price_source': info.get('source', 'unknown'),
                    'screened_at': datetime.now().isoformat(),
                })
            except Exception as e:
                logger.warning("[%s] 가격 조회 실패: %s", ticker, e)
                _record_reject(
                    reject_reasons,
                    reject_examples,
                    ticker,
                    "price_lookup_failed",
                    {"error": str(e)[:100]},
                )

        if not gap_candidates:
            logger.info("갭다운 후보 없음 — 종료")
            self._log_event(threshold_pct, universe, [], [], reject_reasons, reject_examples)
            return []

        logger.info("갭다운 통과: %d종목 → 거래량·ATR 분석 시작", len(gap_candidates))

        # ── 2~3단계: 거래량 + ATR ─────────────────────────────────────────────
        enriched: list[dict] = []
        for c in gap_candidates:
            ticker = c['ticker']
            bars = _fetch_ohlcv_pykrx(ticker, days=max(cfg.ATR_PERIOD + 30, 80))
            atr, avg_vol = build_atr_and_volume_from_bars(
                bars,
                ticker,
                atr_period=cfg.ATR_PERIOD,
                vol_period=20,
            )
            c['_bars'] = bars
            c['atr'] = round(atr, 0) if atr == atr else None  # nan check
            c['avg_volume_20d'] = round(avg_vol, 0) if avg_vol == avg_vol else None

            if c['atr'] is None or c['atr'] <= 0:
                logger.info("[%s] ATR 결측/비정상 패스 | atr=%s", ticker, c['atr'])
                _record_reject(reject_reasons, reject_examples, ticker, "atr_missing", {"atr": c["atr"]})
                continue
            if c['avg_volume_20d'] is None or c['avg_volume_20d'] <= 0:
                logger.info("[%s] 평균 거래량 결측/비정상 패스 | avg_volume=%s", ticker, c['avg_volume_20d'])
                _record_reject(
                    reject_reasons,
                    reject_examples,
                    ticker,
                    "avg_volume_missing",
                    {"avg_volume_20d": c["avg_volume_20d"]},
                )
                continue

            # 거래량 비율 (오늘 누적 거래량 / 20일 평균)
            today_vol = c.get('today_volume', 0)
            if avg_vol and avg_vol > 0 and today_vol > 0:
                vol_ratio = today_vol / avg_vol
                c['volume_ratio'] = round(vol_ratio, 2)
            else:
                logger.info("[%s] 오늘 거래량 결측/비정상 패스 | today_volume=%s", ticker, today_vol)
                _record_reject(
                    reject_reasons,
                    reject_examples,
                    ticker,
                    "today_volume_missing",
                    {"today_volume": today_vol},
                )
                continue

            # 거래량 필터 — 데이터가 충분할 때만 투자 후보로 인정
            if vol_ratio < cfg.MIN_VOLUME_RATIO:
                logger.info(
                    "[%s] 거래량 부족 패스 | 비율=%.2fx (기준 %.1fx)",
                    ticker, vol_ratio, cfg.MIN_VOLUME_RATIO,
                )
                _record_reject(
                    reject_reasons,
                    reject_examples,
                    ticker,
                    "volume_ratio_low",
                    {"volume_ratio": round(vol_ratio, 2), "min_volume_ratio": cfg.MIN_VOLUME_RATIO},
                )
                continue

            # ── 복합 기술적 지표 사전 계산 (trader.py 중복 API 호출 방지) ─────
            try:
                ind = build_signal_indicators(bars, ticker)
            except Exception as _ind_err:
                logger.debug("[%s] 지표 사전계산 실패 (trader에서 재계산): %s", ticker, _ind_err)
                ind = {"ok": False, "signal_score": 0}
            c['_indicators'] = ind
            signal_score = ind.get("signal_score", 0) if ind.get("ok") else 0
            c['screener_signal_score'] = signal_score

            # 52주 위치 계산 + 신저가 근접 우선순위 부스트
            position_52w = None
            near_52w_low = False
            try:
                if not bars.empty and {'high', 'low'}.issubset(bars.columns):
                    w = bars.tail(252)
                    hi, lo = float(w['high'].max()), float(w['low'].min())
                    if hi > lo:
                        op = float(c.get('open', 0))
                        if op:
                            position_52w = round((op - lo) / (hi - lo), 3)
                            near_52w_low = position_52w <= 0.15  # 52주 신저가 15% 이내
            except Exception:
                pass
            c['position_52w'] = position_52w
            c['near_52w_low'] = near_52w_low

            # ── 5일 VWAP 이탈 계산 (장중 가격 < VWAP → 스마트머니 유입 강도 확인) ──
            vwap_deviation_pct = None
            below_vwap = False
            try:
                if not bars.empty and {'high', 'low', 'close', 'volume'}.issubset(bars.columns):
                    recent_bars = bars.tail(5)
                    typical_price = (recent_bars['high'] + recent_bars['low'] + recent_bars['close']) / 3
                    total_vol = float(recent_bars['volume'].sum())
                    if total_vol > 0:
                        vwap = float((typical_price * recent_bars['volume']).sum() / total_vol)
                        cur = float(c.get('current', c.get('open', 0)))
                        if vwap > 0 and cur > 0:
                            vwap_deviation_pct = round((cur - vwap) / vwap * 100, 2)
                            below_vwap = cur < vwap
            except Exception:
                pass
            c['vwap_deviation_pct'] = vwap_deviation_pct
            c['below_vwap'] = below_vwap

            # 상한가 후 갭다운 필터 (이틀 전 +29% 이상 상승 → 고점 매도 물량)
            upper_limit_gap = False
            try:
                if len(bars) >= 3:
                    prev2_close = float(bars['close'].iloc[-3])
                    prev1_close = float(bars['close'].iloc[-2])
                    if prev2_close > 0 and (prev1_close - prev2_close) / prev2_close >= 0.29:
                        upper_limit_gap = True
            except Exception:
                pass
            c['upper_limit_gap'] = upper_limit_gap

            if upper_limit_gap:
                logger.info(
                    "[%s] 상한가 후 갭다운 필터 — 고점 매도 물량 위험 패스",
                    c['ticker'],
                )
                _record_reject(
                    reject_reasons, reject_examples, c['ticker'],
                    "upper_limit_gap", {"position_52w": position_52w},
                )
                continue

            # 복합 점수: 갭 30% + 거래량 40% + 신호 30% + 52주신저 보너스 + VWAP 보너스 + 섹터 로테이션
            gap_score = min(abs(c['gap_pct']) / 5.0, 1.0)
            vol_score = min((vol_ratio or 1.0) / 3.0, 1.0)
            sig_score = min(signal_score / 60.0, 1.0)
            base_score = gap_score * 0.30 + vol_score * 0.40 + sig_score * 0.30
            # 52주 신저가 근접: +0.05 보너스 (같은 갭다운이라도 더 매력적)
            low_52w_bonus = 0.05 if near_52w_low else 0.0
            # VWAP 하회: +0.04 보너스 (장중 가격이 5일 VWAP 미만 = 스마트머니 유입 대기)
            vwap_bonus = 0.04 if below_vwap else 0.0
            # 섹터 로테이션: 유입 섹터 +0.05, 유출 섹터 -0.07
            rotation_bonus = 0.0
            if rotation_result:
                try:
                    from src.market.sector_rotation import sector_rotation_score
                    rotation_bonus = sector_rotation_score(c.get('sector', ''), rotation_result)
                except Exception:
                    pass
            c['rotation_bonus'] = round(rotation_bonus, 3)
            c['score'] = round(base_score + low_52w_bonus + vwap_bonus + rotation_bonus, 4)

            vwap_tag = f" VWAP하회{vwap_deviation_pct:+.1f}%" if below_vwap and vwap_deviation_pct is not None else ""
            logger.info(
                "[후보] %s(%s) 갭=%.2f%% 거래량=%.1fx ATR=%s 신호=%d 점수=%.3f%s",
                c['name'], ticker, c['gap_pct'],
                vol_ratio or 0,
                f"{atr:.0f}원" if atr == atr else 'N/A',
                signal_score,
                c['score'],
                vwap_tag,
            )
            enriched.append(c)

        # ── 4단계: 점수 내림차순 정렬 ────────────────────────────────────────
        enriched.sort(key=lambda x: x['score'], reverse=True)

        # ── 5단계: 섹터 중복 제거 ────────────────────────────────────────────
        candidates: list[dict] = []
        sector_count: dict[str, int] = {}
        for c in enriched:
            sector = c['sector']
            if sector == _UNKNOWN_SECTOR:
                candidates.append(c)
                continue
            count = sector_count.get(sector, 0)
            if count >= cfg.MAX_SECTOR_STOCKS:
                logger.info(
                    "[%s] 섹터 한도 초과 패스 | 섹터=%s (현재 %d/%d개)",
                    c['ticker'], sector, count, cfg.MAX_SECTOR_STOCKS,
                )
                _record_reject(
                    reject_reasons,
                    reject_examples,
                    c["ticker"],
                    "sector_limit",
                    {"sector": sector, "max_sector_stocks": cfg.MAX_SECTOR_STOCKS},
                )
                continue
            sector_count[sector] = count + 1
            candidates.append(c)

        logger.info(
            "최종 후보: %d종목 (갭통과 %d → 거래량 필터 → 섹터 중복 제거)",
            len(candidates), len(gap_candidates),
        )
        for c in candidates:
            logger.info(
                "  ✅ %s(%s) | 갭=%.2f%% | 거래량=%.1fx | ATR=%s | 점수=%.3f | 섹터=%s",
                c['name'], c['ticker'], c['gap_pct'],
                c.get('volume_ratio') or 0,
                f"{c['atr']:.0f}원" if c.get('atr') else 'N/A',
                c['score'],
                c['sector'],
            )

        self._log_event(
            threshold_pct,
            universe,
            gap_candidates,
            candidates,
            reject_reasons,
            reject_examples,
        )
        return candidates

    def _price_snapshot(self, ticker: str) -> dict:
        """Use batched pykrx universe data for first-pass screening when possible.

        KIS 현재가 조회는 300개 전체가 아니라 pykrx 데이터가 부족한 종목에만 사용한다.
        """
        row = self._universe_rows.get(ticker) or {}
        prev_close = row.get("prev_close")
        open_price = row.get("open")
        current = row.get("close")
        volume = row.get("volume")
        if prev_close and open_price and current and not row.get("price_snapshot_stale"):
            return {
                "ticker": ticker,
                "name": row.get("name") or ticker,
                "prev_close": float(prev_close),
                "open": float(open_price),
                "current": float(current),
                "volume": int(volume or 0),
                "source": "pykrx_batch",
            }
        info = self.client.get_price(ticker)
        info["source"] = "kis_realtime"
        return info

    def _log_event(
        self,
        threshold_pct: float,
        universe: list[str],
        gap_passed: list[dict],
        final: list[dict],
        reject_reasons: dict[str, int] | None = None,
        reject_examples: list[dict] | None = None,
    ) -> None:
        self.events.append(
            "strategy_signal",
            "GapDownScreener.screen",
            {
                "strategy": "gapdown_professional",
                "threshold_pct": threshold_pct,
                "universe_size": len(universe),
                "universe_name": cfg.UNIVERSE_NAME,
                "gap_passed": len(gap_passed),
                "candidate_count": len(final),
                "reject_reasons": reject_reasons or {},
                "reject_examples": reject_examples or [],
                "filters": {
                    "volume_ratio_min": cfg.MIN_VOLUME_RATIO,
                    "max_sector_stocks": cfg.MAX_SECTOR_STOCKS,
                    "atr_period": cfg.ATR_PERIOD,
                },
                "candidates": [
                    {
                        "ticker": c["ticker"],
                        "name": c["name"],
                        "gap_pct": c["gap_pct"],
                        "volume_ratio": c.get("volume_ratio"),
                        "atr": c.get("atr"),
                        "score": c.get("score"),
                        "sector": c.get("sector"),
                        "price_source": c.get("price_source"),
                    }
                    for c in final
                ],
            },
            severity="INFO",
        )


def _ranking_ticker(item: dict) -> str:
    for key in ("mksc_shrn_iscd", "stck_shrn_iscd", "pdno"):
        value = str(item.get(key, "") or "").strip()
        if value:
            return value.zfill(6)
    return ""


def _record_reject(
    reasons: dict[str, int],
    examples: list[dict],
    ticker: str,
    reason: str,
    details: dict | None = None,
) -> None:
    reasons[reason] = reasons.get(reason, 0) + 1
    if len(examples) < 20:
        examples.append({
            "ticker": ticker,
            "reason": reason,
            "details": details or {},
        })
