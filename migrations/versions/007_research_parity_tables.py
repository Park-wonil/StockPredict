"""Create research-production parity tables.

Revision ID: 007
Revises: 006
Create Date: 2026-05-24

Tables:
  slippage_calibration  — ticker/side/regime별 실측 슬리피지 커브
  cost_curves           — 시간대별·규모별 비용 커브
  backtest_vs_live      — live vs backtest drift 이력 (append-only)
"""
from alembic import op
import sqlalchemy as sa

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "slippage_calibration",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("ticker", sa.Text, nullable=False),
        sa.Column("side", sa.Text, nullable=False),
        sa.Column("regime", sa.Text, nullable=False, server_default="ALL"),
        sa.Column("window_days", sa.Integer, nullable=False),
        sa.Column("p50_bps", sa.Float, nullable=False),
        sa.Column("p90_bps", sa.Float, nullable=False),
        sa.Column("p95_bps", sa.Float, nullable=False),
        sa.Column("sample_count", sa.Integer, nullable=False),
        sa.Column("calibrated_at", sa.Text, nullable=False),
        sa.UniqueConstraint("ticker", "side", "regime", "window_days",
                            name="uq_sc_ticker_side_regime_window"),
    )
    op.create_index("idx_sc_ticker", "slippage_calibration", ["ticker", "side", "regime"])

    op.create_table(
        "cost_curves",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("curve_type", sa.Text, nullable=False),
        sa.Column("ticker", sa.Text, nullable=True),
        sa.Column("side", sa.Text, nullable=True),
        sa.Column("dimension_key", sa.Text, nullable=False),
        sa.Column("avg_slip_bps", sa.Float, nullable=True),
        sa.Column("p50_slip_bps", sa.Float, nullable=True),
        sa.Column("p95_slip_bps", sa.Float, nullable=True),
        sa.Column("avg_commission_bps", sa.Float, nullable=True),
        sa.Column("sample_count", sa.Integer, nullable=True),
        sa.Column("window_days", sa.Integer, nullable=True),
        sa.Column("calibrated_at", sa.Text, nullable=False),
        sa.UniqueConstraint("curve_type", "ticker", "side", "dimension_key", "window_days",
                            name="uq_cc_composite"),
    )
    op.create_index("idx_cc_ticker", "cost_curves", ["ticker", "side", "curve_type"])

    op.create_table(
        "backtest_vs_live",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("date_str", sa.Text, nullable=False),
        sa.Column("metric_name", sa.Text, nullable=False),
        sa.Column("live_value", sa.Float, nullable=False),
        sa.Column("backtest_value", sa.Float, nullable=False),
        sa.Column("drift", sa.Float, nullable=False),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("checked_at", sa.Text, nullable=False),
    )
    op.create_index("idx_bvl_date", "backtest_vs_live", ["date_str"])


def downgrade() -> None:
    op.drop_table("backtest_vs_live")
    op.drop_table("cost_curves")
    op.drop_table("slippage_calibration")
