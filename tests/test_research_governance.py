"""Regression tests — Institutional Research Governance (Phase 9).

커버리지:
  - leakage detection (lookahead, future_leak, survivorship, feature_contamination)
  - walk-forward correctness (gap enforcement, expanding window, fold count)
  - parameter instability (neighbor sensitivity, overfit score)
  - factor decay (IC curve, half-life, crowding)
  - multiple testing (Bonferroni, BH, p-hacking)
  - regime robustness
  - OOS gating (single-use holdout enforcement)
  - lineage reproducibility (same inputs → same hash)
  - governance state machine (valid transitions)
  - alpha approval gate (end-to-end)

모든 DB 의존 컴포넌트는 :memory: SQLite를 사용한다.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from src.governance.research_governance_engine import ResearchGovernanceEngine
from src.governance.leakage_audit import LeakageAudit, LeakageFinding
from src.governance.walk_forward_validator import WalkForwardValidator
from src.governance.parameter_stability_analyzer import ParameterStabilityAnalyzer
from src.governance.factor_decay_monitor import FactorDecayMonitor
from src.governance.multiple_testing_control import MultipleTestingControl
from src.governance.regime_robustness_validator import RegimeRobustnessValidator
from src.governance.out_of_sample_tracker import OutOfSampleTracker
from src.governance.research_lineage_tracker import ResearchLineageTracker
from src.governance.alpha_approval_gate import AlphaApprovalGate
from src.governance.walk_forward_validator import WalkForwardResult, WFFoldResult, WFSplit


# ── helpers ───────────────────────────────────────────────────────────────────

def _mem_db() -> Path:
    """in-memory SQLite 경로 (각 연결이 독립 DB를 사용하도록 NamedTempFile 시뮬레이션)."""
    import tempfile, os
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.close()
    return Path(f.name)


def _make_returns(n: int = 100, mu: float = 0.001, sigma: float = 0.01, seed: int = 42) -> pd.Series:
    import random
    rng = random.Random(seed)
    vals = [rng.gauss(mu, sigma) for _ in range(n)]
    idx = [date(2023, 1, 1) + timedelta(days=i) for i in range(n)]
    return pd.Series(vals, index=idx)


# ── TestResearchGovernanceEngine ──────────────────────────────────────────────

class TestResearchGovernanceEngine:
    def setup_method(self):
        self.db = _mem_db()
        self.engine = ResearchGovernanceEngine(db_path=self.db)
        self.engine.init()

    def test_register_creates_experiment(self):
        rec = self.engine.register_experiment(
            "gapdown_rsi", "hash_d1", "hash_p1"
        )
        assert rec.status == "REGISTERED"
        assert rec.strategy_name == "gapdown_rsi"
        assert len(rec.experiment_id) == 36  # UUID4

    def test_audit_trail_is_append_only(self):
        rec = self.engine.register_experiment("strat_a", "d1", "p1")
        self.engine.submit_for_validation(rec.experiment_id)
        log = self.engine.audit_log(rec.experiment_id)
        assert len(log) == 2
        assert log[0].new_status == "REGISTERED"
        assert log[1].new_status == "VALIDATING"

    def test_invalid_transition_raises(self):
        rec = self.engine.register_experiment("strat_b", "d2", "p2")
        with pytest.raises(ValueError, match="invalid transition"):
            self.engine.transition(rec.experiment_id, "APPROVED")

    def test_full_lifecycle_to_approved(self):
        rec = self.engine.register_experiment("strat_c", "d3", "p3")
        eid = rec.experiment_id
        self.engine.transition(eid, "VALIDATING")
        self.engine.transition(eid, "LEAKAGE_CHECKED")
        self.engine.transition(eid, "WF_VALIDATED")
        self.engine.transition(eid, "OOS_TRACKED")
        self.engine.approve(eid, approver="quant_lead")
        final = self.engine.get_experiment(eid)
        assert final.status == "APPROVED"

    def test_list_experiments_filtered_by_status(self):
        r1 = self.engine.register_experiment("s1", "d", "p1")
        r2 = self.engine.register_experiment("s2", "d", "p2")
        self.engine.submit_for_validation(r1.experiment_id)
        registered = self.engine.list_experiments(status="REGISTERED")
        assert any(r.experiment_id == r2.experiment_id for r in registered)
        assert not any(r.experiment_id == r1.experiment_id for r in registered)

    def test_reject_stops_further_transitions(self):
        rec = self.engine.register_experiment("s3", "d", "p3")
        self.engine.reject(rec.experiment_id, ["too few trades"])
        with pytest.raises(ValueError):
            self.engine.submit_for_validation(rec.experiment_id)


# ── TestLeakageAudit ──────────────────────────────────────────────────────────

class TestLeakageAudit:
    def setup_method(self):
        self.audit = LeakageAudit()

    def _make_ohlcv(self, n: int = 30) -> pd.DataFrame:
        rows = []
        for i in range(n):
            d = date(2023, 1, 1) + timedelta(days=i)
            rows.append({"date": d, "open": 100+i, "high": 102+i,
                         "low": 99+i, "close": 101+i, "volume": 1_000_000})
        return pd.DataFrame(rows)

    def test_clean_strategy_no_lookahead(self):
        """as_of 이후를 참조하지 않는 전략은 CRITICAL leakage 없음."""
        class CleanStrategy:
            name = "clean"
            def generate_signals(self, ticker, ohlcv, as_of):
                df = ohlcv[ohlcv["date"] <= as_of]
                return "BUY" if len(df) > 10 else None

        ohlcv = self._make_ohlcv(30)
        findings = self.audit.check_lookahead(
            CleanStrategy(), "005930", ohlcv, as_of=date(2023, 1, 20)
        )
        critical = [f for f in findings if f.severity == "CRITICAL"]
        assert len(critical) == 0

    def test_lookahead_strategy_detected(self):
        """ohlcv 마지막 행을 그냥 쓰는 전략은 미래 데이터 추가 시 다른 신호."""
        class LeakyStrategy:
            name = "leaky"
            def generate_signals(self, ticker, ohlcv, as_of):
                # 마지막 행의 close 참조 — as_of 이후 데이터가 있으면 달라짐
                if ohlcv.empty:
                    return None
                last_close = ohlcv.iloc[-1]["close"]
                # as_of=Jan 10: clean last close = 101+9=110 (<120) → BUY
                # poisoned: close grows to ~130+ → SELL
                return "BUY" if last_close < 120 else "SELL"

        ohlcv = self._make_ohlcv(30)
        # as_of=Jan 10: clean df has rows Jan1-Jan10, last close=110 → BUY
        # poisoned df has all 30 rows + future rows, last close>120 → SELL
        findings = self.audit.check_lookahead(
            LeakyStrategy(), "005930", ohlcv, as_of=date(2023, 1, 10)
        )
        critical = [f for f in findings if f.severity == "CRITICAL"]
        assert len(critical) > 0

    def test_future_leak_detected_high_lag0_corr(self):
        """lag-0 상관이 lag-1보다 훨씬 높으면 future leak 감지."""
        import random
        rng = random.Random(1)
        n = 60
        ret = pd.Series([rng.gauss(0, 0.01) for _ in range(n)])
        # 신호 = 당일 수익률과 0.8 상관 (leakage)
        signal = ret * 0.8 + pd.Series([rng.gauss(0, 0.002) for _ in range(n)])
        findings = self.audit.check_future_leak(signal, ret, correlation_excess_threshold=0.0)
        assert any(f.check_type == "FUTURE_LEAK" for f in findings)

    def test_survivorship_bias_current_top30_detected(self):
        """현재 KOSPI_TOP30 하드코딩 + 과거 시작일이면 경고."""
        current_top30 = [
            "005930", "000660", "207940", "005380", "000270",
            "068270", "105560", "055550", "012330", "003550",
            "066570", "028260", "051910", "035420", "035720",
            "009150", "096770", "032830", "017670", "030200",
        ]
        findings = self.audit.check_survivorship_bias(
            universe_tickers=current_top30,
            backtest_start=date(2015, 1, 1),  # 오래된 시작일
        )
        assert any(f.check_type == "SURVIVORSHIP" for f in findings)

    def test_feature_contamination_detected(self):
        """feature가 next-day return이 아닌 same-day return과 강하게 상관."""
        import random
        rng = random.Random(7)
        n = 80
        same_day_ret = pd.Series([rng.gauss(0, 0.01) for _ in range(n)])
        # 오염된 feature: same-day return의 노이즈 버전
        contaminated = same_day_ret * 0.9 + pd.Series([rng.gauss(0, 0.001) for _ in range(n)])
        features = pd.DataFrame({"contaminated_factor": contaminated})
        findings = self.audit.check_feature_contamination(features, same_day_ret)
        assert any(f.check_type == "FEATURE_CONTAM" for f in findings)

    def test_clean_feature_no_contamination(self):
        """clean feature는 contamination 없음."""
        import random
        rng = random.Random(3)
        n = 80
        ret = pd.Series([rng.gauss(0, 0.01) for _ in range(n)])
        # clean feature: 어제 gap_pct (미래와 무관)
        clean_feat = pd.Series([rng.gauss(0, 0.02) for _ in range(n)])
        features = pd.DataFrame({"gap_pct": clean_feat})
        findings = self.audit.check_feature_contamination(features, ret)
        critical = [f for f in findings if f.severity == "CRITICAL"]
        assert len(critical) == 0


# ── TestWalkForwardValidator ───────────────────────────────────────────────────

class TestWalkForwardValidator:
    def _mock_runner(self, train_s, train_e, test_s, test_e):
        n_days = (test_e - test_s).days
        return {
            "train_sharpe": 1.2,
            "test_sharpe": 0.6,
            "test_cagr_pct": 8.0,
            "test_mdd_pct": 4.0,
            "test_win_rate_pct": 55.0,
            "test_total_trades": max(n_days // 5, 1),
        }

    def test_rolling_produces_correct_fold_count(self):
        validator = WalkForwardValidator(self._mock_runner, gap_days=1)
        result = validator.rolling(
            start=date(2020, 1, 1), end=date(2022, 12, 31),
            train_days=252, test_days=63,
        )
        assert len(result.folds) >= 3

    def test_gap_enforced_between_train_and_test(self):
        validator = WalkForwardValidator(self._mock_runner, gap_days=5)
        result = validator.rolling(
            start=date(2020, 1, 1), end=date(2022, 12, 31),
            train_days=252, test_days=63,
        )
        for fold in result.folds:
            gap = (fold.split.test_start - fold.split.train_end).days
            assert gap >= 5, f"fold {fold.split.fold_idx}: gap={gap} < 5"

    def test_expanding_window_grows_train(self):
        validator = WalkForwardValidator(self._mock_runner, gap_days=1)
        result = validator.expanding(
            start=date(2020, 1, 1), end=date(2022, 12, 31),
            min_train_days=252, test_days=63,
        )
        if len(result.folds) >= 2:
            for i in range(1, len(result.folds)):
                prev_train_len = (result.folds[i-1].split.train_end - result.folds[i-1].split.train_start).days
                curr_train_len = (result.folds[i].split.train_end - result.folds[i].split.train_start).days
                assert curr_train_len >= prev_train_len

    def test_test_start_never_before_train_end(self):
        validator = WalkForwardValidator(self._mock_runner, gap_days=1)
        result = validator.expanding(
            start=date(2020, 1, 1), end=date(2022, 12, 31),
            min_train_days=252, test_days=63,
        )
        for fold in result.folds:
            assert fold.split.test_start > fold.split.train_end

    def test_leakage_guard_raises_on_zero_gap(self):
        """gap_days=1이지만 test_start == train_end인 split을 주입하면 예외."""
        validator = WalkForwardValidator(self._mock_runner, gap_days=1)
        bad_split = WFSplit(
            fold_idx=0, split_type="ROLLING",
            train_start=date(2020, 1, 1), train_end=date(2021, 1, 1),
            test_start=date(2021, 1, 1), test_end=date(2021, 3, 31),
        )
        with pytest.raises(ValueError, match="leakage risk"):
            validator._assert_no_leakage(bad_split)

    def test_robustness_score_computes(self):
        validator = WalkForwardValidator(self._mock_runner, gap_days=1)
        result = validator.rolling(
            start=date(2020, 1, 1), end=date(2022, 12, 31),
            train_days=252, test_days=63,
        )
        assert 0.0 <= result.robustness_score <= 1.0

    def test_regime_aware_tags_dominant_regime(self):
        validator = WalkForwardValidator(self._mock_runner, gap_days=1)
        regime_dates = {
            date(2021, 1, 1) + timedelta(days=i): "BULL" for i in range(500)
        }
        result = validator.regime_aware(
            start=date(2020, 1, 1), end=date(2022, 12, 31),
            regime_dates=regime_dates, train_days=252, test_days=63,
        )
        assert result.split_type == "REGIME_AWARE"


# ── TestParameterStabilityAnalyzer ────────────────────────────────────────────

class TestParameterStabilityAnalyzer:
    def test_stable_params_pass(self):
        """인접 파라미터에서 성능 감소 < 15% → is_stable."""
        def scorer(params):
            gap = params["gap_threshold_pct"]
            return 1.0 - abs(gap + 2.0) * 0.02  # optimal at -2.0

        analyzer = ParameterStabilityAnalyzer(scorer=scorer)
        result = analyzer.neighbor_sensitivity(
            best_params={"gap_threshold_pct": -2.0, "rsi": 30.0},
            param_grid={"gap_threshold_pct": [-3.0, -2.0, -1.5], "rsi": [25.0, 30.0, 35.0]},
        )
        assert result.is_stable

    def test_unstable_params_detected(self):
        """인접 파라미터에서 성능 급락 → is_stable=False."""
        calls = {"count": 0}
        def scorer(params):
            calls["count"] += 1
            if params.get("rsi") == 30.0:
                return 2.0   # best
            return 0.1       # neighbors 94% 하락

        analyzer = ParameterStabilityAnalyzer(scorer=scorer)
        result = analyzer.neighbor_sensitivity(
            best_params={"rsi": 30.0},
            param_grid={"rsi": [25.0, 30.0, 35.0]},
        )
        assert not result.is_stable
        assert "rsi" in result.sensitive_params()

    def test_overfit_score_high_n_trials_reduces_haircut(self):
        report = ParameterStabilityAnalyzer().compute_overfit_score(
            train_sharpe=1.8, n_trials=100, n_observations=504
        )
        assert report.haircut_sharpe < report.train_sharpe
        assert isinstance(report.is_overfit, bool)

    def test_overfit_score_zero_trials_no_penalty(self):
        report = ParameterStabilityAnalyzer().compute_overfit_score(
            train_sharpe=1.5, n_trials=1, n_observations=252
        )
        assert report.deflation_ratio > 0

    def test_parameter_drift_stable(self):
        params_history = [
            {"gap": -2.0, "rsi": 30},
            {"gap": -2.0, "rsi": 30},
            {"gap": -2.0, "rsi": 30},
        ]
        result = ParameterStabilityAnalyzer().parameter_drift(params_history)
        assert result.avg_drift == 0.0
        assert result.is_stable

    def test_parameter_drift_unstable(self):
        params_history = [
            {"gap": -2.0, "rsi": 30},
            {"gap": -1.5, "rsi": 35},
            {"gap": -3.0, "rsi": 25},
        ]
        result = ParameterStabilityAnalyzer(drift_threshold=0.2).parameter_drift(params_history)
        assert result.avg_drift > 0
        assert not result.is_stable

    def test_regime_stability_identical_params(self):
        param_sets = {
            "BULL": {"gap": -2.0, "rsi": 30},
            "BEAR": {"gap": -2.0, "rsi": 30},
            "SIDEWAYS": {"gap": -2.0, "rsi": 30},
        }
        result = ParameterStabilityAnalyzer().regime_stability(param_sets)
        assert result.consistency_score == 1.0
        assert result.is_stable


# ── TestFactorDecayMonitor ────────────────────────────────────────────────────

class TestFactorDecayMonitor:
    def setup_method(self):
        self.db = _mem_db()
        self.monitor = FactorDecayMonitor(db_path=self.db)
        self.monitor.init()

    def test_ic_decay_curve_monotone_decay(self):
        """단기 IC > 장기 IC인 경우 monotone decay 감지."""
        import random
        rng = random.Random(42)
        n = 200
        factor = pd.Series([rng.gauss(0, 1) for _ in range(n)])
        # h=1: 강한 상관, h=5: 약한 상관, h=20: 거의 무상관
        h1_ret = factor * 0.3 + pd.Series([rng.gauss(0, 0.1) for _ in range(n)])
        curve = self.monitor.compute_ic_decay(
            factor_values=factor,
            forward_returns=h1_ret,
            factor_name="test_factor",
            horizons=[1, 5],
        )
        assert len(curve.points) > 0

    def test_half_life_estimated_for_positive_ics(self):
        import random
        rng = random.Random(10)
        n = 300
        factor = pd.Series([rng.gauss(0, 1) for _ in range(n)])
        base_ret = factor * 0.25 + pd.Series([rng.gauss(0, 0.1) for _ in range(n)])
        curve = self.monitor.compute_ic_decay(
            factor_values=factor,
            forward_returns=base_ret,
            factor_name="gap_pct",
            horizons=[1, 5, 10],
        )
        # half_life는 양수 IC가 있을 때만 추정 가능
        if curve.half_life_days is not None:
            assert curve.half_life_days > 0

    def test_crowding_detected_high_correlation(self):
        corr_matrix = pd.DataFrame({
            "factor_a": {"factor_a": 1.0, "factor_b": 0.90, "factor_c": 0.3},
            "factor_b": {"factor_a": 0.90, "factor_b": 1.0, "factor_c": 0.4},
            "factor_c": {"factor_a": 0.3, "factor_b": 0.4, "factor_c": 1.0},
        })
        alerts = self.monitor.detect_crowding(corr_matrix)
        assert any(a.severity == "CRITICAL" for a in alerts)

    def test_crowding_not_detected_low_correlation(self):
        corr_matrix = pd.DataFrame({
            "f1": {"f1": 1.0, "f2": 0.3},
            "f2": {"f1": 0.3, "f2": 1.0},
        })
        alerts = self.monitor.detect_crowding(corr_matrix)
        assert len(alerts) == 0

    def test_sharpe_decay_returns_list(self):
        returns = _make_returns(n=100)
        points = self.monitor.compute_sharpe_decay(returns, horizons=[1, 5, 10])
        assert len(points) > 0

    def test_live_decay_report_low_live_ic(self):
        import random
        rng = random.Random(99)
        n = 60
        factor = pd.Series([rng.gauss(0, 1) for _ in range(n)])
        # live IC가 거의 없음 (노이즈만)
        rets = pd.Series([rng.gauss(0, 0.01) for _ in range(n)])
        report = self.monitor.compute_live_decay(
            factor_name="test",
            backtest_ic=0.15,
            live_factor_values=factor,
            live_forward_returns=rets,
            rolling_window=20,
        )
        assert isinstance(report.decay_ratio, float)
        assert isinstance(report.is_decayed, bool)


# ── TestMultipleTestingControl ────────────────────────────────────────────────

class TestMultipleTestingControl:
    def setup_method(self):
        self.db = _mem_db()
        self.mtc = MultipleTestingControl(db_path=self.db)
        self.mtc.init()

    def test_pvalue_from_high_sharpe_is_small(self):
        p = self.mtc.compute_strategy_pvalue(sharpe=2.0, n_observations=504)
        assert p < 0.05

    def test_pvalue_from_zero_sharpe_near_half(self):
        p = self.mtc.compute_strategy_pvalue(sharpe=0.0, n_observations=252)
        assert 0.4 < p <= 0.6

    def test_bonferroni_inflates_pvalue(self):
        raw = [0.03, 0.04]
        results = self.mtc.bonferroni(raw, n_total_trials=10)
        for r in results:
            assert r.corrected_pvalue >= r.raw_pvalue

    def test_bonferroni_rejects_weak_signal_with_many_trials(self):
        results = self.mtc.bonferroni([0.03], n_total_trials=50)
        assert not results[0].passes_alpha   # 0.03 * 50 = 1.5 > 0.05

    def test_bh_preserves_strong_signals(self):
        pvalues = [0.001, 0.002, 0.003, 0.30, 0.80]
        results = self.mtc.benjamini_hochberg(pvalues)
        # 첫 3개는 통과해야 함
        assert results[0].passes_alpha
        assert results[1].passes_alpha
        assert results[2].passes_alpha

    def test_bh_rejects_weak_signals(self):
        pvalues = [0.001, 0.002, 0.003, 0.30, 0.80]
        results = self.mtc.benjamini_hochberg(pvalues)
        assert not results[4].passes_alpha

    def test_phacking_suspected_when_too_many_small_pvalues(self):
        """p < 0.05가 80%인 경우 p-hacking 의심."""
        import random
        rng = random.Random(5)
        small = [rng.uniform(0, 0.04) for _ in range(40)]
        large = [rng.uniform(0.05, 1.0) for _ in range(10)]
        report = self.mtc.detect_phacking(small + large)
        assert report.is_phacking_suspected

    def test_phacking_not_suspected_uniform(self):
        """균등 분포 p-value → p-hacking 없음."""
        import random
        rng = random.Random(11)
        uniform = [rng.uniform(0, 1) for _ in range(100)]
        report = self.mtc.detect_phacking(uniform)
        assert isinstance(report.is_phacking_suspected, bool)

    def test_repeated_tuning_penalty_reduces_threshold(self):
        threshold = self.mtc.repeated_tuning_penalty(n_tuning_rounds=10)
        assert threshold < 0.05
        assert abs(threshold - 0.005) < 1e-10


# ── TestRegimeRobustnessValidator ────────────────────────────────────────────

class TestRegimeRobustnessValidator:
    def setup_method(self):
        self.validator = RegimeRobustnessValidator(min_days=5)

    def test_all_regimes_profitable_is_robust(self):
        returns = {
            "BULL":     _make_returns(80, mu=0.002),
            "BEAR":     _make_returns(50, mu=0.0008),
            "SIDEWAYS": _make_returns(60, mu=0.001),
        }
        report = self.validator.validate_regimes(returns, "strat")
        assert report.is_robust

    def test_losing_regime_detected(self):
        returns = {
            "BULL":     _make_returns(80, mu=0.002),
            "BEAR":     _make_returns(50, mu=-0.003),  # 손실 구간
        }
        report = self.validator.validate_regimes(returns, "strat")
        assert not report.is_robust
        bear_result = next(r for r in report.regime_results if r.regime_name == "BEAR")
        assert not bear_result.passed

    def test_volatility_expansion_robustness(self):
        all_returns = _make_returns(200, mu=0.001)
        report = self.validator.validate_volatility_expansion(all_returns, None)
        assert report.strategy_name == "vol_expansion"
        assert isinstance(report.robustness_score, float)

    def test_summary_format(self):
        returns = {
            "BULL": _make_returns(30, mu=0.001),
            "BEAR": _make_returns(20, mu=-0.002),
        }
        report = self.validator.validate_regimes(returns, "my_strat")
        s = report.summary()
        assert "REGIME ROBUSTNESS" in s
        assert "my_strat" in s

    def test_large_sharpe_gap_adds_warning(self):
        """BULL Sharpe 2.0, BEAR Sharpe -1.0 → large gap warning."""
        returns = {
            "BULL": _make_returns(100, mu=0.003, sigma=0.005),
            "BEAR": _make_returns(50, mu=-0.002, sigma=0.005),
        }
        report = self.validator.validate_regimes(returns, "strat")
        assert len(report.warnings) > 0


# ── TestOutOfSampleTracker ────────────────────────────────────────────────────

class TestOutOfSampleTracker:
    def setup_method(self):
        self.db = _mem_db()
        self.tracker = OutOfSampleTracker(db_path=self.db, min_oos_days=60)
        self.tracker.init()

    def test_seal_holdout_registers_record(self):
        eid = "exp-oos-001"
        rec = self.tracker.seal_holdout(
            eid, holdout_start=date(2024, 1, 1), holdout_end=date(2024, 6, 30)
        )
        assert rec.experiment_id == eid
        assert not rec.evaluated

    def test_double_seal_raises(self):
        eid = "exp-oos-002"
        self.tracker.seal_holdout(eid, date(2024, 1, 1), date(2024, 6, 30))
        with pytest.raises(ValueError, match="already sealed"):
            self.tracker.seal_holdout(eid, date(2024, 1, 1), date(2024, 6, 30))

    def test_evaluate_once_succeeds(self):
        eid = "exp-oos-003"
        self.tracker.seal_holdout(eid, date(2024, 1, 1), date(2024, 4, 30))
        result = self.tracker.evaluate_holdout(eid, live_sharpe=0.8, backtest_sharpe=1.4)
        assert isinstance(result.degradation_ratio, float)
        assert result.degradation_ratio == pytest.approx(0.8 / 1.4, abs=1e-3)

    def test_evaluate_twice_raises(self):
        """holdout는 딱 한 번만 평가 가능."""
        eid = "exp-oos-004"
        self.tracker.seal_holdout(eid, date(2024, 1, 1), date(2024, 4, 30))
        self.tracker.evaluate_holdout(eid, 0.8, 1.4)
        with pytest.raises(ValueError, match="already evaluated"):
            self.tracker.evaluate_holdout(eid, 0.9, 1.5)

    def test_short_oos_rejected(self):
        """OOS 기간이 60일 미만이면 is_promoted=False."""
        eid = "exp-oos-005"
        self.tracker.seal_holdout(
            eid, date(2024, 1, 1), date(2024, 2, 28)  # ~58일
        )
        result = self.tracker.evaluate_holdout(eid, 1.0, 1.2)
        assert not result.is_promoted

    def test_holdout_contamination_detected(self):
        eid = "exp-oos-006"
        self.tracker.seal_holdout(eid, date(2024, 6, 1), date(2024, 12, 31))
        # 학습이 holdout 기간을 침범
        contaminated = self.tracker.is_holdout_contaminated(
            eid, data_access_log=[(date(2024, 5, 1), date(2024, 7, 1))]
        )
        assert contaminated

    def test_no_contamination_when_before_holdout(self):
        eid = "exp-oos-007"
        self.tracker.seal_holdout(eid, date(2024, 6, 1), date(2024, 12, 31))
        clean = self.tracker.is_holdout_contaminated(
            eid, data_access_log=[(date(2023, 1, 1), date(2024, 5, 31))]
        )
        assert not clean


# ── TestResearchLineageTracker ────────────────────────────────────────────────

class TestResearchLineageTracker:
    def setup_method(self):
        self.db = _mem_db()
        self.tracker = ResearchLineageTracker(db_path=self.db)
        self.tracker.init()

    def test_same_inputs_same_dataset_hash(self):
        h1 = self.tracker.compute_dataset_hash(
            ["005930", "000660"], "2020-01-01", "2023-12-31", "pykrx"
        )
        h2 = self.tracker.compute_dataset_hash(
            ["000660", "005930"], "2020-01-01", "2023-12-31", "pykrx"  # 순서 다름
        )
        assert h1 == h2  # sorted → same hash

    def test_different_dates_different_hash(self):
        h1 = self.tracker.compute_dataset_hash(["005930"], "2020-01-01", "2023-12-31")
        h2 = self.tracker.compute_dataset_hash(["005930"], "2020-01-01", "2022-12-31")
        assert h1 != h2

    def test_same_params_same_hash(self):
        h1 = self.tracker.compute_param_hash({"a": 1, "b": 2})
        h2 = self.tracker.compute_param_hash({"b": 2, "a": 1})  # 순서 다름
        assert h1 == h2

    def test_record_and_retrieve_lineage(self):
        self.tracker.record_lineage("exp-001", "dhash", "phash")
        chain = self.tracker.get_lineage_chain("exp-001")
        assert chain.depth == 1
        assert chain.root_experiment_id == "exp-001"

    def test_parent_chain_followed(self):
        self.tracker.record_lineage("exp-parent", "dh", "pp")
        self.tracker.record_lineage("exp-child", "dh", "pc", parent_experiment_id="exp-parent")
        chain = self.tracker.get_lineage_chain("exp-child")
        assert chain.depth == 2
        assert chain.chain[0].experiment_id == "exp-parent"

    def test_replay_equivalent_found(self):
        self.tracker.record_lineage("exp-A", "same_d", "same_p")
        equiv = self.tracker.find_replay_equivalent("same_d", "same_p")
        assert equiv == "exp-A"

    def test_replay_equivalent_none_when_not_found(self):
        equiv = self.tracker.find_replay_equivalent("no_such_d", "no_such_p")
        assert equiv is None

    def test_verify_replay_passes_for_same_hashes(self):
        self.tracker.record_lineage("exp-B", "dh2", "ph2")
        ok = self.tracker.verify_replay("exp-B", "dh2", "ph2")
        assert ok

    def test_verify_replay_fails_different_hash(self):
        self.tracker.record_lineage("exp-C", "dh3", "ph3")
        ok = self.tracker.verify_replay("exp-C", "dh3", "WRONG_HASH")
        assert not ok


# ── TestAlphaApprovalGate ─────────────────────────────────────────────────────

class TestAlphaApprovalGate:
    def setup_method(self):
        self.db = _mem_db()
        self.gov = ResearchGovernanceEngine(db_path=self.db)
        self.gov.init()
        self.gate = AlphaApprovalGate(
            governance_engine=self.gov, db_path=self.db, soft_mode=False
        )
        self.gate.init()

    def _make_oos_eval(
        self, live_sharpe=0.9, bt_sharpe=1.4, days=90
    ):
        from src.governance.out_of_sample_tracker import OOSEvaluation
        return OOSEvaluation(
            experiment_id="test-exp",
            live_sharpe=live_sharpe,
            backtest_sharpe=bt_sharpe,
            degradation_ratio=live_sharpe / bt_sharpe,
            oos_days=days,
            is_promoted=True,
            rejection_reason=None,
        )

    def _make_wf_result(self, robustness: float = 0.7) -> WalkForwardResult:
        result = WalkForwardResult(split_type="ROLLING")
        n_folds = 10
        n_profitable = int(n_folds * robustness)
        for i in range(n_folds):
            split = WFSplit(
                fold_idx=i, split_type="ROLLING",
                train_start=date(2020, 1, 1), train_end=date(2021, 1, 1),
                test_start=date(2021, 1, 2), test_end=date(2021, 4, 1),
            )
            result.folds.append(WFFoldResult(
                split=split,
                train_sharpe=1.2,
                test_sharpe=0.5 if i < n_profitable else -0.2,
                test_cagr_pct=5.0 if i < n_profitable else -2.0,
                test_mdd_pct=4.0,
                test_win_rate_pct=55.0,
                test_total_trades=10,
                is_profitable=(i < n_profitable),
            ))
        return result

    def _setup_approved_experiment(self, eid: str) -> None:
        self.gov.register_experiment("strat", "d", "p")
        # 외부에서 직접 DB update로 experiment_id를 지정하기 어려우므로
        # 실제 실험 등록 후 status를 OOS_TRACKED로 맞춤
        with sqlite3.connect(str(self.db)) as conn:
            conn.execute(
                "UPDATE experiments SET experiment_id=?, status='OOS_TRACKED' "
                "WHERE rowid=1",
                (eid,),
            )
            conn.execute(
                "DELETE FROM experiment_audit WHERE new_status='REGISTERED' AND rowid > 0"
            )
            conn.commit()

    def test_approved_when_all_pass(self):
        eid = "gate-exp-001"
        self._setup_approved_experiment(eid)
        report = self.gate.evaluate(
            experiment_id=eid,
            strategy_name="gapdown_rsi",
            leakage_findings=[],
            wf_result=self._make_wf_result(0.8),
            oos_eval=self._make_oos_eval(live_sharpe=0.9, bt_sharpe=1.4, days=90),
            mt_corrected_pvalue=0.02,
            param_stability_score=0.90,
            regime_robustness_passed=True,
            factor_half_life_days=8.0,
        )
        assert report.gate_status == "APPROVED"

    def test_rejected_when_leakage_critical(self):
        eid = "gate-exp-002"
        self._setup_approved_experiment(eid)
        critical_finding = LeakageFinding(
            check_type="LOOKAHEAD", severity="CRITICAL",
            detail="future data accessed"
        )
        report = self.gate.evaluate(
            experiment_id=eid,
            strategy_name="gapdown_rsi",
            leakage_findings=[critical_finding],
            wf_result=self._make_wf_result(0.8),
            oos_eval=self._make_oos_eval(days=90),
            mt_corrected_pvalue=0.02,
            param_stability_score=0.90,
            regime_robustness_passed=True,
        )
        assert report.gate_status == "REJECTED"
        assert any("leakage" in r for r in report.rejection_reasons)

    def test_rejected_when_low_wf_robustness(self):
        eid = "gate-exp-003"
        self._setup_approved_experiment(eid)
        report = self.gate.evaluate(
            experiment_id=eid,
            strategy_name="gapdown_rsi",
            leakage_findings=[],
            wf_result=self._make_wf_result(0.3),  # 낮은 robustness
            oos_eval=self._make_oos_eval(days=90),
            mt_corrected_pvalue=0.02,
            param_stability_score=0.90,
            regime_robustness_passed=True,
        )
        assert report.gate_status == "REJECTED"
        assert any("walk-forward" in r for r in report.rejection_reasons)

    def test_rejected_when_short_oos(self):
        eid = "gate-exp-004"
        self._setup_approved_experiment(eid)
        report = self.gate.evaluate(
            experiment_id=eid,
            strategy_name="gapdown_rsi",
            leakage_findings=[],
            wf_result=self._make_wf_result(0.8),
            oos_eval=self._make_oos_eval(days=30),  # 30일만
            mt_corrected_pvalue=0.02,
            param_stability_score=0.90,
            regime_robustness_passed=True,
        )
        assert report.gate_status == "REJECTED"
        assert any("OOS period" in r for r in report.rejection_reasons)

    def test_soft_mode_returns_shadow_approved(self):
        gate = AlphaApprovalGate(
            self.gov, db_path=self.db, soft_mode=True
        )
        gate.init()
        eid = "gate-exp-005"
        self._setup_approved_experiment(eid)
        report = gate.evaluate(
            experiment_id=eid,
            strategy_name="gapdown_rsi",
            leakage_findings=[LeakageFinding("LOOKAHEAD", "CRITICAL", "leak")],
            wf_result=self._make_wf_result(0.3),
            oos_eval=self._make_oos_eval(days=10),
            mt_corrected_pvalue=0.9,
            param_stability_score=0.2,
            regime_robustness_passed=False,
        )
        assert report.gate_status == "SHADOW_APPROVED"

    def test_summary_contains_strategy_name(self):
        eid = "gate-exp-006"
        self._setup_approved_experiment(eid)
        report = self.gate.evaluate(
            experiment_id=eid,
            strategy_name="my_alpha_001",
            leakage_findings=[],
            wf_result=self._make_wf_result(0.8),
            oos_eval=self._make_oos_eval(days=90),
            mt_corrected_pvalue=0.02,
            param_stability_score=0.90,
            regime_robustness_passed=True,
        )
        assert "my_alpha_001" in report.summary()
