"""
전문 투자자 변수 게이트.

수급, 이벤트, 호가, 거래량 확인처럼 단순 가격 신호 밖의 변수를 평가한다.
외부 API를 직접 호출하지 않고 RiskContext.professional_factors에 주입된 값만 사용한다.
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class ProfessionalFactorsCheck(AbstractRiskCheck):
    name = "professional_factors"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        if ctx.request.action == "SELL":
            return self._pass("매도 청산 — 전문 변수 게이트 제외")

        factors = ctx.professional_factors or {}
        cfg = self.config
        details = {"ticker": ctx.request.ticker, **factors}

        market_key = str(factors.get("market_overall_key") or "UNKNOWN").upper()
        if market_key == "STRONG_BEAR" and cfg.block_strong_bear_market:
            return self._block(
                "종합 시장환경 강한 위험회피 — 신규 매수 차단",
                details,
            )
        if market_key == "BEAR" and cfg.warn_bear_market:
            return self._warn(
                "종합 시장환경 매수 비우호 — 포지션 축소 필요",
                details,
            )

        vix = _as_float(factors.get("vix"))
        if vix is not None:
            if vix >= cfg.vix_block_level:
                return self._block(
                    f"VIX 공포 구간: {vix:.1f} (차단 기준 {cfg.vix_block_level:.1f})",
                    details,
                )
            if vix >= cfg.vix_warn_level:
                return self._warn(
                    f"VIX 상승 경고: {vix:.1f} (경고 기준 {cfg.vix_warn_level:.1f})",
                    details,
                )

        usd_krw = _as_float(factors.get("usd_krw"))
        if usd_krw is not None:
            if usd_krw >= cfg.usd_krw_block_level:
                return self._block(
                    f"USD/KRW 급등: {usd_krw:,.0f}원 "
                    f"(차단 기준 {cfg.usd_krw_block_level:,.0f}원)",
                    details,
                )
            if usd_krw >= cfg.usd_krw_warn_level:
                return self._warn(
                    f"USD/KRW 약세 경고: {usd_krw:,.0f}원 "
                    f"(경고 기준 {cfg.usd_krw_warn_level:,.0f}원)",
                    details,
                )

        event_risk = str(factors.get("event_risk_level") or "UNKNOWN").upper()
        if event_risk == "HIGH" and cfg.block_high_event_risk:
            return self._block(
                "고위험 이벤트 감지 — 공시/실적/악재 확인 전 신규 매수 차단",
                details,
            )
        if event_risk == "UNKNOWN" and cfg.require_event_clearance:
            return self._block(
                "이벤트 리스크 미확인 — 전문 운용 승인 기준상 매수 차단",
                details,
            )

        news_sentiment = str(factors.get("news_overall_sentiment") or "UNKNOWN").lower()
        news_total = _as_int(factors.get("news_total"))
        news_bear_count = _as_int(factors.get("news_bear_count"))
        if (
            news_sentiment == "bear"
            and news_total is not None
            and news_bear_count is not None
            and news_total >= cfg.min_news_count_for_gate
        ):
            bear_ratio = news_bear_count / max(news_total, 1)
            if cfg.block_bear_news and bear_ratio >= cfg.news_bear_block_ratio:
                return self._block(
                    f"경제뉴스 비우호 비중 과다: {bear_ratio:.0%} "
                    f"(차단 기준 {cfg.news_bear_block_ratio:.0%})",
                    details,
                )
            if bear_ratio >= cfg.news_bear_warn_ratio:
                return self._warn(
                    f"경제뉴스 비우호 우세: {bear_ratio:.0%} "
                    f"(경고 기준 {cfg.news_bear_warn_ratio:.0%})",
                    details,
                )

        spread_pct = _as_float(factors.get("orderbook_spread_pct"))
        if spread_pct is not None:
            if spread_pct >= cfg.max_orderbook_spread_block_pct:
                return self._block(
                    f"호가 스프레드 과다: {spread_pct:.2f}% "
                    f"(차단 기준 {cfg.max_orderbook_spread_block_pct:.2f}%)",
                    details,
                )
            if spread_pct >= cfg.max_orderbook_spread_warn_pct:
                return self._warn(
                    f"호가 스프레드 경고: {spread_pct:.2f}% "
                    f"(경고 기준 {cfg.max_orderbook_spread_warn_pct:.2f}%)",
                    details,
                )

        depth_ratio = _as_float(factors.get("orderbook_depth_ratio"))
        if depth_ratio is not None and depth_ratio < cfg.min_orderbook_depth_ratio:
            return self._warn(
                f"호가 잔량 부족: 주문 대비 잔량 {depth_ratio:.1f}배 "
                f"(기준 {cfg.min_orderbook_depth_ratio:.1f}배)",
                details,
            )

        volume_ratio = _as_float(factors.get("volume_ratio"))
        gap_pct = _as_float(factors.get("gap_pct"))
        gap_atr_ratio = _as_float(factors.get("gap_atr_ratio"))
        if gap_pct is not None and gap_pct <= -2.0:
            if volume_ratio is None:
                return self._warn("갭다운 거래량 확인 불가 — 신호 신뢰도 낮음", details)
            if volume_ratio < cfg.min_volume_ratio_for_gapdown:
                return self._block(
                    f"갭다운 확인 거래량 부족: {volume_ratio:.2f}x "
                    f"(기준 {cfg.min_volume_ratio_for_gapdown:.2f}x)",
                    details,
                )
            if gap_atr_ratio is not None:
                if gap_atr_ratio >= cfg.gap_atr_block_ratio:
                    return self._block(
                        f"ATR 대비 갭 과다: {gap_atr_ratio:.1f}배 "
                        f"(차단 기준 {cfg.gap_atr_block_ratio:.1f}배). "
                        "단순 과매도보다 정보성 악재 가능성 우선.",
                        details,
                    )
                if gap_atr_ratio >= cfg.gap_atr_warn_ratio:
                    return self._warn(
                        f"ATR 대비 갭 경고: {gap_atr_ratio:.1f}배 "
                        f"(경고 기준 {cfg.gap_atr_warn_ratio:.1f}배)",
                        details,
                    )

        position_52w = _as_float(factors.get("position_52w"))
        if position_52w is not None:
            if position_52w <= cfg.low_52w_position_warn:
                # 갭다운 반전 전략에서는 경고만 (신저가 = 반전 기회)
                return self._warn(
                    f"52주 저점권 매수: 위치 {position_52w:.2f} "
                    f"(주의: 추가 하락 가능, 기준 {cfg.low_52w_position_warn:.2f})",
                    details,
                )
            elif position_52w >= 0.85:
                # 52주 신고가 근처에서 갭다운 매수 = 고점 물량 위험
                return self._warn(
                    f"52주 고점권 갭다운 매수: 위치 {position_52w:.2f} "
                    f"— 고점 매도 물량 지속 위험",
                    details,
                )

        intraday_reversal_pct = _as_float(factors.get("intraday_reversal_pct"))
        if (
            intraday_reversal_pct is not None
            and intraday_reversal_pct <= cfg.intraday_followthrough_warn_pct
        ):
            return self._warn(
                f"장중 추가 하락 진행: 시가 대비 {intraday_reversal_pct:.2f}%",
                details,
            )

        foreign = _as_float(factors.get("foreign_net_buy_krw"))
        institution = _as_float(factors.get("institution_net_buy_krw"))
        if foreign is not None and institution is not None and foreign < 0 and institution < 0:
            return self._warn(
                "외국인/기관 동반 순매도 — 반등 신호 신뢰도 하향",
                details,
            )

        return self._pass("전문 투자 변수 게이트 통과", details)


def _as_float(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None
