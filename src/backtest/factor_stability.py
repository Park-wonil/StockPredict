"""
팩터 안정성(Factor Stability) 분석 — Walk-forward 구간별 IC 일관성.

Walk-forward 검증의 각 구간(윈도우)에서 팩터 IC가 일관되게 나오는지,
또는 특정 구간에서만 과적합된 신호를 보이는지를 정량화한다.

주요 지표:
  - IC Stability Ratio: 양수 IC 윈도우 / 전체 윈도우
  - IC Mean / Std / IR 변동성
  - Hit Rate: |IC| > 임계값을 달성한 윈도우 비율
  - Worst-case IC: 가장 낮은 IC를 보인 윈도우 식별

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 팩터 검증 목적.
  - walk-forward 결과 외부 주입. 내부 데이터 조회 금지.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class WindowICResult:
    """단일 Walk-forward 윈도우의 팩터 IC."""
    window_index: int         # 0-based
    train_ic: float | None    # 학습 구간 IC
    test_ic: float | None     # 검증 구간 IC
    ic_decay: float | None    # test_ic / train_ic — 1에 가까울수록 안정


@dataclass
class FactorStabilityResult:
    """팩터 IC Walk-forward 안정성 전체 결과."""
    factor_name: str
    window_results: list[WindowICResult]
    # 집계 지표
    test_ic_mean: float | None
    test_ic_std: float | None
    test_ic_ir: float | None           # IC IR = mean / std
    ic_positive_rate: float            # 양수 test IC 비율
    ic_hit_rate: float                 # |test IC| > 0.05 비율
    worst_window_idx: int | None       # 가장 낮은 test IC 윈도우
    best_window_idx: int | None        # 가장 높은 test IC 윈도우
    stability_grade: str               # "STABLE" | "MODERATE" | "UNSTABLE"
    usage_note: str = (
        "팩터 안정성 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "Walk-forward 검증 품질 판단 참고용으로만 사용하세요."
    )


# ── 내부 유틸 ─────────────────────────────────────────────────────────────────

def _classify_stability(ir: float | None, positive_rate: float) -> str:
    """IC IR과 양수 비율로 안정성 등급 판정."""
    if ir is None:
        return "UNSTABLE" if positive_rate < 0.5 else "MODERATE"
    if ir > 0.5 and positive_rate >= 0.6:
        return "STABLE"
    if ir > 0.2 or positive_rate >= 0.5:
        return "MODERATE"
    return "UNSTABLE"


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_factor_stability(
    window_train_ics: list[float | None],
    window_test_ics: list[float | None],
    *,
    factor_name: str = "factor",
    ic_hit_threshold: float = 0.05,
) -> FactorStabilityResult:
    """
    Walk-forward 구간별 팩터 IC로 안정성을 분석한다.

    Args:
        window_train_ics: 각 윈도우의 학습 구간 IC (길이 N).
        window_test_ics:  각 윈도우의 검증 구간 IC (길이 N).
        factor_name:      팩터 이름.
        ic_hit_threshold: IC Hit Rate 판정 임계값 (기본 |IC| > 0.05).

    Returns:
        FactorStabilityResult — 팩터 IC 안정성 분석.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: 입력 길이 불일치.
    """
    if len(window_train_ics) != len(window_test_ics):
        raise ValueError(
            f"window_train_ics({len(window_train_ics)}) != "
            f"window_test_ics({len(window_test_ics)}) 길이 불일치"
        )

    n = len(window_train_ics)

    # 윈도우별 결과
    window_results: list[WindowICResult] = []
    for i in range(n):
        tr = window_train_ics[i]
        te = window_test_ics[i]
        decay: float | None = None
        if tr is not None and te is not None and abs(tr) > 1e-9:
            decay = round(te / tr, 4)
        window_results.append(WindowICResult(
            window_index=i,
            train_ic=tr,
            test_ic=te,
            ic_decay=decay,
        ))

    # 유효 test IC 목록
    valid_test = [w.test_ic for w in window_results if w.test_ic is not None]
    n_valid = len(valid_test)

    if n_valid == 0:
        return FactorStabilityResult(
            factor_name=factor_name,
            window_results=window_results,
            test_ic_mean=None,
            test_ic_std=None,
            test_ic_ir=None,
            ic_positive_rate=0.0,
            ic_hit_rate=0.0,
            worst_window_idx=None,
            best_window_idx=None,
            stability_grade="UNSTABLE",
        )

    mean_ic = sum(valid_test) / n_valid
    std_ic = math.sqrt(
        sum((ic - mean_ic) ** 2 for ic in valid_test) / max(n_valid - 1, 1)
    ) if n_valid > 1 else 0.0
    ir = round(mean_ic / std_ic, 4) if std_ic > 1e-9 else None

    positive_rate = sum(1 for ic in valid_test if ic > 0) / n_valid
    hit_rate = sum(1 for ic in valid_test if abs(ic) > ic_hit_threshold) / n_valid

    # 최악 / 최선 윈도우
    worst_idx = min(
        (w.window_index for w in window_results if w.test_ic is not None),
        key=lambda i: window_results[i].test_ic or 0,
        default=None,
    )
    best_idx = max(
        (w.window_index for w in window_results if w.test_ic is not None),
        key=lambda i: window_results[i].test_ic or 0,
        default=None,
    )

    grade = _classify_stability(ir, positive_rate)

    return FactorStabilityResult(
        factor_name=factor_name,
        window_results=window_results,
        test_ic_mean=round(mean_ic, 4),
        test_ic_std=round(std_ic, 4),
        test_ic_ir=ir,
        ic_positive_rate=round(positive_rate, 4),
        ic_hit_rate=round(hit_rate, 4),
        worst_window_idx=worst_idx,
        best_window_idx=best_idx,
        stability_grade=grade,
    )


def generate_factor_stability_report(result: FactorStabilityResult) -> str:
    """FactorStabilityResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    grade_icon = {"STABLE": "✅", "MODERATE": "🟡", "UNSTABLE": "❌"}
    icon = grade_icon.get(result.stability_grade, "⚪")

    L += [
        f"### 팩터 안정성: {result.factor_name}",
        "",
        f"- **안정성 등급**: {icon} {result.stability_grade}",
    ]

    if result.test_ic_mean is not None:
        L.append(f"- **검증 IC 평균**: {result.test_ic_mean:+.4f}")
    if result.test_ic_std is not None:
        L.append(f"- **검증 IC 표준편차**: {result.test_ic_std:.4f}")
    if result.test_ic_ir is not None:
        L.append(f"- **IC 정보비율(IR)**: {result.test_ic_ir:+.4f}")
    L.append(f"- **IC 양수 비율**: {result.ic_positive_rate:.0%}")
    L.append(f"- **IC Hit Rate** (|IC|>0.05): {result.ic_hit_rate:.0%}")
    if result.worst_window_idx is not None:
        worst = result.window_results[result.worst_window_idx]
        L.append(f"- **최악 윈도우**: #{result.worst_window_idx} (test IC={worst.test_ic:+.4f})" if worst.test_ic is not None else f"- **최악 윈도우**: #{result.worst_window_idx}")
    L.append("")

    if result.window_results:
        L += [
            "| 윈도우 | 학습 IC | 검증 IC | IC 감쇠비 |",
            "|--------|---------|---------|----------|",
        ]
        for w in result.window_results:
            tr_s = f"{w.train_ic:+.4f}" if w.train_ic is not None else "N/A"
            te_s = f"{w.test_ic:+.4f}" if w.test_ic is not None else "N/A"
            dc_s = f"{w.ic_decay:.3f}" if w.ic_decay is not None else "N/A"
            L.append(f"| #{w.window_index} | {tr_s} | {te_s} | {dc_s} |")
        L.append("")

    _grade_advice = {
        "STABLE": (
            "모든 Walk-forward 윈도우에서 IC가 일관되게 양수. "
            "팩터 신호의 시장 보편성이 높으며 실전 적용 가능성이 높다."
        ),
        "MODERATE": (
            "IC가 일부 윈도우에서 음수 또는 0에 가까움. "
            "시장 국면 필터를 추가해 특정 환경에서의 적용을 선별할 것을 검토하라."
        ),
        "UNSTABLE": (
            "IC 방향이 윈도우마다 뒤집히거나 불규칙함. "
            "이 팩터의 실전 적용은 과적합 위험이 매우 높다. "
            "팩터 재설계 또는 폐기를 강하게 권장한다."
        ),
    }
    advice = _grade_advice.get(result.stability_grade, "")
    if advice:
        L += [f"> 💡 **해석**: {advice}", ""]

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
