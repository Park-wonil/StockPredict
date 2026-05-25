"""Reliability metadata for replay serialization.

Revision ID: 009
Revises: 008
Create Date: 2026-05-24

Adds schema_version to broker_event_journal without touching existing rows.
Existing rows receive version 1 for backward-compatible replay.
"""
from alembic import op
import sqlalchemy as sa

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("broker_event_journal") as batch_op:
        batch_op.add_column(
            sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1")
        )


def downgrade() -> None:
    with op.batch_alter_table("broker_event_journal") as batch_op:
        batch_op.drop_column("schema_version")
