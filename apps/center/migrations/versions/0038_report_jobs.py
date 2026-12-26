"""Versioned definitions, leased jobs and atomically published private artifacts."""

from alembic import op

revision = "0038_report_jobs"
down_revision = "0037_output_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("report_shifts", "report_templates", "report_schedules"):
        op.execute(f"""
            CREATE TABLE {name} (
                id uuid PRIMARY KEY,
                tenant_id uuid NOT NULL REFERENCES tenants(id),
                owner_id uuid NOT NULL,
                name text NOT NULL,
                revision integer NOT NULL CHECK (revision > 0),
                spec jsonb NOT NULL CHECK (jsonb_typeof(spec)='object'),
                updated_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE(tenant_id,id)
            )
        """)
    op.execute("""
        ALTER TABLE report_templates
            ADD COLUMN destination_ids uuid[] NOT NULL DEFAULT '{}',
            ADD COLUMN shift_id uuid,
            ADD FOREIGN KEY (tenant_id,shift_id) REFERENCES report_shifts(tenant_id,id)
    """)
    op.execute("""
        CREATE TABLE report_revisions (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            kind text NOT NULL CHECK(kind IN ('shifts','templates','schedules')),
            entity_id uuid NOT NULL, revision integer NOT NULL CHECK(revision>0),
            actor_id uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            spec jsonb NOT NULL, PRIMARY KEY(tenant_id,kind,entity_id,revision)
        )
    """)
    op.execute("""
        ALTER TABLE report_schedules
            ADD COLUMN template_id uuid NOT NULL,
            ADD COLUMN shift_id uuid,
            ADD COLUMN enabled boolean NOT NULL DEFAULT false,
            ADD COLUMN next_run_at timestamptz,
            ADD COLUMN last_success_at timestamptz,
            ADD FOREIGN KEY (tenant_id,template_id) REFERENCES report_templates(tenant_id,id),
            ADD FOREIGN KEY (tenant_id,shift_id) REFERENCES report_shifts(tenant_id,id)
    """)
    op.execute("CREATE INDEX ix_report_schedule_due ON report_schedules(next_run_at,id) WHERE enabled")
    op.execute("""
        CREATE TABLE report_runs (
            id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants(id), actor_id uuid NOT NULL,
            template_id uuid NOT NULL, template_name text NOT NULL, template_revision integer NOT NULL,
            destination_ids uuid[] NOT NULL DEFAULT '{}',
            schedule_id uuid, schedule_revision integer, previous_run_id uuid, version integer NOT NULL,
            window_start timestamptz NOT NULL, window_end timestamptz NOT NULL,
            snapshot jsonb NOT NULL, dedup_key text NOT NULL,
            status text NOT NULL CHECK(status IN ('QUEUED','GENERATING','CANCELLED','FAILED','PARTIAL','COMPLETED')),
            progress integer NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND 100),
            created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
            attempts integer NOT NULL DEFAULT 0, lease_id uuid, lease_until timestamptz,
            coverage jsonb, issues jsonb NOT NULL DEFAULT '[]',
            CHECK (window_start < window_end AND version > 0),
            CHECK ((lease_id IS NOT NULL AND lease_until IS NOT NULL) = (status='GENERATING')),
            CHECK ((finished_at IS NULL) = (status IN ('GENERATING','QUEUED'))),
            UNIQUE(tenant_id,id), UNIQUE(tenant_id,dedup_key),
            FOREIGN KEY (tenant_id,template_id) REFERENCES report_templates(tenant_id,id),
            FOREIGN KEY (tenant_id,schedule_id) REFERENCES report_schedules(tenant_id,id),
            FOREIGN KEY (tenant_id,previous_run_id) REFERENCES report_runs(tenant_id,id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_report_queue ON report_runs(created_at,id) WHERE status IN ('QUEUED','GENERATING')
    """)
    op.execute("CREATE INDEX ix_report_recent ON report_runs(tenant_id,created_at DESC,id DESC)")
    op.execute("""
        CREATE TABLE report_artifacts (
            tenant_id uuid NOT NULL, run_id uuid NOT NULL, format text NOT NULL CHECK(format IN ('pdf','csv')),
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 4194304),
            expires_at timestamptz NOT NULL,
            PRIMARY KEY(tenant_id,run_id,format),
            FOREIGN KEY(tenant_id,run_id) REFERENCES report_runs(tenant_id,id)
        )
    """)
    op.execute("CREATE INDEX ix_report_expiry ON report_artifacts(expires_at)")


def downgrade() -> None:
    for name in (
        "report_artifacts",
        "report_runs",
        "report_schedules",
        "report_templates",
        "report_shifts",
        "report_revisions",
    ):
        op.execute(f"DROP TABLE {name}")
