#!/usr/bin/env python3
"""
백테스트 실행 스크립트.

사용법:
  python scripts/run_backtest.py                    # 기본 (2022-01-01 ~ 오늘)
  python scripts/run_backtest.py --start 2020-01-01 --end 2024-12-31
  python scripts/run_backtest.py --capital 5000000 --order-amount 500000
  python scripts/run_backtest.py --gap -3.0 --rsi 25
"""
import argparse
import sys
from datetime import date, datetime
from pathlib import Path

# 프로젝트 루트를 sys.path에 추가
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.backtest import BacktestEngine, GapDownRSIStrategy


def parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def main() -> None:
    parser = argparse.ArgumentParser(description="갭다운+RSI 전략 백테스트")
    parser.add_argument("--start", default="2022-01-01", type=parse_date)
    parser.add_argument("--end", default=date.today().isoformat(), type=parse_date)
    parser.add_argument("--capital", default=10_000_000, type=float, help="초기 자본 (원)")
    parser.add_argument("--order-amount", default=1_000_000, type=float, help="1회 주문금액 (원)")
    parser.add_argument("--max-positions", default=5, type=int)
    parser.add_argument("--gap", default=-2.0, type=float, help="갭다운 임계값 (음수, 예: -2.0)")
    parser.add_argument("--rsi", default=30.0, type=float, help="RSI 매수 임계값")
    parser.add_argument("--rsi-period", default=14, type=int)
    parser.add_argument("--take-profit", default=3.0, type=float, help="익절 % (양수)")
    parser.add_argument("--stop-loss", default=2.0, type=float, help="손절 % (양수)")
    parser.add_argument("--slippage", default=0.05, type=float, help="슬리피지 %%")
    parser.add_argument("--commission", default=0.015, type=float, help="편도 수수료 %% (매수/매도 각각)")
    parser.add_argument("--tax", default=0.18, type=float, help="증권거래세 %% (매도 시)")
    args = parser.parse_args()

    strategy = GapDownRSIStrategy(
        gap_threshold_pct=args.gap,
        rsi_period=args.rsi_period,
        rsi_buy_threshold=args.rsi,
        take_profit_pct=args.take_profit,
        stop_loss_pct=args.stop_loss,
    )

    engine = BacktestEngine(
        strategy=strategy,
        initial_capital=args.capital,
        order_amount=args.order_amount,
        max_positions=args.max_positions,
        slippage_pct=args.slippage,
        commission_pct=args.commission,
        tax_pct=args.tax,
    )

    print(f"\n{'='*55}")
    print(f"  갭다운+RSI 백테스트")
    print(f"  기간: {args.start} ~ {args.end}")
    print(f"  초기자본: {args.capital:,.0f}원  |  1회주문: {args.order_amount:,.0f}원")
    print(f"  갭 ≤ {args.gap}%  |  RSI ≤ {args.rsi}  |  익절 +{args.take_profit}%  |  손절 -{args.stop_loss}%")
    print(f"  수수료 {args.commission}%×2  |  거래세 {args.tax}%  (왕복 {args.commission*2+args.tax:.3f}%)")
    print("  검증 규율: RSI는 전일 종가까지만 사용, 당일 시가에는 슬리피지 반영")
    print(f"{'='*55}\n")

    result = engine.run(args.start, args.end)

    print("\n" + "="*55)
    print("  백테스트 결과")
    print("="*55)
    print(result.summary())
    print("="*55)

    if result.trades:
        print("\n최근 거래 10건:")
        print(f"{'날짜':<12} {'종목':<8} {'진입가':>8} {'청산가':>8} {'수익률':>8} {'사유'}")
        print("-" * 60)
        for t in result.trades[-10:]:
            print(
                f"{t.exit_date!s:<12} {t.ticker:<8} "
                f"{t.entry_price:>8,.0f} {t.exit_price:>8,.0f} "
                f"{t.pnl_pct:>+7.2f}%  {t.exit_reason}"
            )

    # 전략 평가 요약
    print("\n" + "="*55)
    print("  전략 평가")
    print("="*55)
    _evaluate(result)


def _evaluate(result) -> None:
    issues = []
    goods = []
    approval_blocks = []

    if result.cagr_pct is not None:
        if result.cagr_pct > 10:
            goods.append(f"CAGR {result.cagr_pct:+.1f}% — 시장 대비 우수")
        elif result.cagr_pct > 0:
            goods.append(f"CAGR {result.cagr_pct:+.1f}% — 플러스 수익")
        else:
            issues.append(f"CAGR {result.cagr_pct:+.1f}% — 손실 전략, 파라미터 재검토 필요")
            approval_blocks.append("장기 복리수익률이 양수로 검증되지 않음")

    if result.mdd_pct is not None:
        if result.mdd_pct > 20:
            issues.append(f"MDD {result.mdd_pct:.1f}% — 과도한 손실 구간, 손절폭 재검토")
            approval_blocks.append("최대낙폭이 전문 운용 승인 기준 초과")
        elif result.mdd_pct > 10:
            issues.append(f"MDD {result.mdd_pct:.1f}% — 허용 가능하나 주의")
        else:
            goods.append(f"MDD {result.mdd_pct:.1f}% — 손실 제어 양호")

    if result.sharpe_ratio is not None:
        if result.sharpe_ratio > 1.0:
            goods.append(f"Sharpe {result.sharpe_ratio:.2f} — 리스크 대비 수익 우수")
        elif result.sharpe_ratio > 0.5:
            goods.append(f"Sharpe {result.sharpe_ratio:.2f} — 보통")
        else:
            issues.append(f"Sharpe {result.sharpe_ratio:.2f} — 리스크 대비 수익 낮음")
            approval_blocks.append("리스크 조정 수익률 부족")

    if result.profit_factor is not None:
        if result.profit_factor > 1.5:
            goods.append(f"Profit Factor {result.profit_factor:.2f} — 수익/손실 비율 양호")
        elif result.profit_factor < 1.0:
            issues.append(f"Profit Factor {result.profit_factor:.2f} — 손실이 수익을 초과")
            approval_blocks.append("거래 기대값이 비용 차감 후 양수로 검증되지 않음")

    if result.total_trades < 30:
        issues.append(f"거래 횟수 {result.total_trades}회 — 통계적으로 불충분, 기간/유니버스 확장 필요")
        approval_blocks.append("표본 수 부족")

    for g in goods:
        print(f"  ✅ {g}")
    for i in issues:
        print(f"  ⚠️  {i}")

    if not approval_blocks:
        print("  → 전문 운용 관점 1차 통과. 그래도 워크포워드/OOS와 모의 체결 검증 후 증액.")
    else:
        print("  → 실전투자 승인 불가. 차단 사유:")
        for block in dict.fromkeys(approval_blocks):
            print(f"    - {block}")


if __name__ == "__main__":
    main()
