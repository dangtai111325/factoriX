"""Bind an Edge's derived-result approval to one recipient, input and target Model field."""
from alembic import op

revision = "0035_model_result_consent"
down_revision = "0034_integration_outputs"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE edge_model_result_consents (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants(id),
            peer_trust_id uuid NOT NULL REFERENCES peer_trust(id) ON DELETE CASCADE,
            peer_installation_id uuid NOT NULL, origin_installation_id uuid NOT NULL,
            peer_key_version integer NOT NULL, origin_epoch bigint NOT NULL, policy_revision bigint NOT NULL,
            scope_revision bigint NOT NULL, catalog_revision bigint NOT NULL,
            input_kind text NOT NULL CHECK(input_kind IN ('signal','asset')), input_id uuid NOT NULL,
            signal_id uuid GENERATED ALWAYS AS (CASE WHEN input_kind='signal' THEN input_id END)
                STORED REFERENCES signal_definitions(id) ON DELETE CASCADE,
            asset_id uuid GENERATED ALWAYS AS (CASE WHEN input_kind='asset' THEN input_id END)
                STORED REFERENCES resources(id) ON DELETE CASCADE,
            model_id uuid NOT NULL, field_id uuid NOT NULL, schema_revision integer NOT NULL CHECK(schema_revision>=0),
            UNIQUE(tenant_id,peer_trust_id,input_kind,input_id,model_id,field_id,schema_revision)
        )
    """)
    op.execute("""
        CREATE TABLE replica_model_result_consents (
            tenant_id uuid NOT NULL REFERENCES tenants(id), peer_trust_id uuid NOT NULL REFERENCES peer_trust(id) ON DELETE CASCADE,
            id uuid NOT NULL, input_kind text NOT NULL CHECK(input_kind IN ('signal','asset')), input_id uuid NOT NULL,
            model_id uuid NOT NULL, field_id uuid NOT NULL, schema_revision integer NOT NULL,
            PRIMARY KEY(tenant_id,peer_trust_id,id)
        )
    """)
    op.execute("CREATE INDEX ix_model_result_target ON replica_model_result_consents(tenant_id,model_id,field_id,schema_revision)")


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM edge_model_result_consents)
          THEN RAISE EXCEPTION 'Retain existing owner decisions during binary rollback.'; END IF; END $$""")
    op.execute("DELETE FROM replica_external_export_grants WHERE source_kind='model_result'")
    op.drop_table("replica_model_result_consents")
    op.drop_table("edge_model_result_consents")
