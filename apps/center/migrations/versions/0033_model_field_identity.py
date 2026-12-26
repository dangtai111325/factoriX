"""Index stable model field identities and pin observable outcomes to committed model revisions."""
from alembic import op

revision = "0033_model_field_identity"
down_revision = "0032_edge_external_export"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE integration_model_fields (
            point_id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            model_id uuid NOT NULL,
            replica boolean NOT NULL,
            local_model uuid GENERATED ALWAYS AS (CASE WHEN NOT replica THEN model_id END) STORED
                REFERENCES output_groups(id) ON DELETE CASCADE,
            remote_model uuid GENERATED ALWAYS AS (CASE WHEN replica THEN model_id END) STORED,
            field_id uuid NOT NULL,
            node_key text,
            field_path text NOT NULL,
            data_type text NOT NULL,
            unit text,
            semantic_signature text NOT NULL,
            schema_revision integer NOT NULL,
            active boolean NOT NULL DEFAULT true,
            valid_from timestamptz NOT NULL DEFAULT transaction_timestamp(),
            generation uuid NOT NULL
        )
    """)
    op.execute("CREATE INDEX ix_external_model_fields ON integration_model_fields(tenant_id,model_id,replica,active)")
    op.execute("CREATE UNIQUE INDEX uq_external_model_field_identity ON integration_model_fields(tenant_id,model_id,replica,field_id)")
    op.execute("""
        CREATE TABLE integration_model_publications (
            tenant_id uuid NOT NULL REFERENCES tenants(id),
            model_id uuid NOT NULL REFERENCES output_groups(id) ON DELETE CASCADE,
            field_id uuid NOT NULL REFERENCES integration_model_fields(point_id) ON DELETE CASCADE,
            allow_aggregate_only boolean NOT NULL DEFAULT false,
            schema_revision integer NOT NULL,
            PRIMARY KEY (tenant_id,model_id,field_id)
        )
    """)
    # A complete catalog rebuild deletes/reinserts replica_models; keep their serving field IDs
    # attached to the durable identity map, never to that transient projection.
    op.execute("""ALTER TABLE edge_external_export_grants DROP CONSTRAINT edge_external_export_grants_source_kind_check,
                  ADD CONSTRAINT edge_external_export_grants_source_kind_check CHECK(source_kind IN ('asset','signal','model_field')),
                  ADD COLUMN model_field_id uuid GENERATED ALWAYS AS
                    (CASE WHEN source_kind='model_field' THEN source_id END) STORED
                    REFERENCES integration_model_fields(point_id) ON DELETE CASCADE,
                  ADD COLUMN model_schema_revision integer""")
    op.execute("""ALTER TABLE replica_external_export_grants ADD COLUMN model_schema_revision integer,
                  ADD COLUMN model_consent_revision bigint, ADD COLUMN field_policy jsonb""")
    op.execute("""
        CREATE TABLE replica_external_model_latest (
            tenant_id uuid NOT NULL REFERENCES tenants(id), point_id uuid NOT NULL REFERENCES integration_model_fields(point_id) ON DELETE CASCADE,
            trust_id uuid NOT NULL REFERENCES peer_trust(id) ON DELETE CASCADE, consent_revision bigint NOT NULL,
            epoch bigint NOT NULL, schema_revision integer NOT NULL, sampled_at timestamptz NOT NULL,
            evaluation_id uuid NOT NULL, value_json jsonb, quality text NOT NULL,
            PRIMARY KEY (tenant_id,point_id)
        )
    """)
    op.execute("""
        CREATE FUNCTION fx_model_leaves(spec jsonb) RETURNS TABLE(
            field_path text,node_key text,data_type text,unit text,semantic_signature text
        ) LANGUAGE sql IMMUTABLE AS $$
            WITH RECURSIVE nodes(node,path) AS (
                SELECT spec->'root',''::text WHERE jsonb_typeof(spec->'root')='object'
                UNION ALL
                SELECT c.item, CASE WHEN n.path='' THEN '' ELSE n.path || '/' END ||
                       CASE WHEN n.node->>'type'='array' THEN (c.ord-1)::text
                            ELSE replace(replace(c.item->>'key','~','~0'),'/','~1') END
                  FROM nodes n CROSS JOIN LATERAL jsonb_array_elements(
                    CASE WHEN n.node->>'type' IN ('object','array') AND jsonb_typeof(n.node->'children')='array'
                         THEN n.node->'children' ELSE '[]'::jsonb END
                  ) WITH ORDINALITY c(item,ord)
            ), leaves AS (
                SELECT path,node FROM nodes WHERE node->>'type'='field' AND path<>''
                UNION ALL
                SELECT ltrim(COALESCE(f->>'path',f->>'key',f->>'name'),'/'),f FROM jsonb_array_elements(
                      CASE WHEN NOT (spec ? 'root') AND jsonb_typeof(spec->'fields')='array'
                           THEN spec->'fields' ELSE '[]'::jsonb END) f
            )
            SELECT path,CASE WHEN NULLIF(node->>'id','') IS NOT NULL THEN 'node:' || (node->>'id') END,
                   CASE COALESCE(node->>'value_type',node->>'data_type',node->>'type','auto')
                     WHEN 'number' THEN 'float64' WHEN 'boolean' THEN 'bool' WHEN 'field' THEN 'auto'
                     ELSE COALESCE(node->>'value_type',node->>'data_type',node->>'type','auto') END,
                   node->>'unit',encode(sha256(convert_to(jsonb_build_array(node-'key'-'name'-'path'-'id',spec->'strict')::text,'UTF8')),'hex')
              FROM leaves WHERE path<>'' AND path IS NOT NULL
            UNION ALL
            SELECT k, 'strict:'||k, 'float64', u, encode(sha256(convert_to((spec->'strict')::text,'UTF8')),'hex')
              FROM (VALUES ('total_production_rate',spec->'strict'->>'production_unit'),
                           ('total_power',spec->'strict'->>'power_unit'),
                           ('specific_energy_rate','kWh/t')) AS canonical(k,u)
             WHERE spec->'strict'->>'mode'='multi_edge_summary' AND NOT EXISTS(SELECT FROM leaves WHERE path=k)
        $$
    """)
    op.execute("""
        CREATE FUNCTION fx_index_model_fields(tid uuid,mid uuid,ver integer,body jsonb,mirror boolean,enabled boolean)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE batch uuid := gen_random_uuid();
        BEGIN
            IF enabled THEN
                WITH raw AS MATERIALIZED (
                    SELECT l.*,NULL::uuid AS upstream FROM fx_model_leaves(CASE WHEN mirror THEN '{}'::jsonb ELSE body END) l
                    UNION ALL
                    SELECT f->>'path',NULL,COALESCE(f->>'data_type','auto'),f->>'unit',
                           COALESCE(f->>'data_type','auto') || ':' || COALESCE(f->>'unit',''),(f->>'field_id')::uuid
                      FROM jsonb_array_elements(CASE WHEN mirror AND jsonb_typeof(body)='array' THEN body ELSE '[]'::jsonb END) f
                     WHERE f->>'field_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                       AND COALESCE(f->>'path','')<>''
                ), checked AS (
                    SELECT r.*,count(*) OVER (PARTITION BY field_path) AS paths,
                           count(*) OVER (PARTITION BY node_key) AS nodes,
                           count(*) OVER (PARTITION BY upstream) AS original_ids FROM raw r
                ), matched AS MATERIALIZED (
                    SELECT c.*,COALESCE(prev.point_id,gen_random_uuid()) AS chosen
                      FROM checked c LEFT JOIN integration_model_fields prev ON prev.tenant_id=tid
                       AND prev.model_id=mid AND prev.replica=mirror AND (
                           (mirror AND prev.field_id=c.upstream) OR
                           (NOT mirror AND prev.active AND c.nodes=1 AND c.node_key=prev.node_key
                            AND prev.semantic_signature=c.semantic_signature))
                     WHERE c.paths=1 AND (NOT mirror OR (c.original_ids=1 AND
                           (prev.point_id IS NULL OR prev.semantic_signature=c.semantic_signature)))
                )
                INSERT INTO integration_model_fields(point_id,tenant_id,model_id,replica,field_id,node_key,field_path,
                           data_type,unit,semantic_signature,schema_revision,active,generation)
                SELECT chosen,tid,mid,mirror,COALESCE(upstream,chosen),CASE WHEN nodes=1 THEN node_key END,field_path,
                       data_type,unit,semantic_signature,ver,true,batch FROM matched
                ON CONFLICT(point_id) DO UPDATE SET field_path=excluded.field_path,node_key=excluded.node_key,
                    data_type=excluded.data_type,unit=excluded.unit,semantic_signature=excluded.semantic_signature,
                    schema_revision=excluded.schema_revision,active=true,generation=excluded.generation,
                    valid_from=CASE WHEN integration_model_fields.field_path<>excluded.field_path OR NOT integration_model_fields.active
                                 THEN transaction_timestamp() ELSE integration_model_fields.valid_from END;
            END IF;
            UPDATE integration_model_fields SET active=false WHERE tenant_id=tid AND model_id=mid
                AND replica=mirror AND active AND generation<>batch;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION fx_index_local_model() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='UPDATE' AND NEW.spec_json IS NOT DISTINCT FROM OLD.spec_json AND NEW.status=OLD.status THEN
                UPDATE integration_model_fields SET schema_revision=NEW.version WHERE tenant_id=NEW.tenant_id
                    AND model_id=NEW.id AND NOT replica AND active AND schema_revision<>NEW.version;
            ELSE
                PERFORM fx_index_model_fields(NEW.tenant_id,NEW.id,NEW.version,NEW.spec_json,false,NEW.status='ACTIVE');
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION fx_index_replica_model() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM fx_index_model_fields(NEW.tenant_id,NEW.center_id,NEW.revision,NEW.fields_json,true,
                                          NEW.accessible AND NEW.status IN ('ACTIVE','RUNNING','PAUSED'));
            RETURN NEW;
        END $$
    """)
    op.execute("""CREATE TRIGGER trg_external_local_model AFTER INSERT OR UPDATE OF spec_json,version,status ON output_groups
                  FOR EACH ROW EXECUTE FUNCTION fx_index_local_model()""")
    op.execute("""CREATE TRIGGER trg_external_replica_model AFTER INSERT OR UPDATE OF fields_json,revision,status,accessible ON replica_models
                  FOR EACH ROW EXECUTE FUNCTION fx_index_replica_model()""")
    op.execute("""
        SELECT fx_index_model_fields(tenant_id,id,version,spec_json,false,true) FROM output_groups WHERE status='ACTIVE'
    """)
    op.execute("""
        SELECT fx_index_model_fields(tenant_id,center_id,revision,fields_json,true,true) FROM replica_models
         WHERE accessible AND status IN ('ACTIVE','RUNNING','PAUSED')
    """)
    op.execute("""
        CREATE TABLE integration_model_receipts (
            tenant_id uuid NOT NULL REFERENCES tenants(id), model_id uuid NOT NULL REFERENCES output_groups(id) ON DELETE CASCADE,
            sampled_at timestamptz NOT NULL, evaluation_id uuid NOT NULL, evaluation_epoch bigint NOT NULL,
            schema_revision integer NOT NULL, field_outcomes jsonb NOT NULL, body_digest bytea NOT NULL,
            PRIMARY KEY (tenant_id,model_id,sampled_at)
        )
    """)
    op.execute("CREATE INDEX ix_model_receipts_retention ON integration_model_receipts(model_id,sampled_at DESC)")
    op.execute("""ALTER TABLE model_state ADD COLUMN evaluation_id uuid, ADD COLUMN schema_revision integer,
                  ADD COLUMN evaluation_epoch bigint, ADD COLUMN field_outcomes jsonb""")
    op.execute("""
        CREATE FUNCTION fx_fence_legacy_model_evaluation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.evaluation_id IS NOT DISTINCT FROM OLD.evaluation_id AND
               ROW(NEW.body_text,NEW.sampled_at,NEW.errors_json) IS DISTINCT FROM ROW(OLD.body_text,OLD.sampled_at,OLD.errors_json) THEN
                NEW.evaluation_id := NULL;
                NEW.schema_revision := NULL;
                NEW.evaluation_epoch := NULL;
                NEW.field_outcomes := NULL;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""CREATE TRIGGER trg_external_model_evaluation BEFORE UPDATE ON model_state
                  FOR EACH ROW EXECUTE FUNCTION fx_fence_legacy_model_evaluation()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM integration_model_fields) THEN
        RAISE EXCEPTION 'Existing external field identities must be retained; use a compatible binary.';
        END IF; END $$""")
    op.execute("DROP TRIGGER trg_external_model_evaluation ON model_state")
    op.execute("DROP FUNCTION fx_fence_legacy_model_evaluation()")
    op.execute("DROP TRIGGER trg_external_local_model ON output_groups")
    op.execute("DROP TRIGGER trg_external_replica_model ON replica_models")
    for signature in ("fx_index_local_model()", "fx_index_replica_model()",
                      "fx_index_model_fields(uuid,uuid,integer,jsonb,boolean,boolean)", "fx_model_leaves(jsonb)"):
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("""ALTER TABLE model_state DROP COLUMN evaluation_id,DROP COLUMN schema_revision,
                  DROP COLUMN evaluation_epoch,DROP COLUMN field_outcomes""")
    op.drop_table("replica_external_model_latest")
    op.execute("""ALTER TABLE replica_external_export_grants DROP COLUMN model_schema_revision,
                  DROP COLUMN model_consent_revision,DROP COLUMN field_policy""")
    op.execute("""ALTER TABLE edge_external_export_grants DROP CONSTRAINT edge_external_export_grants_source_kind_check,
                  ADD CONSTRAINT edge_external_export_grants_source_kind_check CHECK(source_kind IN ('asset','signal')),
                  DROP COLUMN model_schema_revision,DROP COLUMN model_field_id""")
    op.drop_table("integration_model_receipts")
    op.drop_table("integration_model_publications")
    op.drop_table("integration_model_fields")
