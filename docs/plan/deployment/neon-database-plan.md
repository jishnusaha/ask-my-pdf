# Production database plan: Neon Postgres for the AWS Lambda deployment

- **Status:** D1 done; a **staging** Neon project is set up and in use (D2/D3 done for
  staging, 2026-11-06). CI (D4) done 2026-12-02. CD (D5) done for staging 2026-12-08.
  Production project not started. See [Progress](#progress).
- **Written:** 2026-11-05. Code facts checked against `main` @ `9d37456`.
- **Scope:** the database only: where it is hosted, how Django connects to it from
  Lambda, how local development stays separate, and how migrations run in CI/CD.
  Lambda packaging, streaming, upload limits and API protection are listed under
  [Out of scope](#out-of-scope-discuss-separately) and will be discussed separately.
- **Goal:** the database costs **$0** for a small demo deployment, and the free-plan
  quota is used only by the deployed app, never by local development or CI checks.

---

## 1. Decision summary

| Decision | Choice |
|---|---|
| Production database | **Neon** Postgres, **Free plan** (no credit card) |
| Postgres version | **16**, to match local `pgvector/pgvector:pg16` (`docker-compose.yml`) |
| Lambda networking | **Outside a VPC**. Reaches Neon, OpenAI, Voyage and ElevenLabs over the public internet; Neon is reached over TLS |
| Lambda connection | Neon **pooled** endpoint (hostname contains `-pooler`, PgBouncer, transaction mode) |
| Migrations / dumps / admin SQL | Neon **direct** endpoint (hostname without `-pooler`) |
| Local development | Unchanged: Docker `pgvector/pgvector:pg16` on port 9002 through `.env` |
| CI checks | A throwaway `pgvector/pgvector:pg16` service container on the GitHub runner, so no Neon quota is used |
| When migrations run in production | In the **CD job, before** the new Lambda code goes live |
| Migration style | **Expand/contract**: every migration must work with the code deployed before it |

## 2. Why not RDS, and the alternatives that were rejected

What the app needs from a database (from the code):

- **Postgres with pgvector is required.** `DocumentChunk.embedding` is
  `VectorField(dimensions=1536)` (`chats/models.py:21`). Retrieval orders by
  `CosineDistance` (`chats/services/rag/embedder.py:77-79`). `0001_initial` runs
  `CreateExtension("vector")`.
- **The load is light.** There is no vector index (no `Index`/`hnsw`/`ivfflat` in
  `chats/models.py` or `chats/migrations/`), so each retrieval is a sequential scan
  filtered by `chat_id`. The app has no raw SQL, `select_for_update` or `.iterator()`.

The hidden cost of RDS: RDS runs inside a VPC, so Lambda would have to join the VPC.
A Lambda inside a VPC has no internet access, and every request calls OpenAI, Voyage
or ElevenLabs. That needs a NAT Gateway (roughly $32/month plus data), which costs more
than the database. The alternative, a publicly accessible RDS instance, adds a public
IPv4 charge (roughly $3.60/month) and exposes the database to the internet.
*These AWS prices come from general knowledge and were not checked this session;
confirm them on the AWS pricing pages if they matter.*

| Option | DB cost | pgvector | Works with Lambda outside a VPC | Verdict |
|---|---|---|---|---|
| **Neon Free** | $0 | Yes | Yes (public TLS endpoint) | **Chosen** |
| Supabase Free | $0 | Yes | Yes (through its pooler, which supports IPv4) | Fallback. The project **pauses after about 7 days without activity** and has to be restored by hand |
| RDS `db.t4g.micro` | About $12–15/month, plus a NAT Gateway or public IPv4 | Yes | No | Rejected: cost. Accounts created after mid-2025 get a credit-based free plan instead of 12 free months of a micro instance |
| Aurora Serverless v2 (scales to 0) | Compute near $0, storage about $0.10/GB-month | Yes | No (same NAT problem). Resuming takes about 15 s | Rejected |
| Aurora DSQL | Has a free tier | **No extensions** | Yes | Rejected: no pgvector |
| DynamoDB + S3 Vectors | About $0 | n/a | Yes | Rejected: rewrites the ORM, models, retrieval and admin |
| SQLite + sqlite-vec on EFS | About $0 | n/a | No (EFS needs a VPC) | Rejected |

## 3. What the Neon Free plan provides

From neon.com/pricing and neon.com/docs/introduction/plans, read on 2026-11-05.
Re-check before implementing, because free-plan terms change.

| Item | Free plan |
|---|---|
| Price | $0/month, permanent (not a trial) |
| Credit card | Not required |
| Compute | Autoscales up to **2 CU** (1 CU ≈ 4 GB RAM plus matching CPU). Smallest size 0.25 CU ≈ 1 GB RAM |
| Compute hours | **100 CU-hours per project per month** (about 400 hours at 0.25 CU) |
| Storage | **1 GB per project**, 20 GB across all projects |
| Public network transfer | **5 GB per project per month** (shared with Neon Object Storage and Functions) |
| Projects / branches | 100 projects, 10 branches per project (the root branch counts) |
| Scale to zero | Always on and can't be turned off. Suspends after **5 minutes with no active queries** and wakes in a few hundred ms |
| Connections | Pooler: up to 10,000 client connections. At 0.25 CU, Postgres `max_connections` = 104, with 7 reserved for Neon (97 usable) |
| Extensions | pgvector included |
| Backups | Restore to any point in the last **6 hours** (up to 1 GB of change history), plus **1 manual snapshot** |
| AWS regions | `aws-us-east-1`, `aws-us-east-2`, `aws-us-west-2`, `aws-eu-central-1`, `aws-eu-west-2`, `aws-ap-southeast-1`, `aws-ap-southeast-2`, `aws-sa-east-1` |

**What happens at a limit. There is no bill, because there is no card on file:**

- Out of CU-hours or network transfer: compute is **suspended until the next billing
  month** (or an upgrade). The app is down for database calls until then.
- Over 1 GB of storage in a project (or 20 GB in total): inserts, updates and deletes
  fail. Reads keep working.
- No data is ever deleted.

The paid plan, for comparison: Launch is usage-based, with compute at $0.106 per
CU-hour and storage at $0.35/GB-month, typically about $15/month. It is not needed for
this demo.

## 4. Capacity estimate for this app

Measured on the local database on 2026-11-05: 3 chats, 41 chunks, database 10 MB,
`chats_documentchunk` 976 kB in total (about 24 kB per chunk including overhead),
`chats_chatmessage` 64 kB.

| Limit | What it means here |
|---|---|
| **Storage, 1 GB** | About **40k chunks**, or roughly 150–250 PDFs of 100 pages each. Chat messages are tiny in comparison |
| **Compute hours, 100/month** | **The limit most likely to run out.** Every wake-up keeps the compute on for at least 5 minutes, which is about 0.02 CU-hours at 0.25 CU. At 0.25 CU there are **about 13 active hours a day** available. Running 24/7 at 0.25 CU would need 180 CU-hours, so anything that queries every few minutes (uptime monitors, keep-warm pings, bots hitting `GET /chats/api/`) **uses up the month in about 2 weeks**. |
| **Network transfer, 5 GB/month** | `retrieve_chunks` (`chats/services/rag/embedder.py:77-79`) loads whole rows with no `.only()`/`.defer()`. Measured per chunk: about **19.2 kB of embedding text** (`avg(octet_length(embedding::text))` = 19,239) plus about 1 kB of content. That is roughly 100 kB per question (k = 5), so about **50,000 questions/month**. Not a concern. If it ever matters, `.defer("embedding")` cuts it by about 10×. Re-upload also reads every embedding of the chat (`chats/services/rag/ingestor.py:36-40`) |
| **Concurrency** | 97 direct or 10k pooled connections, far more than a demo needs |

**Required setting:** the compute's autoscaling **minimum and maximum are both 0.25 CU**.
At 2 CU, compute hours are used 8× faster.

**Later, if storage runs short:** switching the embedding column to `halfvec` roughly
halves it. That needs a migration and a re-embed of every chunk. Not now.

## 5. Compatibility: does Django on Lambda work with Neon?

Yes. Neon runs standard Postgres, so Django, psycopg and pgvector work as they do with
the local Docker database. Versions checked: Django 6.0.6, psycopg 3.3.4
(`psycopg[binary]`, `pyproject.toml:13`), pgvector 0.3.6. `TIME_ZONE = "UTC"` and
`USE_TZ = True` (`config/settings.py:145,149`).

### 5.1 Pooler (PgBouncer, transaction mode) limits

The pooled endpoint does **not** support session-level `SET`/`RESET`, `LISTEN`/`NOTIFY`,
`WITH HOLD` cursors, SQL `PREPARE`/`DEALLOCATE`, session temporary tables, `LOAD` or
session-level advisory locks. Protocol-level prepared statements are supported.

**The app uses none of these:**

- Django's psycopg 3 backend binds parameters on the client by default
  (`server_side_binding` not set), so it creates no prepared statements.
- The only affected Django feature is server-side cursors, which `.iterator()` uses.
  The app has no `.iterator()`, and `DISABLE_SERVER_SIDE_CURSORS = True` makes sure
  nothing ever uses them.

### 5.2 Scale to zero closes connections

- A compute suspends after 5 minutes with no active queries. Idle connections do
  **not** keep it awake. "Idle in transaction" connections **do**, but Django runs in
  autocommit and leaves none.
- When it suspends, Neon **closes every open connection**. A frozen Lambda environment
  can thaw holding a dead connection, so `CONN_HEALTH_CHECKS = True` is required.
  Django then tests a reused connection before each request and reconnects instead of
  failing.
- The first query after a suspend takes a few hundred ms extra. That is negligible
  next to the 3–5 s first-token time.

### 5.3 Timezone (one-time step on Neon)

Django compares the server's reported `TimeZone` with `"UTC"` and runs
`SET TIME ZONE` on **every new connection** when they differ
(`django/db/backends/postgresql/base.py`, `ensure_timezone`). Through the pooler that is
a session-level `SET`.

- **Local Postgres already differs:** it reports `Etc/UTC`, not `UTC` (measured), so
  Django sends the `SET` on every local connection today. That is harmless with a direct
  connection.
- **On Neon:** run `SHOW timezone;` in the Neon SQL editor. If it isn't exactly `UTC`,
  run `ALTER DATABASE <db_name> SET timezone TO 'UTC';` once. Django then never sends
  the `SET`, and nothing depends on how PgBouncer handles session parameters.

### 5.4 Lambda networking and packaging

- The Lambda runs **outside a VPC**, so it has outbound internet access and reaches
  Neon on port 5432 over TLS.
- The Free plan has **no IP allow-list**, which suits Lambda because its outbound IPs
  change. The connection is protected by the password and TLS.
- `psycopg-binary` must be built **for Lambda's Linux and CPU type** (x86_64 or arm64).
  A wheel installed on macOS will not load. This belongs to the packaging work.
- Same region: create the Neon project in the AWS region the Lambda will use.

### 5.5 What differs from local

- A query round trip takes about 1–2 ms in the same region, against nearly 0 locally.
- Restore covers only the last 6 hours plus 1 manual snapshot. For a demo, losing data
  means re-uploading the PDFs.

## 6. Environments: local stays on Docker, production uses Neon

`config/settings.py:109-118` already reads every connection value from env vars
(`POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`),
so the code does not change per environment. Only the values do.

| Where it runs | Where the values come from | Database | Neon quota used |
|---|---|---|---|
| Laptop (development) | `.env` (unchanged) | Docker `pgvector/pgvector:pg16`, port 9002 | **None** |
| CI checks (every push and PR) | Workflow env (dummy values) | `pgvector/pgvector:pg16` service container on the runner | **None** |
| CD migration step | GitHub Secrets | Neon **direct** host | A few seconds of queries, which keeps the compute on for at least 5 min (about 0.02 CU-hours per deploy) |
| Lambda (production) | Lambda env vars | Neon **pooled** host | All real usage |

**Rules:**

- **Neon credentials never go in the local `.env`.** They live only in GitHub Secrets
  and the Lambda configuration, so a local `flush`, test run or experiment can't touch
  production data. To look at production data, use Neon's web SQL editor, or export the
  direct-host values in a single shell session.
- **A future staging environment is a separate Neon project, not a branch.** CU-hours
  are counted per project, and branch computes share the parent project's 100 hours.
  A separate free project has its own 100 hours.
- **Staging (done 2026-11-06):** Neon project `ask-my-pdf-staging`. Its credentials live
  in the gitignored `.env.staging`, never in `.env`, and are used only by prefixing a
  command with `DJANGO_ENV_FILE=.env.staging`. The production rule above is unchanged:
  production credentials are never on the laptop.

## 7. Implementation steps

### D1 — `config/settings.py`: production-ready database settings

Keep the existing variable names and add three optional ones. Local `.env` needs no
change.

| Setting | Value | Why |
|---|---|---|
| `DATABASES["default"]["OPTIONS"]["sslmode"]` | `env("POSTGRES_SSLMODE", default="prefer")` | Production sets `require`. Local Docker has no TLS, so `require` can't be the default. If production forgot it, Neon refuses plain-text connections, so the failure is a refused connection, never plain text |
| `DATABASES["default"]["CONN_MAX_AGE"]` | `env.int("POSTGRES_CONN_MAX_AGE", default=0)` | Lambda sets `60`: a warm environment reuses its connection instead of a new TLS handshake per request. Local stays `0`, the current behavior |
| `DATABASES["default"]["CONN_HEALTH_CHECKS"]` | `True` (always) | Reconnects after Neon closed the connection during a suspend (section 5.2). Harmless locally |
| `DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"]` | `True` (always) | Required behind PgBouncer in transaction mode (section 5.1). Nothing uses `.iterator()` today, so it changes nothing locally |
| `OPTIONS["pool"]` (Django's own pool) | **Leave off** | Each Lambda environment serves one request at a time, and Neon's pooler already pools |

Open item for D1, **resolved:** added as optional `POSTGRES_CHANNEL_BINDING`
(default `prefer`). Connections with `sslmode=require` + `channel_binding=require`
succeed against Neon (2026-11-06). Whether Neon's Connect string itself contains
`channel_binding=require` was not observed by the person writing this.

Added with D1 (not in the table above): `DJANGO_ENV_FILE`, a shell variable that makes
settings read that file **instead of** `.env` (e.g. `.env.staging`), and fails startup
if the file does not exist (`read_env` would skip it silently).

Also update the docs that describe these settings: the `CLAUDE.md` Environment
variables and Database sections, and `README.md`'s env example.

**Done means:** `python manage.py check` passes and `python manage.py migrate --check`
exits 0 against local Docker. A local ORM read and write, plus a `CosineDistance` query,
still work. `uv run ruff check .` reports nothing new.

### D2 — Create the Neon project (manual, done by the user)

1. Sign up at neon.com with GitHub, Google or email. No card is needed.
2. Create a project: **Postgres 16**, **region = the planned Lambda region**.
3. Compute settings: autoscaling **min 0.25 CU, max 0.25 CU**.
4. From the **Connect** dialog, copy two connection strings and keep them out of the
   repository and out of `.env`:
   - **pooled** (`-pooler` in the host), for the Lambda;
   - **direct** (no `-pooler`), for migrations, `pg_dump`/`pg_restore` and `dbshell`.
5. SQL editor: `SHOW timezone;`. If it isn't `UTC`:
   `ALTER DATABASE <db_name> SET timezone TO 'UTC';`

### D3 — First migration and smoke test against Neon (from the laptop)

No OpenAI, Voyage or ElevenLabs calls, so no paid API usage.

1. In one shell session only, export the **direct**-host `POSTGRES_*` values plus
   `POSTGRES_SSLMODE=require`. These override `.env`, because `read_env` does not
   overwrite variables already set.
2. `python manage.py migrate --plan`, then `python manage.py migrate`. `0001_initial`
   creates the `vector` extension. *Unverified: that Neon's default owner role may run
   `CREATE EXTENSION vector`. Neon's docs say pgvector is available on all plans; this
   step proves it.*
3. Switch the exported host to the **pooled** host and run an ORM read and write: create
   a `Chat`, insert a `DocumentChunk` with a fake 1536-dim vector, run a
   `CosineDistance` query, then delete the rows.
4. Reconnect after a suspend: open a connection, wait more than 5 minutes (the compute
   suspends), then run a query in the same process with `CONN_HEALTH_CHECKS` enabled.
   It must reconnect, not raise.
5. Data: start empty and re-upload the demo PDFs through the deployed app, or
   `pg_dump` locally and `pg_restore` into Neon over the **direct** host.

### D4 — CI workflow (GitHub Actions, every push and PR)

**Done 2026-12-02:** `.github/workflows/ci.yml` (commit `50ad5b5`). Its first run passed
in 37 s. The workflow file and `CLAUDE.md` ("CI") are the reference now, and the table
below is the original plan. Details: `docs/changelogs/2026-12-02-ci-workflow.md`.

The repo (`jishnusaha/ask-my-pdf`) is public. GitHub's billing page, read 2026-12-01:
"The use of standard GitHub-hosted runners is free: In public repositories". A private
repo on the Free plan gets $12 of usage a month. At the page's $0.006 a minute for Linux
2-core, that is about 2,000 minutes (computed here; the page states the dollar amount).

| Step | Command | What it catches |
|---|---|---|
| Lint | `uv run ruff check .` | Code errors. Passes since 2026-12-01: the old `F401` (unused `TestCase` import in `chats/tests.py`) is fixed |
| Format | `uv run ruff format --check .` | Unformatted code. Passes since 2026-12-01 (5 files reformatted) |
| Missing migrations | `python manage.py makemigrations --check --dry-run` | A model changed without a migration, which would break production on deploy |
| Migrations from zero | `python manage.py migrate` against a `pgvector/pgvector:pg16` **service container** | A migration that fails, or that needs the `vector` extension |
| Tests | `python manage.py test` | Nothing yet (no suite; see `CLAUDE.md`, Tests). Kept for when tests exist. Note `ALLOWED_HOSTS` defaults to `["127.0.0.1"]` (`config/settings.py:37`), while the test client sends `Host: testserver` |

CI env uses dummy values (`SECRET_KEY`, `POSTGRES_*` pointing at the service
container). No real API keys are needed for these steps, but **a dummy `OPENAI_API_KEY`
is**. This plan originally guessed it was not. `makemigrations`, `migrate` and `test`
run Django's system checks, which import the views, and the OpenAI clients built at
import raise `openai.OpenAIError: Missing credentials` without a key. First observed
2026-11-11; confirmed 2026-12-01 in a clean local run without `.env`. `VOYAGE_API_KEY`
is not needed: a missing key does not fail startup.

### D5 — CD workflow (push to `main`)

**Done for staging 2026-12-08:** job `deploy-staging` in `.github/workflows/ci.yml`
(commit `bd9f979`). First run `48085206231` passed; a re-run and a manual rollback were
practised the same day. The workflow file and `CLAUDE.md` ("CI/CD") are the reference;
details are in `docs/changelogs/2026-12-08-cd-staging.md`. Production is not done (see
the end of this section).

Order as built, after the `checks` job passes on a push to `main`:

1. **Build** the container image on an ARM runner (`ubuntu-24.04-arm`). Tag it with the
   first 7 characters of the commit SHA and push it to ECR. If the tag is already there
   (a re-run), skip the build and reuse the image.
2. **Migrate Neon:** `docker run` the new image with `python manage.py migrate`, through
   the **direct** host. The four database secrets come from the GitHub environment
   `staging`. If this fails, the job stops and the new code never goes live.
   - *Changed from the original plan:* no `migrate --plan` step. `migrate` prints what
     it applies.
3. **Deploy:** `aws lambda update-function-code` to `$LATEST`, then
   `aws lambda wait function-updated`. The Lambda's own env (pooled host,
   `POSTGRES_SSLMODE=require`, `POSTGRES_CONN_MAX_AGE=60`, app secrets) is set in the
   console and never touched by CD.
   - *Changed from the original plan:* no Lambda versions or alias.
4. **Smoke test:** `GET /chats/api/` must return 200. It only reads the database (no
   paid API calls) and proves the Lambda can reach Neon.

Workflow rules, as built:

- `concurrency: deploy-staging` without cancelling in-progress runs, so two merges can
  never run `migrate` against Neon at the same time (Django takes no migration lock).
- AWS access through **GitHub OIDC and the IAM role** `ask-my-pdf-staging-github-deploy`:
  - short-lived credentials, no stored AWS access keys;
  - the trust policy accepts only `sub = repo:jishnusaha/ask-my-pdf:environment:staging`;
  - the GitHub environment `staging` accepts only `main`.

**For production** (not started):
- its own Neon project, Lambda, IAM role (trust `sub` on `environment:production`) and
  GitHub environment `production`, with a required reviewer;
- automatic rollback (README plans list);
- decide whether the deploy role may keep `lambda:GetFunctionConfiguration`, whose
  response includes the Lambda's environment variables.

**Rejected ways to run migrations:**

| Option | Why rejected |
|---|---|
| Deploy first, then run `migrate` inside Lambda | New code is live before its schema exists, so requests fail until the migration finishes. Also needs extra handler code |
| `migrate` when a Lambda instance starts | Concurrent instances would migrate at the same time (no lock) and every cold start gets slower |

## 8. Migration policy: expand/contract

Migrating before deploying leaves a window, from seconds up to however long the deploy
takes, where the **new schema runs with the old code**. If the deploy step fails after
`migrate` succeeded, that state lasts indefinitely. **Every migration must work with
the code deployed before it.**

Evidence that the default Django pattern breaks this (`python manage.py sqlmigrate`,
run 2026-11-05):

```sql
-- 0003_chatmessage_mode
ALTER TABLE "chats_chatmessage" ADD COLUMN "mode" varchar(5) DEFAULT 'text' NOT NULL;
ALTER TABLE "chats_chatmessage" ALTER COLUMN "mode" DROP DEFAULT;

-- 0004_chat_key_terms
ALTER TABLE "chats_chat" ADD COLUMN "key_terms" jsonb DEFAULT '[]'::jsonb NOT NULL;
ALTER TABLE "chats_chat" ALTER COLUMN "key_terms" DROP DEFAULT;
```

Django's `default=` fills in existing rows and then **removes the default in the
database**. Old code doesn't know about the column, so its inserts leave it out and
Postgres rejects them (`NOT NULL` violation). These two migrations are already applied
everywhere, so they are no longer a risk. The rule is for new ones:

| Change | Safe way |
|---|---|
| Add a column | `db_default=` (Django 5.0+; the project is on 6.0.6), which keeps the default in Postgres, or `null=True` |
| Remove a column | Two deploys: first ship code that no longer uses it, then the migration that drops it |
| Rename a column | Add the new column, copy the data, switch the code, drop the old one in a later deploy. Never a single `RenameField` |
| Large data backfill | A separate data migration. The data is small, so this is mostly theoretical |

## 9. Where each secret lives

*Updated 2026-12-08 for CD on staging. GitHub holds only what the deploy itself needs.
The Lambda's settings stay in the Lambda console, and CD's role cannot change them
(decision log, 2026-12-08). The original plan had GitHub write the pooled credentials
and API keys into the Lambda config at every deploy.*

| Value | Laptop `.env` | GitHub (environment `staging` secrets) | Lambda env |
|---|---|---|---|
| Local Docker `POSTGRES_*` | Yes | — | — |
| Neon **direct** host + database, user, password | **No** | Yes (migrate step only) | — |
| Neon **pooled** host + credentials | **No** | **No** | Yes (set in the console) |
| Production/staging `SECRET_KEY` | No (keep the local one) | **No** | Yes |
| `OPENAI_API_KEY`, `VOYAGE_API_KEY`, `ELEVENLABS_API_KEY` | Yes (as now) | **No** | Yes |
| AWS account ID | — | Yes (builds the role ARN and the registry) | — |
| Function URL | — | Yes (smoke test only) | — |

Plain Lambda env vars or **SSM Parameter Store** standard parameters are free.
**Avoid Secrets Manager**, which charges per secret per month (about $0.40, *not
re-checked*). Never commit any of these values or put them in docs or changelogs.

## 10. Rollback

| What broke | How to recover |
|---|---|
| New code is bad | Deploy the previous image by hand: Lambda console **Image → Deploy new image**, or `update-function-code` with the previous tag. Find that tag in GitHub's Deployments list for `staging` or in ECR. The schema is still compatible because of section 8. There is no alias (D5). Practised on staging 2026-12-08 in the console: to `3592fa9`, then back to `bd9f979` |
| A migration damaged data | Neon can restore to any point in the **last 6 hours**. Take the 1 manual snapshot before a risky migration |
| The migration itself must be undone | `python manage.py migrate chats <previous_migration>` against the **direct** host. Rarely needed if section 8 is followed |

## 11. Monitoring and risks

- **The compute may not scale to zero.** A user report (neondatabase/neon discussion
  #12900) describes compute that never fully scaled to zero at low traffic, with no
  official answer yet. After deploying, **watch the compute-hours graph in the Neon
  dashboard for several days**. If it climbs with no traffic, find what keeps the
  database awake.
- **Avoid anything that wakes the DB on a schedule:** no keep-warm pings, and no uptime
  monitor on a database-backed URL.
- **Bots:** a public, unauthenticated `GET /chats/api/` reads the database. Steady bot
  traffic burns compute hours. That ties in with the API-protection item below.
- **Running out of quota means downtime, not a bill:** compute stays suspended until the
  next month. Upgrading to Launch lifts the limit immediately.

## Out of scope (discuss separately)

From the same analysis. Not database work, but they block or shape the Lambda deploy:

- **SSE streaming:** the Python Lambda runtime doesn't stream responses by itself, and
  API Gateway HTTP APIs buffer them. Streaming needs the AWS Lambda Web Adapter with a
  Function URL set to `InvokeMode: RESPONSE_STREAM`, running Django under a WSGI server
  inside the function. Without it, answers arrive all at once.
- **Upload size:** Lambda requests are limited to 6 MB, and binary bodies are
  base64-encoded, so PDFs over about 4–4.5 MB fail. The fix is a presigned S3 upload.
- **Unauthenticated API with no rate limit:** a public Function URL lets anyone spend
  OpenAI, Voyage and ElevenLabs credit and Neon compute hours. At minimum, set reserved
  concurrency. Consider a shared-secret header.
- **Packaging:** Linux build (psycopg-binary for the right CPU type), zip versus
  container image, deployment tool (SAM, CDK, or plain `aws lambda` commands).
- `LocMemCache` (the ElevenLabs pause flag) becomes per Lambda environment. Acceptable.

## Unverified in this plan

- Neon terms beyond what the pricing and plans pages state (read 2026-11-05). Whether
  idle **pooled** connections keep a compute awake is not documented.
- Whether Neon's Connect string includes `channel_binding=require` (`require` works).
- D3 step 4 (reconnect after a suspend with `CONN_HEALTH_CHECKS`) has not been run.
- `POSTGRES_CONN_MAX_AGE=60` has not been run anywhere (planned for Lambda only).
- ~~That `manage.py check`/`migrate` run without real API keys~~: they need a dummy
  `OPENAI_API_KEY` (see D4, resolved 2026-12-01).
- AWS prices (NAT Gateway, public IPv4, RDS, Secrets Manager). These are from general
  knowledge and were not checked this session. (GitHub Actions pricing was checked on
  2026-12-01; see D4.)

## Progress

- [x] D1 — `settings.py` database settings + doc updates (plus `DJANGO_ENV_FILE`)
- [x] D2 — **staging** Neon project created (user). Production project: not yet.
  Compute autoscaling 0.25–0.25 CU on staging: not confirmed yet
- [~] D3 — staging: `migrate` through the direct host, `showmigrations` through the
  pooled host and timezone set to `UTC` (all run by the user); the app works against
  it (user-reported). Not done: step 4 (reconnect after suspend), step 5 (data)

**Findings on Neon (2026-11-06):** Postgres 16.15, pgvector 0.8.0. The default owner
role may run `CREATE EXTENSION vector` (`chats.0001_initial` applied). The database
default timezone is `GMT`, so `ALTER DATABASE neondb SET timezone TO 'UTC'` is needed;
a pooled connection opened before the change keeps `GMT` until it is recycled. A new
project also comes with Neon Object Storage (S3-compatible bucket and `AWS_*` keys),
unused by the app.
- [x] D4 — CI workflow: `.github/workflows/ci.yml`, first run passed 2026-12-02
- [x] D5 — CD workflow, **staging**: job `deploy-staging`, first run passed 2026-12-08;
  re-run and manual rollback practised. Production: not yet

## Sources

- [Neon pricing](https://neon.com/pricing)
- [Neon plans](https://neon.com/docs/introduction/plans)
- [Neon connection pooling](https://neon.com/docs/connect/connection-pooling)
- [Neon regions](https://neon.com/docs/introduction/regions)
- [Neon compute lifecycle](https://neon.com/docs/introduction/compute-lifecycle)
- [Neon scale to zero](https://neon.com/docs/introduction/scale-to-zero)
- [Neon: auto-suspend with long-running applications](https://neon.com/blog/using-neons-auto-suspend-with-long-running-applications)
- [Neon connection latency and timeouts](https://neon.tech/docs/connect/connection-latency)
- [neondatabase/neon discussion #12900](https://github.com/neondatabase/neon/discussions/12900)
