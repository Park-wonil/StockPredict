"""Create state_transitions audit trail table.

Revision ID: 005
Revises: 004
Create Date: 2026-05-24

Append-only state transition log for fill/exposure/replay causality tracking.
UPDATE/DELETE on this table is permanently forbidden.
"""
from alembic import op
import sqlalchemy as sa

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "state_transitions",
        sa.Column("id",            sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("transition_id", sa.Text, nullable=False, unique=True),
        sa.Column("order_id",      sa.Text, nullable=True),
        sa.Column("order_no",      sa.Text, nullable=True),
        sa.Column("ticker",        sa.Text, nullable=True),
        sa.Column("component",     sa.Text, nullable=False),
        sa.Column("from_state",    sa.Text, nullable=True),
        sa.Column("to_state",      sa.Text, nullable=False),
        sa.Column("cause",         sa.Text, nullable=False),
        sa.Column("cause_id",      sa.Text, nullable=True),
        sa.Column("details",       sa.Text, nullable=True),
        sa.Column("ts",            sa.Text, nullable=False),
    )
    op.create_index("idx_st_order_id",  "state_transitions", ["order_id", "ts"])
    op.create_index("idx_st_ticker",    "state_transitions", ["ticker", "ts"])
    op.create_index("idx_st_component", "state_transitions", ["component", "ts"])
    op.create_index("idx_st_cause_id",  "state_transitions", ["cause_id"])


def downgrade() -> None:
    op.drop_index("idx_st_cause_id",  "state_transitions")
    op.drop_index("idx_st_component", "state_transitions")
    op.drop_index("idx_st_ticker",    "state_transitions")
    op.drop_index("idx_st_order_id",  "state_transitions")
    op.drop_table("state_transitions")
