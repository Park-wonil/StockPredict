"""
전략 통계적 유의성 검정 모듈.

백테스트 결과의 알파가 통계적으로 유의한지 정량화한다.

주요 기능:
  - Sharpe Ratio 신뢰구간 (Lo, 2002)
  - t-test: 전략 평균 수익률 > 0 (단측)
  - Bootstrap 신뢰구간: Sharpe, 평균 수익률
  - 알파 vs 시장 비교 (정보비율 기반)
  - Deflated Sharpe Ratio (Harvey-Liu, 과적합 보정)

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 검증 및 연구 목적.
  - 모든 검정은 일별 수익률 기반. 연환산은 ×√252.
  - 표본 부족(<20개) 시 신뢰도 LOW 표시.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass


# ── 상수 ──────────────────────────────────────────────────────────────────────

TRADING_DAYS_ANNUAL: int = 252
BOOTSTRAP_REPS: int = 2_000
MIN_SAMPLES: int = 20


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class SharpeCI:
    """Sharpe Ratio 신뢰구간 (Lo, 2002)."""
    sharpe_ratio: float        # 연환산 Sharpe
    standard_error: float      # 표준오차
    ci_lower_95: float         # 95% 하한
    ci_upper_95: float         # 95% 상한
    n_obs: int                 # 관측 수 (일)
    is_significant: bool       # 하한 > 0 (양측 95% CI가 0을 포함하지 않음)


@dataclass
class AlphaTestResult:
    """전략 알파 유의성 검정 결과."""
    mean_daily_return: float    # 일 평균 수익률
    std_daily_return: float     # 일 수익률 표준편차
    t_statistic: float          # t = mean / (std / sqrt(n))
    p_value_one_sided: float    # 단측 p-value (H0: mean ≤ 0)
    is_significant_05: bool     # p < 0.05
    is_significant_01: bool     # p < 0.01
    annualized_return: float    # 연환산 기대수익률 (%)
    confidence: str             # "HIGH" | "MEDIUM" | "LOW"


@dataclass
class BootstrapResult:
    """Bootstrap 신뢰구간 결과."""
    statistic_name: str
    observed_value: float
    ci_lower_95: float
    ci_upper_95: float
    bootstrap_reps: int
    is_positive_95pct: bool    # 95% CI 하한 > 0


@dataclass
class DeflatedSharpeResult:
    """Deflated Sharpe Ratio (Harvey & Liu, 2015)."""
    raw_sharpe: float           # 원래 Sharpe
    deflated_sharpe: float      # 과적합 보정 Sharpe
    n_trials: int               # 백테스트에서 시도된 파라미터 조합 수
    prob_true_alpha: float      # P(진짜 알파 존재) 근사
    verdict: str                # "LIKELY_ALPHA" | "UNCERTAIN" | "LIKELY_OVERFIT"


# ── 내부 수학 유틸 ────────────────────────────────────────────────────────────

def _normal_cdf(z: float) -> float:
    """Abramowitz & Stegun 근사 누적정규분포."""
    p, a = 0.3275911, [0.0, 0.254829592, -0.284496736, 1.421413741, -1.453152027, 1.061405429]
    sign = 1 if z >= 0 else -1
    z = abs(z)
    t = 1.0 / (1.0 + p * z)
    poly = t * (a[1] + t * (a[2] + t * (a[3] + t * (a[4] + t * a[5]))))
    return 0.5 * (1.0 + sign * (1.0 - poly * math.exp(-z * z)))


def _t_pvalue_one_sided(t: float, df: int) -> float:
    """단측 t-test p-value 근사 (정규 근사, df > 30 에서 정확)."""
    return 1.0 - _normal_cdf(t)


def _sharpe_from_returns(
    daily_returns: list[float],
    risk_free_annual: float = 0.03,
) -> float:
    n = len(daily_returns)
    if n < 2:
        return 0.0
    rf_daily = risk_free_annual / TRADING_DAYS_ANNUAL
    excess = [r - rf_daily for r in daily_returns]
    mean = sum(excess) / n
    variance = sum((r - mean) ** 2 for r in excess) / (n - 1)
    std = math.sqrt(variance)
    if std < 1e-12:
        # 상수 수익률: 양수면 매우 높은 Sharpe, 음수면 매우 낮은 Sharpe
        if mean > 1e-12:
            return 100.0
        if mean < -1e-12:
            return -100.0
        return 0.0
    return (mean / std) * math.sqrt(TRADING_DAYS_ANNUAL)


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_sharpe_ci(
    daily_returns: list[float],
    *,
    risk_free_annual: float = 0.03,
) -> SharpeCI:
    """
    Lo (2002) 방법으로 연환산 Sharpe Ratio의 신뢰구간을 계산한다.

    V(SR_hat) ≈ (1 + 0.5 × SR² × (κ₃/κ₂^1.5)²) / T
    단순화: 정규 분포 가정 → V(SR_hat) ≈ (1 + 0.5 × SR²) / T

    Args:
        daily_returns:    일별 수익률 (소수).
        risk_free_annual: 연간 무위험 수익률 (기본 3%).

    Returns:
        SharpeCI — Sharpe와 95% CI.
    """
    n = len(daily_returns)
    if n < MIN_SAMPLES:
        return SharpeCI(
            sharpe_ratio=0.0, standard_error=0.0,
            ci_lower_95=0.0, ci_upper_95=0.0,
            n_obs=n, is_significant=False,
        )

    sr_annual = _sharpe_from_returns(daily_returns, risk_free_annual)
    sr_daily = sr_annual / math.sqrt(TRADING_DAYS_ANNUAL)

    # Lo (2002) 표준오차 (정규 분포 가정 단순화)
    se_daily = math.sqrt((1.0 + 0.5 * sr_daily ** 2) / n)
    se_annual = se_daily * math.sqrt(TRADING_DAYS_ANNUAL)

    ci_lo = sr_annual - 1.96 * se_annual
    ci_hi = sr_annual + 1.96 * se_annual

    return SharpeCI(
        sharpe_ratio=round(sr_annual, 4),
        standard_error=round(se_annual, 4),
        ci_lower_95=round(ci_lo, 4),
        ci_upper_95=round(ci_hi, 4),
        n_obs=n,
        is_significant=ci_lo > 0,
    )


def test_strategy_alpha(
    daily_returns: list[float],
    *,
    risk_free_daily: float = 0.03 / TRADING_DAYS_ANNUAL,
) -> AlphaTestResult:
    """
    전략 평균 수익률 > 무위험 수익률 단측 t-검정.

    H₀: μ_excess ≤ 0 (알파 없음)
    H₁: μ_excess > 0 (알파 존재)

    Args:
        daily_returns:    일별 수익률 (소수).
        risk_free_daily:  일별 무위험 수익률 (기본 연 3% / 252일).

    Returns:
        AlphaTestResult — 유의성 검정 결과.
    """
    n = len(daily_returns)
    confidence = "HIGH" if n >= 252 else "MEDIUM" if n >= 60 else "LOW"

    if n < 2:
        return AlphaTestResult(
            mean_daily_return=0.0, std_daily_return=0.0,
            t_statistic=0.0, p_value_one_sided=0.5,
            is_significant_05=False, is_significant_01=False,
            annualized_return=0.0, confidence="LOW",
        )

    excess = [r - risk_free_daily for r in daily_returns]
    mean = sum(excess) / n
    var = sum((r - mean) ** 2 for r in excess) / (n - 1)
    std = math.sqrt(max(var, 0))

    if std > 1e-12:
        t_stat = mean / (std / math.sqrt(n))
    elif mean > 1e-12:
        t_stat = 1e9    # 상수 양수 초과수익 → 확실한 알파
    elif mean < -1e-12:
        t_stat = -1e9   # 상수 음수 초과수익 → 확실한 음의 알파
    else:
        t_stat = 0.0
    p_val = _t_pvalue_one_sided(t_stat, n - 1)

    # 연환산 수익률: 원수익률 기준 (초과수익률이 아닌 raw 수익률)
    raw_mean = sum(daily_returns) / n
    annualized = raw_mean * TRADING_DAYS_ANNUAL * 100

    return AlphaTestResult(
        mean_daily_return=round(mean, 6),
        std_daily_return=round(std, 6),
        t_statistic=round(t_stat, 4),
        p_value_one_sided=round(p_val, 4),
        is_significant_05=p_val < 0.05,
        is_significant_01=p_val < 0.01,
        annualized_return=round(annualized, 4),
        confidence=confidence,
    )


def bootstrap_sharpe(
    daily_returns: list[float],
    *,
    n_reps: int = BOOTSTRAP_REPS,
    seed: int = 42,
    risk_free_annual: float = 0.03,
) -> BootstrapResult:
    """
    Bootstrap으로 Sharpe Ratio의 신뢰구간을 추정한다.

    시계열 구조를 단순화해 i.i.d. 가정으로 복원 추출.
    자기상관이 있는 경우 CI가 과소 추정될 수 있음.

    Args:
        daily_returns: 일별 수익률.
        n_reps:        부트스트랩 반복 횟수.
        seed:          재현성용 RNG 시드.

    Returns:
        BootstrapResult — Sharpe 95% 신뢰구간.
    """
    n = len(daily_returns)
    if n < MIN_SAMPLES:
        sr = _sharpe_from_returns(daily_returns, risk_free_annual)
        return BootstrapResult(
            statistic_name="Sharpe Ratio (연환산)",
            observed_value=sr,
            ci_lower_95=0.0, ci_upper_95=0.0,
            bootstrap_reps=0,
            is_positive_95pct=False,
        )

    rng = random.Random(seed)
    boot_sharpes: list[float] = []
    for _ in range(n_reps):
        sample = [rng.choice(daily_returns) for _ in range(n)]
        boot_sharpes.append(_sharpe_from_returns(sample, risk_free_annual))

    boot_sharpes.sort()
    k = int(0.025 * n_reps)
    ci_lo = boot_sharpes[k]
    ci_hi = boot_sharpes[n_reps - 1 - k]

    observed = _sharpe_from_returns(daily_returns, risk_free_annual)

    return BootstrapResult(
        statistic_name="Sharpe Ratio (연환산)",
        observed_value=round(observed, 4),
        ci_lower_95=round(ci_lo, 4),
        ci_upper_95=round(ci_hi, 4),
        bootstrap_reps=n_reps,
        is_positive_95pct=ci_lo > 0,
    )


def compute_deflated_sharpe(
    sharpe_annual: float,
    n_obs: int,
    n_trials: int,
    *,
    mean_sr_under_null: float = 0.0,
) -> DeflatedSharpeResult:
    """
    Deflated Sharpe Ratio (Harvey & Liu, 2015) 계산.

    다중 백테스트 비교에서 최선 Sharpe를 선택할 때 발생하는
    Multiple Testing 편향을 보정한다.

    DSR = SR × √((1 - ρ̄) × 기댓값 최대 SR 분포)

    단순화: E[max SR | k tests] ≈ Z_{1 - 1/(k+1)} 근사.

    Args:
        sharpe_annual: 관측된 연환산 Sharpe.
        n_obs:         관측 일 수.
        n_trials:      비교된 전략/파라미터 조합 수.
        mean_sr_under_null: 귀무가설 하 평균 SR (기본 0).

    Returns:
        DeflatedSharpeResult — 과적합 보정 DSR.
    """
    if n_obs < MIN_SAMPLES or n_trials < 1:
        return DeflatedSharpeResult(
            raw_sharpe=sharpe_annual,
            deflated_sharpe=sharpe_annual,
            n_trials=n_trials,
            prob_true_alpha=0.5,
            verdict="UNCERTAIN",
        )

    # SR 표준오차 (Lo 2002 단순화)
    sr_daily = sharpe_annual / math.sqrt(TRADING_DAYS_ANNUAL)
    se_annual = math.sqrt((1.0 + 0.5 * sr_daily ** 2) / n_obs) * math.sqrt(TRADING_DAYS_ANNUAL)

    # E[max |SR| | k tests] 근사: Z_{1 - 1/(2k)}
    # 역 정규분포 근사 (Beasley-Springer-Moro)
    p_thresh = max(1e-9, min(1.0 - 1.0 / (2 * max(n_trials, 1)), 1 - 1e-9))

    def _inv_norm(p: float) -> float:
        if p >= 1.0:
            return 8.0
        if p <= 0.0:
            return -8.0
        # rational approximation
        c = [2.515517, 0.802853, 0.010328]
        d = [1.432788, 0.189269, 0.001308]
        if p < 0.5:
            t = math.sqrt(-2.0 * math.log(p))
        else:
            t = math.sqrt(-2.0 * math.log(1.0 - p))
        num = c[0] + t * (c[1] + t * c[2])
        den = 1.0 + t * (d[0] + t * (d[1] + t * d[2]))
        z = t - num / den
        return -z if p < 0.5 else z

    z_max = abs(_inv_norm(p_thresh))
    # DSR = SR - z_max × se_annual
    dsr = sharpe_annual - z_max * se_annual

    # P(진짜 알파) 근사 = Φ(DSR / se_annual) (단측)
    prob = _normal_cdf(dsr / max(se_annual, 1e-9))

    if prob > 0.7:
        verdict = "LIKELY_ALPHA"
    elif prob > 0.4:
        verdict = "UNCERTAIN"
    else:
        verdict = "LIKELY_OVERFIT"

    return DeflatedSharpeResult(
        raw_sharpe=round(sharpe_annual, 4),
        deflated_sharpe=round(dsr, 4),
        n_trials=n_trials,
        prob_true_alpha=round(prob, 4),
        verdict=verdict,
    )


def generate_statistics_report(
    sharpe_ci: SharpeCI,
    alpha_test: AlphaTestResult,
    bootstrap: BootstrapResult,
    deflated: DeflatedSharpeResult,
    strategy_name: str = "전략",
) -> str:
    """통계 검정 결과를 Markdown 문자열로 반환."""
    L: list[str] = []

    sig_icon = "✅" if sharpe_ci.is_significant else "❌"
    L += [
        f"## {strategy_name} — 통계적 유의성 검정",
        "",
        "### Sharpe Ratio 신뢰구간 (Lo, 2002)",
        "",
        f"- **Sharpe Ratio (연환산)**: {sharpe_ci.sharpe_ratio:+.4f}",
        f"- **95% CI**: [{sharpe_ci.ci_lower_95:+.4f}, {sharpe_ci.ci_upper_95:+.4f}]",
        f"- **표준오차**: {sharpe_ci.standard_error:.4f}",
        f"- **유의성**: {sig_icon} {'CI 하한 > 0 — 유의한 알파' if sharpe_ci.is_significant else 'CI 0 포함 — 알파 불확실'}",
        f"- **관측 일수**: {sharpe_ci.n_obs:,}일",
        "",
        "### 알파 t-검정 (H₀: 초과수익 ≤ 0)",
        "",
        f"- **일 평균 초과수익**: {alpha_test.mean_daily_return*100:+.4f}%",
        f"- **연환산 기대수익**: {alpha_test.annualized_return:+.2f}%",
        f"- **t-통계량**: {alpha_test.t_statistic:+.4f}",
        f"- **단측 p-value**: {alpha_test.p_value_one_sided:.4f}",
        f"- **p < 0.05**: {'✅ 유의' if alpha_test.is_significant_05 else '❌ 비유의'}",
        f"- **p < 0.01**: {'✅ 고유의' if alpha_test.is_significant_01 else '❌ 비유의'}",
        f"- **신뢰도**: {alpha_test.confidence} (관측수 기반)",
        "",
        "### Bootstrap Sharpe 신뢰구간",
        "",
        f"- **관측 Sharpe**: {bootstrap.observed_value:+.4f}",
        f"- **95% CI**: [{bootstrap.ci_lower_95:+.4f}, {bootstrap.ci_upper_95:+.4f}]",
        f"- **Bootstrap 반복**: {bootstrap.bootstrap_reps:,}회",
        f"- **95% CI 양수**: {'✅ 예' if bootstrap.is_positive_95pct else '❌ 아니오'}",
        "",
        "### Deflated Sharpe Ratio (과적합 보정)",
        "",
        f"- **Raw Sharpe**: {deflated.raw_sharpe:+.4f}",
        f"- **Deflated Sharpe**: {deflated.deflated_sharpe:+.4f}",
        f"- **파라미터 조합 수**: {deflated.n_trials:,}개",
        f"- **P(진짜 알파)**: {deflated.prob_true_alpha:.1%}",
    ]

    verdict_labels = {
        "LIKELY_ALPHA": "✅ 알파 존재 가능성 높음",
        "UNCERTAIN": "⚠️ 알파 여부 불확실 — 추가 검증 필요",
        "LIKELY_OVERFIT": "❌ 과적합 가능성 높음",
    }
    L.append(f"- **판정**: {verdict_labels.get(deflated.verdict, deflated.verdict)}")
    L.append("")
    L.append("> ⚠️ 이 검정은 자동매수 실행 로직과 직접 연결되지 않습니다. 전략 연구 목적으로만 사용하세요.")
    L.append("")

    return "\n".join(L)
