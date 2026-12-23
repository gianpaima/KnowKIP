"""conectores cívicos: watched_entity, gobpe_official_snapshot, gobpe_norm,
contractor, procurement_record y conosce_loaded_period (ADR-0010, Fase 2).

Revision ID: f4b7e2c18a90
Revises: e3a9c52d71b4
Create Date: 2026-12-23 19:50:00.000000

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f4b7e2c18a90"
down_revision = "e3a9c52d71b4"
branch_labels = None
depends_on = None

_PROCUREMENT_KIND = sa.Enum(
    "OCDS_PROCESS",
    "MINOR_8UIT",
    "CONOSCE_ORDER",
    name="procurement_kind",
    native_enum=False,
    length=48,
)
_CONTRACTOR_KIND = sa.Enum(
    "RUC_10",
    "RUC_20",
    "FOREIGN",
    "OTHER",
    name="contractor_kind",
    native_enum=False,
    length=48,
)


def upgrade() -> None:
    op.create_table(
        "watched_entity",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("ruc", sa.String(length=20), nullable=False),
        sa.Column("gobpe_slug", sa.String(length=100), nullable=True),
        sa.Column("seace_ocds_id", sa.String(length=80), nullable=True),
        sa.Column("seace_8uit_id", sa.String(length=40), nullable=True),
        sa.Column("organization_id", sa.String(length=32), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_watched_entity_slug", "watched_entity", ["slug"], unique=True)
    op.create_index("ix_watched_entity_ruc", "watched_entity", ["ruc"])
    op.create_index("ix_watched_entity_organization_id", "watched_entity", ["organization_id"])

    op.create_table(
        "gobpe_official_snapshot",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("watched_entity_id", sa.String(length=32), nullable=False),
        sa.Column("entry_key", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=400), nullable=False),
        sa.Column("name_normalized", sa.String(length=400), nullable=False),
        sa.Column("identifier_value", sa.String(length=40), nullable=True),
        sa.Column("role_title", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("started_at_raw", sa.String(length=100), nullable=True),
        sa.Column("started_at", sa.Date(), nullable=True),
        sa.Column("resolution_raw", sa.String(length=400), nullable=True),
        sa.Column("email", sa.String(length=250), nullable=True),
        sa.Column("phone", sa.String(length=120), nullable=True),
        sa.Column("profile_url", sa.String(length=500), nullable=True),
        sa.Column("person_id", sa.String(length=32), nullable=True),
        sa.Column("artifact_version_id", sa.String(length=32), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["watched_entity_id"], ["watched_entity.id"]),
        sa.ForeignKeyConstraint(["person_id"], ["person.id"]),
        sa.ForeignKeyConstraint(["artifact_version_id"], ["artifact_version.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "watched_entity_id", "entry_key", name="uq_gobpe_official_entity_entry"
        ),
    )
    op.create_index(
        "ix_gobpe_official_snapshot_watched_entity_id",
        "gobpe_official_snapshot",
        ["watched_entity_id"],
    )
    op.create_index(
        "ix_gobpe_official_snapshot_name_normalized",
        "gobpe_official_snapshot",
        ["name_normalized"],
    )
    op.create_index(
        "ix_gobpe_official_snapshot_identifier_value",
        "gobpe_official_snapshot",
        ["identifier_value"],
    )
    op.create_index(
        "ix_gobpe_official_snapshot_started_at", "gobpe_official_snapshot", ["started_at"]
    )
    op.create_index(
        "ix_gobpe_official_snapshot_person_id", "gobpe_official_snapshot", ["person_id"]
    )

    op.create_table(
        "gobpe_norm",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("watched_entity_id", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=100), nullable=False),
        sa.Column("code", sa.String(length=300), nullable=True),
        sa.Column("title", sa.String(length=1000), nullable=False),
        sa.Column("doc_type", sa.String(length=200), nullable=True),
        sa.Column("published_date", sa.Date(), nullable=True),
        sa.Column("published_raw", sa.String(length=100), nullable=True),
        sa.Column("issuer", sa.String(length=400), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("page_url", sa.String(length=500), nullable=True),
        sa.Column("pdf_url", sa.String(length=500), nullable=True),
        sa.Column("artifact_version_id", sa.String(length=32), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["watched_entity_id"], ["watched_entity.id"]),
        sa.ForeignKeyConstraint(["artifact_version_id"], ["artifact_version.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("watched_entity_id", "external_id", name="uq_gobpe_norm_entity_ext"),
    )
    op.create_index("ix_gobpe_norm_watched_entity_id", "gobpe_norm", ["watched_entity_id"])
    op.create_index("ix_gobpe_norm_code", "gobpe_norm", ["code"])
    op.create_index("ix_gobpe_norm_published_date", "gobpe_norm", ["published_date"])

    op.create_table(
        "contractor",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("ruc", sa.String(length=32), nullable=False),
        sa.Column("name_canonical", sa.String(length=500), nullable=False),
        sa.Column("name_normalized", sa.String(length=500), nullable=False),
        sa.Column("kind", _CONTRACTOR_KIND, nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_contractor_ruc", "contractor", ["ruc"], unique=True)
    op.create_index("ix_contractor_name_normalized", "contractor", ["name_normalized"])

    op.create_table(
        "procurement_record",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("source_kind", _PROCUREMENT_KIND, nullable=False),
        sa.Column("external_key", sa.String(length=200), nullable=False),
        sa.Column("watched_entity_id", sa.String(length=32), nullable=True),
        sa.Column("entity_ruc", sa.String(length=20), nullable=True),
        sa.Column("entity_name", sa.String(length=400), nullable=True),
        sa.Column("contractor_id", sa.String(length=32), nullable=True),
        sa.Column("contractor_ruc", sa.String(length=32), nullable=True),
        sa.Column("contractor_name", sa.String(length=500), nullable=True),
        sa.Column("nomenclature", sa.String(length=300), nullable=True),
        sa.Column("order_type", sa.String(length=120), nullable=True),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("object_type", sa.String(length=120), nullable=True),
        sa.Column("method", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=120), nullable=True),
        sa.Column("outcome", sa.String(length=120), nullable=True),
        sa.Column("amount", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="PEN"),
        sa.Column("reserved_amount", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("issued_date", sa.Date(), nullable=True),
        sa.Column("period", sa.String(length=7), nullable=True),
        sa.Column("area_usuaria", sa.String(length=300), nullable=True),
        sa.Column("tenderers_count", sa.Integer(), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("documents_json", sa.JSON(), nullable=True),
        sa.Column("details_json", sa.JSON(), nullable=True),
        sa.Column("artifact_version_id", sa.String(length=32), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["watched_entity_id"], ["watched_entity.id"]),
        sa.ForeignKeyConstraint(["contractor_id"], ["contractor.id"]),
        sa.ForeignKeyConstraint(["artifact_version_id"], ["artifact_version.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_kind", "external_key", name="uq_procurement_source_ext"),
    )
    op.create_index(
        "ix_procurement_record_watched_entity_id", "procurement_record", ["watched_entity_id"]
    )
    op.create_index("ix_procurement_record_entity_ruc", "procurement_record", ["entity_ruc"])
    op.create_index("ix_procurement_record_contractor_id", "procurement_record", ["contractor_id"])
    op.create_index("ix_procurement_record_contractor_ruc", "procurement_record", ["contractor_ruc"])
    op.create_index("ix_procurement_record_nomenclature", "procurement_record", ["nomenclature"])
    op.create_index("ix_procurement_record_issued_date", "procurement_record", ["issued_date"])
    op.create_index("ix_procurement_record_period", "procurement_record", ["period"])
    op.create_index(
        "ix_procurement_entity_date", "procurement_record", ["entity_ruc", "issued_date"]
    )
    op.create_index(
        "ix_procurement_contractor_date", "procurement_record", ["contractor_ruc", "issued_date"]
    )
    op.create_index(
        "ix_procurement_kind_period", "procurement_record", ["source_kind", "period"]
    )

    op.create_table(
        "conosce_loaded_period",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("scope_key", sa.String(length=120), nullable=False),
        sa.Column("source_kind", sa.String(length=40), nullable=False),
        sa.Column("rows_matched", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("period", "scope_key", name="uq_conosce_period_scope"),
    )
    op.create_index("ix_conosce_loaded_period_period", "conosce_loaded_period", ["period"])
    op.create_index("ix_conosce_loaded_period_scope_key", "conosce_loaded_period", ["scope_key"])


def downgrade() -> None:
    op.drop_index("ix_conosce_loaded_period_scope_key", table_name="conosce_loaded_period")
    op.drop_index("ix_conosce_loaded_period_period", table_name="conosce_loaded_period")
    op.drop_table("conosce_loaded_period")

    op.drop_index("ix_procurement_kind_period", table_name="procurement_record")
    op.drop_index("ix_procurement_contractor_date", table_name="procurement_record")
    op.drop_index("ix_procurement_entity_date", table_name="procurement_record")
    op.drop_index("ix_procurement_record_period", table_name="procurement_record")
    op.drop_index("ix_procurement_record_issued_date", table_name="procurement_record")
    op.drop_index("ix_procurement_record_nomenclature", table_name="procurement_record")
    op.drop_index("ix_procurement_record_contractor_ruc", table_name="procurement_record")
    op.drop_index("ix_procurement_record_contractor_id", table_name="procurement_record")
    op.drop_index("ix_procurement_record_entity_ruc", table_name="procurement_record")
    op.drop_index("ix_procurement_record_watched_entity_id", table_name="procurement_record")
    op.drop_table("procurement_record")

    op.drop_index("ix_contractor_name_normalized", table_name="contractor")
    op.drop_index("ix_contractor_ruc", table_name="contractor")
    op.drop_table("contractor")

    op.drop_index("ix_gobpe_norm_published_date", table_name="gobpe_norm")
    op.drop_index("ix_gobpe_norm_code", table_name="gobpe_norm")
    op.drop_index("ix_gobpe_norm_watched_entity_id", table_name="gobpe_norm")
    op.drop_table("gobpe_norm")

    op.drop_index("ix_gobpe_official_snapshot_person_id", table_name="gobpe_official_snapshot")
    op.drop_index("ix_gobpe_official_snapshot_started_at", table_name="gobpe_official_snapshot")
    op.drop_index(
        "ix_gobpe_official_snapshot_identifier_value", table_name="gobpe_official_snapshot"
    )
    op.drop_index(
        "ix_gobpe_official_snapshot_name_normalized", table_name="gobpe_official_snapshot"
    )
    op.drop_index(
        "ix_gobpe_official_snapshot_watched_entity_id", table_name="gobpe_official_snapshot"
    )
    op.drop_table("gobpe_official_snapshot")

    op.drop_index("ix_watched_entity_organization_id", table_name="watched_entity")
    op.drop_index("ix_watched_entity_ruc", table_name="watched_entity")
    op.drop_index("ix_watched_entity_slug", table_name="watched_entity")
    op.drop_table("watched_entity")
