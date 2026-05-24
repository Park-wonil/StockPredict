"""Execution telemetry tables: fills, order_events, spread_snapshots, execution_analytics.

Revision ID: 001
Revises:
Create Date: 2026-05-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fills",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("fill_id", sa.String(64), nullable=False, unique=True),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("order_no", sa.String(32)),
        sa.Column("ticker", sa.String(12), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("fill_qty", sa.Integer, nullable=False),
        sa.Column("fill_price", sa.Float, nullable=False),
        sa.Column("fill_value_krw", sa.Float, nullable=False),
        sa.Column("commission_krw", sa.Float, nullable=False, server_default="0"),
        sa.Column("net_value_krw", sa.Float, nullable=False),
        sa.Column("intended_price", sa.Float),
        sa.Column("market_price_at_order", sa.Float),
        sa.Column("slippage_krw", sa.Float),
        sa.Column("slippage_bps", sa.Float),
        sa.Column("strategy_id", sa.String(64)),
        sa.Column("broker_fill_id", sa.String(64)),
        sa.Column("filled_at", sa.String(32), nullable=False),
        sa.Column("received_at", sa.String(32), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("is_dry_run", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("extra", sa.Text),
    )
    op.create_index("ix_fills_order_id", "fills", ["order_id"])
    op.create_index("ix_fills_ticker_filled_at", "fills", ["ticker", "filled_at"])
    op.create_index("ix_fills_strategy_id", "fills", ["strategy_id"])

    op.create_table(
        "order_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(64), nullable=False, unique=True),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("order_no", sa.String(32)),
        sa.Column("ticker", sa.String(12), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("order_type", sa.String(12), nullable=False),
        sa.Column("requested_qty", sa.Integer, nullable=False),
        sa.Column("limit_price", sa.Float),
        sa.Column("strategy_id", sa.String(64)),
        sa.Column("idempotency_key", sa.String(128)),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("prev_status", sa.String(24)),
        sa.Column("new_status", sa.String(24), nullable=False),
        sa.Column("filled_qty", sa.Integer, nullable=False, server_default="0"),
        sa.Column("remaining_qty", sa.Integer, nullable=False),
        sa.Column("avg_fill_price", sa.Float),
        sa.Column("error_msg", sa.Text),
        sa.Column("attempt", sa.Integer, nullable=False, server_default="1"),
        sa.Column("latency_ms", sa.Float),
        sa.Column("order_to_fill_ms", sa.Float),
        sa.Column("event_at", sa.String(32), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("is_dry_run", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("raw", sa.Text),
    )
    op.create_index("ix_order_events_order_id", "order_events", ["order_id"])
    op.create_index("ix_order_events_ticker_event_at", "order_events", ["ticker", "event_at"])
    op.create_index("ix_order_events_strategy_event_type", "order_events", ["strategy_id", "event_type"])

    op.create_table(
        "spread_snapshots",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("snapshot_id", sa.String(64), nullable=False, unique=True),
        sa.Column("order_id", sa.String(64)),
        sa.Column("ticker", sa.String(12), nullable=False),
        sa.Column("best_bid", sa.Float),
        sa.Column("best_ask", sa.Float),
        sa.Column("mid_price", sa.Float),
        sa.Column("spread_krw", sa.Float),
        sa.Column("spread_bps", sa.Float),
        sa.Column("bid_depth_qty", sa.Integer),
        sa.Column("ask_depth_qty", sa.Integer),
        sa.Column("bid_depth_value", sa.Float),
        sa.Column("ask_depth_value", sa.Float),
        sa.Column("depth_ratio", sa.Float),
        sa.Column("total_bid_levels", sa.Integer),
        sa.Column("total_ask_levels", sa.Integer),
        sa.Column("snapshot_at", sa.String(32), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="orderbook"),
    )
    op.create_index("ix_spread_snapshots_order_id", "spread_snapshots", ["order_id"])
    op.create_index("ix_spread_snapshots_ticker_at", "spread_snapshots", ["ticker", "snapshot_at"])

    op.create_table(
        "execution_analytics",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("period_type", sa.String(8), nullable=False),
        sa.Column("period_start", sa.String(32), nullable=False),
        sa.Column("ticker", sa.String(12)),
        sa.Column("strategy_id", sa.String(64)),
        sa.Column("total_orders", sa.Integer, nullable=False, server_default="0"),
        sa.Column("filled_orders", sa.Integer, nullable=False, server_default="0"),
        sa.Column("partial_fills", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cancelled_orders", sa.Integer, nullable=False, server_default="0"),
        sa.Column("failed_orders", sa.Integer, nullable=False, server_default="0"),
        sa.Column("fill_rate", sa.Float),
        sa.Column("total_fill_qty", sa.Integer, nullable=False, server_default="0"),
        sa.Column("total_fill_value", sa.Float, nullable=False, server_default="0"),
        sa.Column("avg_fill_price", sa.Float),
        sa.Column("avg_slippage_bps", sa.Float),
        sa.Column("max_slippage_bps", sa.Float),
        sa.Column("p95_slippage_bps", sa.Float),
        sa.Column("avg_order_to_fill_ms", sa.Float),
        sa.Column("p95_order_to_fill_ms", sa.Float),
        sa.Column("avg_spread_bps", sa.Float),
        sa.Column("commission_total", sa.Float, nullable=False, server_default="0"),
        sa.Column("computed_at", sa.String(32), nullable=False),
        sa.UniqueConstraint(
            "period_type", "period_start", "ticker", "strategy_id",
            name="uq_exec_analytics_period",
        ),
    )
    op.create_index("ix_exec_analytics_period_start", "execution_analytics", ["period_start"])


def downgrade() -> None:
    op.drop_table("execution_analytics")
    op.drop_table("spread_snapshots")
    op.drop_table("order_events")
    op.drop_table("fills")
