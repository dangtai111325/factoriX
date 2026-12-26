"""Persist owner alarm state, ordered transitions, source-bound delivery and replica checkpoints."""
from alembic import op

revision="0036_alarm_lifecycle"
down_revision="0035_model_result_consent"
branch_labels=None
depends_on=None


def upgrade():
    op.execute("""
        CREATE TABLE alarm_rules (
            id uuid PRIMARY KEY,tenant_id uuid NOT NULL REFERENCES tenants(id),origin_id uuid NOT NULL,
            name text NOT NULL,source_kind text NOT NULL,source_id uuid NOT NULL,source_label text NOT NULL,enabled boolean NOT NULL,
            revision integer NOT NULL CHECK(revision>0),spec jsonb NOT NULL,
            runtime jsonb NOT NULL DEFAULT '{}',next_due timestamptz NOT NULL DEFAULT now(),
            active_incident uuid,owner_generation uuid,updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX ix_alarm_rule_due ON alarm_rules(next_due,id) WHERE enabled")
    op.execute("CREATE INDEX ix_alarm_signal_rules ON alarm_rules(tenant_id,source_id) WHERE enabled AND source_kind='signal'")
    op.execute("""CREATE TABLE alarm_pending_samples(tenant_id uuid NOT NULL REFERENCES tenants(id),
        rule_id uuid NOT NULL REFERENCES alarm_rules(id),rule_revision integer NOT NULL,epoch bigint NOT NULL,
        event_id text NOT NULL,source_at timestamptz NOT NULL,received_at timestamptz NOT NULL,
        value_json jsonb,quality text NOT NULL,PRIMARY KEY(tenant_id,rule_id,rule_revision,epoch,event_id))""")
    op.execute("CREATE INDEX ix_alarm_samples_due ON alarm_pending_samples(rule_id,rule_revision,received_at,event_id)")
    op.execute("CREATE INDEX ix_alarm_rule_catalog ON alarm_rules(tenant_id,id)")
    op.execute("""CREATE TABLE alarm_rule_revisions(
        tenant_id uuid NOT NULL REFERENCES tenants(id),rule_id uuid NOT NULL REFERENCES alarm_rules(id),
        revision integer NOT NULL,spec jsonb NOT NULL,actor uuid NOT NULL,reason text,
        occurred_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(tenant_id,rule_id,revision))""")
    op.execute("""CREATE TABLE alarm_incidents(
        id uuid PRIMARY KEY,tenant_id uuid NOT NULL REFERENCES tenants(id),origin_id uuid NOT NULL,origin_epoch bigint NOT NULL,
        origin_incident_id uuid NOT NULL,rule_id uuid NOT NULL,rule_revision integer NOT NULL,rule_name text NOT NULL,
        source_kind text NOT NULL,source_id uuid NOT NULL,source_label text NOT NULL,
        severity text NOT NULL,condition text NOT NULL,value_json jsonb,quality text NOT NULL,
        state text NOT NULL CHECK(state IN ('ACTIVE','CLEARED','CLOSED')),activated_at timestamptz NOT NULL,
        cleared_at timestamptz,acked_at timestamptz,ack_by uuid,ack_note text,revision integer NOT NULL,
        replica boolean NOT NULL,cause_id uuid,cause_label text,source_event_id text,
        UNIQUE(tenant_id,origin_id,origin_epoch,origin_incident_id))""")
    op.execute("""CREATE UNIQUE INDEX uq_alarm_one_open ON alarm_incidents(tenant_id,rule_id)
        WHERE NOT replica AND state='ACTIVE'""")
    op.execute("CREATE INDEX ix_alarm_incident_read ON alarm_incidents(tenant_id,activated_at DESC,id DESC)")
    op.execute("""CREATE TABLE alarm_journal_heads(tenant_id uuid NOT NULL REFERENCES tenants(id),origin_id uuid NOT NULL,
        origin_epoch bigint NOT NULL,last_sequence bigint NOT NULL,PRIMARY KEY(tenant_id,origin_id,origin_epoch))""")
    op.execute("""CREATE TABLE alarm_transitions(id uuid PRIMARY KEY,tenant_id uuid NOT NULL REFERENCES tenants(id),
        incident_id uuid NOT NULL REFERENCES alarm_incidents(id),origin_id uuid NOT NULL,origin_epoch bigint NOT NULL,
        sequence bigint NOT NULL,origin_transition_id uuid NOT NULL,transition text NOT NULL,occurred_at timestamptz NOT NULL,
        received_at timestamptz NOT NULL DEFAULT now(),actor uuid,note text,payload jsonb NOT NULL,
        UNIQUE(tenant_id,origin_id,origin_epoch,sequence),UNIQUE(tenant_id,origin_id,origin_epoch,origin_transition_id))""")
    op.execute("CREATE INDEX ix_alarm_history ON alarm_transitions(tenant_id,occurred_at DESC,id DESC)")
    op.execute("""CREATE TABLE alarm_delivery_intents(tenant_id uuid NOT NULL REFERENCES tenants(id),transition_id uuid NOT NULL
        REFERENCES alarm_transitions(id),output_id uuid NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(tenant_id,transition_id,output_id))""")
    op.execute("""CREATE TABLE alarm_replica_checkpoints(tenant_id uuid NOT NULL REFERENCES tenants(id),
        trust_id uuid NOT NULL REFERENCES peer_trust(id) ON DELETE CASCADE,origin_id uuid NOT NULL,origin_epoch bigint NOT NULL,
        scope_revision bigint NOT NULL,policy_revision bigint NOT NULL,ready boolean NOT NULL DEFAULT false,
        last_sequence bigint NOT NULL DEFAULT 0,last_seen_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(tenant_id,trust_id,origin_id,origin_epoch))""")


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM alarm_rules) OR EXISTS(SELECT FROM alarm_transitions)
        THEN RAISE EXCEPTION 'Retain alarm history when rolling back the application.'; END IF; END $$""")
    for table in ("alarm_replica_checkpoints","alarm_pending_samples","alarm_delivery_intents","alarm_transitions","alarm_journal_heads",
                  "alarm_incidents","alarm_rule_revisions","alarm_rules"):
        op.drop_table(table)
