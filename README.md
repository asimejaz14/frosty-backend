# Frosty Terrace POS: API

FastAPI + Postgres backend for the Frosty Terrace POS frontend (`E:\frosty-frontend`).
It implements every route in the frontend's `docs/backend-api.md` under a versioned prefix, `/api/v1`.

- **FastAPI** on **asyncpg** (no ORM). Responses are built as JSON inside Postgres and streamed to the client untouched.
- **Postgres 15+**: local Docker for development, Supabase in production.
- **JWT auth** with a 3-day access token and a 30-day rotating refresh token. Sessions are revocable.
- Append-only audit log, enforced by a database trigger.

## Quick start (local)

```powershell
docker start postgres                       # the existing container (admin / admin on :5432)
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env                      # then set JWT_SECRET (see below)
.venv\Scripts\python -m app.migrate         # creates tables and loads the restaurant menu
.venv\Scripts\python -m app.cli create-staff --name "Your Name" --username you   # prompts for a password
.venv\Scripts\uvicorn app.main:app --reload --port 8000
```

Generate a secret with `python -c "import secrets;print(secrets.token_urlsafe(48))"`.

- Interactive docs: http://localhost:8000/api/v1/docs
- Health: `GET /api/v1/health` (no auth)

The databases `frosty` (development) and `frosty_test` (tests) already exist in the `postgres` container.

### Point the frontend at it

In `frosty-frontend/.env.local`:

```
NEXT_PUBLIC_API_MODE=http
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
```

`CORS_ORIGINS` in `.env` must list the frontend origin (default `http://localhost:3000`).

## Layout

```
app/
  main.py          app factory, middleware (CORS, gzip), router mounting, hourly cleanup task
  config.py        settings from env / .env
  db.py            asyncpg pool
  deps.py          bearer-token auth dependency (JWT + session check)
  security.py      argon2id hashing, JWT issue/verify
  audit.py         audit events, written in the same transaction as the change
  idempotency.py   Idempotency-Key support
  sqljson.py       SQL fragments that build the API's JSON in Postgres
  errors.py        {"message", "code", "fields"} error contract
  routers/         auth, staff, settings, menu, customers, orders, audit, reports, exports
  exports/         designed PDF (reportlab) and Excel (openpyxl) files: model, theme, builders, renderers
  migrate.py       forward-only SQL migration runner
  cli.py           create-staff
migrations/        numbered .sql files (0002 = the restaurant menu)
tests/             end-to-end tests against a real Postgres (frosty_test)
scripts/bench.py   latency check against a running server
scripts/gen_menu_migration.py   source for migrations/0002_frosty_menu.sql (items) and 0007 (sections)
```

## Menu seed

`migrations/0002_frosty_menu.sql` loads the restaurant's printed menu (189 items) on every new database, as part of `python -m app.migrate` (the Docker image runs this on start). Like every migration it runs once per database, so price or availability changes made later in Menu Management are never overwritten. Items have fixed ids (`itm_chicken_karahi_half`) and the insert skips ids that already exist.

The readable source is `scripts/gen_menu_migration.py`. Items printed with several prices are one menu item per price: `Chicken Karahi (Half)` / `(Full)`, `Pepper Steak (Chicken)` / `(Beef)`, `Margherita Pizza (7")` / `(10")` / `(12")`. To ship a menu change to every server, put it in a new migration (`0003_...`) rather than editing 0002, which has already run. Sections come from the script's `section("Pizza")` calls and are set by `0007_fix_menu_sections.sql`; the script writes both files.

## Authentication

| Token | Lifetime | Where |
| --- | --- | --- |
| Access (JWT, HS256) | 3 days | `Authorization: Bearer <token>` on every call |
| Refresh (JWT, HS256) | 30 days from sign-in | `POST /auth/refresh` only |

`POST /auth/login` returns:

```json
{
  "token": "<access JWT>",
  "expiresAt": "2026-12-22T17:00:00.000Z",
  "tokenType": "Bearer",
  "refreshToken": "<refresh JWT>",
  "refreshExpiresAt": "2027-01-18T17:00:00.000Z",
  "user": { "id": "stf_...", "name": "...", ... }
}
```

`token` / `expiresAt` keep the names the frontend already reads.

`POST /auth/refresh` with `{ "refreshToken": "..." }` returns the same shape with a new pair.

- **Rotation:** every refresh issues a new refresh token and retires the old one. The 30-day session end never moves.
- **Reuse detection:** presenting a retired refresh token revokes the whole session, on the assumption that it was stolen. A token retired less than 30 seconds earlier is still accepted, so two tabs refreshing at the same moment don't sign the user out.
- **Revocation:** each sign-in is a row in `auth_sessions`. Every request checks it with one indexed lookup, so logout, password reset and deactivation take effect immediately even though the JWT has not expired.
- **Throttling:** 5 failed attempts lock a username for 5 minutes (stored in Postgres, shared by all workers), plus a per-IP limit inside each worker.
- Passwords are hashed with **argon2id** on a worker thread so hashing never blocks other requests.

## Differences from `docs/backend-api.md`

| Topic | Spec | This API | Frontend impact |
| --- | --- | --- | --- |
| Session length | 12 h, or 30 days with `remember` | Access 3 days; refresh 30 days; `remember` is recorded in the audit event | None today. To use refresh tokens, `http-adapter.ts` must call `/auth/refresh` on 401 and store `refreshToken`. Until then a sign-in lasts 3 days. |
| Absent optional fields | omitted or `null` | always `null` (faster: no re-parse to strip) | None. The spec says both are treated as absent. |
| `/orders` paging | open point | optional `limit` / `offset` | None |
| Idempotency | open point | `Idempotency-Key` header on `POST /orders`, `/orders/:id/items`, `/orders/:id/checkout` | Optional to adopt |
| Removed order lines | deleted | soft-deleted (`removed_at`), never returned | None |
| `averageOrderValue` | revenue / completed | rounded to whole rupees | None |
| Order number | open point | global sequence starting at 1001 | None |

Other choices worth knowing:

- Unavailable **shisha flavors** are rejected too (`"Kiwi is marked unavailable"`), same as food and drinks.
- Adding a food or drink line with an explicit `unitPrice` different from the menu price also writes `item.price_changed`, as shisha lines do.
- The usual service charge (Rs 100 / 200 / 300 by subtotal) is defined in one place, the SQL function `usual_service_charge` (migration 0008). To change the amounts, replace that function in a new migration; running orders pick it up at their next item change.
- Deleted menu items are soft-deleted (`deleted_at`), never returned. A unique index on category, shisha type and name (ignoring case and extra spaces) stops duplicates. Migration 0010 numbers names that are already duplicated (`Fries (2)`) so the index can be created.
- Lines only consolidate when `notes` match as well (the frontend doesn't send notes yet).
- Shisha line names are not prefixed; audit text and price adjustments use `Shisha: Mint + Paan`, as the mock does.

## Exports

`GET /api/v1/exports/{report}?format=pdf|xlsx` returns a designed file for any report or list (sales summary, daily closing, daily sales, monthly revenue, item sales, shisha, payments, price adjustments, customers, order history, audit log). See API_DOCS.md section 13 for every parameter.

- `app/exports/builders.py` turns report data into a format-neutral `Report` (sheets of KPI tiles, notices, facts and tables, see `model.py`).
- `xlsx.py` and `pdf.py` render that model using the app's palette from `theme.py` (ink, ember accent, success and danger tones). PDF: A4 with a repeating header and "Page x of y" footer. Excel: one sheet per section, real number formats, native charts, print setup.
- Files are built in memory on a worker thread; nothing is written to disk or shared by link. The frontend downloads the file or hands it to the device share sheet (WhatsApp).
- New dependencies: `openpyxl`, `reportlab`, and `tzdata` (time zones on Windows).
- The PDF uses Helvetica, so non-Latin characters print as `?`. Swap in a registered TTF in `pdf.py` if names in other scripts are needed.

To look at sample files, run the tests with `EXPORT_SAMPLES_DIR` set to a folder: every report is written there in both formats.

## Performance

How the API stays fast:

- **JSON built in Postgres.** Every read returns a single `json` value from one query, and the bytes go straight to the socket. Python does no row decoding or serialisation.
- **One statement per report.** The dashboard, range and closing reports are single SQL statements. Order lines are scanned once and grouped, and each ranking is a slice of that small grouped set.
- **Few round trips per write.** A typical write is BEGIN, lock-and-read, change, finish (audit + totals + response document in one statement), COMMIT.
- **Indexes:** trigram (GIN) indexes for customer, order and audit search; partial indexes for running orders and live lines; and a cached visit count on customers.
- `jit=off` for OLTP latency, orjson for the few Python-built responses, gzip for large lists, and preflight caching (`max_age=86400`).

Measured on this Windows dev box against deliberately oversized data (10,000 orders over 4 days, about 2,500 per day; a real day is closer to 200). Times are client wall-clock over HTTP, including about 0.9 ms per Docker Desktop round trip:

| Endpoint | p50 |
| --- | --- |
| `GET /auth/me`, `/settings`, `/orders/:id` | 3–4 ms |
| `GET /orders?status=running` | 8 ms |
| `GET /audit` (page of 60) / with search | 8 / 14 ms |
| `GET /reports/dashboard` (2,500-order day) | 36 ms |
| `GET /reports/closing` (2,500-order day) | 32 ms |
| `GET /reports/range` (10,000 orders) | 113 ms |
| `POST /orders`, add item, checkout | ~10 ms |

On Linux, with the API next to the database, expect writes in the 2–4 ms range. Docker Desktop's network hop dominates the numbers above.

Reproduce: load `scripts/bench_seed.sql` into a scratch database (see the header of `scripts/bench.py`), run the server, then:

```powershell
.venv\Scripts\python scripts\bench.py http://localhost:8000/api/v1 <username> <password>
```

## Production on Supabase

1. In Supabase, copy the **connection pooler** string (Session mode, port 5432, works as-is).
   - With **Transaction mode** (port 6543), also set `DB_STATEMENT_CACHE_SIZE=0`. Prepared statements do not survive pooled transactions.
2. Set the environment: `DATABASE_URL`, `JWT_SECRET` (new, long, random), `CORS_ORIGINS=https://<frontend>`, `ENVIRONMENT=production`, optionally `DOCS_ENABLED=false`.
3. Run migrations: `python -m app.migrate`. The Docker image does this on start; it is guarded by an advisory lock.
4. Create the first account: `python -m app.cli create-staff --name ... --username ...`.
5. Run on Linux: `uvicorn app.main:app --workers 4 --proxy-headers` (uvloop and httptools are installed automatically there). Deploy in the **same region** as the Supabase project; every database round trip counts.

The `pg_trgm` extension is created by the migration and is available on Supabase.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

The tests drop and recreate the `public` schema of `frosty_test` (override with `TEST_DATABASE_URL`) and run every business rule end to end: consolidation, shisha normalisation, pricing and audit, checkout, cancellation, visits, business dates, reports, PDF and Excel exports, refresh rotation and reuse, lockout, revocation, idempotency, and audit immutability.
