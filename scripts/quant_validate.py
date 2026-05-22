#!/usr/bin/env python3
"""
퀀트 전략 검증 파이프라인.

Walk-forward 검증 + Monte Carlo 강건성 + 승인 아티팩트 생성.
자동매수 실행 로직과 무관하며, paper_approved_params_{strategy}.json만 출력한다.

사용법:
  python scripts/quant_validate.py                          # baseline + quant 모두
  python scripts/quant_validate.py --strategy baseline
  python scripts/quant_validate.py --strategy quant
  python scripts/quant_validate.py --start 2022-01-01 --end 2024-12-31
  python scripts/quant_validate.py --top-n 50 --train-days 120 --test-days 30
  python scripts/quant_validate.py --dry                   # 더미 데이터로 로직만 검증
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

# 프로젝트 루트를 sys.path에 추가
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
_log = logging.getLogger("quant_validate")

OUTPUT_DIR = ROOT / "reports" / "quant"

# 기본 그리드 (완전 그리드는 오래 걸리므로 실전 권장 범위만)
_DEFAULT_GAP_GRID   = (-1.5, -2.0, -2.5, -3.0)
_DEFAULT_RSI_GRID   = (25.0, 30.0, 35.0)
_DEFAULT_TP_GRID    = (2.0, 3.0, 4.0)
_DEFAULT_SL_GRID    = (1.5, 2.0, 2.5)

# KRX 상위 30 폴백 유니버스 (네트워크 없을 때)
_KOSPI_TOP30 = [
    "005930", "000660", "207940", "005380", "000270",
    "068270", "105560", "055550", "012330", "003550",
    "066570", "028260", "051910", "035420", "035720",
    "009150", "096770", "032830", "017670", "030200",
    "010950", "034730", "086790", "006400", "018260",
    "003670", "011200", "000810", "033780", "316140",
]


def _parse_date(s: str) -> date:
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SystemExit(f"날짜 형식 오류: {s} (YYYY-MM-DD)") from exc


def _load_universe(top_n: int) -> list[str]:
    """pykrx 거래대금 상위 N 종목 조회. 실패 시 KOSPI TOP30 폴백."""
    try:
        from pykrx import stock as krx
        today = date.today().strftime("%Y%m%d")
        df = krx.get_market_trading_value_by_ticker(today, market="ALL")
        if df is not None and not df.empty:
            df = df.sort_values("거래대금", ascending=False)
            tickers = [str(t).zfill(6) for t in df.index[:top_n]]
            if tickers:
                _log.info("pykrx 거래대금 상위 %d종목 로드", len(tickers))
                return tickers
    except Exception as exc:
        _log.warning("유니버스 조회 실패 — KOSPI TOP30 폴백: %s", exc)
    return _KOSPI_TOP30[:top_n]


def _run_strategy_validation(
    strategy_name: str,
    strategy_cls,
    tickers: list[str],
    start_date: date,
    end_date: date,
    *,
    train_days: int,
    test_days: int,
    initial_capital: float,
    order_amount: float,
    max_positions: int,
    mc_sims: int,
    output_dir: Path,
) -> dict:
    """단일 전략에 대한 전체 검증 파이프라인을 실행하고 결과 dict를 반환한다."""
    from src.backtest import (
        walk_forward_gapdown_rsi,
        optimize_gapdown_rsi,
        monte_carlo_simulation,
        evaluate_approval,
        write_approval_artifact,
    )
    from src.backtest.engine import BacktestEngine
    from src.backtest.optimizer import _load_ohlcv_once

    _log.info("=" * 60)
    _log.info("전략: %s | %s ~ %s | 종목 %d개", strategy_name, start_date, end_date, len(tickers))
    _log.info("=" * 60)

    # ── 1. Walk-forward 검증 ──────────────────────────────────────────────
    _log.info("[1/3] Walk-forward 검증 시작 (train=%dd test=%dd)...", train_days, test_days)
    rows, summary = walk_forward_gapdown_rsi(
        tickers,
        start_date,
        end_date,
        output_dir=output_dir,
        initial_capital=initial_capital,
        order_amount=order_amount,
        max_positions=max_positions,
        train_days=train_days,
        test_days=test_days,
        strategy_cls=strategy_cls,
        gap_grid=_DEFAULT_GAP_GRID,
        rsi_grid=_DEFAULT_RSI_GRID,
        take_profit_grid=_DEFAULT_TP_GRID,
        stop_loss_grid=_DEFAULT_SL_GRID,
    )

    _log.info(
        "  윈도우=%d | 수익창출=%d | 강건성=%.0f%% | avg_return=%+.2f%% | corr=%.2f",
        summary.windows, summary.profitable_windows,
        summary.robustness_score * 100,
        summary.avg_test_return_pct,
        summary.train_test_correlation,
    )

    best_param = {
        "gap_threshold_pct":  summary.most_common_gap,
        "rsi_buy_threshold":  summary.most_common_rsi,
    }

    # Walk-forward에서 most_common gap/rsi 기반으로 TP/SL 최적화 결과에서 보완
    _log.info("[2/3] 그리드 최적화 (최우수 파라미터 확인)...")
    opt_rows = optimize_gapdown_rsi(
        tickers,
        start_date,
        end_date,
        output_dir=output_dir,
        initial_capital=initial_capital,
        order_amount=order_amount,
        max_positions=max_positions,
        strategy_cls=strategy_cls,
        gap_grid=_DEFAULT_GAP_GRID,
        rsi_grid=_DEFAULT_RSI_GRID,
        take_profit_grid=_DEFAULT_TP_GRID,
        stop_loss_grid=_DEFAULT_SL_GRID,
    )
    if opt_rows:
        bp = opt_rows[0].params
        best_param = {
            "gap_threshold_pct":  bp.gap_threshold_pct,
            "rsi_buy_threshold":  bp.rsi_buy_threshold,
            "take_profit_pct":    bp.take_profit_pct,
            "stop_loss_pct":      bp.stop_loss_pct,
        }
        _log.info(
            "  최우수: gap=%.1f RSI=%.0f TP=%.1f SL=%.1f | score=%.2f CAGR=%.2f%% MDD=%.2f%%",
            bp.gap_threshold_pct, bp.rsi_buy_threshold,
            bp.take_profit_pct, bp.stop_loss_pct,
            opt_rows[0].score, opt_rows[0].cagr_pct, opt_rows[0].mdd_pct,
        )

    # ── 3. Monte Carlo 강건성 검증 ────────────────────────────────────────
    mc_result = None
    _log.info("[3/3] Monte Carlo 검증 (%d회 순열)...", mc_sims)
    try:
        StrategyCls = strategy_cls or __import__(
            "src.backtest.strategy", fromlist=["GapDownRSIStrategy"]
        ).GapDownRSIStrategy
        strategy_inst = StrategyCls(
            gap_threshold_pct=best_param.get("gap_threshold_pct", -2.0),
            rsi_buy_threshold=best_param.get("rsi_buy_threshold", 30.0),
            take_profit_pct=best_param.get("take_profit_pct", 3.0),
            stop_loss_pct=best_param.get("stop_loss_pct", 2.0),
        )
        ohlcv_map = _load_ohlcv_once(tickers, start_date, end_date)
        engine = BacktestEngine(
            strategy=strategy_inst,
            initial_capital=initial_capital,
            order_amount=order_amount,
            max_positions=max_positions,
            tickers=tickers,
        )
        bt = engine.run_from_ohlcv(ohlcv_map, start_date, end_date)
        mc_result = monte_carlo_simulation(bt.trades, n_sims=mc_sims, initial_capital=initial_capital)
        _log.info(
            "  실제수익=%+.2f%% (랜덤 %d%%ile) | 랜덤우월=%.0f%% | MDD중앙=%.1f%% 95%%ile=%.1f%%",
            mc_result.actual_return_pct,
            mc_result.actual_return_percentile,
            mc_result.prob_outperform_actual * 100,
            mc_result.mdd_p50,
            mc_result.mdd_p95,
        )
    except Exception as exc:
        _log.warning("Monte Carlo 실패 (건너뜀): %s", exc)

    # ── 4. 승인 결정 ──────────────────────────────────────────────────────
    approval = evaluate_approval(summary, strategy_name, best_param)
    artifact_path = write_approval_artifact(approval, output_dir)

    _log.info("=" * 60)
    status_emoji = "✅" if approval.approval_status == "APPROVED" else "❌"
    _log.info(
        "%s 승인 결과: %s — %s",
        status_emoji, strategy_name, approval.approval_status,
    )
    if approval.rejection_reasons:
        for reason in approval.rejection_reasons:
            _log.info("  거부 사유: %s", reason)
    _log.info("  아티팩트: %s", artifact_path)
    _log.info("=" * 60)

    return {
        "strategy_name":    strategy_name,
        "approval_status":  approval.approval_status,
        "rejection_reasons": approval.rejection_reasons,
        "best_param_set":   best_param,
        "summary": {
            "windows":                summary.windows,
            "profitable_windows":     summary.profitable_windows,
            "robustness_score":       summary.robustness_score,
            "avg_test_return_pct":    summary.avg_test_return_pct,
            "avg_test_sharpe":        summary.avg_test_sharpe,
            "avg_test_mdd_pct":       summary.avg_test_mdd_pct,
            "total_test_trades":      summary.total_test_trades,
            "param_stability_pct":    summary.param_stability_pct,
            "train_test_correlation": summary.train_test_correlation,
        },
        "monte_carlo": {
            "actual_return_pct":        mc_result.actual_return_pct if mc_result else None,
            "actual_return_percentile": mc_result.actual_return_percentile if mc_result else None,
            "prob_outperform_actual":   mc_result.prob_outperform_actual if mc_result else None,
            "mdd_p50":                  mc_result.mdd_p50 if mc_result else None,
            "mdd_p95":                  mc_result.mdd_p95 if mc_result else None,
        } if mc_result else None,
        "artifact_path": str(artifact_path),
    }


def _run_dry(output_dir: Path) -> None:
    """네트워크 없이 로직만 검증하는 드라이런."""
    from src.backtest.approval import (
        APPROVAL_CRITERIA,
        ApprovalResult,
        evaluate_approval,
        write_approval_artifact,
    )
    from src.backtest.optimizer import WalkForwardSummary, WalkForwardRow, OptimizationParams

    _log.info("=== DRY RUN 모드 (더미 데이터로 로직 검증) ===")

    dummy_summary = WalkForwardSummary(
        windows=8,
        profitable_windows=6,
        robustness_score=0.75,
        avg_test_return_pct=2.34,
        avg_test_sharpe=0.82,
        avg_test_mdd_pct=4.21,
        total_test_trades=48,
        most_common_gap=-2.0,
        most_common_rsi=30.0,
        param_stability_pct=0.625,
        avg_train_score=18.5,
        train_test_correlation=0.31,
    )
    best_param = {
        "gap_threshold_pct": -2.0,
        "rsi_buy_threshold": 30.0,
        "take_profit_pct":   3.0,
        "stop_loss_pct":     2.0,
    }

    for strategy_name in ("gapdown_rsi [DRY]", "gapdown_rsi_quant [DRY]"):
        result = evaluate_approval(dummy_summary, strategy_name, best_param)
        path = write_approval_artifact(result, output_dir)
        _log.info("DRY 승인: %s → %s | 아티팩트: %s",
                  strategy_name, result.approval_status, path)

    # 거부 케이스도 검증
    low_summary = WalkForwardSummary(
        windows=4, profitable_windows=1, robustness_score=0.25,
        avg_test_return_pct=-1.2, avg_test_sharpe=-0.1, avg_test_mdd_pct=12.0,
        total_test_trades=10, most_common_gap=-2.0, most_common_rsi=30.0,
        param_stability_pct=0.15, avg_train_score=5.0, train_test_correlation=-0.2,
    )
    rejected = evaluate_approval(low_summary, "dry_reject_test", {})
    assert rejected.approval_status == "REJECTED", "거부 케이스 실패"
    assert len(rejected.rejection_reasons) >= 3, "거부 사유 부족"
    _log.info("DRY 거부 검증 통과 — 거부 사유 %d개", len(rejected.rejection_reasons))
    _log.info("=== DRY RUN 완료 ===")


def main() -> int:
    parser = argparse.ArgumentParser(description="퀀트 전략 검증 파이프라인")
    parser.add_argument("--strategy", choices=["baseline", "quant", "both"], default="both")
    parser.add_argument("--start", default=None, help="시작일 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="종료일 YYYY-MM-DD")
    parser.add_argument("--top-n", type=int, default=100, help="유니버스 상위 N종목")
    parser.add_argument("--train-days", type=int, default=180, help="학습 기간 (일)")
    parser.add_argument("--test-days", type=int, default=30, help="검증 기간 (일)")
    parser.add_argument("--capital", type=float, default=50_000_000, help="초기 자본 (원)")
    parser.add_argument("--order-amount", type=float, default=1_000_000, help="1회 주문 금액 (원)")
    parser.add_argument("--max-positions", type=int, default=5)
    parser.add_argument("--mc-sims", type=int, default=3_000, help="Monte Carlo 시뮬레이션 횟수")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR))
    parser.add_argument("--dry", action="store_true", help="더미 데이터로 로직만 검증")
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.dry:
        _run_dry(output_dir)
        return 0

    end_date = _parse_date(args.end) if args.end else date.today()
    start_date = _parse_date(args.start) if args.start else end_date - timedelta(days=365 * 2)

    tickers = _load_universe(args.top_n)
    _log.info("유니버스: %d종목 | 기간: %s ~ %s", len(tickers), start_date, end_date)

    from src.backtest.strategy import GapDownRSIStrategy, GapDownRSIQuantStrategy

    strategies_to_run: list[tuple[str, type | None]] = []
    if args.strategy in ("baseline", "both"):
        strategies_to_run.append(("gapdown_rsi", None))
    if args.strategy in ("quant", "both"):
        strategies_to_run.append(("gapdown_rsi_quant", GapDownRSIQuantStrategy))

    all_results: list[dict] = []
    for strategy_name, strategy_cls in strategies_to_run:
        try:
            result = _run_strategy_validation(
                strategy_name=strategy_name,
                strategy_cls=strategy_cls,
                tickers=tickers,
                start_date=start_date,
                end_date=end_date,
                train_days=args.train_days,
                test_days=args.test_days,
                initial_capital=args.capital,
                order_amount=args.order_amount,
                max_positions=args.max_positions,
                mc_sims=args.mc_sims,
                output_dir=output_dir,
            )
            all_results.append(result)
        except Exception as exc:
            _log.error("전략 검증 실패 [%s]: %s", strategy_name, exc, exc_info=True)
            all_results.append({
                "strategy_name":    strategy_name,
                "approval_status":  "ERROR",
                "rejection_reasons": [str(exc)],
                "best_param_set":   {},
            })

    # ── 종합 요약 저장 ─────────────────────────────────────────────────────
    summary_path = output_dir / f"validation_summary_{end_date:%Y%m%d}.json"
    summary_payload = {
        "validated_at":  datetime.now().isoformat(),
        "start_date":    start_date.isoformat(),
        "end_date":      end_date.isoformat(),
        "universe_size": len(tickers),
        "strategies":    all_results,
    }
    summary_path.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    _log.info("종합 요약 저장: %s", summary_path)

    # ── 최종 결과 출력 ─────────────────────────────────────────────────────
    _log.info("")
    _log.info("════════════════ 검증 완료 ════════════════")
    for r in all_results:
        emoji = "✅" if r["approval_status"] == "APPROVED" else "❌"
        _log.info("  %s %-30s → %s", emoji, r["strategy_name"], r["approval_status"])
    _log.info("═══════════════════════════════════════════")

    any_approved = any(r["approval_status"] == "APPROVED" for r in all_results)
    return 0 if any_approved else 2   # exit 2 = 모두 거부됨


if __name__ == "__main__":
    raise SystemExit(main())
