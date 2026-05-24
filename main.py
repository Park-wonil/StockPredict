#!/usr/bin/env python3
"""한국 주식 AI 투자 라운드테이블 — 6인 전문가 토론 보고서 생성기."""
import sys
import os
import argparse
import webbrowser
from pathlib import Path
from datetime import datetime


_OPS_PASSTHROUGH_FLAGS = {
    "--test",
    "--status",
    "--check-kis",
    "--dashboard",
    "--dashboard-server",
    "--run-all",
    "--stream",
    "--validate-realtime",
    "--ai-committee",
    "--ai-candidates",
    "--ai-cost-plan",
    "--scan-once",
    "--offhours-prepare",
    "--ops-diagnose",
    "--quant-optimize",
    "--quant-walkforward",
}


def _delegate_ops_cli_if_needed(argv: list[str]) -> None:
    """Route Trading OS commands to trading_bot/main.py from the repo root."""
    if "--web" in argv:
        return
    if "--dry-run" not in argv and not any(arg in _OPS_PASSTHROUGH_FLAGS for arg in argv):
        return
    bot_main = Path(__file__).resolve().parent / "trading_bot" / "main.py"
    os.execv(sys.executable, [sys.executable, str(bot_main), *argv])


def _realtime_validation_result(
    counts: dict[str, int],
    expected: dict[str, int],
    error: str = "",
) -> tuple[bool, list[str]]:
    """Compatibility export for tests that import root main.py."""
    reasons: list[str] = []
    if error:
        reasons.append(error)
    if counts.get("trade", 0) < expected.get("trade", 0):
        reasons.append(
            f"trade events {counts.get('trade', 0)} < {expected.get('trade', 0)}"
        )
    if counts.get("orderbook", 0) < expected.get("orderbook", 0):
        reasons.append(
            f"orderbook events {counts.get('orderbook', 0)} < {expected.get('orderbook', 0)}"
        )
    return not reasons, reasons


def main():
    _delegate_ops_cli_if_needed(sys.argv[1:])
    parser = argparse.ArgumentParser(
        description="한국 주식 AI 투자 라운드테이블 보고서 생성기",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
예시:
  python main.py             # 통합 웹 서버 실행
  python main.py 005930      # 삼성전자
  python main.py 000660      # SK하이닉스
  python main.py 035420      # NAVER
  python main.py 005380      # 현대차
  python main.py 051910      # LG화학
        """,
    )
    parser.add_argument("ticker", nargs="?", help="한국 주식 종목코드 (6자리, 예: 005930)")
    parser.add_argument("--output", "-o", default=None, help="출력 HTML 파일 경로")
    parser.add_argument("--no-open", action="store_true", help="브라우저 자동 실행 비활성화")
    parser.add_argument("--web", action="store_true", help="통합 웹 서버 실행")
    parser.add_argument("--host", default="127.0.0.1", help="웹 서버 호스트")
    parser.add_argument("--port", type=int, default=8080, help="웹 서버 포트")
    parser.add_argument("--ops-port", type=int, default=8765, help="자동매매 대시보드 포트")
    parser.add_argument("--auto-trading", action="store_true", help="통합 웹과 자동매매 스케줄러를 함께 실행")
    parser.add_argument("--dry-run", action="store_true", help="통합 웹에서 자동매매 스케줄러를 DRY-RUN으로 실행")
    parser.add_argument("--paper-orders", action="store_true", help="자동매매 스케줄러에서 모의투자 주문 전송 허용")
    args = parser.parse_args()

    if args.web or not args.ticker:
        _run_web_server(
            args.host,
            args.port,
            args.ops_port,
            run_scheduler=args.auto_trading or args.paper_orders or args.dry_run,
            paper_orders=args.paper_orders,
        )
        return

    from src.core import config
    if not config.has_anthropic:
        print("오류: ANTHROPIC_API_KEY 환경변수가 설정되지 않았습니다.")
        print(".env 파일에 ANTHROPIC_API_KEY=sk-... 를 추가하세요.")
        sys.exit(1)

    from src.market import MarketDataFetcher
    from src.analytics.metrics import compute_metrics
    from src.ai.orchestrator import ConversationOrchestrator
    from src.dashboard.html_report import generate_html_report

    ticker = args.ticker.strip().upper()

    _banner(f"AI 투자 라운드테이블  |  종목: {ticker}")

    # ── 1. 시장 데이터 수집 ──────────────────────────────────────────────
    print("시장 데이터 수집 중...", flush=True)
    fetcher = MarketDataFetcher()
    bundle = fetcher.fetch(ticker)

    company_name = bundle.company.name
    quality = bundle.quality
    print(f"   [{bundle.summary.market.value}] {company_name}  |  "
          f"시세: {quality.price_source}  |  커버리지: {quality.price_coverage:.0%}", flush=True)

    if quality.warnings:
        for w in quality.warnings:
            print(f"   경고: {w}", flush=True)

    # ── 2. 재무 지표 계산 ────────────────────────────────────────────────
    print("재무 지표 계산 중...", flush=True)
    metrics = compute_metrics(bundle.legacy_dict)
    _print_quick_metrics(metrics)

    # ── 3. AI 토론 실행 ──────────────────────────────────────────────────
    print("\n6인 전문가 AI 토론을 시작합니다...")
    print("   각 전문가의 분석이 순서대로 진행됩니다.\n", flush=True)

    orchestrator = ConversationOrchestrator(api_key=config.anthropic_api_key)

    def on_agent_start(agent):
        print(f"\n{'─'*64}")
        print(f"  {agent['emoji']}  {agent['name']}  |  {agent['role']}")
        print(f"{'─'*64}", flush=True)

    def on_text(agent, text):
        print(text, end="", flush=True)

    def on_agent_done(agent):
        print("\n", flush=True)

    result = orchestrator.run(
        ticker=ticker,
        company_data=bundle.legacy_dict,
        metrics=metrics,
        on_agent_start=on_agent_start,
        on_text=on_text,
        on_agent_done=on_agent_done,
    )

    decision = result["decision"]
    conversation = result["conversation"]

    # ── 4. 최종 결정 요약 출력 ───────────────────────────────────────────
    _print_decision(decision)

    # ── 5. HTML 생성 및 저장 ─────────────────────────────────────────────
    print("HTML 보고서 생성 중...", flush=True)
    current_date = datetime.now().strftime("%Y년 %m월 %d일")
    html = generate_html_report(
        ticker=ticker,
        company_name=company_name,
        conversation=conversation,
        metrics=metrics,
        current_date=current_date,
        decision=decision,
    )

    output_dir = Path("reports")
    output_dir.mkdir(exist_ok=True)

    if args.output:
        output_path = Path(args.output)
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = output_dir / f"{ticker}_roundtable_{ts}.html"

    output_path.write_text(html, encoding="utf-8")
    print(f"   저장 완료: {output_path.resolve()}", flush=True)

    if not args.no_open:
        webbrowser.open(output_path.resolve().as_uri())

    _banner(f"완료  |  {output_path.resolve()}")


def _print_decision(decision) -> None:
    _SIGNAL_COLORS = {"BUY": "매수", "SELL": "매도", "HOLD": "보류", "NO_SIGNAL": "판단유보"}
    sig_kr = _SIGNAL_COLORS.get(decision.final_signal, decision.final_signal)
    print(f"\n{'═'*64}")
    print(f"  최종 의사결정: [{sig_kr}]  확신도: {decision.consensus_confidence:.0f}%")
    print(f"  리스크: {decision.composite_risk_score:.1f}/10  |  "
          f"최대비중: {decision.max_position_pct:.1f}%  |  "
          f"이견: {decision.disagreement_level}")
    print(f"  표결: BUY {decision.buy_count}  SELL {decision.sell_count}  "
          f"HOLD {decision.hold_count}  N/A {decision.no_signal_count}")
    if not decision.is_actionable:
        print("  ⚠  실행 불가 조건: 이견 과다 또는 리스크 임계값 초과")
    print(f"{'═'*64}\n", flush=True)


def _banner(msg: str):
    width = max(len(msg) + 4, 64)
    print(f"\n{'═'*width}")
    print(f"  {msg}")
    print(f"{'═'*width}\n", flush=True)


def _print_quick_metrics(m: dict):
    name = m.get("company_name", "")
    price = m.get("current_price")
    mktcap = m.get("market_cap_formatted", "N/A")
    pe = m.get("pe_ratio")
    pb = m.get("pb_ratio")
    op = m.get("operating_margin")

    print(f"   {name}")
    if price:
        print(f"   현재가: {price:,.0f}원  |  시가총액: {mktcap}", flush=True)
    parts = []
    if pe:
        parts.append(f"PER: {pe:.1f}x")
    if pb:
        parts.append(f"PBR: {pb:.2f}x")
    if op is not None:
        parts.append(f"영업이익률: {op:.1f}%")
    if parts:
        print(f"   {'  |  '.join(parts)}")


def _run_web_server(
    host: str,
    port: int,
    ops_port: int,
    *,
    run_scheduler: bool = False,
    paper_orders: bool = False,
) -> None:
    from web_app import app, ensure_fixed_local_port, start_ops_dashboard

    os.environ["PORT"] = str(port)
    os.environ["OPS_RUN_ALL"] = "true" if run_scheduler else "false"
    os.environ["OPS_PAPER_ORDERS"] = "true" if paper_orders else "false"
    os.environ["OPS_DASHBOARD_PORT"] = str(ops_port)

    internal_ops_port = ops_port
    if internal_ops_port == port:
        internal_ops_port = 8765 if port != 8765 else 8766

    start_ops_dashboard(
        host="127.0.0.1",
        preferred_port=internal_ops_port,
        run_scheduler=run_scheduler,
        paper_orders=paper_orders,
    )
    ops_mode = "자동매매 스케줄러"
    order_mode = "모의 주문 허용" if paper_orders else "DRY-RUN 주문 차단"
    if not run_scheduler:
        ops_mode = "대시보드만"
        order_mode = "주문 없음"
    print()
    print("═" * 64)
    print("  StockPredict 통합 웹")
    print(f"  통합 UI: http://localhost:{port}")
    print(f"  자동매매 대시보드: http://localhost:{port}/ops")
    print(f"  운영 모드: {ops_mode} | {order_mode}")
    print("  AI 라운드테이블과 운영 대시보드를 한 화면에서 확인합니다.")
    print("═" * 64)
    print()
    ensure_fixed_local_port(host, port)
    app.run(debug=False, threaded=True, host=host, port=port)


if __name__ == "__main__":
    main()
