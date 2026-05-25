"""Runtime validation for append-only execution/replay data."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal, Mapping, NotRequired, TypedDict, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

BrokerEventType = Literal["FILL", "PARTIAL_FILL", "CANCEL", "STATUS_UPDATE"]
Side = Literal["BUY", "SELL"]
ExecutionRegime = Literal[
    "OPENING",
    "NORMAL",
    "MIDDAY_LOW_LIQ",
    "CLOSING",
    "VI_HEAVY",
    "VOLATILITY_EXPANSION",
]

VALID_REGIMES: frozenset[str] = frozenset(
    {
        "OPENING",
        "NORMAL",
        "MIDDAY_LOW_LIQ",
        "CLOSING",
        "VI_HEAVY",
        "VOLATILITY_EXPANSION",
    }
)
VALID_EVENT_TYPES: frozenset[str] = frozenset({"FILL", "PARTIAL_FILL", "CANCEL", "STATUS_UPDATE"})
VALID_SIDES: frozenset[str] = frozenset({"BUY", "SELL"})


class ReplayEventDict(TypedDict):
    seq_id: int
    event_id: str
    event_type: str
    order_no: str
    ticker: str
    side: str
    filled_qty: int
    avg_fill_price: float
    raw_payload: dict[str, Any]
    is_backfill: bool
    journaled_at: str
    schema_version: NotRequired[int]


class BrokerEventSchema(BaseModel):
    """Strict schema for BrokerEvent before it is journaled."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=128)
    seq: int = Field(gt=0)
    event_type: BrokerEventType
    order_no: str = Field(min_length=1, max_length=128)
    ticker: str = Field(min_length=1, max_length=24)
    side: Side
    filled_qty: int = Field(ge=0)
    avg_fill_price: float = Field(ge=0.0)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    polled_at: str
    is_backfill: bool = False

    @field_validator("polled_at")
    @classmethod
    def _valid_datetime(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value


class ReplayEventSchema(BaseModel):
    """Schema for rows read back from broker_event_journal."""

    model_config = ConfigDict(extra="forbid")

    seq_id: int = Field(gt=0)
    event_id: str = Field(min_length=1, max_length=128)
    event_type: BrokerEventType
    order_no: str = Field(min_length=1, max_length=128)
    ticker: str = Field(min_length=1, max_length=24)
    side: Side
    filled_qty: int = Field(ge=0)
    avg_fill_price: float = Field(ge=0.0)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    is_backfill: bool = False
    journaled_at: str
    schema_version: int = Field(default=1, ge=1)

    @field_validator("journaled_at")
    @classmethod
    def _valid_datetime(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value


def validate_regime(regime: str) -> ExecutionRegime:
    if regime not in VALID_REGIMES:
        raise ValueError(f"invalid execution regime: {regime!r}")
    return cast(ExecutionRegime, regime)


def validate_broker_event(event: Any) -> BrokerEventSchema:
    return BrokerEventSchema.model_validate(
        {
            "event_id": event.event_id,
            "seq": event.seq,
            "event_type": event.event_type,
            "order_no": event.order_no,
            "ticker": event.ticker,
            "side": event.side,
            "filled_qty": event.filled_qty,
            "avg_fill_price": event.avg_fill_price,
            "raw_payload": event.raw_payload or {},
            "polled_at": event.polled_at,
            "is_backfill": event.is_backfill,
        }
    )


def canonical_json(payload: Mapping[str, Any] | None) -> str | None:
    if not payload:
        return None
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def decode_json_object(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    decoded = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError("raw_payload must decode to a JSON object")
    return decoded


def validate_replay_event(payload: Mapping[str, Any]) -> ReplayEventDict:
    try:
        model = ReplayEventSchema.model_validate(dict(payload))
    except ValidationError as exc:
        raise ValueError(f"malformed replay event: {exc}") from exc
    return cast(ReplayEventDict, model.model_dump())
