"""
전략 엔진.

역할:
  1. 시장 레짐 감지 (BULL / BEAR / SIDEWAYS)
  2. 레짐에 따라 전략 파라미터 조정
  3. 후보 종목에 신호 생성
  4. AI 신호(optional)와 결합해 최종 판단

레짐별 파라미터 조정:
  BULL     : 기본 파라미터 유지
  SIDEWAYS : 갭 임계값 강화(-3%), RSI 강화(≤25), 익절 +4%
  BEAR     : 신규 매수 차단 (allowed=False)
"""
from __future__ import annotations

from datetime import date
from typing import List, Optional

from src.core.logger import get_logger
from src.trading.models import MarketRegime, RegimeType, StrategySignal
from src.trading.regime import detect_regime

_log = get_logger("trading.engine")


class StrategyEngine:
    """
    레짐 인식 전략 엔진.

    screener가 넘긴 후보 종목 리스트를 받아 레짐 필터 + 신호 생성 후
    StrategySignal 목록을 반환한다.
    """

    # 레짐별 파라미터 오버라이드
    _REGIME_PARAMS: dict[str, dict] = {
        "BULL": {
            "gap_threshold_pct": -2.0,
            "rsi_threshold": 30.0,
            "take_profit_pct": 3.0,
            "stop_loss_pct": 2.0,
        },
        "SIDEWAYS": {
            "gap_threshold_pct": -3.0,
            "rsi_threshold": 25.0,
            "take_profit_pct": 4.0,
            "stop_loss_pct": 2.0,
        },
        "BEAR": {
            "gap_threshold_pct": -4.0,
            "rsi_threshold": 20.0,
            "take_profit_pct": 2.0,
            "stop_loss_pct": 1.5,
        },
        "UNKNOWN": {
            "gap_threshold_pct": -2.5,
            "rsi_threshold": 28.0,
            "take_profit_pct": 3.0,
            "stop_loss_pct": 2.0,
        },
    }

    def __init__(self, as_of: Optional[date] = None) -> None:
        self.as_of = as_of or date.today()
        self.regime: Optional[MarketRegime] = None

    def refresh_regime(self) -> MarketRegime:
        self.regime = detect_regime(self.as_of)
        return self.regime

    def generate_signals(
        self,
        candidates: List[dict],
        *,
        rsi_map: Optional[dict[str, float]] = None,
    ) -> List[StrategySignal]:
        """
        후보 종목 리스트에서 StrategySignal 목록 생성.

        candidates: [{"ticker", "name", "prev_close", "open", "gap_pct"}, ...]
        rsi_map:    {ticker: rsi_value} — 없으면 신호 신뢰도 낮음으로 처리
        """
        if self.regime is None:
            self.refresh_regime()

        regime = self.regime  # type: ignore[assignment]
        params = self._REGIME_PARAMS[regime.regime]
        signals: List[StrategySignal] = []

        if regime.regime == "BEAR":
            _log.warning(
                "BEAR 레짐 — 신규 매수 신호 생성 제한 | %s", regime.note
            )

        for c in candidates:
            ticker = c["ticker"]
            gap_pct = c["gap_pct"]
            entry = float(c["open"])
            rsi = (rsi_map or {}).get(ticker)

            # 레짐별 갭 기준 재확인
            if gap_pct > params["gap_threshold_pct"]:
                continue

            # RSI 필터
            if rsi is not None and rsi > params["rsi_threshold"]:
                continue

            signal_type, confidence, notes = self._classify(
                gap_pct, rsi, regime.regime, params
            )

            tp = entry * (1 + params["take_profit_pct"] / 100)
            sl = entry * (1 - params["stop_loss_pct"] / 100)

            signals.append(StrategySignal(
                ticker=ticker,
                signal=signal_type,
                strategy_name=f"gapdown_rsi_{regime.regime.lower()}",
                confidence=confidence,
                entry_price=entry,
                take_profit_price=round(tp, 0),
                stop_loss_price=round(sl, 0),
                regime=regime.regime,
                indicators={
                    "gap_pct": gap_pct,
                    "rsi": rsi,
                    "gap_threshold": params["gap_threshold_pct"],
                    "rsi_threshold": params["rsi_threshold"],
                },
                notes=notes,
            ))

        signals.sort(key=lambda s: (s.confidence, -s.indicators["gap_pct"]), reverse=True)
        _log.info(
            "신호 생성 완료 | 레짐=%s | 후보=%d → 신호=%d",
            regime.regime, len(candidates), len(signals),
        )
        return signals

    def _classify(
        self,
        gap_pct: float,
        rsi: Optional[float],
        regime: RegimeType,
        params: dict,
    ) -> tuple[str, float, List[str]]:
        notes: List[str] = []
        confidence = 50.0

        # 갭 강도 → 신뢰도 기여
        if gap_pct <= -4.0:
            confidence += 20
            notes.append(f"강한 갭다운 {gap_pct:.1f}%")
        elif gap_pct <= -3.0:
            confidence += 10
            notes.append(f"갭다운 {gap_pct:.1f}%")

        # RSI → 신뢰도 기여
        if rsi is not None:
            if rsi <= 20:
                confidence += 25
                notes.append(f"RSI 과매도 {rsi:.1f}")
            elif rsi <= 25:
                confidence += 15
                notes.append(f"RSI 약 과매도 {rsi:.1f}")
            elif rsi <= params["rsi_threshold"]:
                confidence += 5
                notes.append(f"RSI {rsi:.1f}")
        else:
            confidence -= 10
            notes.append("RSI 데이터 없음 — 신뢰도 감소")

        # 레짐 보정
        if regime == "BULL":
            confidence += 5
            notes.append("BULL 레짐 — 상승 추세")
        elif regime == "SIDEWAYS":
            notes.append("SIDEWAYS — 보수적 파라미터 적용")
        elif regime == "BEAR":
            confidence -= 20
            notes.append("BEAR 레짐 — 매수 위험 경고")
        elif regime == "UNKNOWN":
            confidence -= 5

        confidence = max(0.0, min(100.0, confidence))

        if regime == "BEAR" and confidence < 40:
            return "NO_SIGNAL", confidence, notes

        return "BUY", confidence, notes

    def compute_indicator_boost(
        self,
        ind: dict,
        regime: RegimeType,
    ) -> float:
        """MACD / Bollinger / StochRSI / Volume 기반 신뢰도 부스트 계산 (0-45 pts).

        generate_signals() 이후 per-candidate 단계에서 sig.confidence에 가산한다.
        점수 체계:
          MACD     : 불리시 크로스 +12 | 히스토그램 상승 +6
          Bollinger: 하단 이탈 +12 | pct_b ≤ 0.20 +8 | ≤ 0.30 +4
          StochRSI : k ≤ 20 +8 | 불리시 크로스 +4
          Volume   : 거래량 2배↑ +7 | 1.5배↑ +4 | 1.2배↑ +2
        """
        boost = 0.0

        # ── MACD ──────────────────────────────────────────────────────────
        macd = ind.get("macd") or {}
        if macd.get("bullish_cross"):
            boost += 12
        elif macd.get("histogram_rising"):
            boost += 6

        # ── Bollinger Bands ───────────────────────────────────────────────
        bb = ind.get("bb") or {}
        pct_b = bb.get("pct_b")
        if bb.get("below_lower"):
            boost += 12
        elif pct_b is not None:
            if pct_b <= 0.10:
                boost += 8
            elif pct_b <= 0.20:
                boost += 6
            elif pct_b <= 0.30:
                boost += 4

        # ── Stochastic RSI ────────────────────────────────────────────────
        stoch = ind.get("stoch_rsi") or {}
        k = stoch.get("k")
        if k is not None and k <= 20:
            boost += 8
        if stoch.get("bullish_cross"):
            boost += 4

        # ── Volume ────────────────────────────────────────────────────────
        vol = ind.get("volume") or {}
        ratio = vol.get("ratio_vs_avg") or 0.0
        if ratio >= 2.0:
            boost += 7
        elif ratio >= 1.5:
            boost += 4
        elif ratio >= 1.2:
            boost += 2

        # ── VWRSI 이중 과매도 확인 (거래량 가중 RSI) ─────────────────────
        vwrsi = ind.get("vwrsi") or {}
        if vwrsi.get("confirms_rsi"):
            boost += 5  # RSI 과매도를 VWRSI가 이중 확인 → 반전 신뢰↑

        # ── CMF 축적 신호 (스마트머니 매수) ──────────────────────────────
        cmf = ind.get("cmf") or {}
        if cmf.get("accumulating"):
            boost += 5  # 갭다운 중 매수압력 → 조기 반전 가능성↑
        elif cmf.get("distributing"):
            boost -= 3  # 매도압력 지속 → 신뢰 하향

        # ── BEAR 레짐에서는 부스트 50% 감쇄 (과도한 신뢰 방지) ─────────────
        if regime == "BEAR":
            boost *= 0.5

        return max(0.0, boost)
