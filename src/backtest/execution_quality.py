"""
체결 품질(Execution Quality) 분석.

백테스트 가정 체결가(이론가)와 실제 체결가의 괴리를 측정해
슬리피지 및 시장충격을 정량화한다.

주요 지표:
  - VWAP 슬리피지: 체결가 vs 당일 VWAP 비교
  - Implementation Shortfall (IS): 투자 결정 시점 대비 체결 비용
  - 시장충격 추정: 주문 전후 가격 변화
  - 체결 효율성: 실제 체결 비용 / 이론 비용 비율

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 품질 검증 목적.
  - VWAP, 시가 등 가격 데이터는 외부 주입. 내부에서 데이터 조회 금지.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class TradeExecutionMetrics:
    """단일 거래의 체결 품질 지표."""
    ticker: str
    side: str                       # "BUY" | "SELL"
    executed_price: float           # 실제(백테스트 가정) 체결가
    reference_price: float          # 기준가 (VWAP or 결정 시점 가격)
    slippage_bps: float             # 슬리피지 (bps, 양수 = 불리한 방향)
    is_bps: float                   # Implementation Shortfall (bps)
    quantity: int
    notional_krw: float


@dataclass
class ExecutionQualityReport:
    """체결 품질 분석 전체 결과."""
    total_trades: int
    avg_buy_slippage_bps: float    # 매수 평균 슬리피지 (bps)
    avg_sell_slippage_bps: float   # 매도 평균 슬리피지 (bps)
    avg_is_bps: float              # 평균 IS (bps)
    total_slippage_cost_krw: float # 슬리피지 총 비용 (원)
    slippage_cost_rate_pct: float  # 총 거래규모 대비 슬리피지 비용률 (%)
    trade_metrics: list[TradeExecutionMetrics]
    quality_grade: str             # "A" | "B" | "C" | "D"
    usage_note: str = (
        "체결 품질 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "전략 검증 및 실행 비용 추정 참고용으로만 사용하세요."
    )


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_slippage_bps(
    executed_price: float,
    reference_price: float,
    side: str,
) -> float:
    """
    슬리피지를 bps(basis points) 단위로 계산한다.

    매수 슬리피지: 체결가 > 기준가 → 불리 (양수)
    매도 슬리피지: 체결가 < 기준가 → 불리 (양수)

    Returns:
        슬리피지 bps (양수 = 불리).
    """
    if reference_price <= 0:
        return 0.0
    diff_pct = (executed_price - reference_price) / reference_price
    if side.upper() == "SELL":
        diff_pct = -diff_pct  # 매도는 낮을수록 불리
    return round(diff_pct * 10_000, 4)


def compute_execution_quality(
    executed_entries: list[dict[str, Any]],
    executed_exits: list[dict[str, Any]],
) -> ExecutionQualityReport:
    """
    거래 목록의 체결 품질을 분석한다.

    Args:
        executed_entries: 매수 체결 정보 목록. 각 dict:
            {
                "ticker": str,
                "executed_price": float,   # 실제 체결가
                "vwap": float,             # 당일 VWAP (또는 개장가)
                "decision_price": float,   # 투자 결정 시점 가격 (IS 기준)
                "quantity": int,
            }
        executed_exits: 매도 체결 정보 목록. 동일 구조.

    Returns:
        ExecutionQualityReport — 체결 품질 분석.
        자동매수 실행에 연결하지 말 것.
    """
    all_metrics: list[TradeExecutionMetrics] = []
    total_notional = 0.0

    for entry in executed_entries:
        ticker = entry.get("ticker", "UNKNOWN")
        exec_p = float(entry.get("executed_price", 0))
        vwap = float(entry.get("vwap", exec_p))
        decision_p = float(entry.get("decision_price", exec_p))
        qty = int(entry.get("quantity", 0))
        notional = exec_p * qty

        slip_bps = compute_slippage_bps(exec_p, vwap, "BUY")
        is_bps = compute_slippage_bps(exec_p, decision_p, "BUY")

        all_metrics.append(TradeExecutionMetrics(
            ticker=ticker, side="BUY",
            executed_price=exec_p, reference_price=vwap,
            slippage_bps=slip_bps, is_bps=is_bps,
            quantity=qty, notional_krw=notional,
        ))
        total_notional += notional

    for ex in executed_exits:
        ticker = ex.get("ticker", "UNKNOWN")
        exec_p = float(ex.get("executed_price", 0))
        vwap = float(ex.get("vwap", exec_p))
        decision_p = float(ex.get("decision_price", exec_p))
        qty = int(ex.get("quantity", 0))
        notional = exec_p * qty

        slip_bps = compute_slippage_bps(exec_p, vwap, "SELL")
        is_bps = compute_slippage_bps(exec_p, decision_p, "SELL")

        all_metrics.append(TradeExecutionMetrics(
            ticker=ticker, side="SELL",
            executed_price=exec_p, reference_price=vwap,
            slippage_bps=slip_bps, is_bps=is_bps,
            quantity=qty, notional_krw=notional,
        ))
        total_notional += notional

    buy_metrics = [m for m in all_metrics if m.side == "BUY"]
    sell_metrics = [m for m in all_metrics if m.side == "SELL"]

    avg_buy_slip = (
        sum(m.slippage_bps for m in buy_metrics) / len(buy_metrics)
        if buy_metrics else 0.0
    )
    avg_sell_slip = (
        sum(m.slippage_bps for m in sell_metrics) / len(sell_metrics)
        if sell_metrics else 0.0
    )
    avg_is = (
        sum(m.is_bps for m in all_metrics) / len(all_metrics)
        if all_metrics else 0.0
    )

    # 슬리피지 총 비용: notional × slippage_bps / 10000
    total_slip_cost = sum(
        abs(m.notional_krw * m.slippage_bps / 10_000)
        for m in all_metrics
    )
    slip_rate = total_slip_cost / total_notional * 100 if total_notional > 0 else 0.0

    # 품질 등급: 왕복 슬리피지 기준
    total_bps = avg_buy_slip + avg_sell_slip
    if total_bps < 5:
        grade = "A"
    elif total_bps < 15:
        grade = "B"
    elif total_bps < 30:
        grade = "C"
    else:
        grade = "D"

    return ExecutionQualityReport(
        total_trades=len(all_metrics),
        avg_buy_slippage_bps=round(avg_buy_slip, 4),
        avg_sell_slippage_bps=round(avg_sell_slip, 4),
        avg_is_bps=round(avg_is, 4),
        total_slippage_cost_krw=round(total_slip_cost, 0),
        slippage_cost_rate_pct=round(slip_rate, 4),
        trade_metrics=all_metrics,
        quality_grade=grade,
    )


def generate_execution_quality_report(result: ExecutionQualityReport) -> str:
    """ExecutionQualityReport 를 Markdown 문자열로 반환."""
    L: list[str] = []
    grade_labels = {"A": "✅ 우수", "B": "🟡 양호", "C": "⚠️ 주의", "D": "❌ 미흡"}

    L += [
        "## 체결 품질(Execution Quality) 분석",
        "",
        f"- **총 체결 건수**: {result.total_trades}건",
        f"- **체결 품질 등급**: {grade_labels.get(result.quality_grade, result.quality_grade)}",
        f"- **매수 평균 슬리피지**: {result.avg_buy_slippage_bps:+.2f} bps",
        f"- **매도 평균 슬리피지**: {result.avg_sell_slippage_bps:+.2f} bps",
        f"- **평균 Implementation Shortfall**: {result.avg_is_bps:+.2f} bps",
        f"- **슬리피지 총 비용**: {result.total_slippage_cost_krw:,.0f}원",
        f"- **슬리피지 비용률**: {result.slippage_cost_rate_pct:.4f}%",
        "",
    ]

    if result.total_trades > 0:
        L += [
            "### 거래별 체결 상세",
            "",
            "| 종목 | 구분 | 체결가 | 기준가(VWAP) | 슬리피지(bps) | IS(bps) | 수량 |",
            "|------|------|--------|-------------|-------------|---------|------|",
        ]
        for m in result.trade_metrics[:20]:  # 최대 20건 표시
            L.append(
                f"| {m.ticker} | {m.side} | {m.executed_price:,.0f} "
                f"| {m.reference_price:,.0f} | {m.slippage_bps:+.2f} "
                f"| {m.is_bps:+.2f} | {m.quantity:,} |"
            )
        if len(result.trade_metrics) > 20:
            L.append(f"| ... (총 {len(result.trade_metrics)}건) | | | | | | |")
        L.append("")

    L += [
        "### 슬리피지 해석 기준",
        "",
        "- **< 5 bps**: A등급 — 체결 품질 우수, 시장충격 미미",
        "- **5~15 bps**: B등급 — 양호, 유동성 위험 낮음",
        "- **15~30 bps**: C등급 — 주의 요망, 거래비용 모델 재검토",
        "- **> 30 bps**: D등급 — 미흡, 분할 주문 또는 유동성 필터 도입 필요",
        "",
        f"> ⚠️ {result.usage_note}",
        "",
    ]

    return "\n".join(L)
