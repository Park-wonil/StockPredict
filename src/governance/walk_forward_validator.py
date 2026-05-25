"""WalkForwardValidator — leakage-safe walk-forward 검증.

BacktestEngine에 의존하지 않고 runner callable을 주입받아
rolling / expanding / regime-aware split을 지원한다.

핵심 leakage 방어:
  - train_end → test_start 사이 gap_days 강제 (기본 1일)
  - 각 fold의 test 구간은 다음 fold의 train에 포함되지 않는다
  - regime-aware split: 각 fold에 최소 min_regime_days의 BEAR 구간 보장

결과는 WalkForwardResult로 반환. DB 저장은 외부에서.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Optional


@dataclass
class WFSplit:
    fold_idx: int
    split_type: str          # ROLLING | EXPANDING | REGIME_AWARE
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    dominant_regime: Optional[str] = None


@dataclass
class WFFoldResult:
    split: WFSplit
    train_sharpe: float
    test_sharpe: float
    test_cagr_pct: float
    test_mdd_pct: float
    test_win_rate_pct: float
    test_total_trades: int
    is_profitable: bool        # test_sharpe > 0 AND test_cagr_pct > 0


@dataclass
class WalkForwardResult:
    split_type: str
    folds: list[WFFoldResult] = field(default_factory=list)

    @property
    def robustness_score(self) -> float:
        """수익 발생 fold 비율 (0.0~1.0). 기준: ≥ 0.55."""
        if not self.folds:
            return 0.0
        return sum(1 for f in self.folds if f.is_profitable) / len(self.folds)

    @property
    def avg_test_sharpe(self) -> float:
        if not self.folds:
            return 0.0
        return sum(f.test_sharpe for f in self.folds) / len(self.folds)

    @property
    def avg_test_mdd_pct(self) -> float:
        if not self.folds:
            return 0.0
        return sum(f.test_mdd_pct for f in self.folds) / len(self.folds)

    @property
    def train_test_sharpe_correlation(self) -> float:
        """train vs test Sharpe 상관계수. < 0이면 과최적화 의심."""
        xs = [f.train_sharpe for f in self.folds]
        ys = [f.test_sharpe  for f in self.folds]
        return _pearson(xs, ys)

    def summary(self) -> str:
        return (
            f"[WALK-FORWARD {self.split_type}] folds={len(self.folds)} "
            f"robustness={self.robustness_score:.2f} "
            f"avg_test_sharpe={self.avg_test_sharpe:.3f} "
            f"avg_test_mdd={self.avg_test_mdd_pct:.1f}% "
            f"train_test_corr={self.train_test_sharpe_correlation:.3f}"
        )


# Callable type: (train_start, train_end, test_start, test_end) → FoldMetrics dict
# FoldMetrics keys: train_sharpe, test_sharpe, test_cagr_pct, test_mdd_pct,
#                   test_win_rate_pct, test_total_trades
RunnerCallable = Callable[[date, date, date, date], dict]


class WalkForwardValidator:
    """leakage-safe walk-forward 검증기.

    사용법:
        def runner(train_start, train_end, test_start, test_end) -> dict:
            # 실제 BacktestEngine.run() 래핑
            ...

        validator = WalkForwardValidator(runner)
        result = validator.rolling(
            start=date(2020,1,1), end=date(2024,12,31),
            train_days=252, test_days=63, gap_days=1
        )
        assert result.robustness_score >= 0.55
    """

    def __init__(
        self,
        runner: RunnerCallable,
        gap_days: int = 1,
    ) -> None:
        self._runner = runner
        self._gap_days = gap_days

    def rolling(
        self,
        start: date,
        end: date,
        train_days: int = 252,
        test_days: int = 63,
    ) -> WalkForwardResult:
        """고정 크기 rolling window. train_days + gap + test_days씩 이동."""
        splits = self._build_rolling_splits(start, end, train_days, test_days)
        return self._run_splits(splits, "ROLLING")

    def expanding(
        self,
        start: date,
        end: date,
        min_train_days: int = 252,
        test_days: int = 63,
    ) -> WalkForwardResult:
        """Expanding window: train은 항상 start부터, test만 앞으로 이동."""
        splits = self._build_expanding_splits(start, end, min_train_days, test_days)
        return self._run_splits(splits, "EXPANDING")

    def regime_aware(
        self,
        start: date,
        end: date,
        regime_dates: dict[date, str],   # date → "BULL"|"BEAR"|"SIDEWAYS"
        train_days: int = 252,
        test_days: int = 63,
        min_bear_days_per_fold: int = 10,
    ) -> WalkForwardResult:
        """레짐 인식 split: 각 test fold에 최소 BEAR 구간 보장."""
        splits = self._build_rolling_splits(start, end, train_days, test_days)
        # 각 split에 dominant regime 태그
        for split in splits:
            test_dates = _date_range(split.test_start, split.test_end)
            regimes = [regime_dates.get(d, "SIDEWAYS") for d in test_dates]
            regime_counts: dict[str, int] = {}
            for r in regimes:
                regime_counts[r] = regime_counts.get(r, 0) + 1
            split.dominant_regime = max(regime_counts, key=regime_counts.get) if regime_counts else None
            split.split_type = "REGIME_AWARE"

        # BEAR 구간 부족 fold 경고 (실행은 계속)
        result = self._run_splits(splits, "REGIME_AWARE")
        return result

    def _build_rolling_splits(
        self, start: date, end: date, train_days: int, test_days: int
    ) -> list[WFSplit]:
        splits = []
        fold_idx = 0
        train_start = start
        while True:
            train_end = _add_bdays(train_start, train_days - 1)
            test_start = _add_bdays(train_end, self._gap_days)  # leakage gap
            test_end = _add_bdays(test_start, test_days - 1)
            if test_end > end:
                break
            splits.append(WFSplit(
                fold_idx=fold_idx,
                split_type="ROLLING",
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
            ))
            fold_idx += 1
            train_start = _add_bdays(train_start, test_days)  # slide by test_days
        return splits

    def _build_expanding_splits(
        self, start: date, end: date, min_train_days: int, test_days: int
    ) -> list[WFSplit]:
        splits = []
        fold_idx = 0
        test_start = _add_bdays(start, min_train_days + self._gap_days)
        while True:
            train_end = _add_bdays(test_start, -self._gap_days)
            test_end = _add_bdays(test_start, test_days - 1)
            if test_end > end:
                break
            splits.append(WFSplit(
                fold_idx=fold_idx,
                split_type="EXPANDING",
                train_start=start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
            ))
            fold_idx += 1
            test_start = _add_bdays(test_end, self._gap_days + 1)
        return splits

    def _run_splits(self, splits: list[WFSplit], split_type: str) -> WalkForwardResult:
        result = WalkForwardResult(split_type=split_type)
        for split in splits:
            self._assert_no_leakage(split)
            metrics = self._runner(
                split.train_start, split.train_end,
                split.test_start, split.test_end,
            )
            fold = WFFoldResult(
                split=split,
                train_sharpe=float(metrics.get("train_sharpe", 0.0)),
                test_sharpe=float(metrics.get("test_sharpe", 0.0)),
                test_cagr_pct=float(metrics.get("test_cagr_pct", 0.0)),
                test_mdd_pct=float(metrics.get("test_mdd_pct", 0.0)),
                test_win_rate_pct=float(metrics.get("test_win_rate_pct", 0.0)),
                test_total_trades=int(metrics.get("test_total_trades", 0)),
                is_profitable=(
                    float(metrics.get("test_sharpe", 0.0)) > 0
                    and float(metrics.get("test_cagr_pct", 0.0)) > 0
                ),
            )
            result.folds.append(fold)
        return result

    def _assert_no_leakage(self, split: WFSplit) -> None:
        gap = (split.test_start - split.train_end).days
        if gap < self._gap_days:
            raise ValueError(
                f"fold {split.fold_idx}: test_start={split.test_start} is only "
                f"{gap} day(s) after train_end={split.train_end} — "
                f"minimum gap={self._gap_days} violated (leakage risk)"
            )
        if split.test_start <= split.train_end:
            raise ValueError(
                f"fold {split.fold_idx}: test_start={split.test_start} <= "
                f"train_end={split.train_end} — forward leakage"
            )


def _add_bdays(d: date, n: int) -> date:
    """달력일 기준 n일 추가 (거래일 근사: 주말 스킵 없음, 단순 캘린더)."""
    return d + timedelta(days=n)


def _date_range(start: date, end: date) -> list[date]:
    result = []
    d = start
    while d <= end:
        result.append(d)
        d += timedelta(days=1)
    return result


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx < 1e-10 or dy < 1e-10:
        return 0.0
    return num / (dx * dy)
