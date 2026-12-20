# Docker

US-AUTH-004 requires separate runtime and migration identities. For a fresh local
Compose database, use `app_runtime` / `app_runtime_local_only` in `DATABASE_URL`,
`AUDIT_RUNTIME_ROLE=app_runtime`, and owner `postgres` / `postgres` only for
migration `DIRECT_DATABASE_URL`. Override local `APP_RUNTIME_PASSWORD` consistently
when needed. Existing volumes do not rerun init SQL and are never auto-repaired.
All apps and the worker fail startup if actual identity, grants, ledger triggers,
or migration head are unsafe. See the API guide's deployment section before
upgrading an existing database. Keep owner credentials out of deployed APIs/workers.

Nine images (three apps, three stages each), one compose stack.

| File | For | Notes |
|---|---|---|
| `<app>/Dockerfile.dev` | local development | `--reload`, source bind-mounted, runs as root |
| `<app>/Dockerfile.staging` | pre-production | **identical build to prod**; only config and a git-sha label differ |
| `<app>/Dockerfile.prod` | production | multi-stage, non-root, no dev deps, healthcheck |

`<app>` is `student`, `faculty`, or `admin`. Each image contains only its own app
under `apps/` and the kernel packages under `packages/`, and listens on its own
port:

| App | Port | Serves |
|---|---|---|
| student | 8001 | auth, users, notifications, items |
| faculty | 8002 | auth, users, notifications |
| admin | 8003 | auth, users, notifications, iam, audit, and the `/admin` panel (development only) |

The admin images also carry `packages/migrations` (with Alembic) and `scripts/`.
The one-shot `migrate` service, the outbox worker, and the seed scripts all run
from the admin image of the matching stage, because each is administrative work
over the shared database, and reusing that image avoids a fourth image per stage.

## Local development

```bash
make migrate                             # apply migrations, only when you mean to
make up                                  # everything else, in the background
docker compose -f docker/docker-compose.yml logs -f api-student
docker compose -f docker/docker-compose.yml exec api-admin sh
make down                                # stop (add wipe=1 to drop the database)
```

`up` starts `db`, then `api-student`, `api-faculty`, `api-admin`, and `worker`.
It never migrates: the one-shot `migrate` service sits behind the `migrate`
profile, so only `make migrate` (`compose run --rm migrate`) runs it. The dev env
files point at a shared Neon database, and a migration applied from one person's
branch breaks every other checkout. An app whose database is not at the code's
head refuses to start with "Expected sole Alembic head"; run `make migrate` then. Source is bind-mounted: an edit on the
host reloads the apps in a few seconds.

### The web clients

When the `cbpupsis-client` checkout sits beside this repo, `make up` (dev only) also
layers `docker-compose.clients.yml` and serves the four portals, each already pointed at
its app and allowed by that app's CORS:

| Client | URL | Talks to |
|---|---|---|
| student | http://localhost:3000 | api-student :8001 |
| faculty | http://localhost:3001 | api-faculty :8002 |
| admin | http://localhost:3002 | api-admin :8003 |
| superadmin | http://localhost:3003 | api-admin :8003 |

- `make up clients=0` leaves them out; `CLIENT_DIR=...` (relative to `docker/`) points at
  a checkout elsewhere.
- The overlay sets `CORS_ORIGINS` on each app, and `WEBAUTHN_RP_ID=localhost` with
  `WEBAUTHN_ORIGIN=http://localhost:3002` on api-admin, overriding the env files.
- It also sets `FRONTEND_BASE_URL_STUDENT`, `_FACULTY`, `_ADMIN`, and `_SUPERADMIN` on the
  worker, which renders every account email, so each link opens that account's portal.
- The client checkout is one npm workspace. `client-install` installs it once into a named
  volume, again only when `package-lock.json` changes, so the first start takes a minute or
  two; the four portals start after it finishes.
- Client edits hot-reload through polling, because file events do not cross the bind mount.

First run on a new project:

```bash
docker compose -f docker/docker-compose.yml run --rm migrate alembic revision --autogenerate -m "init"
docker compose -f docker/docker-compose.yml run --rm migrate
docker compose -f docker/docker-compose.yml run --rm api-admin python -m scripts.seed_iam
# register a user through POST /api/v1/auth/register on any app, then:
docker compose -f docker/docker-compose.yml run --rm api-admin python -m scripts.bootstrap_admin you@example.com
```

## Why `.venv` exists when everything runs in Docker

The local virtualenv is the **development** environment; Docker is the
**deployment** environment. They never mix: `.dockerignore` excludes `.venv/`,
and each image builds its own inside the container.

Keep it because:

- Your editor resolves imports through it. Without it, every import shows as
  unresolved in Pylance/mypy.
- Git hooks and editor integrations run `uv run ruff` and `uv run pytest` through
  it. Round-tripping those through Docker on every file save would cost seconds
  instead of milliseconds.
- The suite is in-memory SQLite and needs no services.

To run the tests on Linux, `make test-docker` runs them in a throwaway uv
container. No app image can run them: the suite imports all three apps.

## Building for deployment

Build from the **project root**, not from `docker/`: the build context must
include `pyproject.toml`, `uv.lock`, `packages/`, and `apps/`:

```bash
docker build -f docker/student/Dockerfile.prod -t api-student:latest .
docker build -f docker/faculty/Dockerfile.prod -t api-faculty:latest .
docker build -f docker/admin/Dockerfile.prod -t api-admin:latest .
docker build -f docker/student/Dockerfile.staging --build-arg GIT_SHA=$(git rev-parse --short HEAD) -t api-student:staging .
```

Run one:

```bash
docker run -p 8001:8001 \
  -e DATABASE_URL="postgresql://..." \
  -e JWT_SECRET="$(python -c 'import secrets;print(secrets.token_urlsafe(48))')" \
  -e PII_ENCRYPTION_KEY="..." \
  -e ENVIRONMENT=production \
  -e LOG_JSON=true \
  api-student:latest
```

All three apps must share `DATABASE_URL`, `JWT_SECRET`, and the
`PII_ENCRYPTION_*` keys: a token issued by one app is accepted by the others,
because they verify it with the same secret and resolve permissions from the same
database, and each reads personal data the others encrypted.

**Secrets are injected at runtime, never baked in.** Anyone who can pull an image
can read every layer of it.

## Environment variables

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | yes | pooled URL for the app |
| `DIRECT_DATABASE_URL` | for migrations | non-pooled; Neon's pooler breaks Alembic |
| `JWT_SECRET` | yes | at least 32 chars, or the app refuses to start; the same value in every app |
| `PII_ENCRYPTION_KEY` | yes | 32 random bytes in hex or base64, or the app refuses to start; the same value in every app. See [PII-ENCRYPTION.md](../docs/tech-book/PII-ENCRYPTION.md) |
| `PII_ENCRYPTION_KEY_ID` | no | id of the current key, default `k2` |
| `PII_ENCRYPTION_PREVIOUS_KEYS` | while old rows exist | JSON object of key id to key, read only |
| `ENVIRONMENT` | yes | `production` closes `/docs`, `/scalar`, and `/openapi.json` |
| `LOG_JSON` | no | `true` in deployed environments |
| `CORS_ORIGINS` | no | JSON array of browser origins |

## Migrations in deployment

Run them as a **separate step before** rolling out new images, not from any
app's `CMD`. Several containers starting at once would all run migrations, and a
failed migration inside `CMD` produces a crash-looping deployment rather than a
clear failure. The admin image carries Alembic and sets `ALEMBIC_CONFIG`, so:

```bash
docker run --rm -e DIRECT_DATABASE_URL="..." -e DATABASE_URL="..." -e JWT_SECRET="..." \
  -e PII_ENCRYPTION_KEY="..." \
  api-admin:latest alembic upgrade head
```

## Notes

- `.dockerignore` lives at the **project root**, not in `docker/`, because that
  is the build context and Docker reads it only from there. The `.venv/`
  exclusion matters most: a host venv copied into an image has wrong platform
  binaries and a broken interpreter path.
- The healthcheck hits `/health` on the image's own port, which deliberately
  does not touch the database: a check that queried Postgres would get a healthy
  container killed whenever the database was briefly slow.
- No `--workers` in the production CMD: scale by running more containers, so each
  gets its own health check and rolling restart.
