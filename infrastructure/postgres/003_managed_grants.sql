-- Managed PostgreSQL exact runtime grant matrix + maintenance objects (idempotent).
--
-- Run as the migration login (owner_role) AFTER `alembic upgrade head`. Runtime app receives
-- only the operations actually issued by Center/Acquisition/workers, never broad DML defaults.
-- Contains no application table/data mutation, so the clean-state contract remains unchanged.
\set ON_ERROR_STOP on

\set owner_role factorix_owner
\getenv owner_role POSTGRES_OWNER_ROLE
\set app_user factorix_app
\getenv app_user POSTGRES_APP_USER
\set explorer_role factorix_explorer_ro
\getenv explorer_role POSTGRES_EXPLORER_ROLE

SELECT COALESCE(NULLIF(:'owner_role', ''), 'factorix_owner') AS owner_role \gset
SELECT COALESCE(NULLIF(:'app_user', ''), 'factorix_app') AS app_user \gset
SELECT COALESCE(NULLIF(:'explorer_role', ''), 'factorix_explorer_ro') AS explorer_role \gset

-- Pre-provision observation partitions for the previous month through the next 12 months.
-- Managed runtime never issues DDL; missing distant months fail closed until this job reruns.
SELECT format(
    'CREATE TABLE IF NOT EXISTS public.%I PARTITION OF public.observations FOR VALUES FROM (%L) TO (%L)',
    'observations_' || to_char(month_start, 'YYYY_MM'),
    to_char(month_start, 'YYYY-MM-DD'),
    to_char(month_start + interval '1 month', 'YYYY-MM-DD')
)
FROM generate_series(
    date_trunc('month', now() AT TIME ZONE 'UTC') - interval '1 month',
    date_trunc('month', now() AT TIME ZONE 'UTC') + interval '12 months',
    interval '1 month'
) AS month_start \gexec

-- Reset runtime ACLs to a read-only baseline, then apply explicit minimal DML grants.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM :"app_user";
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM :"app_user";
REVOKE ALL ON SCHEMA public FROM :"app_user";
GRANT USAGE ON SCHEMA public TO :"app_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"app_user";

-- INSERT grants (runtime tables actually receiving inserts/upserts).
GRANT INSERT ON TABLE
    public.acquisition_jobs, public.admin_accounts, public.audit_events, public.collector_runtime_status,
    public.commissioning_jobs, public.connections, public.dashboard_revisions, public.dashboard_templates,
    public.dashboards, public.edge_mounts, public.export_jobs, public.fleet_installations,
    public.formula_definitions, public.formula_dependencies, public.hierarchy_views, public.ingest_dedup,
    public.installation_profile, public.latest_signal_state, public.login_throttle, public.model_refs,
    public.model_snapshots, public.model_state, public.observation_quarantine, public.observations,
    public.output_groups, public.pairing_sessions, public.password_reset_codes, public.peer_trust,
    public.relation_types, public.replica_catalog_changes, public.replica_catalog_revision,
    public.replica_catalog_staging, public.replica_catalog_state, public.replica_connections,
    public.replica_dashboards, public.replica_history_records, public.replica_identity_map,
    public.replica_latest, public.replica_models, public.replica_origin_epochs, public.replica_relations,
    public.replica_resources, public.replica_signals, public.replica_source_capabilities,
    public.replica_storage_inventory, public.replica_types, public.replication_applied_coverage,
    public.replication_backfill_jobs, public.replication_capture_intents, public.replication_checkpoints,
    public.replication_epoch_transitions, public.replication_gap_ranges, public.replication_inbox,
    public.replication_outbox, public.resource_relations, public.resource_types, public.resources,
    public.retention_jobs, public.retention_policies, public.saved_queries, public.secret_store,
    public.sessions, public.signal_bindings, public.signal_definitions, public.sites, public.source_fields,
    public.storage_bindings, public.storage_bulk_jobs, public.storage_datasets, public.storage_dependencies,
    public.storage_design_versions, public.storage_designs, public.storage_field_bindings,
    public.storage_field_state, public.storage_object_drafts, public.storage_objects,
    public.storage_operations, public.storage_physical_registry, public.storage_record_outbox,
    public.storage_recording_policies, public.sync_policies, public.sync_policy_status,
    public.telemetry_generations, public.tenants, public.type_adjacency
TO :"app_user";

-- UPDATE grants (only mutable state/upsert targets; append-only tables are excluded).
GRANT UPDATE ON TABLE
    public.acquisition_jobs, public.admin_accounts, public.collector_runtime_status, public.commissioning_jobs,
    public.connections, public.dashboard_templates, public.dashboards, public.edge_mounts,
    public.export_jobs, public.fleet_installations, public.formula_definitions, public.installation_profile,
    public.latest_signal_state, public.login_throttle, public.model_state, public.output_groups,
    public.pairing_sessions, public.password_reset_codes, public.peer_trust, public.replica_catalog_revision,
    public.replica_catalog_state, public.replica_connections, public.replica_dashboards, public.replica_latest,
    public.replica_models, public.replica_origin_epochs, public.replica_resources, public.replica_signals,
    public.replica_source_capabilities, public.replication_applied_coverage, public.replication_backfill_jobs,
    public.replication_capture_intents, public.replication_checkpoints, public.replication_epoch_transitions,
    public.replication_inbox, public.replication_outbox, public.resource_relations, public.resources,
    public.retention_policies, public.saved_queries, public.sessions, public.signal_bindings,
    public.signal_definitions, public.storage_bindings, public.storage_bulk_jobs, public.storage_datasets,
    public.storage_designs, public.storage_field_state, public.storage_object_drafts, public.storage_objects,
    public.storage_operations, public.storage_physical_registry, public.storage_recording_policies,
    public.storage_record_outbox, public.sync_policies, public.sync_policy_status, public.telemetry_generations
TO :"app_user";

-- DELETE grants (catalog edit, archive retention, telemetry retention/reset and outbox cleanup only).
GRANT DELETE ON TABLE
    public.acquisition_jobs, public.commissioning_jobs, public.connections, public.dashboard_revisions,
    public.dashboard_templates, public.dashboards, public.export_jobs, public.formula_definitions,
    public.formula_dependencies, public.ingest_dedup, public.latest_signal_state, public.login_throttle,
    public.mapping_definitions, public.model_refs, public.model_snapshots, public.model_state,
    public.observation_quarantine, public.observations, public.output_deliveries, public.output_group_members,
    public.output_groups, public.password_reset_codes, public.replica_catalog_staging,
    public.replica_connections, public.replica_dashboards, public.replica_models, public.replica_relations,
    public.replica_resources, public.replica_signals, public.replica_storage_inventory, public.replica_types,
    public.replication_capture_intents, public.resource_relations, public.resources, public.saved_queries,
    public.signal_bindings, public.signal_definitions, public.source_fields, public.storage_bindings,
    public.storage_dependencies, public.storage_designs, public.storage_field_bindings,
    public.storage_field_state, public.storage_physical_registry, public.storage_record_outbox
TO :"app_user";

-- Keys are retained for audit. Only their use and revocation timestamps may change.
GRANT INSERT ON TABLE public.integration_applications, public.integration_credentials TO :"app_user";
GRANT UPDATE (scope_json, scope_revision, enabled, updated_at) ON public.integration_applications TO :"app_user";
GRANT UPDATE (last_used_at, revoked_at) ON public.integration_credentials TO :"app_user";
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.integration_model_fields, public.integration_model_publications, public.replica_external_model_latest TO :"app_user";
GRANT SELECT,INSERT,UPDATE ON TABLE public.alarm_rules, public.alarm_incidents, public.alarm_journal_heads, public.alarm_replica_checkpoints TO :"app_user";
GRANT SELECT,INSERT ON TABLE public.alarm_rule_revisions, public.alarm_transitions, public.alarm_delivery_intents TO :"app_user";
GRANT SELECT,INSERT,DELETE ON TABLE public.alarm_pending_samples TO :"app_user";
GRANT SELECT, INSERT, DELETE ON TABLE public.edge_model_result_consents, public.replica_model_result_consents TO :"app_user";
GRANT SELECT, INSERT, DELETE ON TABLE public.integration_model_receipts TO :"app_user";
GRANT INSERT, DELETE ON TABLE public.edge_external_export_grants, public.replica_external_export_grants TO :"app_user";

-- Delivery workers lease and settle existing work; revocation clears the encrypted destination credential.
GRANT INSERT, UPDATE ON TABLE public.integration_outputs, public.integration_deliveries,
    public.integration_delivery_attempts TO :"app_user";
-- Private report artifacts are immutable. Retention may delete expired bytes.
GRANT SELECT, INSERT, UPDATE ON TABLE public.report_templates, public.report_shifts,
    public.report_schedules, public.report_runs TO :"app_user";
GRANT SELECT, INSERT ON TABLE public.report_revisions TO :"app_user";
GRANT SELECT, INSERT, DELETE ON TABLE public.report_artifacts TO :"app_user";
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.integration_metrics TO :"app_user";
GRANT DELETE ON TABLE public.integration_deliveries TO :"app_user";

-- Append-only / protected tables: explicit least privilege overrides.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE public.audit_events FROM :"app_user";
GRANT SELECT, INSERT ON TABLE public.audit_events TO :"app_user";
REVOKE ALL ON TABLE public.alembic_version FROM :"app_user";
GRANT SELECT ON TABLE public.alembic_version TO :"app_user";
REVOKE UPDATE, TRUNCATE ON TABLE public.observations FROM :"app_user";
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE public.alembic_version FROM :"app_user";

-- Ensure future owner-created tables/sequences only get the read-only baseline by default.
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public REVOKE ALL ON TABLES FROM :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public REVOKE ALL ON SEQUENCES FROM :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public GRANT SELECT ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";

-- Controlled owner-owned SECURITY DEFINER helper for bounded health-audit noise pruning.
-- Runtime app has no broad DELETE/UPDATE on audit_events; only this fixed-type bounded function.
CREATE OR REPLACE FUNCTION public.factorix_prune_audit_noise(p_cutoff timestamptz, p_batch integer DEFAULT 5000)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $fn$
DECLARE
    v_batch integer := LEAST(GREATEST(COALESCE(p_batch, 5000), 1), 10000);
    v_deleted integer := 0;
BEGIN
    IF p_cutoff IS NULL THEN
        RETURN 0;
    END IF;
    DELETE FROM public.audit_events
    WHERE id IN (
        SELECT id
        FROM public.audit_events
        WHERE event_type = ANY (ARRAY[
            'INGEST_REJECTED', 'CONNECTION_DEGRADED', 'CONNECTION_RECOVERED', 'EDGE_OFFLINE', 'EDGE_ONLINE'
        ]::text[])
          AND occurred_at < p_cutoff
        ORDER BY occurred_at, id
        LIMIT v_batch
    );
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted;
END
$fn$;
ALTER FUNCTION public.factorix_prune_audit_noise(timestamptz, integer) OWNER TO :"owner_role";
REVOKE ALL ON FUNCTION public.factorix_prune_audit_noise(timestamptz, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.factorix_prune_audit_noise(timestamptz, integer) TO :"app_user";

-- Partitions are accessed through the parent; grant DML on child tables explicitly as well.
SELECT format('GRANT SELECT, INSERT, DELETE ON TABLE public.%I TO %I', c.relname, :'app_user')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind IN ('r', 'p')
  AND c.relname LIKE 'observations\_%' \gexec