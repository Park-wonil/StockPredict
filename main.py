#!/usr/bin/env python3
"""한국 주식 AI 투자 라운드테이블 — 6인 전문가 토론 보고서 생성기"""
import sys
import os
import argparse
import webbrowser
from pathlib import Path
from datetime import datetime

from dotenv import load_dotenv

load_dotenv()


def main():
    parser = argparse.ArgumentParser(
        description='한국 주식 AI 투자 라운드테이블 보고서 생성기',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
예시:
  python main.py 005930      # 삼성전자
  python main.py 000660      # SK하이닉스
  python main.py 035420      # NAVER
  python main.py 005380      # 현대차
  python main.py 051910      # LG화학
        """,
    )
    parser.add_argument('ticker', help='한국 주식 종목코드 (6자리, 예: 005930)')
    parser.add_argument('--output', '-o', default=None, help='출력 HTML 파일 경로 (기본: reports/ 폴더)')
    parser.add_argument('--no-open', action='store_true', help='완료 후 브라우저 자동 실행 비활성화')
    args = parser.parse_args()

    api_key = os.getenv('ANTHROPIC_API_KEY')
    if not api_key:
        print("오류: ANTHROPIC_API_KEY 환경변수가 설정되지 않았습니다.")
        print(".env 파일에 ANTHROPIC_API_KEY=sk-... 를 추가하거나")
        print("export ANTHROPIC_API_KEY=sk-... 로 설정하세요.")
        sys.exit(1)

    from src.data.fetcher import KoreanStockFetcher
    from src.analysis.metrics import compute_metrics
    from src.report.conversation import ConversationOrchestrator
    from src.report.html_report import generate_html_report

    ticker = args.ticker.strip().upper()

    _banner(f"🏛️  AI 투자 라운드테이블 분석 시작  |  종목: {ticker}")

    # ── 1. 데이터 수집 ───────────────────────────────────────
    print("📡 주식 데이터 수집 중...", flush=True)
    fetcher = KoreanStockFetcher(ticker)
    company_data = fetcher.get_all_data()

    company_name = (
        company_data['info'].get('longName') or
        company_data['info'].get('shortName') or
        ticker
    )
    print(f"   ✓ {company_name}  [{company_data['full_ticker']}]\n", flush=True)

    # ── 2. 재무 지표 계산 ────────────────────────────────────
    print("📊 재무 지표 계산 중...", flush=True)
    metrics = compute_metrics(company_data)
    _print_quick_metrics(metrics)

    # ── 3. AI 토론 실행 ──────────────────────────────────────
    print("\n🤖 6인 전문가 AI 토론을 시작합니다...")
    print("   각 전문가의 분석이 순서대로 진행됩니다.\n", flush=True)

    orchestrator = ConversationOrchestrator(api_key=api_key)

    def on_agent_start(agent):
        print(f"\n{'─'*64}")
        print(f"  {agent['emoji']}  {agent['name']}  |  {agent['role']}")
        print(f"{'─'*64}", flush=True)

    def on_text(agent, text):
        print(text, end='', flush=True)

    def on_agent_done(agent):
        print('\n', flush=True)

    conversation = orchestrator.run(
        ticker=ticker,
        company_data=company_data,
        metrics=metrics,
        on_agent_start=on_agent_start,
        on_text=on_text,
        on_agent_done=on_agent_done,
    )

    # ── 4. HTML 생성 ─────────────────────────────────────────
    print("📝 HTML 보고서 생성 중...", flush=True)
    current_date = datetime.now().strftime('%Y년 %m월 %d일')
    html = generate_html_report(
        ticker=ticker,
        company_name=company_name,
        conversation=conversation,
        metrics=metrics,
        current_date=current_date,
    )

    # ── 5. 파일 저장 ─────────────────────────────────────────
    output_dir = Path('reports')
    output_dir.mkdir(exist_ok=True)

    if args.output:
        output_path = Path(args.output)
    else:
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        output_path = output_dir / f"{ticker}_roundtable_{timestamp}.html"

    output_path.write_text(html, encoding='utf-8')
    print(f"   ✓ 저장 완료: {output_path.resolve()}", flush=True)

    if not args.no_open:
        print("🌐 브라우저에서 보고서를 열고 있습니다...", flush=True)
        webbrowser.open(output_path.resolve().as_uri())

    _banner(f"✅ 완료  |  {output_path.resolve()}")


def _banner(msg: str):
    width = max(len(msg) + 4, 64)
    print(f"\n{'═'*width}")
    print(f"  {msg}")
    print(f"{'═'*width}\n", flush=True)


def _print_quick_metrics(m: dict):
    price = m.get('current_price')
    mktcap = m.get('market_cap_formatted', 'N/A')
    pe = m.get('pe_ratio')
    pb = m.get('pb_ratio')
    op = m.get('operating_margin')
    name = m.get('company_name', '')

    print(f"   {name}")
    if price:
        print(f"   현재가: {price:,.0f}원  |  시가총액: {mktcap}", flush=True)
    if pe:
        print(f"   PER: {pe:.1f}x", end='')
    if pb:
        print(f"  PBR: {pb:.2f}x", end='')
    if op is not None:
        print(f"  영업이익률: {op:.1f}%", end='')
    if pe or pb or op is not None:
        print()


if __name__ == '__main__':
    main()
