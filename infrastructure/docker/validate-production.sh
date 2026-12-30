#!/usr/bin/env bash
# Run only against a disposable Compose project. Invoked by the hosted deployment job.
set -euo pipefail
: "${REPOLENS_DEPLOYMENT_TEST_PROJECT:?set a disposable Compose project}"
: "${REPOLENS_DEPLOYMENT_TEST_ENV:?set the Compose environment file}"
: "${REPOLENS_SMOKE_URL:?set the edge URL}"
: "${REPOLENS_SMOKE_USER:?set the HTTP user}"
: "${REPOLENS_SMOKE_PASSWORD:?set the HTTP password}"

compose=(docker compose -p "$REPOLENS_DEPLOYMENT_TEST_PROJECT" --env-file "$REPOLENS_DEPLOYMENT_TEST_ENV" -f infrastructure/docker/compose.production.yml)
edge="${REPOLENS_SMOKE_URL%/}"
api="$edge/backend/api/v1/repositories"
curl_auth=(curl --silent --show-error --max-time 10 -u "$REPOLENS_SMOKE_USER:$REPOLENS_SMOKE_PASSWORD")
work=$(mktemp -d)
trap 'rm -f "$work/backup.dump" "$work/queued.json"; rmdir "$work"' EXIT

status() { "${curl_auth[@]}" -o /dev/null -w '%{http_code}' "$@"; }
await_status() {
    local expected=$1
    shift
    for attempt in {1..45}; do
        if [[ $(status "$@") == "$expected" ]]; then return; fi
        sleep 2
    done
    printf 'Timed out expecting HTTP %s for %s\n' "$expected" "$*" >&2
    return 1
}

if [[ ${1:-} == operational ]]; then
    [[ $(curl -sS -o /dev/null -w '%{http_code}' "$edge/") == 401 ]]
    [[ $(curl -sS -o /dev/null -w '%{http_code}' "$api") == 401 ]]
    await_status 200 "$edge/"
    await_status 200 "$edge/backend/health/ready"
    [[ $(status -H 'Sec-Fetch-Site: cross-site' "$api") == 403 ]]
    [[ $(status "$api") == 200 ]]

    "${compose[@]}" stop worker
    payload='{"github_url":"https://github.com/pallets/flask","commit_sha":"05e9c6bd630ecf4ec0ec884b1fc7901663737bc7"}'
    "${curl_auth[@]}" --fail -H 'Content-Type: application/json' -d "$payload" "$api/ingest" > "$work/queued.json"
    [[ $(status -H 'Content-Type: application/json' -d "$payload" "$api/ingest") == 503 ]]
    run=$(python -c 'import json,sys; v=json.load(sys.stdin); assert v["status"]=="QUEUED"; print(v["analysis_run_id"])' < "$work/queued.json")
    "${compose[@]}" start worker
    "${curl_auth[@]}" --max-time 150 --fail -N "$api/events/$run" | grep '"step": "COMPLETED"'
    "${compose[@]}" stop db
    await_status 200 "$edge/backend/health/live"
    await_status 503 "$edge/backend/health/ready"
    "${compose[@]}" start db
    await_status 200 "$edge/backend/health/ready"
    printf 'Private edge, durable queued job, queue capacity, SSE and database recovery passed.\n'
elif [[ ${1:-} == backup ]]; then
    sql() {
        local database=$1
        shift
        "${compose[@]}" exec -T db psql -X -U postgres -d "$database" -v ON_ERROR_STOP=1 -At "$@"
    }
    runtime_permissions="SELECT NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb
        AND NOT has_schema_privilege(rolname, 'public', 'CREATE')
        AND has_table_privilege(rolname, 'repositories', 'SELECT')
        AND has_table_privilege(rolname, 'repositories', 'INSERT')
        AND has_table_privilege(rolname, 'repositories', 'UPDATE')
        AND has_table_privilege(rolname, 'repositories', 'DELETE')
        AND has_table_privilege(rolname, 'repolens_schema_revisions', 'SELECT')
        AND NOT has_table_privilege(rolname, 'repolens_schema_revisions', 'UPDATE')
        FROM pg_roles WHERE rolname='repolens_app'"
    [[ $(sql repolens -c "$runtime_permissions") == t ]]
    "${compose[@]}" run --rm --no-deps migrate
    "${compose[@]}" exec -T db pg_dump -U postgres -Fc repolens > "$work/backup.dump"
    "${compose[@]}" exec -T db createdb -U postgres -T template0 repolens_restore
    "${compose[@]}" exec -T db pg_restore -U postgres --exit-on-error --single-transaction \
        -d repolens_restore < "$work/backup.dump"
    evidence="SELECT (SELECT max(revision) FROM repolens_schema_revisions),
        (SELECT extversion FROM pg_extension WHERE extname='vector'),
        (SELECT count(*) FROM repository_versions WHERE status='COMPLETED'),
        (SELECT count(*) FROM files), (SELECT count(*) FROM audit_runs WHERE status='COMPLETED'),
        (SELECT count(*) FROM impact_reports), count(*), min(vector_dims(embedding)),
        md5(string_agg(id || ':' || embedding::text, ',' ORDER BY id))
        FROM code_chunks WHERE embedding IS NOT NULL"
    expected=$(sql repolens -c "$evidence")
    [[ -n "$expected" && $(sql repolens_restore -c "$evidence") == "$expected" ]]
    [[ $(sql repolens_restore -c "$runtime_permissions") == t ]]
    printf 'Restored revision, extension, snapshots, files, audits, impacts, vectors and runtime grants.\n'
else
    printf 'Usage: bash %s {operational|backup}\n' "$0" >&2
    exit 2
fi
