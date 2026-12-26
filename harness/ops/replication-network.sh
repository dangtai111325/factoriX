#!/usr/bin/env bash
# Run one synthetic replication suite. Each invocation owns a fresh PG17 and internal network.
set -euo pipefail
cd "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
mode=${1:-}
case "$mode" in
    support|profiles|history|mixed|long-outage) ;;
    *) echo "Usage: bash harness/ops/replication-network.sh {support|profiles|history|mixed|long-outage}" >&2; exit 2 ;;
esac
image=${FACTORIX_TEST_IMAGE:-factorix-network-tests:local}
pg=postgres:17-alpine
docker image inspect "$image" "$pg" --format '{{.Id}}'
git rev-parse HEAD
sha256sum apps/center/tests/integration/test_replication_network_*.py

runid="fx-repl-test-$(date +%s)-$$"
label="factorix.network-test"
net=$(docker network create --internal --label "$label=$runid" "$runid")
runner="$runid-runner"
database="$runid-postgres"
cleanup() {
    for name in "$runner" "$database"; do
        if [[ $(docker inspect --format "{{index .Config.Labels \"$label\"}}" "$name" 2>/dev/null) == "$runid" ]]; then
            docker stop -t 5 "$name" >/dev/null
        fi
    done
    docker network rm "$net" >/dev/null
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Generate credentials locally for this invocation. Docker takes their values from the environment.
POSTGRES_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
FACTORIX_DATA_KEY=$(python3 -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())')
export POSTGRES_PASSWORD FACTORIX_DATA_KEY
export FACTORIX_DATABASE_URL="postgresql+asyncpg://test:${POSTGRES_PASSWORD}@postgres-test:5432/factorix_test"
docker run -d --rm --pull=never --network "$net" --network-alias postgres-test --name "$database" --label "$label=$runid" \
    --cpus .30 --memory 440m --memory-swap 440m --tmpfs /var/lib/postgresql/data:rw,size=360m \
    -e POSTGRES_USER=test -e POSTGRES_PASSWORD -e POSTGRES_DB=factorix_test "$pg" >/dev/null
for _ in {1..30}; do
    if docker exec "$database" pg_isready -h 127.0.0.1 -U test -d factorix_test >/dev/null; then break; fi
    sleep 1
done
docker exec "$database" pg_isready -h 127.0.0.1 -U test -d factorix_test
args=(--rm --pull=never --name "$runner" --label "$label=$runid" --network "$net" --workdir /repo
    --user "$(id -u):$(id -g)" --cpus .65 --memory 960m --memory-swap 960m --cap-drop ALL
    --security-opt no-new-privileges --tmpfs /data:rw,size=40m
    -e FACTORIX_DATABASE_URL -e FACTORIX_DATA_KEY -e FACTORIX_ENVIRONMENT=test
    -e FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB
    -e FACTORIX_SCHEMA_SQL=/repo/infrastructure/postgres/001_schema.sql -e FACTORIX_WEB_DIST=
    -e FACTORIX_RABBITMQ_URL= -e FACTORIX_RABBITMQ_MGMT_URL= -e FACTORIX_TDENGINE_DSN=
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/repo:/repo/apps/center/src:/repo/apps/acquisition/src:/repo/apps/shared/src)
for item in apps/center apps/shared/src apps/acquisition/src infrastructure/postgres tests conftest.py pytest.ini .env.test.example; do
    args+=(--mount "type=bind,source=$PWD/$item,target=/repo/$item,readonly")
done
docker run "${args[@]}" --entrypoint bash "$image" -ec 'cd apps/center && python -B -m alembic upgrade head'
if [[ "$mode" == support ]]; then
    tests=(
        apps/center/tests/unit/test_data_api_contract_v1.py::test_bad_clock_cannot_create_freshness
        apps/center/tests/unit/test_data_api_contract_signal_reader.py::test_live_replica_uses_clock_bound_and_never_refreshes_a_replay
        apps/center/tests/unit/replication/test_{heartbeat_clock,sync_heartbeat,edge_delivery_recovery,rotation_trust_clone,pairing_and_fleet,sync_engine_and_ack}.py
        apps/center/tests/unit/replication/test_external_export.py::test_old_heartbeat_never_proves_new_export_consent
        apps/center/tests/unit/replication/test_external_export.py::test_missing_markers_and_mixed_fences_are_safe
        apps/center/tests/integration/test_edge_review_integration.py::test_real_pg_mapping_origin_conflict_is_quarantined_without_canonical_overwrite_or_ack
        apps/center/tests/integration/test_replication_network_enrollment.py
        apps/center/tests/integration/test_live_wss_tls_pg_e2e.py
        apps/center/tests/integration/test_edge_review_integration.py::test_real_pg_live_latest_batch_and_atomic_rollback
        apps/center/tests/integration/test_edge_review_integration.py::test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23
        apps/center/tests/integration/test_edge_review_integration.py::test_real_pg_epoch_first_fences_late_history_without_td_or_ack
        apps/center/tests/integration/test_edge_review_integration.py::test_real_pg_edge_rotation_commits_before_confirm_and_retries_lost_reply
    )
    docker run "${args[@]}" --entrypoint python "$image" -m pytest -q -p no:cacheprovider --tb=short "${tests[@]}"
elif [[ "$mode" == mixed ]]; then
    old_revision=$(git rev-parse 'v1.0.0^{commit}')
    [[ "$old_revision" == "10ccb4372d51a166b3880204dab10574f2b30eb1" ]]
    git archive "$old_revision" apps/center/src apps/acquisition/src apps/shared/src |
        docker run -i "${args[@]}" --entrypoint bash -e FACTORIX_M_OLD_REVISION="$old_revision" -e FACTORIX_M_NETWORK_PROFILE=mixed "$image" -ec '
            mkdir -p /tmp/m-old-source
            tar -xf - -C /tmp/m-old-source
            exec python -m pytest -q -p no:cacheprovider --tb=short -s apps/center/tests/integration/test_replication_network_mixed.py'
elif [[ "$mode" == history ]]; then
    docker run "${args[@]}" -e FACTORIX_M_NETWORK_PROFILE="$mode" --entrypoint python "$image" -m pytest -q -p no:cacheprovider --tb=short -s apps/center/tests/integration/test_replication_network_history.py
else
    docker run "${args[@]}" -e FACTORIX_M_NETWORK_PROFILE="$mode" --entrypoint python "$image" -m pytest -q -p no:cacheprovider --tb=short -s apps/center/tests/integration/test_replication_network_profiles.py
fi
