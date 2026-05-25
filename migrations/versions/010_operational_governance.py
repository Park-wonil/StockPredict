"""Create operational governance tables.

Revision ID: 010
Revises: 009
Create Date: 2026-05-24
"""
from alembic import op
import sqlalchemy as sa

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operational_audit",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.Text, nullable=False, unique=True),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("operator", sa.Text, nullable=False),
        sa.Column("target", sa.Text, nullable=False),
        sa.Column("before_json", sa.Text, nullable=True),
        sa.Column("after_json", sa.Text, nullable=True),
        sa.Column("diff_json", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("rollback_of", sa.Text, nullable=True),
        sa.Column("correlation_id", sa.Text, nullable=True),
        sa.Column("occurred_at", sa.Text, nullable=False),
        sa.Column("prev_hash", sa.Text, nullable=False),
        sa.Column("event_hash", sa.Text, nullable=False, unique=True),
    )
    op.create_index("idx_oa_target", "operational_audit", ["target", "occurred_at"])
    op.create_index("idx_oa_type", "operational_audit", ["event_type", "occurred_at"])

    op.create_table(
        "runtime_feature_flags",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("rollout_percentage", sa.Integer, nullable=False),
        sa.Column("emergency_disabled", sa.Integer, nullable=False, server_default="0"),
        sa.Column("runtime_override", sa.Text, nullable=True),
        sa.Column("owner", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
    )

    op.create_table(
        "operational_control_state",
        sa.Column("singleton_id", sa.Integer, primary_key=True),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("policy_rollout_state", sa.Text, nullable=False),
        sa.Column("maintenance_reason", sa.Text, nullable=True),
        sa.Column("updated_by", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
    )

    op.create_table(
        "operational_commands",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("command", sa.Text, nullable=False),
        sa.Column("payload_json", sa.Text, nullable=True),
        sa.Column("operator", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("requested_at", sa.Text, nullable=False),
    )

    op.create_table(
        "runtime_config_versions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("namespace", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("parent_version", sa.Integer, nullable=True),
        sa.Column("values_json", sa.Text, nullable=False),
        sa.Column("checksum", sa.Text, nullable=False),
        sa.Column("operator", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.UniqueConstraint("namespace", "version", name="uq_runtime_config_version"),
    )
    op.create_index("idx_rcv_namespace", "runtime_config_versions", ["namespace", "version"])


def downgrade() -> None:
    op.drop_table("runtime_config_versions")
    op.drop_table("operational_commands")
    op.drop_table("operational_control_state")
    op.drop_table("runtime_feature_flags")
    op.drop_table("operational_audit")

