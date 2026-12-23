"""motor de señales deterministas de integridad: integrity_signal (ADR-0010, Fase 3).

Revision ID: a7c3d9e15b20
Revises: f4b7e2c18a90
Create Date: 2026-12-23 20:55:00.000000

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a7c3d9e15b20"
down_revision = "f4b7e2c18a90"
branch_labels = None
depends_on = None

_SIGNAL_CODE = sa.Enum(
    "SPLITTING_8UIT",
    "CONTRACTOR_CONCENTRATION",
    "SINGLE_BIDDER_PROCESS",
    "IDENTICAL_AMOUNT_CLUSTER",
    "POST_APPOINTMENT_SURGE",
    name="signal_code",
    native_enum=False,
    length=48,
)
_SIGNAL_SEVERITY = sa.Enum(
    "LOW",
    "MEDIUM",
    "HIGH",
    name="signal_severity",
    native_enum=False,
    length=48,
)
_SIGNAL_STATUS = sa.Enum(
    "NEW",
    "REVIEWING",
    "PROMOTED_TO_CASE",
    "DISMISSED",
    name="signal_status",
    native_enum=False,
    length=48,
)


def upgrade() -> None:
    op.create_table(
        "integrity_signal",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("watched_entity_id", sa.String(length=32), nullable=False),
        sa.Column("signal_code", _SIGNAL_CODE, nullable=False),
        sa.Column("rule_version", sa.String(length=80), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("severity", _SIGNAL_SEVERITY, nullable=False),
        sa.Column("status", _SIGNAL_STATUS, nullable=False, server_default="NEW"),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("period_from", sa.Date(), nullable=True),
        sa.Column("period_to", sa.Date(), nullable=True),
        sa.Column("total_amount", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="PEN"),
        sa.Column("records_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("contractor_ruc", sa.String(length=32), nullable=True),
        sa.Column("contractor_name", sa.String(length=500), nullable=True),
        sa.Column("official_snapshot_id", sa.String(length=32), nullable=True),
        sa.Column("official_name", sa.String(length=400), nullable=True),
        sa.Column("official_role", sa.String(length=500), nullable=True),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["watched_entity_id"], ["watched_entity.id"]),
        sa.ForeignKeyConstraint(["official_snapshot_id"], ["gobpe_official_snapshot.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "watched_entity_id", "fingerprint", name="uq_signal_entity_fingerprint"
        ),
    )
    op.create_index(
        "ix_integrity_signal_watched_entity_id", "integrity_signal", ["watched_entity_id"]
    )
    op.create_index("ix_integrity_signal_status", "integrity_signal", ["status"])
    op.create_index("ix_integrity_signal_contractor_ruc", "integrity_signal", ["contractor_ruc"])
    op.create_index(
        "ix_integrity_signal_official_snapshot_id", "integrity_signal", ["official_snapshot_id"]
    )
    op.create_index(
        "ix_signal_entity_code_sev",
        "integrity_signal",
        ["watched_entity_id", "signal_code", "severity"],
    )


def downgrade() -> None:
    op.drop_index("ix_signal_entity_code_sev", table_name="integrity_signal")
    op.drop_index("ix_integrity_signal_official_snapshot_id", table_name="integrity_signal")
    op.drop_index("ix_integrity_signal_contractor_ruc", table_name="integrity_signal")
    op.drop_index("ix_integrity_signal_status", table_name="integrity_signal")
    op.drop_index("ix_integrity_signal_watched_entity_id", table_name="integrity_signal")
    op.drop_table("integrity_signal")
