"""Add AI ingestion identity and idempotency records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_ai_ingestion_api"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _column_names(inspector: sa.Inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    document_columns = _column_names(inspector, "documents")
    additions = {
        "external_system": sa.Column("external_system", sa.String(100), nullable=True),
        "external_id": sa.Column("external_id", sa.String(200), nullable=True),
        "content_format": sa.Column(
            "content_format",
            sa.String(30),
            nullable=False,
            server_default="markdown",
        ),
        "producer": sa.Column(
            "producer",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        "provenance": sa.Column(
            "provenance",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    }
    for name, column in additions.items():
        if name not in document_columns:
            op.add_column("documents", column)

    inspector = sa.inspect(bind)
    unique_names = {
        constraint["name"] for constraint in inspector.get_unique_constraints("documents")
    }
    if "uq_documents_external_identity" not in unique_names:
        op.create_unique_constraint(
            "uq_documents_external_identity",
            "documents",
            ["external_system", "external_id"],
        )

    if "ingestion_requests" not in inspector.get_table_names():
        op.create_table(
            "ingestion_requests",
            sa.Column("id", sa.UUID(), nullable=False),
            sa.Column("idempotency_key", sa.String(200), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.Column("document_id", sa.UUID(), nullable=True),
            sa.Column("job_id", sa.UUID(), nullable=True),
            sa.Column("response_status", sa.Integer(), nullable=False),
            sa.Column(
                "response_body",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["job_id"], ["ingestion_jobs.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_ingestion_requests_idempotency_key",
            "ingestion_requests",
            ["idempotency_key"],
            unique=True,
        )
        op.create_index(
            "ix_ingestion_requests_document_id",
            "ingestion_requests",
            ["document_id"],
        )
        op.create_index(
            "ix_ingestion_requests_job_id",
            "ingestion_requests",
            ["job_id"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "ingestion_requests" in inspector.get_table_names():
        op.drop_table("ingestion_requests")

    unique_names = {
        constraint["name"] for constraint in inspector.get_unique_constraints("documents")
    }
    if "uq_documents_external_identity" in unique_names:
        op.drop_constraint(
            "uq_documents_external_identity",
            "documents",
            type_="unique",
        )

    document_columns = _column_names(inspector, "documents")
    for name in (
        "provenance",
        "producer",
        "content_format",
        "external_id",
        "external_system",
    ):
        if name in document_columns:
            op.drop_column("documents", name)
