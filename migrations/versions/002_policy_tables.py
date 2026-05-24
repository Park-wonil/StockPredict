"""Adaptive execution policy tables.

Revision ID: 002
Revises: 001
Create Date: 2026-05-24
"""
from alembic import op
import sqlalchemy as sa

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "policy_decisions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("decision_id", sa.String(64), unique=True, nullable=False),
        sa.Column("order_id", sa.String(64)),
        sa.Column("ticker", sa.String(12), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("requested_qty", sa.Integer, nullable=False),
        sa.Column("order_type", sa.String(12), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("regime", sa.String(32), nullable=False),
        sa.Column("toxicity_score", sa.Float),
        sa.Column("ticker_score", sa.Float),
        sa.Column("spread_bps", sa.Float),
        sa.Column("slippage_bps_recent", sa.Float),
        sa.Column("blocking_rules", sa.Text),  # JSON list
        sa.Column("warning_rules", sa.Text),   # JSON list
        sa.Column("policy_mode", sa.String(16), nullable=False),
        sa.Column("strategy_id", sa.String(64)),
        sa.Column("decided_at", sa.String(32), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
    )
    op.create_index("ix_pd_ticker_decided_at", "policy_decisions", ["ticker", "decided_at"])
    op.create_index("ix_pd_verdict", "policy_decisions", ["verdict"])
    op.create_index("ix_pd_order_id", "policy_decisions", ["order_id"])

    op.create_table(
        "toxicity_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(64), unique=True, nullable=False),
        sa.Column("ticker", sa.String(12), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(12), nullable=False),
        sa.Column("component", sa.String(32)),
        sa.Column("current_value", sa.Float),
        sa.Column("threshold_value", sa.Float),
        sa.Column("regime", sa.String(32)),
        sa.Column("detected_at", sa.String(32), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
    )
    op.create_index("ix_te_ticker_detected_at", "toxicity_events", ["ticker", "detected_at"])
    op.create_index("ix_te_severity", "toxicity_events", ["severity"])

    op.create_table(
        "regime_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(64), unique=True, nullable=False),
        sa.Column("from_regime", sa.String(32)),
        sa.Column("to_regime", sa.String(32), nullable=False),
        sa.Column("trigger", sa.String(32), nullable=False),
        sa.Column("ticker", sa.String(12)),
        sa.Column("trigger_value", sa.Float),
        sa.Column("detected_at", sa.String(32), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
    )
    op.create_index("ix_re_detected_at", "regime_events", ["detected_at"])

    op.create_table(
        "policy_config",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(64), unique=True, nullable=False),
        sa.Column("value", sa.Text, nullable=False),  # JSON
        sa.Column("updated_at", sa.String(32), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("policy_config")
    op.drop_table("regime_events")
    op.drop_table("toxicity_events")
    op.drop_table("policy_decisions")
