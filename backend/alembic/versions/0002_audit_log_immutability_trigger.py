"""Add database-level append-only immutability triggers on audit_log."""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_audit_log_immutability_trigger"
down_revision: str | Sequence[str] | None = "0001_initial_oltp_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Prevent UPDATE and DELETE operations on `audit_log` at the database layer."""
    dialect_name = op.get_bind().dialect.name
    if dialect_name == "postgresql":
        # Alembic defaults alembic_version.version_num to VARCHAR(32); widen it
        # before storing this 35-character revision identifier on PostgreSQL.
        op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")
        op.execute(
            """
            CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                RAISE EXCEPTION 'audit_log is append-only; UPDATE and DELETE are forbidden.';
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_audit_log_immutable
            BEFORE UPDATE OR DELETE ON audit_log
            FOR EACH ROW
            EXECUTE FUNCTION prevent_audit_log_mutation();
            """
        )
    elif dialect_name == "sqlite":
        op.execute(
            """
            CREATE TRIGGER trg_audit_log_no_update
            BEFORE UPDATE ON audit_log
            BEGIN
                SELECT RAISE(ABORT, 'audit_log is append-only; UPDATE is forbidden.');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_audit_log_no_delete
            BEFORE DELETE ON audit_log
            BEGIN
                SELECT RAISE(ABORT, 'audit_log is append-only; DELETE is forbidden.');
            END;
            """
        )


def downgrade() -> None:
    """Forward-only migrations disallow downgrades."""
    raise NotImplementedError("UDIOS OLTP migrations are forward-only; downgrade is disabled.")
