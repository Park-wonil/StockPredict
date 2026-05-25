"""Create institutional research governance tables.

Revision ID: 008
Revises: 007
Create Date: 2026-05-24

Tables:
  experiments          — 실험 레지스트리 (상태 머신)
  experiment_audit     — 상태 전환 이력 (append-only)
  leakage_findings     — leakage 감지 결과 (append-only)
  wf_results           — walk-forward fold 결과
  oos_holdouts         — OOS holdout 봉인 (experiment당 1건)
  factor_decay_log     — IC 감쇠 이력
  multiple_testing_log — 다중 검정 보정 이력
  research_lineage     — 데이터셋·파라미터·코드 lineage
  alpha_approvals      — 최종 승인 게이트 결과
"""
from alembic import op
import sqlalchemy as sa

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "experiments",
        sa.Column("experiment_id", sa.Text, primary_key=True),
        sa.Column("strategy_name", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="REGISTERED"),
        sa.Column("dataset_hash", sa.Text, nullable=False),
        sa.Column("param_hash", sa.Text, nullable=False),
        sa.Column("feature_hash", sa.Text, nullable=True),
        sa.Column("code_hash", sa.Text, nullable=True),
        sa.Column("parent_experiment_id", sa.Text, nullable=True),
        sa.Column("registered_at", sa.Text, nullable=False),
        sa.Column("last_updated_at", sa.Text, nullable=False),
    )
    op.create_index("idx_exp_strategy", "experiments", ["strategy_name", "status"])

    op.create_table(
        "experiment_audit",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("old_status", sa.Text, nullable=True),
        sa.Column("new_status", sa.Text, nullable=True),
        sa.Column("actor", sa.Text, nullable=True),
        sa.Column("detail", sa.Text, nullable=True),
        sa.Column("occurred_at", sa.Text, nullable=False),
    )
    op.create_index("idx_audit_exp", "experiment_audit", ["experiment_id"])

    op.create_table(
        "leakage_findings",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False),
        sa.Column("check_type", sa.Text, nullable=False),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("detail", sa.Text, nullable=False),
        sa.Column("detected_at", sa.Text, nullable=False),
    )
    op.create_index("idx_leak_exp", "leakage_findings", ["experiment_id"])

    op.create_table(
        "wf_results",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False),
        sa.Column("fold_idx", sa.Integer, nullable=False),
        sa.Column("split_type", sa.Text, nullable=False),
        sa.Column("train_start", sa.Text, nullable=False),
        sa.Column("train_end", sa.Text, nullable=False),
        sa.Column("test_start", sa.Text, nullable=False),
        sa.Column("test_end", sa.Text, nullable=False),
        sa.Column("test_sharpe", sa.Float, nullable=True),
        sa.Column("test_cagr_pct", sa.Float, nullable=True),
        sa.Column("test_mdd_pct", sa.Float, nullable=True),
        sa.Column("test_win_rate_pct", sa.Float, nullable=True),
        sa.Column("test_total_trades", sa.Integer, nullable=True),
        sa.Column("dominant_regime", sa.Text, nullable=True),
        sa.Column("is_profitable", sa.Integer, nullable=False),
        sa.Column("evaluated_at", sa.Text, nullable=False),
        sa.UniqueConstraint("experiment_id", "fold_idx", "split_type", name="uq_wf_fold"),
    )
    op.create_index("idx_wf_exp", "wf_results", ["experiment_id"])

    op.create_table(
        "oos_holdouts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False, unique=True),
        sa.Column("holdout_start", sa.Text, nullable=False),
        sa.Column("holdout_end", sa.Text, nullable=False),
        sa.Column("sealed_at", sa.Text, nullable=False),
        sa.Column("evaluated", sa.Integer, nullable=False, server_default="0"),
        sa.Column("live_sharpe", sa.Float, nullable=True),
        sa.Column("backtest_sharpe", sa.Float, nullable=True),
        sa.Column("degradation_ratio", sa.Float, nullable=True),
        sa.Column("evaluated_at", sa.Text, nullable=True),
    )
    op.create_index("idx_oos_exp", "oos_holdouts", ["experiment_id"])

    op.create_table(
        "factor_decay_log",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False),
        sa.Column("factor_name", sa.Text, nullable=False),
        sa.Column("horizon_days", sa.Integer, nullable=False),
        sa.Column("ic", sa.Float, nullable=False),
        sa.Column("half_life_days", sa.Float, nullable=True),
        sa.Column("sample_size", sa.Integer, nullable=True),
        sa.Column("regime", sa.Text, nullable=False, server_default="ALL"),
        sa.Column("measured_at", sa.Text, nullable=False),
        sa.UniqueConstraint(
            "experiment_id", "factor_name", "horizon_days", "regime",
            name="uq_fdecay",
        ),
    )
    op.create_index("idx_fdecay_exp", "factor_decay_log", ["experiment_id"])

    op.create_table(
        "multiple_testing_log",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False),
        sa.Column("strategy_family", sa.Text, nullable=False),
        sa.Column("n_trials", sa.Integer, nullable=False),
        sa.Column("raw_pvalue", sa.Float, nullable=False),
        sa.Column("corrected_pvalue", sa.Float, nullable=False),
        sa.Column("correction_method", sa.Text, nullable=False),
        sa.Column("passes_threshold", sa.Integer, nullable=False),
        sa.Column("logged_at", sa.Text, nullable=False),
    )
    op.create_index("idx_mt_exp", "multiple_testing_log", ["experiment_id"])

    op.create_table(
        "research_lineage",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False),
        sa.Column("parent_experiment_id", sa.Text, nullable=True),
        sa.Column("dataset_hash", sa.Text, nullable=False),
        sa.Column("feature_hash", sa.Text, nullable=True),
        sa.Column("param_hash", sa.Text, nullable=False),
        sa.Column("code_hash", sa.Text, nullable=True),
        sa.Column("created_at", sa.Text, nullable=False),
    )
    op.create_index("idx_lineage_exp", "research_lineage", ["experiment_id"])
    op.create_index("idx_lineage_hash", "research_lineage", ["dataset_hash", "param_hash"])

    op.create_table(
        "alpha_approvals",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("experiment_id", sa.Text, nullable=False, unique=True),
        sa.Column("approval_status", sa.Text, nullable=False),
        sa.Column("leakage_passed", sa.Integer, nullable=False),
        sa.Column("wf_robustness_score", sa.Float, nullable=True),
        sa.Column("mt_corrected_pvalue", sa.Float, nullable=True),
        sa.Column("oos_days", sa.Integer, nullable=True),
        sa.Column("param_stability_score", sa.Float, nullable=True),
        sa.Column("regime_robustness_score", sa.Float, nullable=True),
        sa.Column("factor_half_life_days", sa.Float, nullable=True),
        sa.Column("rejection_reasons", sa.Text, nullable=True),
        sa.Column("approved_by", sa.Text, nullable=True),
        sa.Column("approved_at", sa.Text, nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
    )
    op.create_index("idx_approvals_exp", "alpha_approvals", ["experiment_id"])


def downgrade() -> None:
    op.drop_table("alpha_approvals")
    op.drop_table("research_lineage")
    op.drop_table("multiple_testing_log")
    op.drop_table("factor_decay_log")
    op.drop_table("oos_holdouts")
    op.drop_table("wf_results")
    op.drop_table("leakage_findings")
    op.drop_table("experiment_audit")
    op.drop_table("experiments")
