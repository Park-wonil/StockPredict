"""MultipleTestingControl — 다중 검정 보정 및 p-hacking 감지.

구현 항목:
  1. Bonferroni correction   — 가장 보수적: α/N
  2. Benjamini-Hochberg FDR  — False Discovery Rate 제어
  3. strategy family grouping — 동일 전략군 내 N 집계
  4. repeated_tuning_penalty — 동일 데이터에 파라미터 재조정 횟수 누적
  5. p-hacking detection     — p-value 분포가 U[0,1]과 다른지 KS 검정

p-value 계산:
  H0: SR <= 0, H1: SR > 0
  t-stat = SR_annualized × sqrt(T / annual_factor)  (T = 거래일 수)
  p-value = 1 - Φ(t)  (one-sided, 정규 근사 for T > 30)

DB 저장: multiple_testing_log 테이블 (migration 008)
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_ALPHA = 0.05
_ANNUAL_FACTOR = 252


@dataclass
class CorrectedPValue:
    experiment_id: str
    strategy_family: str
    raw_pvalue: float
    corrected_pvalue: float
    correction_method: str     # BONFERRONI | BH
    n_trials: int
    passes_alpha: bool         # corrected_pvalue < 0.05


@dataclass
class FamilyGroup:
    family_name: str
    experiment_ids: list[str]
    raw_pvalues: list[float]
    corrected_pvalues: list[float]   # BH-corrected
    n_significant: int               # corrected_pvalue < alpha
    family_fdr: float


@dataclass
class PHackingReport:
    n_pvalues: int
    ks_statistic: float          # KS distance from U[0,1]
    ks_pvalue: float             # p-value of KS test (low → not uniform → p-hacking)
    small_pvalue_excess: float   # observed % with p<0.05 vs expected 5%
    is_phacking_suspected: bool  # ks_pvalue < 0.05 or small_pvalue_excess > 0.10


class MultipleTestingControl:
    """다중 검정 보정 및 p-hacking 감지기.

    사용법:
        mtc = MultipleTestingControl()
        mtc.init()

        # Sharpe→ p-value 변환
        pval = mtc.compute_strategy_pvalue(sharpe=1.8, n_observations=504)

        # Bonferroni 보정 (N=48 파라미터 조합)
        corrected = mtc.bonferroni([pval], n_total_trials=48)

        # BH FDR 보정 (전략군 전체)
        corrected_bh = mtc.benjamini_hochberg([0.001, 0.02, 0.08, 0.15, 0.40])
    """

    def __init__(self, db_path: Path = _DB_PATH, alpha: float = _ALPHA) -> None:
        self._db = db_path
        self._alpha = alpha

    def init(self) -> None:
        with self._rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS multiple_testing_log (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id    TEXT NOT NULL,
                    strategy_family  TEXT NOT NULL,
                    n_trials         INTEGER NOT NULL,
                    raw_pvalue       REAL NOT NULL,
                    corrected_pvalue REAL NOT NULL,
                    correction_method TEXT NOT NULL,
                    passes_threshold INTEGER NOT NULL,
                    logged_at        TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mt_exp
                    ON multiple_testing_log(experiment_id);
            """)

    def compute_strategy_pvalue(
        self,
        sharpe: float,
        n_observations: int,
        annual_factor: int = _ANNUAL_FACTOR,
    ) -> float:
        """H0: SR ≤ 0 에 대한 단측 p-value.

        t = SR_ann × sqrt(T_years) where T_years = n_observations / annual_factor
        p = 1 - Φ(t)
        """
        if n_observations <= 1:
            return 1.0
        t_years = n_observations / annual_factor
        t_stat = sharpe * math.sqrt(t_years)
        p = 1.0 - _norm_cdf(t_stat)
        return max(0.0, min(1.0, p))

    def bonferroni(
        self,
        pvalues: list[float],
        n_total_trials: Optional[int] = None,
    ) -> list[CorrectedPValue]:
        """Bonferroni correction: adjusted_p = min(raw_p × N, 1.0).

        n_total_trials: 전체 시도 횟수. None이면 len(pvalues) 사용.
        """
        n = n_total_trials if n_total_trials else len(pvalues)
        results = []
        for i, p in enumerate(pvalues):
            corrected = min(p * n, 1.0)
            results.append(CorrectedPValue(
                experiment_id=f"bonf_{i}",
                strategy_family="",
                raw_pvalue=round(p, 6),
                corrected_pvalue=round(corrected, 6),
                correction_method="BONFERRONI",
                n_trials=n,
                passes_alpha=corrected < self._alpha,
            ))
        return results

    def benjamini_hochberg(
        self,
        pvalues: list[float],
        alpha: Optional[float] = None,
    ) -> list[CorrectedPValue]:
        """Benjamini-Hochberg FDR correction.

        Procedure: sort p ascending, threshold = (i/n) × α.
        Return adjusted p-values (step-up BH).
        """
        a = alpha or self._alpha
        n = len(pvalues)
        if n == 0:
            return []

        indexed = sorted(enumerate(pvalues), key=lambda x: x[1])
        adjusted = [1.0] * n
        min_so_far = 1.0
        for rank in range(n - 1, -1, -1):
            orig_idx, p = indexed[rank]
            bh_adj = min(p * n / (rank + 1), 1.0)
            min_so_far = min(min_so_far, bh_adj)
            adjusted[orig_idx] = min_so_far

        results = []
        for i, (orig_p, adj_p) in enumerate(zip(pvalues, adjusted)):
            results.append(CorrectedPValue(
                experiment_id=f"bh_{i}",
                strategy_family="",
                raw_pvalue=round(orig_p, 6),
                corrected_pvalue=round(adj_p, 6),
                correction_method="BH",
                n_trials=n,
                passes_alpha=adj_p < a,
            ))
        return results

    def group_by_family(
        self,
        experiment_ids: list[str],
        pvalues: list[float],
        family_name: str,
        method: str = "BH",
    ) -> FamilyGroup:
        """동일 전략군 실험들에 대한 군집 보정.

        family: 같은 전략 클래스의 파라미터 변형들 (예: GapDownRSI 전체 그리드)
        """
        if method == "BH":
            corrected_results = self.benjamini_hochberg(pvalues)
        else:
            corrected_results = self.bonferroni(pvalues)

        corrected_pvalues = [r.corrected_pvalue for r in corrected_results]
        n_sig = sum(1 for p in corrected_pvalues if p < self._alpha)
        fdr = n_sig / max(len(pvalues), 1)

        return FamilyGroup(
            family_name=family_name,
            experiment_ids=experiment_ids,
            raw_pvalues=pvalues,
            corrected_pvalues=corrected_pvalues,
            n_significant=n_sig,
            family_fdr=round(fdr, 4),
        )

    def repeated_tuning_penalty(
        self,
        n_tuning_rounds: int,
        base_alpha: float = _ALPHA,
    ) -> float:
        """반복 파라미터 조정에 대한 Bonferroni 보정 임계값.

        같은 데이터로 N번 파라미터를 재조정하면 유효 임계값은 α/N.
        반환: 보정된 유효 α 임계값.
        """
        return base_alpha / max(n_tuning_rounds, 1)

    def detect_phacking(
        self,
        pvalues: list[float],
        ks_critical: float = 0.05,
    ) -> PHackingReport:
        """p-value 분포가 U[0,1]에서 이탈하는지 KS 검정.

        정직한 연구: H0 아래 p-value ~ U[0,1].
        p-hacking: p<0.05 근방에 과도하게 집중 (선택 편향).
        """
        n = len(pvalues)
        if n < 5:
            return PHackingReport(
                n_pvalues=n, ks_statistic=0.0, ks_pvalue=1.0,
                small_pvalue_excess=0.0, is_phacking_suspected=False,
            )

        # KS statistic vs U[0,1]: max |empirical_CDF(x) - x|
        sorted_p = sorted(pvalues)
        ks_stat = max(
            max(abs((i + 1) / n - p) for i, p in enumerate(sorted_p)),
            max(abs(i / n - p) for i, p in enumerate(sorted_p)),
        )

        # Approximate KS p-value (Kolmogorov distribution)
        ks_pvalue = _ks_pvalue(ks_stat, n)

        # Excess of small p-values
        observed_small = sum(1 for p in pvalues if p < 0.05) / n
        expected_small = 0.05
        excess = observed_small - expected_small

        return PHackingReport(
            n_pvalues=n,
            ks_statistic=round(ks_stat, 5),
            ks_pvalue=round(ks_pvalue, 5),
            small_pvalue_excess=round(excess, 4),
            is_phacking_suspected=(ks_pvalue < ks_critical or excess > 0.10),
        )

    def log_correction(
        self,
        experiment_id: str,
        strategy_family: str,
        n_trials: int,
        raw_pvalue: float,
        corrected_pvalue: float,
        correction_method: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        passes = int(corrected_pvalue < self._alpha)
        try:
            with self._rw() as conn:
                conn.execute(
                    "INSERT INTO multiple_testing_log "
                    "(experiment_id,strategy_family,n_trials,raw_pvalue,"
                    "corrected_pvalue,correction_method,passes_threshold,logged_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (experiment_id, strategy_family, n_trials, raw_pvalue,
                     corrected_pvalue, correction_method, passes, now),
                )
        except Exception:
            pass

    def _rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn


def _norm_cdf(x: float) -> float:
    """표준정규분포 CDF — 수치 근사 (Abramowitz & Stegun)."""
    if x < 0:
        return 1.0 - _norm_cdf(-x)
    t = 1.0 / (1.0 + 0.2316419 * x)
    poly = t * (0.319381530
        + t * (-0.356563782
        + t * (1.781477937
        + t * (-1.821255978
        + t * 1.330274429))))
    return 1.0 - math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi) * poly


def _ks_pvalue(ks: float, n: int) -> float:
    """Kolmogorov 분포 근사 p-value (Marsaglia & Marsaglia 근사)."""
    z = ks * math.sqrt(n)
    if z < 0.27:
        return 1.0
    if z > 3.1:
        return 0.0
    # Series approximation: P(K <= z) ≈ 1 - 2*sum((-1)^(j-1)*exp(-2j²z²))
    total = 0.0
    for j in range(1, 20):
        term = ((-1) ** (j - 1)) * math.exp(-2 * j * j * z * z)
        total += term
        if abs(term) < 1e-10:
            break
    cdf = min(max(2 * total, 0.0), 1.0)
    return round(1.0 - cdf, 5)
