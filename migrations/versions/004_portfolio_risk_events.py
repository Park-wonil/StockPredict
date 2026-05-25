"""Create portfolio_risk_events table.

Revision ID: 004
Revises: 003
Create Date: 2026-05-24

portfolio_risk_events stores every portfolio-level risk decision
(PortfolioRiskEngine.evaluate() output) for replay and dashboard queries.
All timestamps UTC ISO, KST conversion at display layer.
"""
from alembic import op
import sqlalchemy as sa

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "portfolio_risk_events",
        sa.Column("id",              sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("event_id",        sa.Text,    nullable=False, unique=True),
        sa.Column("order_id",        sa.Text,    nullable=True),
        sa.Column("ticker",          sa.Text,    nullable=False),
        sa.Column("side",            sa.Text,    nullable=False),
        sa.Column("qty",             sa.Integer, nullable=False),
        sa.Column("order_value",     sa.Float,   nullable=False),
        sa.Column("sector",          sa.Text,    nullable=True),
        sa.Column("strategy_id",     sa.Text,    nullable=True),
        sa.Column("regime",          sa.Text,    nullable=False, server_default="NORMAL"),
        sa.Column("verdict",         sa.Text,    nullable=False),
        sa.Column("reason",          sa.Text,    nullable=True),
        sa.Column("blocking_checks", sa.Text,    nullable=True),
        sa.Column("warning_checks",  sa.Text,    nullable=True),
        sa.Column("throttle_qty",    sa.Integer, nullable=True),
        sa.Column("gross_exposure_pct",   sa.Float, nullable=True),
        sa.Column("net_exposure_pct",     sa.Float, nullable=True),
        sa.Column("largest_ticker_pct",   sa.Float, nullable=True),
        sa.Column("largest_sector_pct",   sa.Float, nullable=True),
        sa.Column("pending_value",        sa.Float, nullable=True),
        sa.Column("snapshot",        sa.Text,    nullable=True),
        sa.Column("decided_at",      sa.Text,    nullable=False),
    )
    op.create_index(
        "idx_pre_ticker",
        "portfolio_risk_events",
        ["ticker", "decided_at"],
    )
    op.create_index(
        "idx_pre_verdict",
        "portfolio_risk_events",
        ["verdict", "decided_at"],
    )
    op.create_index(
        "idx_pre_decided",
        "portfolio_risk_events",
        ["decided_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_pre_decided",  "portfolio_risk_events")
    op.drop_index("idx_pre_verdict",  "portfolio_risk_events")
    op.drop_index("idx_pre_ticker",   "portfolio_risk_events")
    op.drop_table("portfolio_risk_events")
