"""Location directory (ADR-0005): directory_entry and the refresh cursor.

pg_trgm gives similarity search over Customer names and Location name, street and city;
the postcode is matched exactly. No contact columns exist: they are dropped at import.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TRGM_COLUMNS = (
    "customer_name",
    "customer_name_2",
    "location_name",
    "location_street",
    "location_city",
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_table(
        "directory_entry",
        sa.Column("service_point", sa.String(64), primary_key=True),
        sa.Column("customer_number", sa.String(64)),
        sa.Column("customer_name", sa.Text()),
        sa.Column("customer_name_2", sa.Text()),
        sa.Column("location_id", sa.String(64)),
        sa.Column("location_number", sa.String(64)),
        sa.Column("location_name", sa.Text()),
        sa.Column("location_street", sa.Text()),
        sa.Column("location_postcode", sa.String(16)),
        sa.Column("location_city", sa.Text()),
        sa.Column("location_country", sa.Text()),
        sa.Column("container", sa.Text()),
        sa.Column("container_number", sa.String(64)),
        sa.Column("waste_type", sa.Text()),
        sa.Column("waste_type_number", sa.String(64)),
        sa.Column("avv_code", sa.String(32)),
        sa.Column("avv_description", sa.Text()),
        sa.Column("order_type", sa.Text()),
        sa.Column("rhythm", sa.Text()),
        sa.Column("commissioned_disposer_number", sa.String(64)),
        sa.Column("commissioned_disposer_name", sa.Text()),
        sa.Column("performing_disposer_number", sa.String(64)),
        sa.Column("performing_disposer_name", sa.Text()),
        sa.Column("last_order_number", sa.String(16)),
        sa.Column("last_order_action", sa.Text()),
        sa.Column("last_order_date", sa.Date()),
        sa.Column("last_planned_quantity", sa.Integer()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
    )
    for col in TRGM_COLUMNS:
        op.create_index(
            f"ix_directory_entry_{col}_trgm",
            "directory_entry",
            [col],
            postgresql_using="gin",
            postgresql_ops={col: "gin_trgm_ops"},
        )
    op.create_index("ix_directory_entry_postcode", "directory_entry", ["location_postcode"])
    op.create_index(
        "ix_directory_entry_location", "directory_entry", ["customer_number", "location_id"]
    )
    op.create_index("ix_directory_entry_last_seen_at", "directory_entry", ["last_seen_at"])

    op.create_table(
        "directory_scan_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("cursor", sa.Text(), nullable=False, server_default=""),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
    )


def downgrade() -> None:
    op.drop_table("directory_scan_state")
    op.drop_table("directory_entry")
