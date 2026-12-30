# Private RepoLens deployment

Deploy one trusted workspace on a Linux host with Docker Engine and the Docker Compose v2 plugin. The stack uses a Next.js production server, a FastAPI process, a PostgreSQL 16 instance with pgvector, and a separate durable worker. A one-shot migration process owns schema changes. Nginx exposes a single authenticated address and forwards browser API and SSE traffic through `/backend/`. PostgreSQL holds the queue and progress state. Public GitHub and GitLab repositories are fetched with Git over HTTPS.

## Configuration and startup

From the repository root, create a private environment file outside the checkout using [production.env.example](../infrastructure/docker/production.env.example). Set three different hexadecimal passwords generated with `openssl rand -hex 32`. Hex avoids URL-encoding problems in the Compose-generated PostgreSQL URLs. Keep the environment file mode `0600`. Generate a separate strong HTTP access password and an htpasswd file:

```sh
umask 077
htpasswd -cB /absolute/path/to/repolens.htpasswd operator
chmod 644 /absolute/path/to/repolens.htpasswd
```

Use a private parent directory on the host and a password-file mode readable by the unprivileged Nginx process inside the container. Set `REPOLENS_HTPASSWD_FILE` to the absolute path. `POSTGRES_PASSWORD` is for the database administrator. `REPOLENS_MIGRATION_DB_PASSWORD` is for the schema owner and `REPOLENS_APP_DB_PASSWORD` is for the API and worker. The database mounts its initialization SQL on first creation of the named volume. To rotate passwords on an existing volume, rotate the PostgreSQL roles and update the deployment secrets together.

Optional settings:

| Variable | Default | Use |
| --- | --- | --- |
| `REPOLENS_EDGE_PORT` | `8080` | Host loopback port. |
| `GEMINI_API_KEY` | Empty | Backend provider key. Without it, ingestion uses local embeddings and chat uses cited evidence summaries. |
| `GEMINI_CHAT_MODEL` | `gemini-3.5-flash-lite` | Gemini generation model when keyed. |
| `EMBEDDING_MODEL_NAME` | `models/gemini-embedding-2` | Gemini embedding model when keyed. |
| `EMBEDDING_DIMENSION` | `768` | Embedding dimension for both providers. Choose a value supported by the selected model. |
| `REPOLENS_WORKER_CONCURRENCY` | `1` | Slots per worker process, accepted range 1–8. Measure memory before increasing it. |
| `REPOLENS_JOB_LEASE_SECONDS` | `120` | Lease duration, accepted range 6–3,600 seconds. |
| `REPOLENS_JOB_MAX_ATTEMPTS` | `3` | Attempts per durable job, accepted range 1–10. |
| `REPOLENS_QUEUE_CAPACITY` | `32` | Maximum admitted active jobs, accepted range 1–10,000. |

The image builds embed only the public API prefix, `/backend`. Git needs outbound HTTPS and DNS for public repositories. A Gemini key reaches only API and worker containers. Choose your embedding mode before indexing and reindex existing snapshots if switching providers. Host operators with Docker access can inspect container environments. Store secrets outside Git, coordinate rotation with the database, and restrict Docker access accordingly.

```sh
compose() {
  docker compose --env-file /absolute/path/to/repolens.env -f infrastructure/docker/compose.production.yml "$@"
}
compose config --quiet
compose up --build -d --wait --wait-timeout 240
compose ps -a
```

Startup requires the database health check, a successful migration, and healthy app services. The migration takes a PostgreSQL transaction advisory lock and applies versioned schema changes. The runtime roles have application DML and readiness permissions without ownership or table creation rights. An existing development volume requires a deliberate migration of roles, ownership, and ACLs before this layout can use it. Start with a fresh production volume and plan imports separately. On upgrade, back up, drain writes and run the migration from the new build before restoring traffic.

Connect via an SSH tunnel, for example `ssh -N -L 8080:127.0.0.1:8080 deploy-host`, and open `http://127.0.0.1:8080` locally. For remote browser access, put a trusted TLS proxy or private ingress in front and preserve the loopback bind. Basic auth assumes an encrypted transport other than the local loopback hop. It grants shared workspace access, including write operations. The API provides no tenant-level identity or authorization. Direct API and database ports are internal to the stack. Keep accidental public exposure out of the deployment configuration.

## Health, operations and troubleshooting

```sh
curl --user operator http://127.0.0.1:8080/backend/health/live
curl --user operator http://127.0.0.1:8080/backend/health/ready
compose exec worker python -m services.worker.runner --health
compose logs --tail=100 api worker migrate
```

Liveness means the API can respond. Readiness checks PostgreSQL connectivity, expected revision and vector availability. Check worker health separately. Its probe records a recent successful database check and expires if the worker stops making progress on that check. This probe cannot certify individual jobs or Gemini. API JSON records include duration to response headers, generated request ID and route template. Worker attempt logs include identifiers, outcome and duration. For an SSE connection, inspect worker progress and terminal state to determine job completion.

If the database is unreachable, verify `compose ps -a` and migration status. A full queue returns HTTP 503 with a retry interval. If a Git job fails, check that the remote is public, has a supported canonical HTTPS URL and the requested ref exists. Production disallows Git HTTP redirects and credential helpers. Repository contents are parsed rather than executed, with existing source and AST budgets. Fetch and checkout can still consume temporary disk before parser budgets apply. Size host storage and memory for workload, monitor both and raise worker concurrency only after measurement.

On Linux the worker drains active attempts on SIGTERM, maintaining their leases until completion or the 45-second Compose grace period. If killed during an attempt, a future worker can reclaim the job after lease expiry. Existing completed snapshots stay published until a new snapshot commits. Inspect status and attempt history before retrying. Backup archives contain indexed source and should be protected like the database.

## Backup and restore

Use a protected shell environment. The example writes a custom-format dump and restores it to a separate database on the same PostgreSQL instance, where both RepoLens roles already exist:

```sh
umask 077
compose exec -T db pg_dump -U postgres -Fc repolens > repolens.dump
compose exec -T db createdb -U postgres -T template0 repolens_restore
compose exec -T db pg_restore -U postgres --exit-on-error --single-transaction \
  -d repolens_restore < repolens.dump
compose exec -T db psql -U postgres -d repolens_restore -c 'ANALYZE'
```

For a separate cluster, provision the PostgreSQL major version, pgvector and roles before restoring. Database-level connection permissions are not copied by this restore command. Grant connection privileges deliberately before routing application traffic, and verify ownership, permissions, revision, data and readiness. A single logical dump offers no point-in-time recovery. Restore only trusted archives. See [PostgreSQL SQL dumps](https://www.postgresql.org/docs/16/backup-dump.html).

## Reproducible release gate

The `production-compose` CI job provisions disposable credentials, runs the production stack, exercises auth, queue admission, SSE, database loss and recovery, then runs the live Playwright suite against that stack. It tests failed ingestion and retry, graph and source evidence, audit, hybrid search, reindex, fallback chat and impact. The backup drill checks schema revision, pgvector, snapshots, files, audits, impact reports, a vector digest and runtime ACLs after restore. A separate PostgreSQL integration job covers existing schema upgrades and fencing. See the actual run linked from [M6 readiness](M6_READINESS.md) for validation status.

This topology runs on one host. High availability, point-in-time recovery, tenant isolation, live Gemini validation and deployment to a hosted URL are separate gates. The supportable operating scope is a private workspace with a trusted operator and measured resource limits.
