# Decision log

## 2026-11-02 — OpenAI for every model call (replaces three incorrect 2026-08-23 entries)

The code uses OpenAI throughout:
- Query rewriting and answer generation share the single `llm` in
  `chats/services/rag/config.py`: `ChatOpenAI`, `gpt-4.1-mini`, `temperature=0.2`.
- Embeddings use `text-embedding-3-small` (1536 dimensions).
- History trimming counts tokens with tiktoken's encoding for `MODEL_NAME`,
  which resolves to `o200k_base`. `cl100k_base` is only the `KeyError` fallback.
- The budget ceiling is `TOKEN_LIMIT = 128000`.

**Why this entry exists:** three entries dated 2026-08-23 described a migration
to Anthropic that the code never had:
- `claude-opus-5` for generation;
- a second `rewrite_llm` client running `claude-haiku-4-5`;
- `cl100k_base` as a stand-in for Anthropic's tokenizer, with a "1M context"
  budget.

`git log --all -G'[Aa]nthropic|rewrite_llm'` finds only the commit that
created this log (`ad83085`), and `uv.lock` has no `anthropic` package. Those entries were
deleted.

**Still true from them:** replacing `text-embedding-3-small` with a model of a
different dimension needs a migration on `DocumentChunk.embedding` (1536) and a
re-embed of every stored chunk.

**Rules out:**
- Treating the deleted entries as history.
- Changing `config.llm` without considering both callers: `query_rewriter.py`
  and `generate_response.py` use the same instance.

## 2026-09-07 — Template views are GET-only; every mutation goes through `/chats/api/`

`chats/views.py` holds exactly two view classes (`ChatListView`,
`ChatDetailView`), each with a `get` and nothing else, and it does not import
the RAG service layer. All writes — ingest, ask, re-upload — are reached only
through the DRF layer in `chats/api/`, which the templates call with `fetch()`.
**Why:** both paths existed simultaneously after the DRF migration; the
form-and-redirect handlers had no caller and were a second implementation of
ingest, ask, re-upload, and chunk listing that would drift from the API. **Rules
out:** adding a `post`/`put`/`delete` to a template view as a shortcut, and
hand-rolled `JsonResponse` endpoints alongside DRF — a new mutation or JSON
read belongs in `chats/api/` with a serializer, and DRF's global
`LimitOffsetPagination` is the pagination mechanism, not manual `limit`/`offset`
parsing.

## 2026-11-02 — Answer streaming is SSE framing over a sync POST, consumed with fetch()

`/chats/api/<pk>/messages/stream/` returns a `StreamingHttpResponse` of
`event:`/`data:` frames from a sync generator. The chat page reads it with
`fetch()` plus `body.getReader()`. Only the complete answer is saved, and the
client swaps in server-rendered `content_html` on `done`.
**Why:** this is the smallest change that streams on the existing WSGI stack,
and it adds no new dependencies.
**Rules out:**
- WebSockets/Channels, which would need ASGI, Redis and a consumer layer for a
  one-way stream.
- `EventSource`, which is GET-only, so the question would have to go in the
  query string.
- A client-side Markdown renderer, which would be a second renderer that drifts
  from `render_answer`.
- Saving partial answers on disconnect.
- Moving to ASGI without first rewriting the generator as async. Django buffers
  sync iterators under ASGI, which would silently disable streaming.

## 2026-11-02 — Streaming is the only way to ask; the blocking path is removed

The blocking path is gone:
- `POST /chats/api/<pk>/messages/`
- `pipeline.ask()`
- the `invoke`-based `generate_response()`

`ask_stream()` and `generate_response_stream()` are each one straight-line
function again. `/chats/api/<pk>/messages/` is now `MessageListAPIView`
(GET only; POST returns 405).

**Why:** nothing in the repo called the blocking endpoint after `chat.html`
moved to `/messages/stream/`. Keeping both paths required helpers
(`_retrieve_context`, `_save_exchange`, `_build_chain_input`) whose only purpose
was to let the two paths share code.

**Kept deliberately:** the three GET endpoints (`/chats/api/`, `.../messages/`,
`.../chunks/`). No page calls them, because the sidebar and history are
server-rendered. They are kept as the JSON read API.

`query_rewriter.py` keeps `.invoke`: retrieval needs the complete rewritten
query.

**Rules out:**
- Re-adding a parallel non-streaming ask endpoint. Callers that need one JSON
  result should read the `done` event, or ask via the stream and then call
  `GET /messages/`.
- Treating the unused GETs as dead code.

## 2026-11-04 — Voice mode is a `mode` flag on the existing ask path, with a second answer prompt built from shared pieces

`ChatMessage.mode` (`"text"` / `"voice"`, default `"text"`) is stored on both
rows of a turn and means "voice mode was on", not "the question was spoken"
(in voice mode the user can still type). `"voice"` selects
`voice_answer_generation_prompt`; everything else in the RAG pipeline is shared.
Plan: `docs/plan/voice-mood/`.

The text and voice answer prompts are concatenated from shared constants in
`prompts.py` (`_ANSWER_INTRO`, `_CITATION_RULES_AND_CONTEXT`); only the
formatting-rules piece differs. The text prompt renders byte-for-byte as before.

**Why:** `render_answer` and the frontend speech cleaner both depend on the
exact `[Page N]` format, so the citation rules must not drift between two copies.
Answer length is set by the prompt, not by `max_tokens`, because `config.llm`
(and `TOKEN_BUFFER` as its `max_tokens`) is shared with text mode.

**Voice prompt must name a fallback for forbidden formats.** Without the line
"If the user asks for a table, a list or another visual format, give the same
information in spoken sentences instead", a voice question ending "in a table"
answered "I couldn't find that in the document." on two of two runs, although
the text-mode answer found it.

**Rules out:**
- A separate voice pipeline or endpoint for asking.
- Naming the field `input_mode`.
- Editing the citation rules in only one of the two answer prompts.
- Shortening voice answers by lowering `TOKEN_BUFFER` / `max_tokens`.

## 2026-11-04 — Speech-to-text calls fail fast and send nothing client-written but the audio

In `chats/services/voice/transcriber.py`, the ElevenLabs call uses
`request_options={"max_retries": 0}` and `timeout=8`, and
`TranscribeAPIView` sends the provider `audio.<validated ext>`, never the
client's filename.

**Why:** the SDK retries 5xx/408/409/429 twice with backoff by default
(3 billed attempts, measured offline against fake 503s), and the user waits
through all of them. Once the OpenAI fallback exists (B6), the right reaction
to an ElevenLabs failure is to switch providers, not retry. The `timeout` is
httpx per-phase, not a whole-request cap: one real call took 16.5 s with it set.

Key-term cleaning drops `< > { } [ ] \` (the ElevenLabs SDK docstring for
`speech_to_text.convert` forbids `{ } [ ] \` as well as `< >`; the voice plan
listed only `< >`).

**Rules out:**
- Relying on SDK retries for transcription reliability.
- ElevenLabs `no_verbatim` filler removal: the plan (B7) keeps the original
  question for display and saving and cleans only the search query, and the
  OpenAI fallback has no equivalent.

## 2026-11-04 — ElevenLabs "out of credits" is `detail.code == "insufficient_credits"`; the OpenAI fallback also fails fast

`_is_quota_error` in `chats/services/voice/transcriber.py` pauses ElevenLabs
(6 h, `LocMemCache`) only when the error body has
`detail.code == "insufficient_credits"` or the legacy
`detail.status == "quota_exceeded"`. Every other ElevenLabs error falls back to
OpenAI without pausing. The OpenAI client uses `timeout=15, max_retries=0`.

**Why:** the voice plan's `detail.status == "quota_exceeded"` came from an
older help-center article. ElevenLabs' current error docs list
`insufficient_credits` (type `payment_required`, HTTP 402) and call `status`
"a legacy field that is no longer used, instead use the `code` property".
A wrong guess is harmless: the request still falls back; only the pause is
lost. OpenAI's SDK default is 2 retries and a 600 s timeout; same reasoning as
the 2026-11-04 fail-fast entry for ElevenLabs.

**Rules out:**
- Detecting quota from the HTTP status code (401 also means a wrong key).
- Pausing ElevenLabs on errors other than quota.

## 2026-11-05 — This repo is backend-only; the Django template UI is removed (supersedes the 2026-09-07 entry)

`chats/views.py`, `chats/templates/` and `chats/templatetags/` are deleted.
`/chats/` and `/chats/<pk>/` now return 404. `chats/urls.py` keeps only
`path("api/", include("chats.api.urls"))`, so every API URL is unchanged.
The UI is `ask-my-pdf-frontend` (Next.js), which calls only `/chats/api/...`.

**Why:** the frontend repo ported the templates in 2026-10 and has been the
only UI in use since. The template pages were a second UI that nobody
maintained (text-only, no voice mode, no `mode` in requests).

**Kept deliberately:**
- The `TEMPLATES` setting and `STATIC_URL`: the admin and DRF's browsable API
  render with them.
- `parser.render_answer`: it produces `content_html`. The 2026-11-02 streaming
  entry still applies, with the Next.js client in place of `chat.html`.

**Rules out:**
- Adding page views or templates back to this repo. UI work belongs in the
  frontend repo.
- Moving the API off the `/chats/api/` prefix as part of this cleanup. That
  would break the frontend's `baseUrl` paths.

## 2026-11-05 — Reranking is the hosted Voyage AI API, the model comes from the environment, and it fails open

`reranker.py` calls `voyageai.Client(max_retries=2, timeout=10).rerank(...)`.
The model is `settings.VOYAGE_RERANK_MODEL`, which defaults to `rerank-3-lite`
when the variable is missing or empty, so local and prod can differ. On any
exception it logs the traceback and answers from the first
`RERANK_FALLBACK_K = 5` chunks in vector order. The local cross-encoder stays
only as reference code in `reranker(ms-marco).py`, which nothing imports. Its
`sentence-transformers` dependency, which pulled in torch, is removed.

**Why:** the user chose a hosted reranker (`448cea8`). Dropping torch cut
server start from about 14 s to about 1 s. Failing open is deliberate:
reranking is a quality step, not a gate, so a Voyage outage or a missing key
must not turn every question into an SSE `error` event.

**Rules out:**
- Keeping the cross-encoder as an in-process fallback. It would bring torch
  back for an outage path; the fallback is vector order. Running the reference
  file means reinstalling `sentence-transformers` first.
- Hardcoding the model name in `config.py`.
- Comparing `RERANK_THRESHOLD` with the old value `3`. Voyage's scores are on a
  different scale (the old threshold was a cross-encoder logit), and `0.5` is
  untuned.

## 2026-11-05 — Only dependencies the app imports (or Django needs) are declared

Removed `langchain`, `langchain-postgres` and `psycopg2-binary` (12 packages left
`uv.lock`). The app uses `langchain_core`, `langchain_openai` and
`langchain_text_splitters` directly, vector search goes through `pgvector.django`,
and Django's PostgreSQL backend uses `psycopg` (v3), trying it before `psycopg2`.

**Why:** smaller container image for the AWS Lambda deployment; the three were
never imported, and nothing that stays depends on them (checked in the lock's
dependency graph, plus lazy imports in the remaining packages).

**Rules out:**
- Re-adding `psycopg2-binary` as a second driver; psycopg 3 is the driver.
- Re-adding `langchain-postgres` / the `langchain` meta-package without a code
  path that imports them (`PGVector` would duplicate `pgvector.django`).

## 2026-11-06 — Staging is its own Neon project, selected with `DJANGO_ENV_FILE=.env.staging`

Staging is a separate Neon project (`ask-my-pdf-staging`), not a branch of production:
CU-hours are counted per project. The laptop reaches it only through
`DJANGO_ENV_FILE=.env.staging` (gitignored). That file **replaces** `.env`; nothing is
merged, and a missing file stops startup.

**Why:** a value missing from the staging file must fail, not silently come from the
local Docker `.env`. Production credentials still never go on the laptop.

**Rules out:**
- Merging `.env.staging` over `.env`.
- Neon's `neon init` setup prompt: it writes credentials into `.env` as a URL the
  settings do not read, and installs Neon skills and an MCP server.
- A `DATABASE_URL` setting: the five `POSTGRES_*` values stay.

## 2026-11-10 — Lambda packaging: container image + Web Adapter + Function URL; CORS in Django

The backend runs on AWS Lambda as an `arm64` container image (`Dockerfile`):
- the AWS Lambda Web Adapter in front of gunicorn (one sync worker), with
  `AWS_LWA_INVOKE_MODE=response_stream`;
- a Function URL (invoke mode `RESPONSE_STREAM`).

ECR tags are immutable and equal the git short SHA. Staging (`ask-my-pdf-staging`) comes
first; production gets its own Lambda and Neon project.

**Why:**
- The unpacked dependencies (666 MB image) exceed the zip package limit.
- The adapter keeps the WSGI app unchanged, and streaming works end to end (verified).
- The Function URL costs nothing.
- Lambda sends one request per environment at a time, so more gunicorn workers or
  threads would sit idle.

**Rules out:**
- API Gateway HTTP API: it buffers responses, which breaks SSE.
- API Gateway REST API, for now: it costs per request and adds nothing needed yet.
- Configuring CORS on the Function URL as well as in `django-cors-headers`: duplicate
  headers.
- gthread or multiple workers on Lambda.
- Running `migrate` from inside the Lambda (already ruled out in the plan, D5).

## 2026-11-11 — Static files: WhiteNoise inside the Lambda, collected at build time

`whitenoise.middleware.WhiteNoiseMiddleware` (after `SecurityMiddleware`) serves
`STATIC_ROOT = BASE_DIR / "staticfiles"`. `collectstatic` runs in the `Dockerfile` with
dummy settings values. The storage is the default one, not the Manifest storage.

**Why:** only the admin uses static files (the UI is the separate Next.js app), and it
has one user. WhiteNoise needs one dependency and no AWS resources.

**Rules out, for now:**
- S3 + CloudFront (`django-storages`): a bucket, a CDN and an upload step for one admin user.
  Revisit if static files ever serve real users.
- `CompressedManifestStaticFilesStorage`: a local `DEBUG=False` run without
  `collectstatic` would fail on the missing manifest. The cost is `max-age=60` instead of
  long caching.
- Running `collectstatic` at Lambda start: the filesystem is read-only except `/tmp`, and
  it would add to every cold start.

## 2026-11-23 — gunicorn on Lambda runs with `--timeout 0`

The worker timeout is disabled in the `Dockerfile` `CMD`. Lambda freezes environments
between requests, so the idle worker cannot refresh its heartbeat. After a freeze longer
than the timeout, gunicorn killed the healthy worker on the next request, which then
waited ~5 s for a new one (`WORKER TIMEOUT` → `SIGKILL` in CloudWatch, 2026-11-21).

**Why:** Lambda's function timeout (120 s) already stops hung requests, and more
thoroughly: it resets the whole environment.

**Rules out:**
- Any finite `--timeout`: a frozen environment can stay frozen for hours.
- Treating `Perhaps out of memory?` after a `WORKER TIMEOUT` as a memory problem. gunicorn
  adds that text to every SIGKILL.
- Raising Lambda memory or switching worker class to fix this: neither changes the heartbeat check.

## 2026-12-02 — CI on GitHub Actions: real pgvector database, dummy keys, actions pinned by SHA

`.github/workflows/ci.yml`: one job on every push to `main` and every pull request.
- It checks lint, formatting and missing migrations, runs `migrate` on an empty
  `pgvector/pgvector:pg16` service container, then runs `test`.
- The env holds dummy values only, including `OPENAI_API_KEY`, which Django's system
  checks need to import the views.
- uv `0.9.15` and Python `3.13` match the `Dockerfile`.
- Third-party actions are pinned by full commit SHA, with the release as a comment.

**Why:**
- Migrations from zero catch a broken migration before it reaches Neon. Only Postgres
  with pgvector can run `0001_initial`'s `CreateExtension("vector")`.
- A tag can be moved to other code by anyone who gains write access to the action's
  repo (`tj-actions/changed-files`, March 2025, CVE-2025-30066); a SHA cannot. The CD
  workflow will hold AWS deploy rights, so the habit starts here.

**Rules out:**
- Referencing actions by tag or branch (`@v7`, `@main`).
- SQLite, or skipping `migrate`, in CI.
- Real API keys or repository secrets in the CI job. CI calls no paid API.
- CI and the Lambda image on different uv or Python versions.

## 2026-12-08 — CD to staging: one workflow, an OIDC role locked to the `staging` environment

- **Where the deploy runs.** Job `deploy-staging` in `.github/workflows/ci.yml`, with
  `needs: checks`. It runs only on a push to `main`.
- **How it gets into AWS.** GitHub OIDC → role `ask-my-pdf-staging-github-deploy`.
  - The trust policy requires `sub = repo:jishnusaha/ask-my-pdf:environment:staging`.
  - GitHub environment `staging` accepts only `main`.
  - Each future environment gets its own role and its own `sub`.
- **What GitHub holds.** Only what the deploy itself needs: six `staging` environment
  secrets.
- **What stays in the Lambda console.** The Lambda's settings and the app's secrets
  (`SECRET_KEY`, pooled Neon credentials, API keys). The role has no
  `lambda:UpdateFunctionConfiguration`.

**Why:**
- No long-lived AWS keys. The old `GithubUser` access key was deleted on 2026-12-06.
- A token from a pull request or another branch has a different `sub`, so AWS refuses it.
  Removing `environment:` from the job changes the `sub` too.
- The repo is public. Fewer secrets in GitHub means less that a bad workflow change could
  leak.

**Rules out:**
- IAM user access keys in GitHub secrets.
- A trust policy on `ref:refs/heads/main` or with wildcards in `sub`.
- One shared role for staging and production.
- CD writing Lambda environment variables.
- A separate CD workflow that repeats CI.
- `url:` on the environment, which would publish the Function URL on the public
  Deployments page.

## 2026-12-08 — CD migrates inside the new image, after the push and before the switch

The migrate step runs `docker run --rm ... "$IMAGE" python manage.py migrate`:
- through Neon's **direct** host;
- with the four database secrets in that step's `env` only;
- with dummy `SECRET_KEY` and `OPENAI_API_KEY`, which Django's system checks need.

**Why:**
- It migrates with exactly the code and migration files that are about to go live, and
  the runner needs no Python setup.
- A failing migrate stops the job before the switch, so the old image keeps serving.
- The pooler is PgBouncer in transaction mode, which is not meant for migrations.

**Rules out:**
- Switching first and migrating afterwards.
- Migrating from the runner's checkout with uv.
- Migrating inside the Lambda, either per request or at cold start (see plan D5).
- `migrate --plan` as a separate step. Nobody reads it in an unattended run, and
  `migrate` prints what it applies.

This makes the expand/contract policy (plan section 8) mandatory. Old code runs against
the new schema at least until the switch finishes.

## 2026-12-08 — CD images, re-runs and rollback

- **Tags.** The tag is the first 7 characters of `GITHUB_SHA`.
- **Re-runs.** Before building, the job asks ECR for that tag:
  - if it exists, the build is skipped and the image is reused;
  - if it is missing (`ImageNotFoundException`), the image is built;
  - any other error stops the job.
- **Lifecycle rule.** Keep the 10 newest images, `tagStatus: any`.
- **Trigger filter.** `paths-ignore: **.md, docs/**`, on `push` only.
- **Queueing.** `concurrency: deploy-staging`, `cancel-in-progress: false`.
- **Rollback.** Manual for now: deploy the previous image in the console or the CLI.
  Automatic rollback is on the README plans list.

**Why:**
- ECR tags are immutable, so a re-run cannot push the same tag again. A rebuild would
  not be byte-identical anyway.
- Keeping 10 leaves several rollback targets. The old rule only expired untagged images;
  the docs had called it "keep 2".
- A required status check skipped by a path filter stays pending and blocks the PR. So
  pull requests are never filtered.
- Cancelling a running deploy could stop it in the middle of `migrate`.

**Rules out:**
- Mutable tags or `latest`.
- Rebuilding on a re-run.
- Building on an x86 runner under emulation. `ubuntu-24.04-arm` builds `arm64` natively.
- Path filters on `pull_request`.
- `cancel-in-progress: true`.
- Automatic rollback before the manual path was practised. It was practised on
  2026-12-08.
