"""KIS WebSocket client with reconnect, subscription restore, and logging."""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from src.core import EventStore

try:
    import websockets
except ModuleNotFoundError:  # pragma: no cover - dependency may be absent locally
    websockets = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WebSocketSubscription:
    tr_id: str
    ticker: str


@dataclass(frozen=True)
class WebSocketRuntimeConfig:
    reconnect_initial_delay_sec: float = 1.0
    reconnect_max_delay_sec: float = 30.0
    subscribe_delay_sec: float = 0.05
    recv_timeout_sec: float = 35.0


class KISWebSocketClient:
    REAL_WS = "ws://ops.koreainvestment.com:21000"
    PAPER_WS = "ws://ops.koreainvestment.com:31000"

    TRADE_TR_ID = "H0STCNT0"
    ORDERBOOK_TR_ID = "H0STASP0"

    def __init__(
        self,
        kis_client,
        *,
        store: EventStore | None = None,
        runtime: WebSocketRuntimeConfig | None = None,
    ) -> None:
        self.kis = kis_client
        self.url = self.PAPER_WS if kis_client.is_paper else self.REAL_WS
        self.store = store or EventStore()
        self.runtime = runtime or WebSocketRuntimeConfig()

    async def subscribe_trades(self, tickers: list[str]) -> AsyncIterator[dict[str, Any]]:
        subscriptions = [WebSocketSubscription(self.TRADE_TR_ID, t) for t in tickers]
        async for event in self.stream(subscriptions):
            yield event

    async def subscribe_orderbook(self, tickers: list[str]) -> AsyncIterator[dict[str, Any]]:
        subscriptions = [WebSocketSubscription(self.ORDERBOOK_TR_ID, t) for t in tickers]
        async for event in self.stream(subscriptions):
            yield event

    async def subscribe_market(
        self,
        tickers: list[str],
        *,
        trades: bool = True,
        orderbook: bool = True,
    ) -> AsyncIterator[dict[str, Any]]:
        subscriptions: list[WebSocketSubscription] = []
        if trades:
            subscriptions.extend(WebSocketSubscription(self.TRADE_TR_ID, t) for t in tickers)
        if orderbook:
            subscriptions.extend(WebSocketSubscription(self.ORDERBOOK_TR_ID, t) for t in tickers)
        async for event in self.stream(subscriptions):
            yield event

    async def run_forever(
        self,
        subscriptions: list[WebSocketSubscription],
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        async for event in self.stream(subscriptions):
            if on_event:
                on_event(event)

    async def stream(
        self,
        subscriptions: list[WebSocketSubscription],
    ) -> AsyncIterator[dict[str, Any]]:
        if websockets is None:
            raise RuntimeError("websockets 패키지가 설치되지 않았습니다. requirements.txt를 설치하세요.")
        if not subscriptions:
            raise ValueError("WebSocket 구독 종목이 없습니다.")

        delay = self.runtime.reconnect_initial_delay_sec
        while True:
            try:
                async for event in self._connect_once(subscriptions):
                    delay = self.runtime.reconnect_initial_delay_sec
                    yield event
            except asyncio.CancelledError:
                self._log_system("websocket_cancelled", {"subscriptions": _sub_payload(subscriptions)})
                raise
            except Exception as e:
                self._log_system(
                    "websocket_reconnect",
                    {
                        "error": str(e),
                        "delay_sec": delay,
                        "url": self.url,
                        "subscriptions": _sub_payload(subscriptions),
                    },
                    severity="WARN",
                )
                logger.warning("KIS WS 연결 복구 대기 %.1fs | %s", delay, e)
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.runtime.reconnect_max_delay_sec)

    async def _connect_once(
        self,
        subscriptions: list[WebSocketSubscription],
    ) -> AsyncIterator[dict[str, Any]]:
        approval_key = self.kis.get_ws_approval_key()
        if not approval_key:
            raise RuntimeError("KIS WebSocket approval_key 발급 실패")

        self._log_system(
            "websocket_connecting",
            {"url": self.url, "is_paper": self.kis.is_paper, "subscriptions": _sub_payload(subscriptions)},
        )

        async with websockets.connect(self.url, ping_interval=None) as ws:  # type: ignore[union-attr]
            self._log_system("websocket_connected", {"url": self.url})
            await self._restore_subscriptions(ws, approval_key, subscriptions)

            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=self.runtime.recv_timeout_sec)
                except TimeoutError:
                    await ws.ping()
                    self._log_system("websocket_ping", {"url": self.url}, severity="INFO")
                    continue

                if await self._handle_ping(ws, raw):
                    continue

                event = self._parse_message(raw)
                self._persist_event(event)
                yield event

    async def _restore_subscriptions(
        self,
        ws,
        approval_key: str,
        subscriptions: list[WebSocketSubscription],
    ) -> None:
        for sub in subscriptions:
            payload = {
                "header": {
                    "approval_key": approval_key,
                    "custtype": "P",
                    "tr_type": "1",
                    "content-type": "utf-8",
                },
                "body": {"input": {"tr_id": sub.tr_id, "tr_key": sub.ticker}},
            }
            await ws.send(json.dumps(payload))
            self._log_system(
                "websocket_subscribe",
                {"tr_id": sub.tr_id, "ticker": sub.ticker, "url": self.url},
            )
            logger.info("KIS WS subscribe | tr_id=%s ticker=%s", sub.tr_id, sub.ticker)
            await asyncio.sleep(self.runtime.subscribe_delay_sec)

    async def _handle_ping(self, ws, raw) -> bool:
        if isinstance(raw, bytes):
            raw_text = raw.decode("utf-8", errors="replace")
        else:
            raw_text = str(raw)

        if raw_text in ("PINGPONG", "PING") or raw_text.startswith("PINGPONG"):
            await ws.pong(raw if isinstance(raw, bytes) else raw_text.encode())
            self._log_system("websocket_pong", {"message": raw_text[:80]})
            return True
        return False

    def _parse_message(self, raw) -> dict[str, Any]:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")

        received_at = datetime.now().isoformat(timespec="milliseconds")
        if str(raw).startswith("{"):
            try:
                data = json.loads(raw)
                return {
                    "type": "control",
                    "received_at": received_at,
                    "raw": data,
                    "tr_id": _nested(data, "header", "tr_id") or _nested(data, "body", "input", "tr_id") or "",
                    "ticker": _nested(data, "body", "input", "tr_key") or "",
                }
            except json.JSONDecodeError:
                return {"type": "raw", "received_at": received_at, "raw": raw}

        parts = str(raw).split("|")
        fields = parts[-1].split("^") if parts else []
        tr_id = parts[1] if len(parts) > 1 else ""
        ticker = fields[0] if fields else ""
        event: dict[str, Any] = {
            "type": "realtime",
            "received_at": received_at,
            "tr_id": tr_id,
            "ticker": ticker,
            "raw": raw,
            "fields": fields,
        }
        if tr_id == self.TRADE_TR_ID:
            event["trade"] = _parse_trade_fields(fields)
        elif tr_id == self.ORDERBOOK_TR_ID:
            event["orderbook"] = _parse_orderbook_fields(fields)
        return event

    def _persist_event(self, event: dict[str, Any]) -> None:
        if event.get("type") == "control":
            event_type = "websocket_control"
        elif event.get("tr_id") == self.TRADE_TR_ID:
            event_type = "realtime_trade"
        elif event.get("tr_id") == self.ORDERBOOK_TR_ID:
            event_type = "realtime_orderbook"
        else:
            event_type = "websocket_raw"

        payload = dict(event)
        raw = payload.get("raw")
        if isinstance(raw, str) and len(raw) > 800:
            payload["raw"] = raw[:800]
            payload["raw_truncated"] = True
        self.store.append(event_type, "KISWebSocketClient", payload)

    def _log_system(self, action: str, payload: dict[str, Any], severity: str = "INFO") -> None:
        self.store.append(action, "KISWebSocketClient", payload, severity=severity)


def _parse_trade_fields(fields: list[str]) -> dict[str, Any]:
    return {
        "ticker": _field(fields, 0),
        "time": _field(fields, 1),
        "price": _to_int(_field(fields, 2)),
        "change_sign": _field(fields, 3),
        "change": _to_int(_field(fields, 4)),
        "change_rate": _to_float(_field(fields, 5)),
        "weighted_avg_price": _to_float(_field(fields, 6)),
        "open": _to_int(_field(fields, 7)),
        "high": _to_int(_field(fields, 8)),
        "low": _to_int(_field(fields, 9)),
        "ask_price_1": _to_int(_field(fields, 10)),
        "bid_price_1": _to_int(_field(fields, 11)),
        "volume": _to_int(_field(fields, 12)),
        "acc_volume": _to_int(_field(fields, 13)),
        "acc_trade_value": _to_int(_field(fields, 14)),
    }


def _parse_orderbook_fields(fields: list[str]) -> dict[str, Any]:
    asks = [_to_int(_field(fields, idx)) for idx in range(3, 13)]
    bids = [_to_int(_field(fields, idx)) for idx in range(13, 23)]
    ask_sizes = [_to_int(_field(fields, idx)) for idx in range(23, 33)]
    bid_sizes = [_to_int(_field(fields, idx)) for idx in range(33, 43)]
    best_ask = next((v for v in asks if v > 0), 0)
    best_bid = next((v for v in bids if v > 0), 0)
    spread = best_ask - best_bid if best_ask and best_bid else 0
    return {
        "ticker": _field(fields, 0),
        "time": _field(fields, 1),
        "best_ask": best_ask,
        "best_bid": best_bid,
        "spread": spread,
        "asks": asks,
        "bids": bids,
        "ask_sizes": ask_sizes,
        "bid_sizes": bid_sizes,
        "total_ask_size": _to_int(_field(fields, 43)),
        "total_bid_size": _to_int(_field(fields, 44)),
    }


def _field(fields: list[str], idx: int) -> str:
    return fields[idx] if idx < len(fields) else ""


def _to_int(value: str) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or 0))
    except Exception:
        return 0


def _to_float(value: str) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except Exception:
        return 0.0


def _nested(data: dict[str, Any], *keys: str) -> Any:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _sub_payload(subscriptions: list[WebSocketSubscription]) -> list[dict[str, str]]:
    return [{"tr_id": sub.tr_id, "ticker": sub.ticker} for sub in subscriptions]
