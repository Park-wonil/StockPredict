"""
WebSocket 실시간 포지션 모니터.

오픈 포지션의 KIS WebSocket 체결 스트림을 구독하고,
매 체결 틱에서 손절·익절 조건을 즉시 체크한다.
30초 REST 폴링 대비 평균 ~100ms 반응 속도.

설계 원칙:
  - 별도 daemon 스레드에서 asyncio 루프 실행 (메인 APScheduler 블로킹 없음)
  - WS 연결 실패 시 자동 재시도 (지수 백오프 최대 30s)
  - 포지션 변경 감지 → 구독 목록 자동 갱신
  - 모든 청산 로직은 trader._monitor_lock 보유 후 trader._check_single_position() 위임
  - 30초 REST 폴링(job_monitor)은 WS 장애 대비 이중 안전망으로 유지
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.strategy.trader import Trader

logger = logging.getLogger(__name__)

_KIS_WS_MAX_TICKERS = 20  # KIS WebSocket 동시 구독 안전 상한


class RealtimePositionMonitor:
    """
    KIS WebSocket 체결 스트림 기반 실시간 포지션 모니터.

    사용법::

        monitor = RealtimePositionMonitor(trader)
        monitor.start()   # 봇 시작 시 1회 호출 (daemon 스레드)
        ...
        monitor.stop()    # 봇 종료 시 (선택적)

    is_active() → True: WS 정상 수신 중
    is_active() → False: WS 장애 (REST 폴링이 단독 대응)
    """

    def __init__(self, trader: "Trader") -> None:
        self.trader = trader
        self._running = False
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribed: set[str] = set()
        self._ws_available = False  # 첫 접속 전까지 False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run_async,
            daemon=True,
            name="ws-realtime-monitor",
        )
        self._thread.start()
        logger.info("실시간 WS 포지션 모니터 시작 (daemon 스레드)")

    def stop(self) -> None:
        self._running = False
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)

    def is_active(self) -> bool:
        return self._running and self._ws_available

    # ── 내부 구현 ─────────────────────────────────────────────────────────

    def _run_async(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._monitor_loop())
        except Exception as exc:
            logger.warning("WS 모니터 루프 비정상 종료: %s", exc)
        finally:
            self._loop.close()
            self._running = False
            self._ws_available = False
            logger.info("실시간 WS 포지션 모니터 종료")

    async def _monitor_loop(self) -> None:
        try:
            from src.api.kis_websocket import KISWebSocketClient
        except Exception as exc:
            logger.warning("KISWebSocketClient 임포트 실패 — WS 모니터 비활성: %s", exc)
            return

        ws_client = KISWebSocketClient(self.trader.client)
        consecutive_errors = 0

        while self._running:
            open_tickers = [
                p.ticker for p in self.trader.positions if p.is_open
            ][:_KIS_WS_MAX_TICKERS]

            if not open_tickers:
                self._ws_available = False
                await asyncio.sleep(5)
                continue

            try:
                self._subscribed = set(open_tickers)
                logger.info(
                    "WS 모니터 구독 시작 | %d종목: %s",
                    len(open_tickers),
                    ",".join(open_tickers),
                )

                async for event in ws_client.subscribe_trades(open_tickers):
                    if not self._running:
                        return

                    self._ws_available = True
                    consecutive_errors = 0

                    trade = event.get("trade")
                    if not trade:
                        continue

                    ticker = event.get("ticker", "")
                    price = int(trade.get("price") or 0)
                    if ticker and price > 0:
                        self._on_price_tick(ticker, float(price))

                    # 포지션 변경 감지 → 재구독
                    current_open = {
                        p.ticker for p in self.trader.positions if p.is_open
                    }
                    if current_open != self._subscribed:
                        logger.info(
                            "포지션 변경 감지 — WS 재구독 | 기존=%s 현재=%s",
                            self._subscribed, current_open,
                        )
                        break  # 내부 루프 탈출 → outer while로 재구독

            except asyncio.CancelledError:
                return
            except Exception as exc:
                consecutive_errors += 1
                self._ws_available = False
                wait_sec = min(5 * consecutive_errors, 30)
                logger.warning(
                    "WS 모니터 오류 #%d (%.0fs 후 재시도): %s",
                    consecutive_errors, wait_sec, exc,
                )
                await asyncio.sleep(wait_sec)

    def _on_price_tick(self, ticker: str, price: float) -> None:
        """체결 가격 수신 시 해당 포지션 즉시 체크 (lock 획득 후 위임)."""
        with self.trader._monitor_lock:
            for pos in self.trader.positions:
                if pos.ticker == ticker and pos.is_open:
                    self.trader._check_single_position(pos, price)
