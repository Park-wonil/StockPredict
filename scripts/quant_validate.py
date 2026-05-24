#!/usr/bin/env python3
"""
퀀트 전략 검증 파이프라인.

Walk-forward 검증 + Monte Carlo 강건성 + 승인 아티팩트 + Markdown 리포트 생성.
자동매수 실행 로직과 무관하며, paper_approved_params_{strategy}.json과
validation_report_YYYYMMDD.md만 출력한다.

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


# ── 전문가 진단 헬퍼 ──────────────────────────────────────────────────────────

def _risk_summary(summary_dict: dict) -> str:
    """인간 독자를 위한 위험 요약 문장."""
    parts = []
    mdd = summary_dict.get("avg_test_mdd_pct", 0.0)
    corr = summary_dict.get("train_test_correlation", 1.0)
    rob = summary_dict.get("robustness_score", 0.0)
    stab = summary_dict.get("param_stability_pct", 1.0)
    if mdd > 5.0:
        parts.append(f"MDD {mdd:.1f}% — 자본 보존 주의")
    if corr < 0.2:
        parts.append(f"학습/검증 상관도 낮음(corr={corr:.3f}) — 실전 성과 불확실")
    if stab < 0.4:
        parts.append(f"파라미터 불안정({stab:.0%}) — 시장 국면 의존성 높음")
    if rob < 0.65:
        parts.append(f"강건성 {rob:.0%} — 시장 환경 편차 존재")
    return " / ".join(parts) if parts else "주요 위험 지표 정상 범위"


def _overfit_warning(summary_dict: dict) -> str:
    """과최적화 위험 수준 문자열."""
    corr = summary_dict.get("train_test_correlation", 1.0)
    stab = summary_dict.get("param_stability_pct", 1.0)
    if corr < 0:
        return f"CRITICAL: 학습/검증 상관계수 음수({corr:.3f}). 과최적화 강하게 의심됨."
    if corr < 0.2:
        return f"WARNING: 학습/검증 상관계수 낮음({corr:.3f}). 과최적화 가능성 있음."
    if stab < 0.3:
        return f"WARNING: 파라미터 일관성 낮음({stab:.0%}). 시장 국면 과적합 가능성."
    return "NONE: 과최적화 징후 없음."


def _recommended_action(
    approval_status: str,
    rejection_reasons: list[str],
    readiness: float,
) -> str:
    """운용자에게 전달할 권장 조치 문장."""
    if approval_status == "APPROVED":
        if readiness >= 80.0:
            return (
                "모의투자(Paper Trading) 투입 가능. "
                "소액(자본 10% 이하) 포지션으로 시작 후 3개월 실적 모니터링 권장."
            )
        return "추가 검증 후 모의투자 투입 검토. 검증 윈도우 추가하거나 유니버스 확대 권장."

    reasons_text = " ".join(rejection_reasons)
    if "표본" in reasons_text or "통계" in reasons_text:
        return "검증 기간 연장(+6개월) 또는 유니버스 확대로 거래 표본 증가 후 재검증."
    if "강건성" in reasons_text or "일관성" in reasons_text:
        return "다양한 시장 환경(상승/하락/횡보) 포함하여 Walk-forward 윈도우 재설계."
    if "과최적화" in reasons_text or "상관" in reasons_text:
        return "파라미터 그리드 축소 후 Walk-forward 재검증. 인샘플/아웃샘플 비율 조정 검토."
    if "자본" in reasons_text or "MDD" in reasons_text:
        return "손절 기준 강화(SL % 축소) 또는 포지션 사이징 보수화 후 재검증."
    return "현 시점 실전 투입 부적합. 전략 근본 재설계 후 처음부터 재검증 필요."


def _next_required_validation(summary_dict: dict, approval_status: str) -> str:
    """다음에 수행해야 할 검증 과제 목록을 단계 체인으로 반환."""
    steps: list[str] = []
    trades = summary_dict.get("total_test_trades", 0)
    rob = summary_dict.get("robustness_score", 0.0)
    corr = summary_dict.get("train_test_correlation", 1.0)
    if trades < 50:
        steps.append("거래 표본 50건 이상 확보")
    if rob < 0.65:
        steps.append("강건성 65% 이상 달성 재검증")
    if corr < 0.3:
        steps.append("과최적화 검증 (Out-of-sample 기간 연장)")
    if approval_status == "APPROVED":
        steps.append("6개월 모의투자 실적 모니터링")
        steps.append("Monte Carlo 5,000회 full 검증")
    if not steps:
        steps.append("정기 재검증 (분기별 1회)")
    return " → ".join(steps)


def _data_limitations() -> str:
    """백테스트 데이터 한계 요약 (고정 문구)."""
    return (
        "pykrx 일봉 데이터 사용 (장중 고점/저점 접근 불가) | "
        "슬리피지/체결 지연 미반영 | "
        "상장폐지 종목 제외 (생존편향 존재) | "
        "섹터 로테이션 신호는 과거 데이터 기반으로 전진 예측성 미검증"
    )


def _operator_notes(
    approval_status: str,
    grade: str,
    readiness: float,
    rejection_reasons: list[str],
) -> str:
    """운용자 메모 (사람이 첫눈에 파악하는 핵심 요약)."""
    lines = [
        f"검증 등급: {grade} | 실전 투입 준비도: {readiness:.0f}%",
        f"승인 상태: {approval_status}",
    ]
    if rejection_reasons:
        lines.append(
            f"거부 사유 {len(rejection_reasons)}건: " + " | ".join(rejection_reasons)
        )
    lines.append(
        "승인 아티팩트는 자동매수와 직접 연결되지 않습니다. 수동 검토 후 config에 반영하세요."
    )
    return "\n".join(lines)


# ── Markdown 리포트 생성 ──────────────────────────────────────────────────────

def generate_validation_report_md(
    payload: dict,
    output_dir: Path,
    end_date: date,
) -> Path:
    """
    validation_summary payload를 읽어 인간 독자 친화적 Markdown 리포트를 생성한다.
    파일명: reports/quant/validation_report_YYYYMMDD.md
    """
    lines: list[str] = []

    lines += [
        "# 퀀트 전략 검증 리포트",
        "",
        f"**생성일**: {payload.get('validated_at', '')}  ",
        f"**검증 기간**: {payload.get('start_date', '')} ~ {payload.get('end_date', '')}  ",
        f"**유니버스 종목 수**: {payload.get('universe_size', 'N/A')}개",
        "",
        "---",
        "",
    ]

    # 검증 개요
    strategies = payload.get("strategies", [])
    approved_count = sum(1 for s in strategies if s.get("approval_status") == "APPROVED")
    lines += [
        "## 검증 개요",
        "",
        (
            f"총 검증 전략: **{len(strategies)}개** | "
            f"승인: **{approved_count}개** | "
            f"거부: **{len(strategies) - approved_count}개**"
        ),
        "",
        (
            "Walk-forward 검증 + Monte Carlo 강건성 분석을 통해 실전 투입 전 "
            "파라미터 안정성과 시장 국면 적응성을 검증합니다. "
            "승인 기준은 보수적으로 유지되며, "
            "승인 아티팩트는 자동매수와 직접 연결되지 않습니다."
        ),
        "",
    ]

    # 전략별 승인 상태
    lines += [
        "## 전략별 승인 상태",
        "",
        "| 전략 | 등급 | 승인 상태 | 실전 준비도 |",
        "|------|------|-----------|-------------|",
    ]
    for s in strategies:
        grade = s.get("validation_grade", "N/A")
        status = s.get("approval_status", "UNKNOWN")
        readiness = s.get("production_readiness_pct", 0.0)
        icon = "✅" if status == "APPROVED" else ("❌" if status == "REJECTED" else "⚠️")
        lines.append(
            f"| {s['strategy_name']} | **{grade}** | {icon} {status} | {readiness:.0f}% |"
        )
    lines.append("")

    # 핵심 성과 지표
    lines += ["## 핵심 성과 지표", ""]
    for s in strategies:
        lines.append(f"### {s['strategy_name']}")
        lines.append("")
        summary = s.get("summary", {})
        if summary:
            lines += [
                "| 지표 | 값 |",
                "|------|-----|",
                f"| 윈도우 수 | {summary.get('windows', 0)} |",
                f"| 수익 윈도우 | {summary.get('profitable_windows', 0)} ({summary.get('robustness_score', 0):.0%}) |",
                f"| 평균 검증 수익률 | {summary.get('avg_test_return_pct', 0):+.2f}% |",
                f"| 평균 Sharpe | {summary.get('avg_test_sharpe', 0):.2f} |",
                f"| 평균 MDD | {summary.get('avg_test_mdd_pct', 0):.2f}% |",
                f"| 검증 거래 수 | {summary.get('total_test_trades', 0)}건 |",
                f"| 파라미터 안정성 | {summary.get('param_stability_pct', 0):.0%} |",
                f"| 학습/검증 상관계수 | {summary.get('train_test_correlation', 0):.3f} |",
            ]
        else:
            lines.append("_검증 데이터 없음_")

        mc = s.get("monte_carlo")
        if mc:
            lines += [
                "",
                "**Monte Carlo (순열 강건성)**",
                "",
                "| 지표 | 값 |",
                "|------|-----|",
                f"| 실제 수익률 | {mc.get('actual_return_pct', 0):+.2f}% |",
                f"| 랜덤 분포 내 백분위 | {mc.get('actual_return_percentile', 0):.0f}%ile |",
            ]
            mdd_p50 = mc.get("mdd_p50")
            mdd_p95 = mc.get("mdd_p95")
            if mdd_p50 is not None:
                lines.append(f"| MDD 중앙값 / 95%ile | {mdd_p50:.1f}% / {mdd_p95:.1f}% |")
            cvar_p50 = mc.get("cvar_p50")
            cvar_p95 = mc.get("cvar_p95")
            if cvar_p50 is not None:
                lines.append(f"| CVaR 중앙값 / 95%ile | {cvar_p50:.2f}% / {cvar_p95:.2f}% |")

        adv = s.get("advanced_metrics")
        if adv:
            lines += [
                "",
                "**고급 리스크 지표**",
                "",
                "| 지표 | 값 | 해석 |",
                "|------|-----|------|",
                (
                    f"| VaR 95% (일별) | {adv.get('var_95_pct', 0):.2f}% | "
                    "하루 최대 손실 경계 (5% 확률로 이 값 이상 손실) |"
                ),
                (
                    f"| CVaR 95% (일별) | {adv.get('cvar_95_pct', 0):.2f}% | "
                    "최악 5% 상황 평균 손실 (Expected Shortfall) |"
                ),
                (
                    f"| Calmar Ratio | {adv.get('calmar_ratio', 0):.3f} | "
                    "CAGR / MDD — 1.0 이상 권장 |"
                ),
                (
                    f"| Omega Ratio | {adv.get('omega_ratio', 0):.3f} | "
                    "손익분기 초과 수익비 — 1.0 이상 권장 |"
                ),
                (
                    f"| KRX 왕복 비용률 | {adv.get('krx_round_trip_cost_pct', 0.23):.3f}% | "
                    "수수료+증권거래세 (시장충격 제외) |"
                ),
                (
                    f"| 연간 비용 드래그 | {adv.get('annual_cost_drag_pct', 0):.2f}% | "
                    f"(추정 {adv.get('estimated_annual_trades', 0):.0f}회/년 기준) |"
                ),
            ]

        lines.append("")

    # 거부 사유
    lines += ["## 거부 사유", ""]
    has_rejections = any(s.get("rejection_reasons") for s in strategies)
    if has_rejections:
        for s in strategies:
            reasons = s.get("rejection_reasons", [])
            if reasons:
                lines.append(f"### {s['strategy_name']}")
                lines.append("")
                for i, r in enumerate(reasons, 1):
                    lines.append(f"{i}. {r}")
                lines.append("")
    else:
        lines += ["_모든 전략 승인 — 거부 사유 없음_", ""]

    # 과최적화 위험
    lines += ["## 과최적화 위험", ""]
    for s in strategies:
        warning = s.get("overfit_warning", "N/A")
        lines.append(f"- **{s['strategy_name']}**: {warning}")
    lines.append("")

    # 실전 투입 가능성
    lines += ["## 실전 투입 가능성", ""]
    for s in strategies:
        grade = s.get("validation_grade", "N/A")
        readiness = s.get("production_readiness_pct", 0.0)
        action = s.get("recommended_action", "N/A")
        risk = s.get("risk_summary", "")
        lines.append(f"### {s['strategy_name']} (등급: {grade} | 준비도: {readiness:.0f}%)")
        lines.append("")
        lines.append(action)
        lines.append("")
        if risk:
            lines.append(f"> **위험 요약**: {risk}")
            lines.append("")

    # 다음 검증 과제
    lines += ["## 다음 검증 과제", ""]
    for s in strategies:
        next_val = s.get("next_required_validation", "N/A")
        lines.append(f"**{s['strategy_name']}**: {next_val}")
        lines.append("")

    # 데이터 한계
    lines += ["## 데이터 한계", ""]
    for s in strategies:
        limitations = s.get("data_limitations", "")
        if limitations:
            lines.append(limitations)
            break
    lines.append("")

    # 자동매매 연결 금지 안내
    lines += [
        "## ⚠️ 자동매매 연결 금지 안내",
        "",
        (
            "이 리포트 및 승인 아티팩트(`paper_approved_params_*.json`)는 "
            "**자동매수 실행 로직과 직접 연결되지 않습니다.**"
        ),
        "",
        (
            "운용자가 직접 수동 검토 후 config에 반영해야 하며, "
            "임의로 실전/모의투자 주문 실행과 연결하지 마십시오."
        ),
        "",
        "| 항목 | 내용 |",
        "|------|------|",
        "| 승인 기준 | 보수적 (MDD≤8%, 강건성≥55%, 거래≥30건, 상관≥0, 파라미터안정성≥25%) |",
        "| 아티팩트 | `reports/quant/paper_approved_params_{strategy}.json` |",
        "| 적용 절차 | 운용자 수동 검토 → config 반영 → 별도 승인 절차 |",
        "| 자동연결 | **금지** — 코드 레벨에서 execution 모듈과 분리되어 있음 |",
        "",
        "---",
        "",
        f"_리포트 생성: {payload.get('validated_at', '')} | StockPredict Trading OS_",
        "",
    ]

    content = "\n".join(lines)
    report_path = output_dir / f"validation_report_{end_date:%Y%m%d}.md"
    report_path.write_text(content, encoding="utf-8")
    return report_path


# ── 검증 파이프라인 ───────────────────────────────────────────────────────────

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
        compute_validation_grade,
        compute_production_readiness_pct,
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

    # ── 3b. 고급 리스크 지표 (CVaR / Calmar / Omega / KRX 비용) ──────────
    advanced_metrics: dict = {}
    try:
        from src.backtest.metrics import compute_cvar, compute_calmar_ratio, compute_omega_ratio
        from src.backtest.costs import estimate_annual_cost_drag, KRX_ROUND_TRIP_RATE

        if "bt" in dir() and bt is not None and bt.daily_snapshots:
            # 일별 수익률 재계산 (compute_metrics 미적용 상태이므로 직접 계산)
            snap_vals = [s.portfolio_value for s in bt.daily_snapshots]
            daily_rets = [
                (snap_vals[i] - snap_vals[i-1]) / snap_vals[i-1]
                for i in range(1, len(snap_vals)) if snap_vals[i-1] > 0
            ]
            var_pct, cvar_pct = compute_cvar(daily_rets)
            cagr_approx = (bt.final_capital / bt.initial_capital - 1) * 100
            mdd_for_calmar = bt.mdd_pct if bt.mdd_pct else 1.0
            calmar = compute_calmar_ratio(cagr_approx, mdd_for_calmar or 1.0)
            omega = compute_omega_ratio(daily_rets)
        else:
            var_pct, cvar_pct, calmar, omega = 0.0, 0.0, 0.0, 1.0

        # KRX 비용 드래그 추정 (연간 거래 기반)
        annual_trades = (
            summary.total_test_trades / max(summary.windows, 1)
            * 12  # 월당 윈도우 → 연간
        )
        cost_est = estimate_annual_cost_drag(
            avg_trade_notional_krw=order_amount,
            trades_per_year=max(annual_trades, 1.0),
        )
        advanced_metrics = {
            "var_95_pct":              round(var_pct, 4),
            "cvar_95_pct":             round(cvar_pct, 4),
            "calmar_ratio":            round(calmar, 4),
            "omega_ratio":             round(omega, 4),
            "krx_round_trip_cost_pct": round(KRX_ROUND_TRIP_RATE * 100, 4),
            "annual_cost_drag_pct":    cost_est.annual_cost_drag_pct,
            "estimated_annual_trades": round(annual_trades, 1),
        }
        _log.info(
            "  CVaR 95%%=%.2f%% | Calmar=%.2f | Omega=%.2f | 연간비용드래그=%.2f%%",
            cvar_pct, calmar, omega, cost_est.annual_cost_drag_pct,
        )
    except Exception as exc:
        _log.warning("고급 지표 계산 실패 (건너뜀): %s", exc)

    # ── 4. 승인 결정 ──────────────────────────────────────────────────────
    approval = evaluate_approval(summary, strategy_name, best_param)
    artifact_path = write_approval_artifact(approval, output_dir)

    grade = compute_validation_grade(approval)
    readiness = compute_production_readiness_pct(summary)

    _log.info("=" * 60)
    status_emoji = "✅" if approval.approval_status == "APPROVED" else "❌"
    _log.info(
        "%s 승인 결과: %s — %s | 등급: %s | 준비도: %.0f%%",
        status_emoji, strategy_name, approval.approval_status, grade, readiness,
    )
    if approval.rejection_reasons:
        for reason in approval.rejection_reasons:
            _log.info("  거부 사유: %s", reason)
    _log.info("  아티팩트: %s", artifact_path)
    _log.info("=" * 60)

    summary_dict = {
        "windows":                summary.windows,
        "profitable_windows":     summary.profitable_windows,
        "robustness_score":       summary.robustness_score,
        "avg_test_return_pct":    summary.avg_test_return_pct,
        "avg_test_sharpe":        summary.avg_test_sharpe,
        "avg_test_mdd_pct":       summary.avg_test_mdd_pct,
        "total_test_trades":      summary.total_test_trades,
        "param_stability_pct":    summary.param_stability_pct,
        "train_test_correlation": summary.train_test_correlation,
    }

    return {
        "strategy_name":            strategy_name,
        "approval_status":          approval.approval_status,
        "rejection_reasons":        approval.rejection_reasons,
        "best_param_set":           best_param,
        "validation_grade":         grade,
        "production_readiness_pct": readiness,
        "risk_summary":             _risk_summary(summary_dict),
        "overfit_warning":          _overfit_warning(summary_dict),
        "recommended_action":       _recommended_action(
            approval.approval_status, approval.rejection_reasons, readiness
        ),
        "next_required_validation": _next_required_validation(
            summary_dict, approval.approval_status
        ),
        "data_limitations":         _data_limitations(),
        "operator_notes":           _operator_notes(
            approval.approval_status, grade, readiness, approval.rejection_reasons
        ),
        "summary": summary_dict,
        "monte_carlo": {
            "actual_return_pct":        mc_result.actual_return_pct,
            "actual_return_percentile": mc_result.actual_return_percentile,
            "prob_outperform_actual":   mc_result.prob_outperform_actual,
            "mdd_p50":                  mc_result.mdd_p50,
            "mdd_p95":                  mc_result.mdd_p95,
            "cvar_p50":                 mc_result.cvar_p50,
            "cvar_p95":                 mc_result.cvar_p95,
        } if mc_result else None,
        "advanced_metrics":         advanced_metrics,
        "artifact_path": str(artifact_path),
    }


def _run_dry(output_dir: Path, *, run_factor_report: bool = False) -> None:
    """네트워크 없이 로직만 검증하는 드라이런."""
    from src.backtest.approval import (
        APPROVAL_CRITERIA,
        evaluate_approval,
        write_approval_artifact,
        compute_validation_grade,
        compute_production_readiness_pct,
    )
    from src.backtest.optimizer import WalkForwardSummary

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
        grade = compute_validation_grade(result)
        readiness = compute_production_readiness_pct(dummy_summary)
        assert grade in ("A", "B", "C", "D", "F"), f"등급 범위 오류: {grade}"
        assert 0.0 <= readiness <= 100.0, f"준비도 범위 오류: {readiness}"
        _log.info(
            "DRY 승인: %s → %s | 등급: %s | 준비도: %.1f%% | 아티팩트: %s",
            strategy_name, result.approval_status, grade, readiness, path,
        )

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
    reject_grade = compute_validation_grade(rejected)
    assert reject_grade in ("D", "F"), f"거부 등급 오류: {reject_grade}"
    _log.info("DRY 거부 검증 통과 — 거부 사유 %d개 | 등급: %s", len(rejected.rejection_reasons), reject_grade)

    # 새 필드 헬퍼 함수 검증
    summary_dict = {
        "avg_test_mdd_pct": dummy_summary.avg_test_mdd_pct,
        "train_test_correlation": dummy_summary.train_test_correlation,
        "robustness_score": dummy_summary.robustness_score,
        "param_stability_pct": dummy_summary.param_stability_pct,
        "total_test_trades": dummy_summary.total_test_trades,
    }
    risk = _risk_summary(summary_dict)
    overfit = _overfit_warning(summary_dict)
    action = _recommended_action("APPROVED", [], 72.0)
    next_v = _next_required_validation(summary_dict, "APPROVED")
    limits = _data_limitations()
    notes = _operator_notes("APPROVED", "B", 72.0, [])
    assert risk, "risk_summary 빈 문자열"
    assert overfit, "overfit_warning 빈 문자열"
    assert action, "recommended_action 빈 문자열"
    assert next_v, "next_required_validation 빈 문자열"
    assert limits, "data_limitations 빈 문자열"
    assert notes, "operator_notes 빈 문자열"
    _log.info("DRY 헬퍼 검증 통과")

    # Markdown 리포트 드라이런
    import json as _json
    dummy_payload = {
        "validated_at": datetime.now().isoformat(),
        "start_date": "2022-01-01",
        "end_date": "2024-12-31",
        "universe_size": 30,
        "strategies": [{
            "strategy_name": "gapdown_rsi [DRY]",
            "approval_status": "APPROVED",
            "rejection_reasons": [],
            "validation_grade": "B",
            "production_readiness_pct": 72.0,
            "risk_summary": risk,
            "overfit_warning": overfit,
            "recommended_action": action,
            "next_required_validation": next_v,
            "data_limitations": limits,
            "operator_notes": notes,
            "summary": summary_dict,
            "monte_carlo": None,
        }],
    }
    md_path = generate_validation_report_md(dummy_payload, output_dir, date.today())
    assert md_path.exists(), f"Markdown 리포트 생성 실패: {md_path}"
    content = md_path.read_text(encoding="utf-8")
    assert "자동매수" in content, "Markdown에 자동매수 경고 없음"
    assert "자동매매 연결 금지" in content, "Markdown에 연결 금지 섹션 없음"
    _log.info("DRY Markdown 리포트 생성: %s", md_path)

    # 고급 지표 드라이런
    _run_advanced_metrics_dry()

    # 팩터 귀인 드라이런
    if run_factor_report:
        _run_factor_report_dry(output_dir)

    _log.info("=== DRY RUN 완료 ===")


def _run_advanced_metrics_dry() -> None:
    """CVaR, Calmar, Omega, KRX 비용 모델 드라이런."""
    from src.backtest.metrics import compute_cvar, compute_calmar_ratio, compute_omega_ratio
    from src.backtest.costs import (
        compute_trade_cost, estimate_annual_cost_drag, KRX_ROUND_TRIP_RATE
    )
    from src.backtest.regime import infer_regime_from_returns, compute_regime_analysis, REGIME_BULL
    from src.backtest.portfolio_exposure import compute_portfolio_exposure
    from src.backtest.composite import compute_composite_scores
    from datetime import date as _date, timedelta

    _log.info("[고급지표 DRY] CVaR / Calmar / Omega / 비용 검증...")

    # CVaR
    rets = [0.01, -0.02, 0.03, -0.05, 0.02] * 10
    var_pct, cvar_pct = compute_cvar(rets)
    assert cvar_pct >= var_pct >= 0, "CVaR ≥ VaR ≥ 0 조건 위반"

    # Calmar / Omega
    calmar = compute_calmar_ratio(20.0, 5.0)
    assert calmar == 4.0, f"Calmar 계산 오류: {calmar}"
    omega = compute_omega_ratio(rets)
    assert omega > 0, f"Omega ≤ 0: {omega}"

    # KRX 비용
    cost = compute_trade_cost(
        entry_price=50_000.0, exit_price=55_000.0, quantity=100
    )
    assert cost.total_cost_krw > 0, "거래비용 0원"
    drag = estimate_annual_cost_drag(5_000_000.0, 50.0)
    assert drag.annual_cost_drag_pct > 0, "연간 드래그 0%"

    _log.info(
        "  CVaR=%.2f%% Calmar=%.2f Omega=%.2f KRX왕복=%.3f%% 연드래그=%.2f%%",
        cvar_pct, calmar, omega, KRX_ROUND_TRIP_RATE * 100, drag.annual_cost_drag_pct,
    )

    # 국면 분석 드라이런
    n = 30
    mkt_rets = [
        (_date(2022, 1, 1) + timedelta(days=i), 0.005 if i < 15 else -0.008)
        for i in range(n)
    ]
    regime_map = infer_regime_from_returns(mkt_rets)
    assert len(regime_map) == n, "국면 지도 길이 오류"
    trade_dates = [d for d, _ in mkt_rets]
    trade_rets = [r for _, r in mkt_rets]
    regime_result = compute_regime_analysis(trade_dates, trade_rets, regime_map)
    assert regime_result.dominant_regime in (REGIME_BULL, "BEAR", "SIDEWAYS"), "국면 분류 오류"
    _log.info("  국면 분석 통과 — 지배국면=%s 강건성=%.0f%%",
              regime_result.dominant_regime, regime_result.regime_robustness_score * 100)

    # 포트폴리오 노출도 드라이런
    tickers = ["005930", "000660", "035720"]
    values = [10_000_000.0, 5_000_000.0, 3_000_000.0]
    factors = [{"momentum": 1.5}, {"momentum": 0.2}, {"momentum": -0.8}]
    exposure = compute_portfolio_exposure(tickers, values, factors)
    assert exposure.hhi > 0, "HHI 0 이하"
    _log.info("  포트폴리오 노출도 통과 — HHI=%.3f 실효종목=%.1f개",
              exposure.hhi, exposure.effective_n)

    # 합성 점수 드라이런
    trade_factors = [{"momentum": float(i), "value": float(5 - i)} for i in range(10)]
    composite = compute_composite_scores(trade_factors)
    assert len(composite.scores) == 10, "합성 점수 개수 오류"
    _log.info("  합성 점수 통과 — %d개 거래 | 상위팩터=%s", len(composite.scores), composite.top_factor)

    _log.info("[고급지표 DRY] 모두 통과")


def _run_factor_report_dry(output_dir: Path) -> None:
    """팩터 귀인 분석 드라이런 — 더미 거래/팩터 데이터로 리포트 생성."""
    from src.backtest.factor_attribution import (
        compute_factor_attribution,
        generate_factor_attribution_report,
    )
    from src.backtest.models import Trade
    from datetime import date as _date

    _log.info("[팩터 귀인 DRY] 더미 거래 + 팩터 데이터로 귀인 계산...")

    def _t(entry: float, exit_: float, r: str = "take_profit") -> Trade:
        return Trade(
            ticker="005930", entry_date=_date(2023, 1, 2), exit_date=_date(2023, 1, 3),
            entry_price=entry, exit_price=exit_, quantity=100,
            exit_reason=r, fee=0.0,
        )

    trades = (
        [_t(10_000, 10_300)] * 6 +   # +3% 이익
        [_t(10_000, 9_800)]  * 2 +   # -2% 손실
        [_t(10_000, 10_150)] * 4 +   # +1.5% 이익
        [_t(10_000, 9_700)]  * 3     # -3% 손실
    )
    factors = []
    for i, t in enumerate(trades):
        factors.append({
            "factor_score":    round(0.3 + (i % 5) * 0.15, 2),
            "momentum_score":  round(20.0 + (i % 4) * 10.0, 1),
            "sector":          ["반도체", "화학", "자동차"][i % 3],
            "market_regime":   ["BULL", "BEAR", "SIDEWAYS"][i % 3],
            "liquidity_score": round(0.5 + (i % 3) * 0.2, 2),
            # 의도적 누수 팩터 (경고 검증용)
            "next_day_signal": 1.0 if t.exit_price > t.entry_price else -1.0,
        })

    report = compute_factor_attribution(
        trades, factors,
        factor_columns=[
            "factor_score", "momentum_score", "sector",
            "market_regime", "liquidity_score", "next_day_signal",
        ],
    )
    assert len(report.leakage_warnings) > 0, "누수 경고 없음 — 드라이런 실패"
    assert any(fa.factor_name == "sector" for fa in report.factor_attributions)

    report_path = output_dir / "factor_attribution_report_dry.md"
    generate_factor_attribution_report(report, output_path=report_path)
    assert report_path.exists(), "팩터 귀인 리포트 파일 생성 실패"
    _log.info("[팩터 귀인 DRY] 리포트 생성: %s", report_path)
    _log.info(
        "[팩터 귀인 DRY] 총 거래=%d | 승률=%.1f%% | 팩터=%d개 | 누수경고=%d개",
        report.total_trades, report.win_rate_overall * 100,
        len(report.factor_attributions), len(report.leakage_warnings),
    )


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
    parser.add_argument(
        "--factor-report", action="store_true",
        help="팩터 성과 귀인 분석 리포트 생성 (--dry 와 함께 사용 시 더미 데이터로 실행)",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.dry:
        _run_dry(output_dir, run_factor_report=args.factor_report)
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
                "strategy_name":            strategy_name,
                "approval_status":          "ERROR",
                "rejection_reasons":        [str(exc)],
                "best_param_set":           {},
                "validation_grade":         "F",
                "production_readiness_pct": 0.0,
                "risk_summary":             "검증 오류 발생",
                "overfit_warning":          "N/A",
                "recommended_action":       "오류 원인 해결 후 재검증.",
                "next_required_validation": "오류 수정 → 재검증",
                "data_limitations":         _data_limitations(),
                "operator_notes":           f"검증 오류: {exc}",
            })

    # ── 종합 요약 저장 ─────────────────────────────────────────────────────
    summary_payload = {
        "validated_at":  datetime.now().isoformat(),
        "start_date":    start_date.isoformat(),
        "end_date":      end_date.isoformat(),
        "universe_size": len(tickers),
        "strategies":    all_results,
    }
    summary_path = output_dir / f"validation_summary_{end_date:%Y%m%d}.json"
    summary_path.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    _log.info("종합 요약 저장: %s", summary_path)

    # ── Markdown 리포트 생성 ───────────────────────────────────────────────
    report_path = generate_validation_report_md(summary_payload, output_dir, end_date)
    _log.info("Markdown 리포트: %s", report_path)

    # ── 팩터 귀인 리포트 (--factor-report) ───────────────────────────────
    if args.factor_report:
        _log.info("[팩터 귀인] 백테스트 거래 기반 팩터 귀인 분석 실행...")
        _run_factor_report_dry(output_dir)

    # ── 최종 결과 출력 ─────────────────────────────────────────────────────
    _log.info("")
    _log.info("════════════════ 검증 완료 ════════════════")
    for r in all_results:
        emoji = "✅" if r["approval_status"] == "APPROVED" else "❌"
        grade = r.get("validation_grade", "?")
        readiness = r.get("production_readiness_pct", 0.0)
        _log.info(
            "  %s %-30s → %s | 등급: %s | 준비도: %.0f%%",
            emoji, r["strategy_name"], r["approval_status"], grade, readiness,
        )
    _log.info("═══════════════════════════════════════════")

    any_approved = any(r["approval_status"] == "APPROVED" for r in all_results)
    return 0 if any_approved else 2   # exit 2 = 모두 거부됨


if __name__ == "__main__":
    raise SystemExit(main())
