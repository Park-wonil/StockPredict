# StockPredict Trading OS

한국 주식 시장(KOSPI/KOSDAQ)을 대상으로 한 **기관투자 수준의 퀀트 자동매매 시스템**.  
갭다운 반전 전략을 핵심으로, 리스크 우선 설계 원칙과 다중 안전장치를 갖추고 있다.

---

## 특징

| 영역 | 구현 내용 |
|------|-----------|
| **전략** | 갭다운(-2%) + RSI(14)≤30 + MACD·볼린저·StochRSI·VWRSI·CMF 다중 지표 |
| **실행** | KIS API WebSocket 실시간 체결가 → sub-second 손절 |
| **리스크** | 10개 체크 레이어, ATR 기반 손절, 2트랜치 익절, Half-Kelly 포지션 사이징 |
| **백테스트** | Walk-forward 검증 + Monte Carlo 5,000회 순열 강건성 분석 |
| **AI** | Claude 기반 매수 최종 확인, 6인 AI 투자위원회, 시장 환경 점수(100점) |
| **알림** | Slack 실시간 알림, Google Sheets 자동 매매일지 |
| **대시보드** | 실시간 포지션 히트맵, PnL, 신호점수, 레짐 상태 (포트 8080) |

---

## 아키텍처

```
trading_bot/              # 실전 자동매매 봇 (KIS API)
├── main.py               # CLI 진입점 + APScheduler
└── src/
    ├── api/              # KIS REST / WebSocket 클라이언트
    ├── strategy/
    │   ├── screener.py   # 갭다운 스크리닝 (VWAP·52W·섹터 로테이션)
    │   ├── trader.py     # 매수·모니터링·청산 로직
    │   ├── indicators.py # RSI·MACD·BB·StochRSI·VWRSI·CMF·ATR
    │   └── realtime_monitor.py  # WS 실시간 포지션 모니터
    ├── market/
    │   ├── environment.py    # 시장 환경 종합 점수 (VIX·S&P·환율·외인·뉴스)
    │   ├── sector_rotation.py # KRX 섹터 20일/5일 모멘텀 감지
    │   └── news_digest.py    # AI 뉴스 감성 요약
    ├── dashboard/        # 실시간 HTTP 대시보드 (포트 8080)
    └── notifications/    # Slack + Google Sheets

src/                      # 공유 핵심 모듈
├── backtest/
│   ├── engine.py         # 백테스트 엔진 (pykrx OHLCV)
│   ├── strategy.py       # GapDownRSIStrategy / GapDownRSIQuantStrategy
│   ├── optimizer.py      # 그리드 최적화 + Walk-forward + WalkForwardSummary
│   ├── metrics.py        # CAGR·MDD·Sharpe·Sortino + Monte Carlo 시뮬레이션
│   └── approval.py       # 승인 기준 평가 → paper_approved_params.json
├── risk/                 # 10개 리스크 체크 + RiskEngine
├── execution/            # 중복 방지·재시도·dry-run ExecutionEngine
├── trading/              # 레짐 감지 (BULL/BEAR/SIDEWAYS) + StrategyEngine
└── ai/                   # 6인 AI 투자위원회

scripts/
├── quant_validate.py     # Walk-forward + Monte Carlo + 승인 파이프라인
└── run_backtest.py       # 단일 백테스트 실행

tests/
├── test_quant_validation.py   # 33개 단위 테스트 (네트워크 불필요)
└── test_risk_and_trading_flow.py
```

---

## 빠른 시작

### 1. 의존성 설치

```bash
cd trading_bot
pip install -r requirements.txt
```

### 2. 환경변수 설정

```bash
cp trading_bot/.env.example trading_bot/.env
# .env 파일에서 KIS API 키 입력
```

필수 항목:

```env
KIS_PAPER_APP_KEY=...       # 모의투자 앱키
KIS_PAPER_APP_SECRET=...    # 모의투자 시크릿
KIS_PAPER_ACCOUNT_NO=...    # 모의투자 계좌번호

# 선택 (AI 매수 확인, 뉴스 요약)
ANTHROPIC_API_KEY=...

# 선택 (알림)
SLACK_BOT_TOKEN=xoxb-...
SLACK_CHANNEL=#투자프로그램
```

### 3. KIS 연결 확인

```bash
cd trading_bot
python main.py --check-kis
```

### 4. 통합 실행 (대시보드 + 자동매매)

```bash
# DRY-RUN (주문 없이 전체 흐름 확인)
python main.py --run-all --dashboard-host 127.0.0.1 --dashboard-port 8080

# 모의투자 주문까지 실제 전송
python main.py --run-all --dashboard-host 127.0.0.1 --dashboard-port 8080 --paper-orders
```

대시보드: `http://127.0.0.1:8080`

---

## 주요 CLI 명령

```bash
# 현재 운영 상태 확인
python main.py --status

# 스크리닝만 1회 실행 (주문 없음)
python main.py --scan-once

# 즉시 1회 전체 사이클 테스트
python main.py --test

# KIS WebSocket 실시간 수신 검증
python main.py --validate-realtime 005930 000660

# 종목 강제 매수 (조건 무시, 모의투자)
python main.py --force-buy 005930 --force-amount 1000000

# AI 투자위원회 분석
python main.py --ai-committee 005930

# WS 실시간 모니터 없이 REST 폴링 전용
python main.py --run-all --no-realtime-monitor --paper-orders
```

---

## 백테스트 & 검증

### 파라미터 최적화

```bash
# 기본 전략 (갭+RSI)
python main.py --quant-optimize --quant-start 2022-01-01 --quant-end 2024-12-31

# 퀀트 전략 (MACD+BB+ATR 다중지표)
python main.py --quant-optimize --quant-strategy quant --quant-start 2022-01-01
```

### Walk-forward 검증

```bash
# baseline 전략
python main.py --quant-walkforward --quant-start 2022-01-01

# quant 전략 (강건성 분석 + Monte Carlo 포함)
python main.py --quant-walkforward --quant-strategy quant --quant-start 2022-01-01
```

### 전체 검증 파이프라인 (승인 아티팩트 생성)

```bash
# 더미 데이터로 로직 검증 (네트워크 불필요)
python scripts/quant_validate.py --dry

# baseline + quant 모두 검증 (KRX 상위 100종목)
python scripts/quant_validate.py

# quant 전략만, 빠른 검증 (상위 50종목, 1년)
python scripts/quant_validate.py --strategy quant --top-n 50 --start 2024-01-01
```

결과물: `reports/quant/paper_approved_params_{strategy}.json`

승인 기준 (보수적):

| 항목 | 기준 |
|------|------|
| 강건성 (수익 윈도우 비율) | ≥ 55% |
| 총 검증 거래 수 | ≥ 30건 |
| 평균 최대낙폭 | ≤ 8% |
| 학습/검증 상관계수 | ≥ 0 |
| 파라미터 안정성 | ≥ 25% |

> 승인 아티팩트는 자동매수와 직접 연결되지 않으며, 운용자가 수동 검토 후 `cfg`에 반영한다.

### 단일 백테스트

```bash
python scripts/run_backtest.py --start 2022-01-01 --end 2024-12-31 --gap -2.0 --rsi 30
```

### 단위 테스트

```bash
python -m unittest tests.test_quant_validation -v   # 33개, 네트워크 불필요
python -m unittest tests.test_risk_and_trading_flow -v
```

---

## 리스크 관리 설계

### 포지션 사이징

- **ATR 기반 손절**: `stop = entry - ATR × 1.5` → 리스크 예산(자본의 1%)에서 역산
- **Half-Kelly (이중법)**: Classic Half-Kelly + Sharpe-Kelly(분산기반) 최솟값 적용
- **환경 등급 보정**: 시장환경 A=100% / B=70% / C=50% / D=매수차단

### 2트랜치 청산

```
TP1: entry + ATR × 1.5 → 50% 청산 → 손절가를 손익분기로 이동
TP2: entry + ATR × 3.0 → 나머지 50% 청산 (트레일링 스탑)
SL:  entry - ATR × 1.5 (ATR 손절) 또는 손익분기 스탑
시간스탑: 보유 N시간 경과 + 손실 중이면 청산
```

### 10개 리스크 체크 레이어

`EmergencyStop` → `DailyLoss` → `ConsecutiveLoss` → `VolatilitySpike` → `MarketCrash` → `SectorExposure` → `PositionLimit` → `MarketHours` → `Liquidity` → `TradingHalt`

### 이중 모니터링

| 방식 | 간격 | 역할 |
|------|------|------|
| KIS WebSocket (`H0STCNT0`) | 실시간 체결 | 즉시 손절 실행 |
| REST 폴링 (APScheduler) | 60초 | WS 장애 시 이중 안전망 |

두 스레드는 `threading.Lock`으로 동기화 — 중복 청산 방지.

---

## 스크리닝 복합 점수

```
score = gap_score × 0.30 + vol_score × 0.40 + signal_score × 0.30
      + 52주_신저가_보너스(+0.05)
      + VWAP_하회_보너스(+0.04)
      + 섹터_로테이션_보정(±0.05~0.07)
```

추가 필터:
- 상한가 후 갭다운 차단 (전일 +29% → 고점 매도 물량)
- MA60 대비 -15% 초과 이탈 차단 (추세 붕괴)
- 장중 추가 하락(-1.5%) 차단 (갭다운 지속 종목)
- 52주 상관관계 게이트 (포트폴리오 내 유사 포지션 페널티)

---

## 환경변수 전체 목록

| 변수 | 기본값 | 설명 |
|------|--------|------|
| `KIS_IS_PAPER` | `true` | 모의투자 모드 |
| `KIS_ALLOW_REAL_TRADING` | `false` | 실전 주문 최종 허가 |
| `KIS_PAPER_APP_KEY` | — | 모의투자 앱키 |
| `KIS_PAPER_APP_SECRET` | — | 모의투자 시크릿 |
| `KIS_PAPER_ACCOUNT_NO` | — | 모의투자 계좌번호 |
| `GAP_DOWN_THRESHOLD` | `-2.0` | 갭다운 임계값 (%) |
| `RSI_BUY_THRESHOLD` | `30` | RSI 매수 기준 |
| `MAX_POSITIONS` | `5` | 최대 동시 보유 |
| `ORDER_AMOUNT` | `1000000` | 종목당 투자금액 (원) |
| `ANTHROPIC_API_KEY` | — | AI 매수 확인 (선택) |
| `SLACK_BOT_TOKEN` | — | Slack 알림 (선택) |
| `SLACK_CHANNEL` | `#투자프로그램` | Slack 채널 |
| `GOOGLE_SHEET_ID` | — | 매매일지 시트 ID (선택) |
| `GOOGLE_CREDENTIALS_FILE` | — | GCP 서비스 계정 JSON (선택) |
| `UNIVERSE_NAME` | `KRX_TRADING_VALUE_TOP300` | 스크리닝 유니버스 |
| `UNIVERSE_SIZE` | `300` | 유니버스 종목 수 |

전체 설정: `trading_bot/.env.example` 참고

---

## 실전투자 전환

```env
# trading_bot/.env
KIS_IS_PAPER=false
KIS_ALLOW_REAL_TRADING=true   # 명시적 허가 필수
KIS_REAL_APP_KEY=...
KIS_REAL_APP_SECRET=...
KIS_REAL_ACCOUNT_NO=...
```

> **경고**: 두 변수가 모두 `true`여야 실전 주문이 전송된다. 어느 하나라도 누락/`false`이면 주문 차단.

---

## 데이터 소스

| 데이터 | 소스 |
|--------|------|
| OHLCV (일봉) | pykrx (KRX 공식, API키 불필요) |
| 실시간 체결/호가 | KIS WebSocket |
| 섹터 인덱스 | pykrx KRX 업종지수 |
| VIX, S&P500, USD/KRW | yfinance |
| 경제 뉴스 요약 | Claude (Anthropic API) |
| 재무제표 | yfinance (보완) |

---

## 라이선스

개인 학습 및 연구 목적. 실전 투자 손실에 대한 책임은 사용자 본인에게 있다.
