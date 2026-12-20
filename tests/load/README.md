# Load tests

Rerunnable load tests against a running API. They are not part of the unit
suite: `conftest.py` here makes pytest ignore this folder, no script is named
`test_*.py`, and no pre-commit hook runs them. CI does not run them either.

| File | What it does |
| :-- | :-- |
| `dashboard.py` | Signs in N synthetic students, then sends N concurrent `GET /api/v1/student/dashboard` and reports p90/p95 against SRS 4.1 |
| `seed_students.py` | Creates the synthetic students (local database only) |
| `students.py` | The synthetic identities both scripts share |
| `stats.py` | Percentiles and the report; unit tested in `tests/core/test_load_stats.py` |

## Dashboard at 5,000 students (US-STU-001, #155)

Targets (SRS 4.1): **p90 at or under 500ms, p95 at or under 1000ms**, every
request answering 200.

### Rules

- **Synthetic students only.** Student numbers `2099-00001-LT-0` to
  `2099-05000-LT-0`, birthdate `2005-01-15`, emails
  `load-student-NNNNN@example.com`, password `LoadTestPassword123!`.
- **Never against production, and never against the shared Neon dev database.**
  `env/*/env.dev` points at that shared database, and the settings fall back to
  `env/admin/env.dev` when a variable is missing. Do not run `make up`,
  `make migrate`, or any `make seed*` for this. Use the throwaway Postgres
  below and export every variable in the shell, which overrides the env file.
- `seed_students.py` refuses any `DATABASE_URL` that is not on localhost and
  prints the host before it writes. `dashboard.py` refuses a non-local
  `--base-url` unless `--allow-remote` is passed. A staging run needs the
  owner's approval and a staging database seeded with these synthetic students.

### 1. A throwaway Postgres 16

On its own port and container, so it cannot be mistaken for anything shared:

```bash
docker run -d --name cbp-load-db -p 55432:5432 \
  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=app postgres:16-alpine
```

### 2. Environment for every command below (same shell)

```bash
export DATABASE_URL=postgresql://postgres:postgres@localhost:55432/app
export DIRECT_DATABASE_URL=$DATABASE_URL
export JWT_SECRET=load-test-secret-that-is-at-least-32-characters
export PII_ENCRYPTION_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
export ENVIRONMENT=development
export DEBUG=false
export LOG_LEVEL=WARNING
# 5,000 sign-ins from one address would hit the 10/minute login limit.
export RATE_LIMIT_ENABLED=false
# Each worker holds pool_size + max_overflow connections. Keep
# workers x (pool + overflow) under Postgres's max_connections (100 by default).
export DB_POOL_SIZE=10
export DB_MAX_OVERFLOW=10
```

Check before going on: `echo $DATABASE_URL` must say `localhost:55432`.

### 3. Schema and seed (throwaway database only)

```bash
uv run alembic -c packages/migrations/alembic.ini upgrade head
uv run python -m scripts.seed_iam
uv run python -m scripts.seed_programs
uv run python -m tests.load.seed_students --count 5000
```

`seed_students` is idempotent: a re-run only creates the missing students.

### 4. Start the API

In the same shell (so it sees the variables above), with enough workers to use
the machine. Record the worker count in the results.

```bash
uv run uvicorn main:app --port 8001 --workers 4 --no-access-log
```

### 5. Run the load test

From a second shell at the repository root (it needs no database variables):

```bash
uv run python -m tests.load.dashboard --students 5000 --json-out load-dashboard.json
```

Useful options (`--help` lists all):

| Option | Default | Use |
| :-- | :-- | :-- |
| `--base-url` | `http://localhost:8001` | Where the API listens |
| `--students` | 5000 | Students signed in, one dashboard request each |
| `--concurrency` | all of them | Cap requests in flight (to find the knee) |
| `--login-concurrency` | 50 | Sign-ins in flight during phase 1 |
| `--timeout` | 60 | Per-request timeout, seconds |

Phase 1 signs everyone in first, so password hashing never lands in the
dashboard numbers. Phase 2 holds all requests behind one gate and releases
them together. Phase 2 must start within the 15-minute access token and idle
session window, which phase 1 easily leaves at 5,000 students.

Exit code: `0` pass, `1` a target missed or any non-200, `2` setup failed.

The client machine needs room for 5,000 sockets. On Linux or macOS raise the
open file limit first (`ulimit -n 10000`). Running client and API on the same
machine is allowed, but say so in the results: they compete for CPU.

### 6. Report

Post one run as a comment on #155 with: machine (CPU, RAM, OS), whether client
and API shared it, API worker count, student count, terms and activity rows in
the database, p90, p95, and the full printed report. If a target is missed,
file a bug naming the slow dashboard panel (time each panel's query with
`LOG_LEVEL=DEBUG` or `log_slow_call_ms`).

A freshly seeded student has no enrollment, grades, or activity, so the
dashboard returns mostly empty panels: that run is a floor, not the peak. Say
so in the comment, or seed terms and activity first and record their counts.

### Clean up

```bash
docker rm -f cbp-load-db
```
