"""0004 append-only immutability for report_evidence and report_approvals

Enforces PostgreSQL-level append-only immutability on `report_evidence` and
`report_approvals` via defense-in-depth:
1. BEFORE UPDATE OR DELETE row-level triggers (`prevent_append_only_mutation`)
   that block any modification or deletion of historical rows.
2. Revoking UPDATE and DELETE table privileges from `smip_app` (when present)
   while preserving SELECT and INSERT so new evidence/approval records can
   always be appended and the migration role retains full schema management.

Revision ID: 0004_append_only_audit_records
Revises: 0003_intelligence_and_reporting
Create Date: 2026-12-09
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0004_append_only_audit_records"
down_revision: Union[str, Sequence[str], None] = "0003_intelligence_and_reporting"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_append_only_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'Table % is append-only; % operations are not permitted',
                TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_report_evidence_append_only
        BEFORE UPDATE OR DELETE ON report_evidence
        FOR EACH ROW
        EXECUTE FUNCTION prevent_append_only_mutation();
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_report_approvals_append_only
        BEFORE UPDATE OR DELETE ON report_approvals
        FOR EACH ROW
        EXECUTE FUNCTION prevent_append_only_mutation();
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                REVOKE UPDATE, DELETE ON TABLE report_evidence, report_approvals FROM smip_app;
                GRANT SELECT, INSERT ON TABLE report_evidence, report_approvals TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                GRANT UPDATE, DELETE ON TABLE report_evidence, report_approvals TO smip_app;
            END IF;
        END
        $$;
        """
    )

    op.execute("DROP TRIGGER IF EXISTS trg_report_approvals_append_only ON report_approvals;")
    op.execute("DROP TRIGGER IF EXISTS trg_report_evidence_append_only ON report_evidence;")
    op.execute("DROP FUNCTION IF EXISTS prevent_append_only_mutation();")
