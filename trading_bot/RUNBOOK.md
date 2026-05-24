# StockPredict Trading OS Runbook

## 현재 운용 원칙

- 기본 모드는 모의투자입니다.
- 실전투자 API 키가 없어도 모의투자 키만으로 실행할 수 있습니다.
- 실전 주문은 `KIS_IS_PAPER=false`와 `KIS_ALLOW_REAL_TRADING=true`가 동시에 설정되어야 열립니다.
- AI 분석은 비용 절감을 위해 KOSPI 시총 상위 30개 안에서 전략 후보로 올라온 종목만 실행합니다.
- AI 위원회 결과는 주문 지시가 아닙니다. 리스크 엔진이 최종 차단권을 가집니다.

## 빠른 상태 확인

```bash
python3 main.py --status
```

확인 항목:

- 현재 진행률과 단계
- 모의투자/실전투자 설정 상태
- KIS 연결 점검 결과
- AI 비용 정책
- 다음 작업 목록

## 한 번에 실행

통합 웹, 자동매매 대시보드, 운영 스케줄러를 한 번에 실행하려면 루트에서 실행합니다.

```bash
cd /Users/wonilpark/StockPredict
python3 main.py --web --auto-trading
```

이 명령은 한 번에 실행합니다.

- 통합 웹 UI (`http://localhost:8080`)
- 로컬 자동매매 대시보드 서버
- 운영 스케줄러
- 이벤트 로그 기록
- AI 후보 분석 스케줄

기본값은 안전을 위해 주문을 보내지 않는 `DRY-RUN`입니다.

모의투자 계좌로 실제 모의 주문까지 보내려면 명시적으로 실행합니다.

```bash
cd /Users/wonilpark/StockPredict
python3 main.py --web --paper-orders
```

## 잠자기 방지 실행

맥북에서 서버와 자동매매 스케줄러를 오래 켜둘 때는 `caffeinate` 래퍼를 사용합니다.

```bash
cd /Users/wonilpark/StockPredict
./scripts/run_trading_keepawake.sh --auto-trading
```

모의투자 주문까지 허용하려면 기존 옵션을 그대로 뒤에 붙입니다.

```bash
cd /Users/wonilpark/StockPredict
./scripts/run_trading_keepawake.sh --paper-orders
```

이 스크립트는 실행 중 시스템 idle sleep, display sleep, disk sleep, user inactivity sleep을 억제합니다. 다만 macOS는 덮개를 닫으면 하드웨어 잠자기를 우선 적용할 수 있으므로, 덮개를 닫고 계속 돌리려면 전원 어댑터 연결과 외부 모니터/키보드/마우스를 사용하는 클램쉘 모드가 필요합니다.

## macOS 자동 시작/재시작 등록

로그인 후 자동으로 통합 UI와 자동매매 스케줄러를 실행하고, 프로세스가 죽으면 `launchd`가 재시작하게 하려면 LaunchAgent를 등록합니다.

모의투자 주문까지 허용:

```bash
cd /Users/wonilpark/StockPredict
./scripts/install_macos_autotrader_launch_agent.sh --paper-orders
```

DRY-RUN으로만 실행:

```bash
cd /Users/wonilpark/StockPredict
./scripts/install_macos_autotrader_launch_agent.sh --dry-run
```

상태/로그 확인:

```bash
./scripts/status_macos_autotrader_launch_agent.sh
tail -f logs/autotrader.launchd.out.log
```

자동 시작 해제:

```bash
./scripts/uninstall_macos_autotrader_launch_agent.sh
```

주의: LaunchAgent와 `caffeinate`는 프로세스 종료와 일반 절전은 방지하지만, 맥북 덮개를 닫아 하드웨어 잠자기에 들어가면 장중 실행이 멈출 수 있습니다. 덮고 운용하려면 전원 연결 + 외부 모니터/키보드/마우스의 클램쉘 모드가 필요합니다. 확실한 장중 무인 운용은 맥북보다 항상 켜진 Mac mini, 서버, VPS가 더 안전합니다.

대시보드 기본 주소:

```text
http://127.0.0.1:8080
```

해당 포트가 이미 사용 중이면 기존 로컬 대시보드 서버를 종료하고 같은 8080 포트로 다시 실행합니다.

## 대시보드만 실행

로컬 서버:

```bash
python3 main.py --dashboard-server --dashboard-port 8080
```

브라우저에서 엽니다:

```text
http://127.0.0.1:8080
```

정적 HTML만 생성:

```bash
python3 main.py --dashboard
```

생성 파일:

```text
dashboard.html
```

## KIS 연결 점검

주문 없이 토큰, 잔고, 삼성전자 현재가 조회만 점검합니다.

```bash
python3 main.py --check-kis
```

현재 확인된 차단점:

- 모의투자 토큰 발급 단계에서 `403 Forbidden` 기록이 있습니다.
- 코드는 모의투자 엔드포인트를 사용하고 있으므로, KIS 포털의 모의투자 App Key/App Secret, 계좌번호, Open API 사용 승인 상태를 먼저 확인해야 합니다.

## AI 비용 제한 분석

최근 스크리닝 후보만 분석:

```bash
python3 main.py --ai-candidates
```

단일 종목 분석:

```bash
python3 main.py --ai-committee 005930
```

기본 비용 가드:

- `UNIVERSE_NAME=KRX_TRADING_VALUE_TOP300`
- `UNIVERSE_SIZE=300`
- `AI_MAX_ANALYSES_PER_DAY=5`
- `AI_REANALYZE_COOLDOWN_MIN=240`
- `AI_REQUIRE_STRATEGY_CANDIDATE=true`

## 실시간 시세 수신 점검

KIS 토큰 문제가 해결된 뒤 실행합니다.

```bash
python3 main.py --stream 005930 --stream-limit 10
```

체결만:

```bash
python3 main.py --stream 005930 --stream-limit 10 --no-orderbook
```

호가만:

```bash
python3 main.py --stream 005930 --stream-limit 10 --no-trades
```

## 모의 자동매매 실행

주문 전 흐름을 검증할 때는 먼저 dry-run으로 실행합니다.

```bash
python3 main.py --dry-run
```

스케줄:

- 09:00 갭다운 스크리닝
- 09:10 RSI 확인 및 매수 평가
- 09:12 AI 위원회 후보 분석
- 09:10-15:20 포지션 모니터링
- 15:20 잔여 포지션 정리
- 15:40 일일 리포트

## 다음 구현 순서

1. KIS 모의투자 토큰 403 해결
2. WebSocket 체결/호가 실데이터 수신 확인
3. 주문/체결 엔진의 부분 체결, 재시도, 중복 주문 방지 통합 테스트
4. 리스크 엔진의 일일손실, 연속손실, 유동성, VI 차단 통합 테스트
5. 포트폴리오 exposure와 sector heatmap 실데이터 연결
6. 백테스트 워크포워드, 몬테카를로, 과최적화 탐지 확장
