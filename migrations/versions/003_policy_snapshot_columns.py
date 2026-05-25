"""Add threshold_snapshot and orderbook context columns to policy_decisions.

Revision ID: 003
Revises: 002
Create Date: 2026-05-24

모든 컬럼은 nullable — 기존 레코드에 영향 없음.
SQLite ALTER TABLE은 ADD COLUMN만 지원하므로 render_as_batch 불필요.
"""
from alembic import op
import sqlalchemy as sa

revision = "003"
down_revision = "002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("policy_decisions") as batch:
        batch.add_column(sa.Column("threshold_snapshot",       sa.Text,  nullable=True))
        batch.add_column(sa.Column("best_bid_at_decision",     sa.Float, nullable=True))
        batch.add_column(sa.Column("best_ask_at_decision",     sa.Float, nullable=True))
        batch.add_column(sa.Column("depth_ratio_at_decision",  sa.Float, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("policy_decisions") as batch:
        batch.drop_column("depth_ratio_at_decision")
        batch.drop_column("best_ask_at_decision")
        batch.drop_column("best_bid_at_decision")
        batch.drop_column("threshold_snapshot")
