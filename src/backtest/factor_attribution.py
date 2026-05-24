"""
팩터 성과 귀인(Factor Attribution) 분석.

백테스트 거래 결과를 팩터별로 분해해 실제 수익 기여도를 정량화한다.
자동매수 실행 로직과 무관하며, 리포트/검증 목적으로만 사용한다.

설계 원칙:
  - 결측값: "unknown/missing" 버킷으로 처리하고 계속 진행
  - 소표본 (< 5건): 신뢰도 LOW 표시, 결과 폐기 금지
  - 미래 데이터 누수: factor_name 패턴 경고 + timestamp 검증
  - 자동매수 연결 금지: usage_note 및 docstring 명시

미래 데이터 누수(Look-ahead Bias) 주의:
  trade_factors 의 팩터 값은 반드시 각 거래의 entry_date 이전
  정보만을 바탕으로 계산해야 한다. 진입 이후 데이터(다음날 수익,
  향후 실적 발표 등)를 포함하면 IC가 과장되며 실전과 괴리가 생긴다.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from src.backtest.models import Trade

# ── 상수 ──────────────────────────────────────────────────────────────────────

MIN_TRADES_HIGH: int = 15   # HIGH 신뢰도 최소 거래 수
MIN_TRADES_MED: int = 5     # MEDIUM 신뢰도 최소 거래 수

# 미래 데이터 누수 의심 패턴 (factor_name 에서 탐색)
_LEAKAGE_PATTERNS: tuple[str, ...] = (
    "next", "future", "forward", "ahead", "t+1", "tomorrow",
    "후행", "다음", "미래", "선행지표_미래",
)


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class FactorBucket:
    """단일 팩터의 하나의 버킷(분위수 또는 카테고리) 성과."""
    factor_name: str
    bucket: str               # "Q1 (하위)".."Q4 (상위)" / 카테고리 이름 / "unknown/missing"
    quantile: int | None      # 1-N (수치형), None (카테고리/결측)
    trade_count: int
    win_rate: float           # 0.0 ~ 1.0
    avg_return_pct: float
    median_return_pct: float
    profit_factor: float      # Σ|gain| / Σ|loss|, float('inf') = 손실 없음
    worst_return_pct: float
    best_return_pct: float
    contribution_score: float # avg_return_pct × (bucket_weight), 음수 = 손실 기여
    confidence: str           # "HIGH" | "MEDIUM" | "LOW"


@dataclass
class FactorAttribution:
    """단일 팩터의 전체 귀인 결과."""
    factor_name: str
    factor_type: str                  # "numeric" | "categorical"
    buckets: list[FactorBucket]
    ic: float | None                  # 수치형: Pearson corr(factor, return)
    ic_pvalue_approx: float | None    # 근사 p-value
    monotonicity: float | None        # 수치형: Spearman(분위순서, avg_return)
    top_bucket: str | None            # 최고 avg_return 버킷
    bottom_bucket: str | None         # 최저 avg_return 버킷
    data_leakage_warning: str | None  # 누수 의심 경고 문구


@dataclass
class AttributionReport:
    """팩터 귀인 분석 전체 결과."""
    generated_at: str
    total_trades: int
    total_return_pct: float
    win_rate_overall: float
    factor_attributions: list[FactorAttribution]
    leakage_warnings: list[str]
    usage_note: str = (
        "이 귀인 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "백테스트 검증 및 전략 개선 참고용으로만 사용하세요."
    )


# ── 내부 수학 유틸 ────────────────────────────────────────────────────────────

def _confidence(n: int) -> str:
    if n >= MIN_TRADES_HIGH:
        return "HIGH"
    if n >= MIN_TRADES_MED:
        return "MEDIUM"
    return "LOW"


def _profit_factor_calc(returns: list[float]) -> float:
    """Σ|양수 수익| / Σ|음수 손실|. 손실 0 → inf."""
    gains = sum(r for r in returns if r > 0)
    losses = sum(abs(r) for r in returns if r < 0)
    if losses == 0.0:
        return float("inf") if gains > 0 else 1.0
    return gains / losses


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    try:
        mx, my = sum(xs) / n, sum(ys) / n
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
        sy = math.sqrt(sum((y - my) ** 2 for y in ys))
        if sx < 1e-12 or sy < 1e-12:
            return None
        return cov / (sx * sy)
    except Exception:
        return None


def _spearman(x_vals: list[float], y_vals: list[float]) -> float | None:
    """Spearman 순위 상관계수. x_vals, y_vals 모두 raw 값으로 입력 → 내부에서 순위화."""
    n = len(x_vals)
    if n < 2:
        return None
    try:
        def _rank(v: list[float]) -> list[float]:
            order = sorted(range(n), key=lambda i: v[i])
            r = [0.0] * n
            for rank, idx in enumerate(order, 1):
                r[idx] = float(rank)
            return r

        rx = _rank(x_vals)
        ry = _rank(y_vals)
        d_sq = sum((a - b) ** 2 for a, b in zip(rx, ry))
        denom = n * (n * n - 1)
        return 1.0 - 6.0 * d_sq / denom if denom else None
    except Exception:
        return None


def _normal_cdf(z: float) -> float:
    """Abramowitz & Stegun 근사."""
    p, a = 0.3275911, [0.0, 0.254829592, -0.284496736, 1.421413741, -1.453152027, 1.061405429]
    sign = 1 if z >= 0 else -1
    z = abs(z)
    t = 1.0 / (1.0 + p * z)
    poly = t * (a[1] + t * (a[2] + t * (a[3] + t * (a[4] + t * a[5]))))
    return 0.5 * (1.0 + sign * (1.0 - poly * math.exp(-z * z)))


def _t_pvalue(corr: float, n: int) -> float | None:
    if n < 4 or corr is None:
        return None
    try:
        denom = math.sqrt(max(1.0 - corr ** 2, 1e-12))
        t = corr * math.sqrt(n - 2) / denom
        return 2.0 * (1.0 - _normal_cdf(abs(t)))
    except Exception:
        return None


# ── 팩터 분류 ─────────────────────────────────────────────────────────────────

def _is_numeric_factor(values: list[Any]) -> bool:
    """None 제외 값 중 90% 이상 수치형이면 numeric으로 판정."""
    non_null = [v for v in values if v is not None and v != ""]
    if not non_null:
        return False
    return sum(1 for v in non_null if isinstance(v, (int, float))) / len(non_null) >= 0.9


def _leakage_check(factor_name: str) -> str | None:
    """팩터 이름에 미래 데이터 누수 의심 패턴이 있으면 경고 문구 반환."""
    low = factor_name.lower()
    for pat in _LEAKAGE_PATTERNS:
        if pat in low:
            return (
                f"팩터 '{factor_name}'에 미래 데이터 누수 의심 패턴 포함 ('{pat}'). "
                "거래 진입(entry_date) 이전 데이터만 사용했는지 확인 필요."
            )
    return None


# ── 버킷 계산 ─────────────────────────────────────────────────────────────────

_QUANTILE_LABELS: dict[int, dict[int, str]] = {
    4: {1: "Q1 (하위)", 2: "Q2", 3: "Q3", 4: "Q4 (상위)"},
    3: {1: "T1 (하위)", 2: "T2", 3: "T3 (상위)"},
    2: {1: "Low", 2: "High"},
}


def _quantile_label(q: int, n: int) -> str:
    return _QUANTILE_LABELS.get(n, {}).get(q, f"Q{q}")


def _make_bucket(
    factor_name: str,
    bucket_label: str,
    quantile: int | None,
    rets: list[float],
    total_trades: int,
) -> FactorBucket:
    """FactorBucket 생성 헬퍼."""
    if not rets:
        return FactorBucket(
            factor_name=factor_name, bucket=bucket_label, quantile=quantile,
            trade_count=0, win_rate=0.0, avg_return_pct=0.0, median_return_pct=0.0,
            profit_factor=1.0, worst_return_pct=0.0, best_return_pct=0.0,
            contribution_score=0.0, confidence="LOW",
        )
    n = len(rets)
    win_rate = sum(1 for r in rets if r > 0) / n
    avg_r = sum(rets) / n
    med_r = statistics.median(rets)
    pf = _profit_factor_calc(rets)
    # 포트폴리오 총수익 기여도 = 해당 버킷 평균수익 × 버킷 비중
    # 손실 버킷은 avg_r < 0 → contribution 음수
    contrib = avg_r * n / max(total_trades, 1)
    return FactorBucket(
        factor_name=factor_name,
        bucket=bucket_label,
        quantile=quantile,
        trade_count=n,
        win_rate=round(win_rate, 4),
        avg_return_pct=round(avg_r, 4),
        median_return_pct=round(med_r, 4),
        profit_factor=round(pf, 4) if math.isfinite(pf) else pf,
        worst_return_pct=round(min(rets), 4),
        best_return_pct=round(max(rets), 4),
        contribution_score=round(contrib, 6),
        confidence=_confidence(n),
    )


def _buckets_numeric(
    factor_name: str,
    values: list[float | None],
    returns: list[float],
    n_quantiles: int,
    total_trades: int,
) -> list[FactorBucket]:
    """수치형 팩터를 분위수로 나눠 FactorBucket 리스트를 반환."""
    # 유효값 / 결측값 분리
    valid: list[tuple[float, float]] = []
    missing_rets: list[float] = []
    for v, r in zip(values, returns):
        if v is None:
            missing_rets.append(r)
        else:
            valid.append((v, r))

    buckets: list[FactorBucket] = []

    if valid:
        sorted_vals = sorted(set(v for v, _ in valid))
        # 구간 경계 계산 (중복 값 처리)
        thresholds: list[float] = []
        for i in range(1, n_quantiles):
            idx = max(0, min(int(len(sorted_vals) * i / n_quantiles), len(sorted_vals) - 1))
            t = sorted_vals[idx]
            if not thresholds or t != thresholds[-1]:
                thresholds.append(t)

        # 버킷 배정
        actual_q = len(thresholds) + 1  # 실제 분위수 개수
        bucket_map: dict[int, list[float]] = {i: [] for i in range(1, actual_q + 1)}
        for v, r in valid:
            q = 1
            for t in thresholds:
                if v > t:
                    q += 1
            q = min(q, actual_q)
            bucket_map[q].append(r)

        for q in range(1, actual_q + 1):
            rets = bucket_map[q]
            if not rets:
                continue
            label = _quantile_label(q, n_quantiles) if q <= n_quantiles else f"Q{q}"
            buckets.append(_make_bucket(factor_name, label, q, rets, total_trades))

    if missing_rets:
        buckets.append(_make_bucket(factor_name, "unknown/missing", None, missing_rets, total_trades))

    return buckets


def _buckets_categorical(
    factor_name: str,
    values: list[str | None],
    returns: list[float],
    total_trades: int,
) -> list[FactorBucket]:
    """카테고리형 팩터를 카테고리별로 분류해 FactorBucket 리스트를 반환."""
    bucket_map: dict[str, list[float]] = {}
    for v, r in zip(values, returns):
        key = str(v).strip() if v is not None and str(v).strip() != "" else "unknown/missing"
        bucket_map.setdefault(key, []).append(r)

    return [
        _make_bucket(factor_name, cat, None, rets, total_trades)
        for cat, rets in sorted(bucket_map.items())
    ]


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_factor_attribution(
    trades: list[Trade],
    trade_factors: list[dict[str, Any]],
    *,
    factor_columns: list[str] | None = None,
    n_quantiles: int = 4,
) -> AttributionReport:
    """
    백테스트 거래 목록과 팩터 데이터로 팩터별 성과 귀인을 계산한다.

    Args:
        trades:         백테스트 거래 목록 (Trade 모델).
        trade_factors:  각 거래에 대응하는 팩터 dict. trades 와 동일 순서.
                        keys: 팩터 이름, values: 숫자 또는 문자열.
                        결측 팩터는 키 없음 또는 None 값으로 처리.
        factor_columns: 분석할 팩터 이름 목록. None 이면 trade_factors 에서 자동 수집.
        n_quantiles:    수치형 팩터 분위수 개수 (기본 4).

    Returns:
        AttributionReport — 팩터별 귀인 결과.
        자동매수 실행 로직에 직접 연결하지 말 것.

    Raises:
        ValueError: trades 와 trade_factors 길이 불일치.

    미래 데이터 누수 주의:
        trade_factors 의 팩터 값은 반드시 trades[i].entry_date 이전
        정보만을 바탕으로 계산해야 한다.
    """
    if len(trades) != len(trade_factors):
        raise ValueError(
            f"trades({len(trades)})와 trade_factors({len(trade_factors)}) 길이 불일치"
        )

    if not trades:
        return AttributionReport(
            generated_at=datetime.now().isoformat(),
            total_trades=0,
            total_return_pct=0.0,
            win_rate_overall=0.0,
            factor_attributions=[],
            leakage_warnings=[],
        )

    # 거래별 수익률 계산 (Trade.pnl_pct 활용)
    returns: list[float] = [round(t.pnl_pct, 4) for t in trades]
    total_return = round(sum(returns), 4)
    win_rate_overall = round(sum(1 for r in returns if r > 0) / len(returns), 4)

    # 팩터 컬럼 자동 탐지
    if factor_columns is None:
        seen: dict[str, None] = {}
        for fd in trade_factors:
            for k in fd:
                seen[k] = None
        factor_columns = list(seen)

    leakage_warnings: list[str] = []
    factor_attributions: list[FactorAttribution] = []

    for fname in factor_columns:
        raw_values: list[Any] = [fd.get(fname) for fd in trade_factors]

        # 누수 경고
        leak_warn = _leakage_check(fname)
        if leak_warn and leak_warn not in leakage_warnings:
            leakage_warnings.append(leak_warn)

        numeric = _is_numeric_factor(raw_values)

        if numeric:
            # None / 비숫자 → None 처리
            float_vals: list[float | None] = []
            for v in raw_values:
                if v is None or v == "":
                    float_vals.append(None)
                else:
                    try:
                        float_vals.append(float(v))
                    except (TypeError, ValueError):
                        float_vals.append(None)

            buckets = _buckets_numeric(fname, float_vals, returns, n_quantiles, len(trades))

            # IC: 수치형 팩터값 vs 수익률 Pearson 상관
            valid_pairs = [(v, r) for v, r in zip(float_vals, returns) if v is not None]
            if len(valid_pairs) >= 3:
                ic_xs = [v for v, _ in valid_pairs]
                ic_ys = [r for _, r in valid_pairs]
                ic = _pearson(ic_xs, ic_ys)
                ic = round(ic, 4) if ic is not None else None
                ic_pval = _t_pvalue(ic, len(ic_xs)) if ic is not None else None
                ic_pval = round(ic_pval, 4) if ic_pval is not None else None
            else:
                ic, ic_pval = None, None

            # 단조성: 분위수 순서 vs 평균 수익률 Spearman
            sorted_q = sorted(
                [b for b in buckets if b.quantile is not None],
                key=lambda b: b.quantile or 0,
            )
            if len(sorted_q) >= 2:
                q_ranks = list(range(1, len(sorted_q) + 1))
                q_avgs = [b.avg_return_pct for b in sorted_q]
                mono = _spearman(q_ranks, q_avgs)
                mono = round(mono, 4) if mono is not None else None
            else:
                mono = None

            factor_type = "numeric"
        else:
            str_vals = [
                str(v).strip() if (v is not None and str(v).strip() != "") else None
                for v in raw_values
            ]
            buckets = _buckets_categorical(fname, str_vals, returns, len(trades))
            ic, ic_pval, mono = None, None, None
            factor_type = "categorical"

        # 최상/최하 버킷 (결측 제외)
        real_buckets = [b for b in buckets if b.bucket != "unknown/missing" and b.trade_count > 0]
        top_b = max(real_buckets, key=lambda b: b.avg_return_pct).bucket if real_buckets else None
        bot_b = min(real_buckets, key=lambda b: b.avg_return_pct).bucket if real_buckets else None

        factor_attributions.append(FactorAttribution(
            factor_name=fname,
            factor_type=factor_type,
            buckets=buckets,
            ic=ic,
            ic_pvalue_approx=ic_pval,
            monotonicity=mono,
            top_bucket=top_b,
            bottom_bucket=bot_b,
            data_leakage_warning=leak_warn,
        ))

    return AttributionReport(
        generated_at=datetime.now().isoformat(),
        total_trades=len(trades),
        total_return_pct=total_return,
        win_rate_overall=win_rate_overall,
        factor_attributions=factor_attributions,
        leakage_warnings=leakage_warnings,
    )


# ── 리포트 생성 ───────────────────────────────────────────────────────────────

def generate_factor_attribution_report(
    report: AttributionReport,
    output_path: Path | str | None = None,
) -> str:
    """
    AttributionReport 를 Markdown 리포트로 변환한다.

    Args:
        report:      compute_factor_attribution() 결과.
        output_path: 파일 저장 경로. None 이면 문자열로만 반환.

    Returns:
        Markdown 문자열.

    자동매수 연결 금지: 이 리포트는 검증/분석 목적으로만 사용한다.
    """
    L: list[str] = []

    L += [
        "# 팩터 성과 귀인 분석 리포트",
        "",
        f"**생성일**: {report.generated_at}  ",
        f"**총 거래 수**: {report.total_trades}건  ",
        f"**총 수익률 합계**: {report.total_return_pct:+.2f}%  ",
        f"**전체 승률**: {report.win_rate_overall:.1%}",
        "",
        "---",
        "",
        f"> ⚠️ **자동매수 연결 금지**: {report.usage_note}",
        "",
    ]

    # 미래 데이터 누수 경고
    if report.leakage_warnings:
        L += ["## ⚠️ 미래 데이터 누수(Look-ahead Bias) 경고", ""]
        for w in report.leakage_warnings:
            L.append(f"- {w}")
        L += [
            "",
            "> 누수 의심 팩터의 IC/기여도는 신뢰 불가. 해당 팩터를 실전에 적용하지 마세요.",
            "",
        ]

    if report.total_trades == 0:
        L += ["_거래 없음 — 귀인 불가_", ""]
        content = "\n".join(L)
        _write_if_path(content, output_path)
        return content

    # 팩터 요약 테이블
    L += [
        "## 팩터 요약",
        "",
        "| 팩터 | 유형 | IC | IC p값 | 단조성 | 최상 버킷 | 최하 버킷 | 누수 |",
        "|------|------|-----|--------|--------|-----------|-----------|------|",
    ]
    for fa in report.factor_attributions:
        ic_s = f"{fa.ic:+.3f}" if fa.ic is not None else "N/A"
        pv_s = f"{fa.ic_pvalue_approx:.3f}" if fa.ic_pvalue_approx is not None else "N/A"
        mo_s = f"{fa.monotonicity:+.3f}" if fa.monotonicity is not None else "N/A"
        leak = "⚠️" if fa.data_leakage_warning else "✅"
        L.append(
            f"| {fa.factor_name} | {fa.factor_type} | {ic_s} | {pv_s} | {mo_s} "
            f"| {fa.top_bucket or 'N/A'} | {fa.bottom_bucket or 'N/A'} | {leak} |"
        )
    L.append("")

    # 팩터별 상세
    L += ["## 팩터별 상세 분석", ""]
    for fa in report.factor_attributions:
        L.append(f"### {fa.factor_name}")
        L.append("")

        if fa.data_leakage_warning:
            L.append(f"> ⚠️ 누수 경고: {fa.data_leakage_warning}")
            L.append("")

        meta: list[str] = []
        if fa.ic is not None:
            sign = "양성 (↑ 수익)" if fa.ic > 0 else "음성 (↓ 수익)"
            pv_note = f", p≈{fa.ic_pvalue_approx:.4f}" if fa.ic_pvalue_approx is not None else ""
            sig = " ✓" if (fa.ic_pvalue_approx is not None and fa.ic_pvalue_approx < 0.05) else ""
            meta.append(f"**IC**: {fa.ic:+.4f} ({sign}{pv_note}{sig})")
        if fa.monotonicity is not None:
            interp = (
                "단조 증가 ✅" if fa.monotonicity > 0.5
                else "단조 감소 ❌" if fa.monotonicity < -0.5
                else "비단조 (불안정)"
            )
            meta.append(f"**단조성**: {fa.monotonicity:+.4f} ({interp})")
        for m in meta:
            L.append(f"- {m}")
        if meta:
            L.append("")

        # 버킷 테이블
        L += [
            "| 버킷 | 거래수 | 승률 | 평균수익 | 중앙값 | 이익팩터 | 최악수익 | 기여도 | 신뢰 |",
            "|------|--------|------|----------|--------|----------|----------|--------|------|",
        ]
        conf_icon = {"HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🔴"}
        for b in fa.buckets:
            pf_s = "∞" if b.profit_factor == float("inf") else f"{b.profit_factor:.2f}"
            ci = conf_icon.get(b.confidence, "⚪")
            L.append(
                f"| {b.bucket} | {b.trade_count} | {b.win_rate:.1%} "
                f"| {b.avg_return_pct:+.2f}% | {b.median_return_pct:+.2f}% "
                f"| {pf_s} | {b.worst_return_pct:+.2f}% "
                f"| {b.contribution_score:+.4f} | {ci} {b.confidence} |"
            )

        # 소표본 경고
        low = [b for b in fa.buckets if b.confidence == "LOW" and b.trade_count > 0]
        if low:
            names = ", ".join(b.bucket for b in low)
            L += [
                "",
                f"> ⚠️ 소표본 버킷({names}): {MIN_TRADES_MED}건 미만으로 통계적 유의성 낮음.",
            ]
        L.append("")

    # 기여도 순위
    _all_contrib: list[tuple[str, float, str, float]] = []
    for fa in report.factor_attributions:
        real = [b for b in fa.buckets if b.bucket != "unknown/missing" and b.trade_count > 0]
        if real:
            best = max(real, key=lambda b: b.contribution_score)
            _all_contrib.append((fa.factor_name, best.contribution_score, best.bucket, best.avg_return_pct))
    _all_contrib.sort(key=lambda x: x[1], reverse=True)

    L += ["## 팩터 기여도 순위", "", "### 수익에 기여한 팩터 (기여도 양수)", ""]
    pos = [(fn, cs, bk, ar) for fn, cs, bk, ar in _all_contrib if cs > 0]
    if pos:
        for fn, cs, bk, ar in pos:
            L.append(f"- **{fn}** `{bk}` → 기여도 {cs:+.4f} | 평균수익 {ar:+.2f}%")
    else:
        L.append("_양의 기여 팩터 없음_")
    L.append("")

    L += ["### 손실을 키운 팩터 (기여도 음수)", ""]
    neg = [(fn, cs, bk, ar) for fn, cs, bk, ar in _all_contrib if cs < 0]
    if neg:
        for fn, cs, bk, ar in neg:
            L.append(f"- **{fn}** `{bk}` → 기여도 {cs:+.4f} | 평균수익 {ar:+.2f}%")
    else:
        L.append("_손실 기여 팩터 없음_")
    L.append("")

    # 과최적화 위험 경고
    low_conf_factors = [
        fa.factor_name
        for fa in report.factor_attributions
        if any(b.confidence == "LOW" and b.trade_count > 0 for b in fa.buckets)
    ]
    if low_conf_factors:
        L += [
            "## 과최적화 위험",
            "",
            f"소표본 버킷이 존재하는 팩터: **{', '.join(low_conf_factors)}**",
            "",
            (
                "소표본 버킷에서 도출된 IC/기여도는 우연에 의한 편향 가능성이 높다. "
                "검증 구간을 늘리거나 버킷 수를 줄여 재분석할 것을 권장한다."
            ),
            "",
        ]

    # 분석 한계
    L += [
        "---",
        "",
        "## 분석 한계 및 주의사항",
        "",
        "- IC는 단순 선형 상관계수이며 인과관계를 보장하지 않는다.",
        "- 팩터 값은 반드시 거래 진입 시점(entry_date) 이전 데이터로만 계산해야 한다.",
        "- 소표본(<5건) 버킷 결과는 과적합 가능성이 높으므로 신중히 해석하라.",
        "- 이 분석은 백테스트 기반이며 실전 성과를 보장하지 않는다.",
        "- **자동매수 실행 로직과 직접 연결하지 마세요.**",
        "",
        f"_리포트 생성: {report.generated_at} | StockPredict Trading OS_",
        "",
    ]

    content = "\n".join(L)
    _write_if_path(content, output_path)
    return content


def _write_if_path(content: str, output_path: Path | str | None) -> None:
    if output_path is not None:
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


# ── 팩터 정규화 유틸 ──────────────────────────────────────────────────────────

def _get_factor_columns(
    trade_factors: list[dict[str, Any]],
    factor_columns: list[str] | None,
) -> list[str]:
    if factor_columns is not None:
        return factor_columns
    seen: dict[str, None] = {}
    for fd in trade_factors:
        for k in fd:
            seen[k] = None
    return list(seen)


def normalize_factors_zscore(
    trade_factors: list[dict[str, Any]],
    factor_columns: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    팩터를 Z-score 정규화 (평균 0, 표준편차 1).

    수치형 팩터만 정규화. None / 비수치형 값은 None 유지.
    원본 리스트를 복사해 반환하므로 trade_factors 가 변경되지 않는다.

    Args:
        trade_factors:  거래별 팩터 dict 목록.
        factor_columns: 정규화할 팩터 이름 목록. None → 전체 자동 탐지.

    Returns:
        Z-score 정규화된 trade_factors 사본.
    """
    cols = _get_factor_columns(trade_factors, factor_columns)
    result: list[dict[str, Any]] = [{**fd} for fd in trade_factors]

    for col in cols:
        raw: list[float | None] = []
        for fd in trade_factors:
            v = fd.get(col)
            if v is not None and isinstance(v, (int, float)):
                raw.append(float(v))
            else:
                raw.append(None)

        valid = [v for v in raw if v is not None]
        if len(valid) < 2:
            continue

        mean = sum(valid) / len(valid)
        n = len(valid)
        std = math.sqrt(sum((v - mean) ** 2 for v in valid) / (n - 1))
        if std < 1e-12:
            # 전 값이 동일 → 정규화 불가, 모두 0으로 설정
            for i, v in enumerate(raw):
                if v is not None:
                    result[i][col] = 0.0
            continue

        for i, v in enumerate(raw):
            if v is not None:
                result[i][col] = round((v - mean) / std, 6)

    return result


def normalize_factors_rank(
    trade_factors: list[dict[str, Any]],
    factor_columns: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    팩터를 순위 기반 정규화 [0, 1].

    가장 작은 값 → 0.0, 가장 큰 값 → 1.0. 동점은 평균 순위.
    None / 비수치형 값은 None 유지.

    Returns:
        순위 정규화된 trade_factors 사본.
    """
    cols = _get_factor_columns(trade_factors, factor_columns)
    result: list[dict[str, Any]] = [{**fd} for fd in trade_factors]

    for col in cols:
        indexed: list[tuple[int, float]] = []
        for i, fd in enumerate(trade_factors):
            v = fd.get(col)
            if v is not None and isinstance(v, (int, float)):
                indexed.append((i, float(v)))

        if len(indexed) < 2:
            continue

        # 순위화: 동점 평균 처리
        sorted_by_val = sorted(indexed, key=lambda x: x[1])
        n = len(sorted_by_val)
        ranks: dict[int, float] = {}
        j = 0
        while j < n:
            k = j
            while k < n and sorted_by_val[k][1] == sorted_by_val[j][1]:
                k += 1
            avg_rank = (j + k - 1) / 2.0  # 0-indexed average rank
            for m in range(j, k):
                ranks[sorted_by_val[m][0]] = avg_rank
            j = k

        max_rank = n - 1.0
        for idx, _ in indexed:
            normalized = ranks[idx] / max_rank if max_rank > 0 else 0.0
            result[idx][col] = round(normalized, 6)

    return result


def orthogonalize_factors(
    trade_factors: list[dict[str, Any]],
    target_factor: str,
    control_factors: list[str],
) -> list[dict[str, Any]]:
    """
    Gram-Schmidt 직교화: target_factor 에서 control_factors 의 선형 영향을 제거.

    각 control_factor 에 대한 OLS 잔차를 순차적으로 계산해
    직교화된 target_factor 값을 반환한다.

    Args:
        trade_factors:   거래별 팩터 dict 목록.
        target_factor:   직교화할 팩터 이름.
        control_factors: 제거할 팩터(들). 순서대로 Gram-Schmidt 적용.

    Returns:
        target_factor 값이 직교화된 trade_factors 사본.
        control_factors 는 변경되지 않는다.

    주의: 샘플 수가 control_factors 수보다 적으면 원본 그대로 반환.
    """
    result: list[dict[str, Any]] = [{**fd} for fd in trade_factors]
    n = len(trade_factors)

    # 유효 샘플 인덱스: target + 모든 control 모두 수치형인 행
    valid_idx = []
    for i, fd in enumerate(trade_factors):
        t = fd.get(target_factor)
        if t is None or not isinstance(t, (int, float)):
            continue
        ok = True
        for cf in control_factors:
            cv = fd.get(cf)
            if cv is None or not isinstance(cv, (int, float)):
                ok = False
                break
        if ok:
            valid_idx.append(i)

    if len(valid_idx) <= len(control_factors):
        return result  # 부족한 샘플 — 직교화 불가

    # 현재 잔차 = target 값 (float 변환)
    residuals: list[float] = [float(trade_factors[i][target_factor]) for i in valid_idx]

    for cf in control_factors:
        ctrl_vals: list[float] = [float(trade_factors[i][cf]) for i in valid_idx]
        # OLS: residuals ~ β × ctrl + ε
        # β = cov(ctrl, resid) / var(ctrl)
        m_c = sum(ctrl_vals) / len(ctrl_vals)
        m_r = sum(residuals) / len(residuals)
        cov_cr = sum(
            (c - m_c) * (r - m_r) for c, r in zip(ctrl_vals, residuals)
        )
        var_c = sum((c - m_c) ** 2 for c in ctrl_vals)
        if var_c < 1e-15:
            continue  # control 값이 모두 동일 → 영향 없음
        beta = cov_cr / var_c
        # 잔차 업데이트
        residuals = [r - beta * (c - m_c) for r, c in zip(residuals, ctrl_vals)]

    # 결과 반영
    for i, orig_i in enumerate(valid_idx):
        result[orig_i][target_factor] = round(residuals[i], 6)

    return result
