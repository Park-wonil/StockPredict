"""Create broker_event_journal and fill_dedup_seen tables.

Revision ID: 006
Revises: 005
Create Date: 2026-05-24

broker_event_journal: 브로커 이벤트 append-only 원장.
journal_cursor: 재생 커서 위치 추적.
fill_dedup_seen: 체결 중복 제거 영속 저장소.

UPDATE/DELETE on broker_event_journal is permanently forbidden.
"""
from alembic import op
import sqlalchemy as sa

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_event_journal",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("seq_id", sa.Integer, nullable=False, unique=True),
        sa.Column("event_id", sa.Text, nullable=False, unique=True),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("order_no", sa.Text, nullable=False),
        sa.Column("ticker", sa.Text, nullable=False),
        sa.Column("side", sa.Text, nullable=False),
        sa.Column("filled_qty", sa.Integer, nullable=False),
        sa.Column("avg_fill_price", sa.Float, nullable=False),
        sa.Column("raw_payload", sa.Text, nullable=True),
        sa.Column("is_backfill", sa.Integer, nullable=False, server_default="0"),
        sa.Column("journaled_at", sa.Text, nullable=False),
    )
    op.create_index("idx_bej_order_no", "broker_event_journal", ["order_no"])
    op.create_index("idx_bej_journaled_at", "broker_event_journal", ["journaled_at"])
    op.create_index("idx_bej_seq_id", "broker_event_journal", ["seq_id"])

    op.create_table(
        "journal_cursor",
        sa.Column("cursor_name", sa.Text, primary_key=True),
        sa.Column("last_seq_id", sa.Integer, nullable=False, server_default="0"),
        sa.Column("updated_at", sa.Text, nullable=False),
    )

    op.create_table(
        "fill_dedup_seen",
        sa.Column("composite_key", sa.Text, primary_key=True),
        sa.Column("event_id", sa.Text, nullable=False),
        sa.Column("order_no", sa.Text, nullable=False),
        sa.Column("seen_at", sa.Text, nullable=False),
    )
    op.create_index("idx_fds_seen_at", "fill_dedup_seen", ["seen_at"])


def downgrade() -> None:
    op.drop_table("fill_dedup_seen")
    op.drop_table("journal_cursor")
    op.drop_table("broker_event_journal")
