"""casos de investigación, evidencias vinculadas y seguimiento de trámites SAIP/denuncias (Fase 4).

Revision ID: c8d4e1f92a30
Revises: a7c3d9e15b20
Create Date: 2026-12-23 21:05:00.000000

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c8d4e1f92a30"
down_revision = "a7c3d9e15b20"
branch_labels = None
depends_on = None

_CASE_STATUS = sa.Enum(
    "DRAFT",
    "INVESTIGATING",
    "READY_TO_FILE",
    "FILED",
    "CLOSED",
    "ARCHIVED",
    name="case_status",
    native_enum=False,
    length=48,
)
_CASE_PRIORITY = sa.Enum(
    "LOW",
    "MEDIUM",
    "HIGH",
    name="case_priority",
    native_enum=False,
    length=48,
)
_EVIDENCE_KIND = sa.Enum(
    "SIGNAL",
    "PROCUREMENT",
    "OFFICIAL",
    "NORM",
    "FILE_ATTACHMENT",
    "NOTE",
    name="case_evidence_kind",
    native_enum=False,
    length=48,
)
_FILING_CHANNEL = sa.Enum(
    "SAIP_TRANSPARENCIA",
    "CONTRALORIA_SINAD",
    "PCM_DENUNCIAS",
    "OCI_ENTIDAD",
    "FISCALIA",
    "OTRO",
    name="filing_channel",
    native_enum=False,
    length=48,
)
_FILING_STATUS = sa.Enum(
    "DRAFT",
    "FILED",
    "IN_REVIEW",
    "ANSWERED",
    "APPEALED",
    "CLOSED",
    name="filing_status",
    native_enum=False,
    length=48,
)


def upgrade() -> None:
    op.create_table(
        "investigation_case",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("watched_entity_id", sa.String(length=32), nullable=True),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("hypothesis", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", _CASE_STATUS, nullable=False, server_default="DRAFT"),
        sa.Column("priority", _CASE_PRIORITY, nullable=False, server_default="MEDIUM"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["watched_entity_id"], ["watched_entity.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_investigation_case_code", "investigation_case", ["code"], unique=True)
    op.create_index(
        "ix_investigation_case_watched_entity_id", "investigation_case", ["watched_entity_id"]
    )
    op.create_index("ix_investigation_case_status", "investigation_case", ["status"])

    op.create_table(
        "case_evidence_item",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=32), nullable=False),
        sa.Column("kind", _EVIDENCE_KIND, nullable=False),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("signal_id", sa.String(length=32), nullable=True),
        sa.Column("procurement_record_id", sa.String(length=32), nullable=True),
        sa.Column("official_snapshot_id", sa.String(length=32), nullable=True),
        sa.Column("gobpe_norm_id", sa.String(length=32), nullable=True),
        sa.Column("artifact_version_id", sa.String(length=32), nullable=True),
        sa.Column("file_name", sa.String(length=300), nullable=True),
        sa.Column("file_sha256", sa.String(length=64), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("event_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(length=10), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["investigation_case.id"]),
        sa.ForeignKeyConstraint(["signal_id"], ["integrity_signal.id"]),
        sa.ForeignKeyConstraint(["procurement_record_id"], ["procurement_record.id"]),
        sa.ForeignKeyConstraint(["official_snapshot_id"], ["gobpe_official_snapshot.id"]),
        sa.ForeignKeyConstraint(["gobpe_norm_id"], ["gobpe_norm.id"]),
        sa.ForeignKeyConstraint(["artifact_version_id"], ["artifact_version.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_case_evidence_item_case_id", "case_evidence_item", ["case_id"])
    op.create_index("ix_case_evidence_item_signal_id", "case_evidence_item", ["signal_id"])
    op.create_index(
        "ix_case_evidence_item_procurement_record_id",
        "case_evidence_item",
        ["procurement_record_id"],
    )
    op.create_index(
        "ix_case_evidence_item_official_snapshot_id",
        "case_evidence_item",
        ["official_snapshot_id"],
    )
    op.create_index("ix_case_evidence_item_gobpe_norm_id", "case_evidence_item", ["gobpe_norm_id"])
    op.create_index("ix_case_evidence_item_file_sha256", "case_evidence_item", ["file_sha256"])
    op.create_index("ix_case_evidence_item_event_date", "case_evidence_item", ["event_date"])

    op.create_table(
        "case_filing",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=32), nullable=False),
        sa.Column("channel", _FILING_CHANNEL, nullable=False),
        sa.Column("recipient_entity", sa.String(length=300), nullable=False),
        sa.Column("tracking_code", sa.String(length=120), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=False),
        sa.Column("status", _FILING_STATUS, nullable=False, server_default="DRAFT"),
        sa.Column("filed_date", sa.Date(), nullable=True),
        sa.Column("legal_deadline_days", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("responded_date", sa.Date(), nullable=True),
        sa.Column("response_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["investigation_case.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_case_filing_case_id", "case_filing", ["case_id"])
    op.create_index("ix_case_filing_tracking_code", "case_filing", ["tracking_code"])
    op.create_index("ix_case_filing_status", "case_filing", ["status"])
    op.create_index("ix_case_filing_filed_date", "case_filing", ["filed_date"])
    op.create_index("ix_case_filing_due_date", "case_filing", ["due_date"])


def downgrade() -> None:
    op.drop_index("ix_case_filing_due_date", table_name="case_filing")
    op.drop_index("ix_case_filing_filed_date", table_name="case_filing")
    op.drop_index("ix_case_filing_status", table_name="case_filing")
    op.drop_index("ix_case_filing_tracking_code", table_name="case_filing")
    op.drop_index("ix_case_filing_case_id", table_name="case_filing")
    op.drop_table("case_filing")

    op.drop_index("ix_case_evidence_item_event_date", table_name="case_evidence_item")
    op.drop_index("ix_case_evidence_item_file_sha256", table_name="case_evidence_item")
    op.drop_index("ix_case_evidence_item_gobpe_norm_id", table_name="case_evidence_item")
    op.drop_index("ix_case_evidence_item_official_snapshot_id", table_name="case_evidence_item")
    op.drop_index("ix_case_evidence_item_procurement_record_id", table_name="case_evidence_item")
    op.drop_index("ix_case_evidence_item_signal_id", table_name="case_evidence_item")
    op.drop_index("ix_case_evidence_item_case_id", table_name="case_evidence_item")
    op.drop_table("case_evidence_item")

    op.drop_index("ix_investigation_case_status", table_name="investigation_case")
    op.drop_index("ix_investigation_case_watched_entity_id", table_name="investigation_case")
    op.drop_index("ix_investigation_case_code", table_name="investigation_case")
    op.drop_table("investigation_case")
