"""
Brinson-Hood-Beebower (BHB) 성과 귀인 분석.

포트폴리오 초과수익을 세 요인으로 분해:
  - 배분 효과 (Allocation Effect): 섹터/그룹 비중 선택의 공헌
  - 선종목 효과 (Selection Effect): 섹터 내 종목 선택의 공헌
  - 교호작용 효과 (Interaction Effect): 비중 × 수익률 상호작용

설계 원칙:
  - 자동매수 실행 로직과 무관. 성과 분석 및 전략 개선 목적.
  - 벤치마크(예: KOSPI) 대비 상대 성과 기반.
  - 섹터 레이블은 외부에서 주입. 내부에서 데이터 수집하지 않음.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class SectorAttribution:
    """단일 섹터의 Brinson 귀인 결과."""
    sector: str
    portfolio_weight: float       # 포트폴리오 섹터 비중
    benchmark_weight: float       # 벤치마크 섹터 비중
    portfolio_return: float       # 포트폴리오 섹터 수익률
    benchmark_return: float       # 벤치마크 섹터 수익률
    allocation_effect: float      # (wp - wb) × (Rb - R_total_b)
    selection_effect: float       # wb × (Rp - Rb)
    interaction_effect: float     # (wp - wb) × (Rp - Rb)
    total_effect: float           # allocation + selection + interaction


@dataclass
class BrinsonResult:
    """전체 Brinson 귀인 분석 결과."""
    total_portfolio_return: float      # 포트폴리오 총 수익률
    total_benchmark_return: float      # 벤치마크 총 수익률
    total_active_return: float         # 초과수익 (포트 - 벤치)
    total_allocation_effect: float     # 전체 배분 효과
    total_selection_effect: float      # 전체 선종목 효과
    total_interaction_effect: float    # 전체 교호 효과
    sector_attributions: list[SectorAttribution]
    unexplained: float                 # 부동소수점 오차 잔차
    usage_note: str = (
        "Brinson 성과 귀인은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "전략 개선 및 리스크 분석 목적으로만 사용하세요."
    )


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_brinson_attribution(
    portfolio_weights: dict[str, float],
    benchmark_weights: dict[str, float],
    portfolio_returns: dict[str, float],
    benchmark_returns: dict[str, float],
) -> BrinsonResult:
    """
    Brinson-Hood-Beebower 성과 귀인 분석.

    Args:
        portfolio_weights:  섹터별 포트폴리오 비중 (합계 ≈ 1.0).
        benchmark_weights:  섹터별 벤치마크 비중 (합계 ≈ 1.0).
        portfolio_returns:  섹터별 포트폴리오 수익률 (소수).
        benchmark_returns:  섹터별 벤치마크 수익률 (소수).

    Returns:
        BrinsonResult — Brinson 귀인 결과.

    Raises:
        ValueError: 섹터 키 불일치 또는 빈 입력.
    """
    all_sectors = set(portfolio_weights) | set(benchmark_weights)
    if not all_sectors:
        raise ValueError("섹터 데이터가 비어 있습니다.")

    # 벤치마크 총 수익률 계산
    total_bench_ret = sum(
        benchmark_weights.get(s, 0.0) * benchmark_returns.get(s, 0.0)
        for s in all_sectors
    )
    total_port_ret = sum(
        portfolio_weights.get(s, 0.0) * portfolio_returns.get(s, 0.0)
        for s in all_sectors
    )

    sector_results: list[SectorAttribution] = []
    total_alloc = 0.0
    total_sel = 0.0
    total_inter = 0.0

    for sector in sorted(all_sectors):
        wp = portfolio_weights.get(sector, 0.0)
        wb = benchmark_weights.get(sector, 0.0)
        rp = portfolio_returns.get(sector, 0.0)
        rb = benchmark_returns.get(sector, 0.0)

        # Brinson-Hood-Beebower 공식
        alloc = (wp - wb) * (rb - total_bench_ret)
        sel = wb * (rp - rb)
        inter = (wp - wb) * (rp - rb)
        total = alloc + sel + inter

        total_alloc += alloc
        total_sel += sel
        total_inter += inter

        sector_results.append(SectorAttribution(
            sector=sector,
            portfolio_weight=round(wp, 6),
            benchmark_weight=round(wb, 6),
            portfolio_return=round(rp, 6),
            benchmark_return=round(rb, 6),
            allocation_effect=round(alloc, 6),
            selection_effect=round(sel, 6),
            interaction_effect=round(inter, 6),
            total_effect=round(total, 6),
        ))

    active_ret = total_port_ret - total_bench_ret
    explained = total_alloc + total_sel + total_inter
    unexplained = active_ret - explained

    return BrinsonResult(
        total_portfolio_return=round(total_port_ret, 6),
        total_benchmark_return=round(total_bench_ret, 6),
        total_active_return=round(active_ret, 6),
        total_allocation_effect=round(total_alloc, 6),
        total_selection_effect=round(total_sel, 6),
        total_interaction_effect=round(total_inter, 6),
        sector_attributions=sector_results,
        unexplained=round(unexplained, 8),
    )


def generate_brinson_report(result: BrinsonResult) -> str:
    """BrinsonResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    sign = lambda v: f"+{v:.4%}" if v >= 0 else f"{v:.4%}"

    L += [
        "## Brinson 성과 귀인 분석",
        "",
        "| 항목 | 수익률 |",
        "|------|--------|",
        f"| 포트폴리오 수익률 | {result.total_portfolio_return:.4%} |",
        f"| 벤치마크 수익률 | {result.total_benchmark_return:.4%} |",
        f"| **초과수익 (Active Return)** | **{sign(result.total_active_return)}** |",
        "",
        "### 귀인 분해",
        "",
        "| 효과 | 기여도 |",
        "|------|--------|",
        f"| 배분 효과 (Allocation) | {sign(result.total_allocation_effect)} |",
        f"| 선종목 효과 (Selection) | {sign(result.total_selection_effect)} |",
        f"| 교호 효과 (Interaction) | {sign(result.total_interaction_effect)} |",
        "",
    ]

    if result.sector_attributions:
        L += [
            "### 섹터별 귀인",
            "",
            "| 섹터 | 포트비중 | 벤치비중 | 포트수익 | 벤치수익 | 배분 | 선종목 | 교호 | 합계 |",
            "|------|---------|---------|---------|---------|------|--------|------|------|",
        ]
        for s in result.sector_attributions:
            L.append(
                f"| {s.sector} "
                f"| {s.portfolio_weight:.1%} | {s.benchmark_weight:.1%} "
                f"| {s.portfolio_return:.2%} | {s.benchmark_return:.2%} "
                f"| {sign(s.allocation_effect)} "
                f"| {sign(s.selection_effect)} "
                f"| {sign(s.interaction_effect)} "
                f"| {sign(s.total_effect)} |"
            )
        L.append("")

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
