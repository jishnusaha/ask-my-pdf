# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Start the database (required before running the server or any DB-touching command)
docker compose up -d

# Install dependencies
uv sync

# Run database migrations
python manage.py migrate

# Start the development server on 9001, where the frontend expects the API
# (plain `runserver` binds 8000). The VS Code "Django" launch config passes 9001.
python manage.py runserver 9001

# Same server against the Neon staging database instead of local Docker
# (needs the gitignored .env.staging; migrations: see "Staging on Neon" below)
DJANGO_ENV_FILE=.env.staging python manage.py runserver 9001

# Build the Lambda container image (Linux arm64) and run it locally on port 9001.
# The image has no .env: every setting comes from --env-file (here: Neon staging).
docker buildx build --platform linux/arm64 --provenance=false -t ask-my-pdf:local .
docker run --rm -p 9001:8080 --env-file .env.staging ask-my-pdf:local

# Lint with ruff
uv run ruff check .
uv run ruff format .

# Run tests — see "Tests" below: there is no suite yet, this collects nothing.
python manage.py test
```

`uv run ruff check .` and `uv run ruff format --check .` both pass, clean since
2026-12-01 (`docs/changelogs/2026-12-01-ruff-cleanup.md`). CI runs both on every pull
request and on every push to `main` except pushes that only change `**.md` or `docs/**`
files (see "CI/CD" below).

## Architecture

Backend-only Django project: a DRF API under `chats/api/` over a RAG pipeline implemented as a service layer, plus a speech-to-text service (`chats/services/voice/`) for voice mode. The UI is the separate Next.js app `ask-my-pdf-frontend` (its own repo, checked out at `../ask-my-pdf-frontend`). Voice-mode plan: `docs/plan/voice-mood/` (backend steps B1–B8 are built; see its Progress list). Staging runs on AWS Lambda as a container image, deployed by CD after CI passes on a push to `main` (see "Deployment" and "CI/CD" below); deployment plan: `docs/plan/deployment/neon-database-plan.md`.

**Data flow — PDF ingestion (API):**
`ChatListCreateAPIView.create` → `serializer.save()` → **`ChatCreateSerializer.create`** does the real work: `parser.extract_text_by_page` → `embedder.chunk_pages` (also computes the SHA-256 `content_hash`) → `embedder.embed_chunks` → `key_terms.extract_key_terms(title, first 3 pages)` (one more LLM call, outside the transaction; `[]` on any failure, never fails the upload) → `ingestor.ingest_chunks(title, chunks, key_terms)` (atomic DB write). The view itself only re-serializes the result with `ChatSerializer` and returns 201.

**Data flow — question answering (API, streaming is the only path):**
`MessageStreamAPIView.post` → `StreamingHttpResponse(_event_stream(...))` → `pipeline.ask_stream()` → query rewrite (`.invoke` — must finish before retrieval; text mode skips it on the first question, voice mode always runs it and also strips fillers) → vector retrieval with the rewritten query (top `k=5`) → Voyage AI rerank (original question in text mode, rewritten query in voice mode) → `generate_response.generate_response_stream()` (picks the text or voice prompt and chain from `mode`, token-aware prompt build, then `chain.stream(...)`) → each text fragment is yielded up as an SSE `token` event → once the answer is complete, `ChatMessage.bulk_create` saves the user + assistant rows, both with the request's `mode` → `_event_stream` re-queries them (`last_id` recorded before the call, then `id__gt=last_id`) and sends the `done` event. There is no non-streaming ask endpoint; `POST /chats/api/<pk>/messages/` returns 405.

- **Where errors land.** The chat lookup (404) and `MessageCreateSerializer` validation (400) run in `post()` before the response is built, so they are normal DRF JSON errors. Everything after that runs inside the generator, after the view has already returned a 200 response object, so any failure in rewrite/retrieve/rerank/generation becomes an SSE `error` event, not a 5xx.
- **Headers are not sent immediately.** WSGI servers send nothing until the generator yields its first non-empty value (PEP 3333; `wsgiref.handlers.BaseHandler.write` sends headers on the first write). The first yield is the first LLM token, so the status line, headers and first token arrive together — measured 3.4–5.0 s after the request.
- **Client disconnects.** The server only notices on its next socket write: the write fails, it calls `close()` on the response, which closes the generator (`GeneratorExit` at the `yield`), so `bulk_create` never runs and **nothing is saved** — neither the question nor a partial answer. A disconnect during rewrite/retrieve/rerank is not noticed until the first token write.

**Data flow — PDF re-upload (API):**
`ChatReuploadAPIView.post` → `parser.extract_text_by_page` → `embedder.chunk_pages` → `ingestor.reingest_chunks`. Hash comparison and selective embedding happen *inside* `reingest_chunks`, not as separate steps in the view: it builds a `content_hash → embedding` map from the existing rows (deliberately outside the transaction, so no DB lock is held across the OpenAI call), reuses embeddings for unchanged text, embeds only new/changed chunks, then atomically deletes and re-creates all chunks. After that the view re-extracts `chat.key_terms` from the new pages and saves only that field (`[]` on failure — the old terms describe the old PDF). Chat history is untouched.

### RAG service layer (`chats/services/rag/`)

Each file has exactly one responsibility:

| File | Responsibility |
|---|---|
| `config.py` | `MODEL_NAME` (`gpt-4.1-mini`), `TOKEN_LIMIT`, `TOKEN_BUFFER`, `RERANK_THRESHOLD` (`0.5`), `RERANK_MODEL` (from `settings.VOYAGE_RERANK_MODEL`), `RERANK_FALLBACK_K` (`5`), the single shared `llm` instance (`ChatOpenAI`, `temperature=0.2`) |
| `prompts.py` | The five `ChatPromptTemplate`s: `query_rewriter_prompt`, `voice_query_rewriter_prompt` (also removes fillers, even from a standalone question), `answer_generation_prompt` (text mode, Markdown), `voice_answer_generation_prompt` (voice mode: short spoken sentences, no Markdown) and `key_terms_prompt`, plus an unused `SYSTEM_PROMPT` string. The two answer prompts are built from shared string pieces (`_ANSWER_INTRO`, `_CITATION_RULES_AND_CONTEXT`) and differ only in their formatting rules, so the citation rules cannot drift apart. The two rewrite prompts likewise share `_REWRITE_INTRO_AND_RULES` and `_REWRITE_HUMAN` and differ only in their last rules. Two lines of `_REWRITE_INTRO_AND_RULES` end in a deliberate trailing space — an editor that strips trailing whitespace changes the text-mode prompt |
| `types.py` | Pydantic `BaseModel`s `PageData`, `ChunkData` and `KeyTerms` (all strict `extra="forbid"`); `ChunkData` also carries `content_hash` and an optional `embedding`; `KeyTerms` (`terms: list[str]`) is the structured-output schema for key term extraction |
| `key_terms.py` | `extract_key_terms(title, texts)`: one `llm.with_structured_output(KeyTerms)` call on the title + first pages (cut to 8,000 chars), then cleans every term for both speech-to-text providers (whitespace collapsed, none of `< > { } [ ] \`, ≤ 5 words, ≤ 50 chars, case-insensitive dedupe, max 40). Never raises: logs and returns `[]` |
| `parser.py` | PDF text extraction via `pypdf`; `render_answer()` converts raw markdown + `[Page N]` markers to safe HTML |
| `embedder.py` | Chunking (`RecursiveCharacterTextSplitter`, 1600/200) with SHA-256 hashing, batch embedding (`text-embedding-3-small`, skips chunks that already have an embedding), pgvector cosine retrieval |
| `ingestor.py` | `ingest_chunks` — atomic new `Chat` (with `key_terms`) + `DocumentChunk` save; `reingest_chunks` — hash-based embedding reuse then atomic chunk replacement on an existing `Chat` |
| `query_rewriter.py` | `get_rewritten_query(original_query, chat_history, mode)`: rewrites follow-up questions into standalone retrieval queries, using the last 6 history messages. Text mode returns the original query unchanged when there is no history (no LLM call); voice mode always calls the LLM (`voice_query_rewrite_chain`), also for the first question, and also removes fillers |
| `reranker.py` | Hosted Voyage AI rerank (`voyageai.Client(max_retries=2, timeout=10)`, model `RERANK_MODEL`), keeps chunks with `relevance_score >= RERANK_THRESHOLD` in score order, falls back to the top chunk if everything is filtered. On **any** exception from the call (missing/wrong `VOYAGE_API_KEY`, timeout, 5xx, 429) it logs the traceback and returns the first `RERANK_FALLBACK_K` chunks in vector order, so the answer is still generated |
| `reranker(ms-marco).py` | Reference code only: a local cross-encoder reranker (`sentence-transformers`, `cross-encoder/ms-marco-MiniLM-L-6-v2`, threshold `3`). Nothing imports it, `sentence-transformers` is not a dependency, and the parentheses make it unimportable as a module. Ignore it when tracing the pipeline |
| `generate_response.py` | `generate_response_stream`: picks `generate_answer_chain` or `voice_answer_chain` from `mode`, builds the context, trims history to the token budget (counting the chosen prompt's system message; drops oldest first), then streams the chain (`chain.stream`), yielding text fragments |
| `pipeline.py` | `ask_stream()` (generator): rewrite → retrieve (rewritten query) → rerank (original query in text mode, rewritten filler-free query in voice mode) → stream the answer (always the original question) → `bulk_create` of user + assistant rows once complete, both carrying `mode` |

### Voice service layer (`chats/services/voice/`)

Speech-to-text is not part of RAG, so it has its own package. `transcriber.py`: `transcribe(audio_bytes, filename, key_terms, title) -> str` is the only entry point — callers never know the provider. Order:

1. **ElevenLabs** (`elevenlabs` SDK, model `scribe_v2`) — skipped when `ELEVENLABS_API_KEY` is empty or the pause flag is set.
2. On an ElevenLabs **quota** error: set the cache key `stt:elevenlabs:paused` for 6 hours, then use OpenAI. On **any other** ElevenLabs error (wrong key, 5xx, timeout, unexpected response type): log it and use OpenAI, no pause.
3. **OpenAI** (`openai` SDK, model `gpt-transcribe`, `prompt="A question about a PDF titled <title>."`, `key_terms` as `extra_body={"keywords": [...]}` when non-empty; `timeout=15`, `max_retries=0`, client created per call so a missing `OPENAI_API_KEY` fails the request, not startup).
4. Both failed → `TranscriptionUnavailable`, which the view turns into a 503.

Each request logs `STT provider: elevenlabs` or `STT provider: openai` at INFO level. It is printed only when `DJANGO_LOG_LEVEL` is `INFO` or lower (default `WARNING`; see "Logging" below). The staging Lambda sets `INFO`.

- **Quota detection reads the error body, not the status code** (a 401 can also mean a wrong key): `detail.code == "insufficient_credits"` (ElevenLabs' current error docs: type `payment_required`, HTTP 402) or the legacy `detail.status == "quota_exceeded"`. The docs call `status` a legacy field.
- **The pause flag lives in the default `LocMemCache`** (no `CACHES` setting): one per worker process, so with several gunicorn workers each one discovers empty credits separately. Restarting the server clears it. On Lambda that means one flag per environment, lost at every cold start.
- The `openai` 2.44.0 SDK has no `keywords` parameter; in the multipart upload it encodes the list as repeated `keywords[]` fields (observed offline).
- `key_terms` are sent as `keyterms` only when non-empty (`+20%` cost per the SDK docstring; chats created before key terms have `[]`).
- `tag_audio_events=False`, so no `(laughter)`-style tags end up in the question text.
- `timeout=8` on the client is an httpx **per-phase** timeout (connect / upload / each wait for data), not a cap on the whole request.
- `request_options={"max_retries": 0}`: the SDK otherwise retries 5xx/408/409/429 twice with backoff (3 billed attempts).
- The response type is a union; anything but `SpeechToTextChunkResponseModel` raises `TypeError`.

### Key design decisions

- The Voyage `client` and `OpenAIEmbeddings` / `splitter` instances are initialized once at module import time — they are singletons per Django worker process. The Voyage client reads `VOYAGE_API_KEY` from the environment **when it is constructed**, so a key added to `.env` needs a server restart. A missing key does not fail startup; every rerank call then raises and takes the fallback.
- **Reranking fails open, unlike the rest of the pipeline.** A Voyage failure never becomes an SSE `error` event: the answer is generated from unreranked chunks, and the only trace is the logged traceback. In `voyageai` 0.5.0 `max_retries` is the total attempt count (`tenacity.stop_after_attempt`), so `max_retries=2` is one retry, only on `RateLimitError` / `ServiceUnavailableError` / `Timeout`, with a 1–2 s backoff. A hanging Voyage API therefore delays the first token by about 20 s before the fallback; `timeout=10` is `requests`' per-phase timeout (connect, then each read), not a total cap.
- The `logger.debug("rerank scores: ...")` line in `reranker.py` is meant for tuning `RERANK_THRESHOLD`. It is printed only with `DJANGO_LOG_LEVEL=DEBUG`, which also turns on DEBUG output from every library that logs through the root logger (`httpx`, `openai`, …), so expect a lot of noise.
- **Logging** (`LOGGING` in `config/settings.py`): one `StreamHandler` to stderr (on Lambda, CloudWatch collects it), format `%(levelname)s %(name)s: %(message)s`. The `django` logger is fixed at `INFO` and does not propagate, so request warnings and 500 tracebacks (`django.request`) are printed even with `DEBUG=False`. Django's default config would only mail them to `ADMINS`, which is unset. Everything else, the app's `chats.*` loggers and third-party libraries alike, uses the root level `DJANGO_LOG_LEVEL` (default `WARNING`). At `INFO` that also prints `httpx` request lines. Checked 2026-11-10 by reading each logger's effective level under unset / `INFO` / `DEBUG`.
- **One LLM instance serves every call.** `query_rewriter.py`, `generate_response.py` and `key_terms.py` all import the same `llm` from `config.py`; there is no separate cheaper model for rewriting or key terms. Any change to `config.llm` affects all of them.
- `TOKEN_BUFFER` does double duty: it is both the reserve subtracted from the history budget *and* the `max_tokens` output cap on the `llm` instance. Changing it changes both behaviors.
- `ChatMessage.content` stores raw markdown + `[Page N]` citation markers. `ChatMessageSerializer.content_html` renders it with `parser.render_answer`, for both the SSE `done` event and `GET /messages/`; `content_html` is `null` for user messages. The frontend shows the raw streamed text, then swaps in `content_html` on `done`, so there is one renderer.
- `DocumentChunk.embedding` is a 1536-dim `VectorField` (pgvector). Vector similarity search uses `CosineDistance` from `pgvector.django`.
- Token budget: `TOKEN_LIMIT (128000) - TOKEN_BUFFER (2000) - system_prompt_tokens - query_tokens = history budget`. If budget is exceeded, oldest messages are dropped.
- **The uploaded PDF is never persisted.** It is parsed in memory and discarded; only the extracted chunks live in the DB. `MEDIA_URL` / `MEDIA_ROOT` are configured in settings but unused. Re-upload therefore requires the user to supply the file again, and there is nothing to serve back for download.

### Database

PostgreSQL with the `pgvector` extension is required — SQLite is not supported. The Docker image `pgvector/pgvector:pg16` is used. The extension is created by the app's own migration (`0001_initial` runs `CreateExtension("vector")`), so a bare Postgres database is fine as long as the role may create extensions.

`docker-compose.yml` publishes `${POSTGRES_PORT}:5432` with no fallback — the port comes entirely from `.env`. This project uses **9002** by convention (README example and the running container).

**Staging on Neon.** A separate Neon project (`ask-my-pdf-staging`, Postgres 16) is the staging database; production will be another Neon project (`docs/plan/deployment/neon-database-plan.md`). Any `manage.py` command uses it with `DJANGO_ENV_FILE=.env.staging` in front. That file holds the **pooled** host (contains `-pooler`). Migrations go through the **direct** host (the same name without `-pooler`) by putting `POSTGRES_HOST=<direct host>` in front of the command; shell variables win over the file because `read_env` never overwrites. CD also
runs `migrate` on staging through the direct host, before every deploy (see "CI/CD"). Neon's default database timezone is `GMT`; staging was set to `UTC` (`ALTER DATABASE neondb SET timezone TO 'UTC'`) so Django never sends `SET TIME ZONE` through the pooler. A new Neon database needs the same step. The Neon project also comes with an S3-compatible bucket (Neon Object Storage, `AWS_*` / `S3_BUCKET` values); the app does not use it.

Connection settings in `DATABASES["default"]` beyond the five `POSTGRES_*` values: `OPTIONS.sslmode` and `OPTIONS.channel_binding` (env, default `prefer`), `CONN_MAX_AGE` (env, default `0`), and two that are always on: `CONN_HEALTH_CHECKS = True` (Neon closes every connection when the compute suspends) and `DISABLE_SERVER_SIDE_CURSORS = True` (the pooler is PgBouncer in transaction mode; nothing uses `.iterator()` today).

Migrations: `0001_initial` (extension + all three models), `0002_add_content_hash_to_documentchunk` (adds `content_hash` and backfills SHA-256 hashes for existing rows), `0003_chatmessage_mode` (adds `ChatMessage.mode`, `"text"` or `"voice"`, default `"text"`; existing rows become `"text"`), `0004_chat_key_terms` (adds `Chat.key_terms`, `jsonb`, default `[]`; no backfill, so chats created before it keep `[]`).

### URL structure

Only two prefixes are routed: `/admin/` and `/chats/api/` (`config/urls.py` mounts `chats.urls`, which includes `chats.api.urls` at `api/`). Everything else, including `/` and `/chats/`, returns 404. `chats/admin.py` registers `Chat`, `ChatMessage` and `DocumentChunk` with the default `ModelAdmin` (no customization). Logging in needs a staff user (`python manage.py createsuperuser`); the admin is the only part of the app behind authentication.

**DRF API** (under `/chats/api/`):

| Method | URL | View | Purpose |
|---|---|---|---|
| `GET` | `/chats/api/` | `ChatListCreateAPIView` | List all chats |
| `POST` | `/chats/api/` | `ChatListCreateAPIView` | Upload PDF + create chat (`pdf` file, optional `title`) |
| `GET` | `/chats/api/<pk>/messages/` | `MessageListAPIView` | List messages for a chat (`POST` here returns 405) |
| `POST` | `/chats/api/<pk>/messages/stream/` | `MessageStreamAPIView` | Send a question (`question`, optional `mode`: `"text"` / `"voice"`); streams the answer as Server-Sent Events (see below). The only way to ask. |
| `POST` | `/chats/api/<pk>/reupload/` | `ChatReuploadAPIView` | Replace PDF for an existing chat (`pdf` file) |
| `GET` | `/chats/api/<pk>/chunks/` | `ChunkListAPIView` | List stored chunks |
| `POST` | `/chats/api/<pk>/transcribe/` | `TranscribeAPIView` | Speech-to-text for one recorded question (multipart `audio`); returns `{"text": "..."}` (see below) |

### API behavior worth knowing

- **All three GET list endpoints are paginated**, not just chunks. `DEFAULT_PAGINATION_CLASS = LimitOffsetPagination` with `PAGE_SIZE = 20` is global, so `/chats/api/`, `/chats/api/<pk>/messages/` and `/chats/api/<pk>/chunks/` all return `{"count", "next", "previous", "results"}` and all accept `limit`/`offset`. The frontend reads the chat list and chat history through them. Its cross-origin calls are allowed by `django-cors-headers` (`CorsMiddleware`, first in `MIDDLEWARE`) and `CORS_ALLOWED_ORIGINS`.
- **The API is unauthenticated and effectively CSRF-exempt.** `DEFAULT_AUTHENTICATION_CLASSES` and `DEFAULT_PERMISSION_CLASSES` are both `[]`, so DRF never runs `SessionAuthentication.enforce_csrf`. POSTs without a CSRF token reach the view and are processed. Anyone who can reach the server can read every chat and spend OpenAI, Voyage AI and ElevenLabs credit (there is no rate limit either). Adding `SessionAuthentication` makes DRF enforce CSRF on unsafe requests from logged-in sessions, so the frontend's calls would need CSRF handling at the same time.
- Chats have no owner field and no scoping — `GET /chats/api/` lists every chat in the database for every caller.
- **Transcribe (`/transcribe/`).** Multipart, one file field `audio`. Order: unknown chat → 404; then `TranscribeSerializer` → 400 for a missing/empty file, over 5 MB, or an extension other than `webm`/`mp4`/`m4a`/`wav` (checked by extension, not `content_type`; no `ogg`). Then `transcribe(...)` with the chat's `key_terms` and `title`, and `200 {"text": "..."}` (stripped; `""` when nothing was said). The client's filename is never forwarded: the provider gets `audio.<validated ext>`. The audio is never stored. If both providers fail: `503 {"detail": "Voice input is unavailable right now, please type your question."}`. Worst-case wait is both providers' per-phase timeouts added together. Like the ask endpoint it is unauthenticated, so anyone who can reach the server can spend ElevenLabs credits.
- **Streaming protocol (`/messages/stream/`).** Body `{"question": "...", "mode": "text" | "voice"}`. `mode` is optional (default `"text"`); any other value is a 400 (`{"mode": ["\"loud\" is not a valid choice."]}`) before the stream starts. `mode` means voice mode was on for the turn, not how the question was entered; `"voice"` selects the voice answer prompt and the filler-cleaning rewrite, and is saved on both rows. `ChatMessageSerializer` returns it (`"mode": "text" | "voice"`), so both `GET /messages/` and the `done` event carry it. Response is `text/event-stream` with `Cache-Control: no-cache` and `X-Accel-Buffering: no`; every frame is `event: <name>\ndata: <single-line JSON>\n\n`:
  - `token` → `{"delta": "<text fragment>"}`, zero or more.
  - `done` → `[user_msg, assistant_msg]`, serialized with `ChatMessageSerializer` (fields `id`, `role`, `mode`, `content`, `content_html`, `created_at`; assistant `content_html` rendered server-side).
  - `error` → `{"detail": "The answer could not be generated. Please try again."}` — generic on purpose; the traceback goes to the server log only. Nothing is saved.
  Exactly one of `done`/`error` ends each stream. The view overrides `perform_content_negotiation(force=True)` because `Accept: text/event-stream` matches no DRF renderer and would otherwise 406 before the view runs. Clients must read it with `fetch()` + a body reader, not `EventSource`, which cannot POST.
- **Every ask holds a server worker for the whole answer** (about 6–7 s end to end in measured runs, longer for long answers) — the time is spent waiting on OpenAI. Fine under threaded `runserver`. `gunicorn` is a dependency (26.2.0). On Lambda the image runs **one sync worker**, because Lambda sends each environment one request at a time and scales by starting more environments. On a normal server, use gunicorn's threaded worker class instead, e.g. `gunicorn config.wsgi --worker-class gthread --workers 2 --threads 8`, so one slow question doesn't block others. The streaming view is sync — under ASGI (uvicorn/daphne), Django consumes a sync generator fully via `sync_to_async(list)` before sending (`django/http/response.py`), which silently turns streaming back into one delayed response. Convert it to `async def` + LangChain `astream` before any move to ASGI.
- The `last_id` / `id__gt` capture in `_event_stream` is racy: if two asks on the same chat overlap, one `done` event can include the other request's rows. Not fixed.

### Deployment (AWS Lambda, staging only)

Set up by hand on 2026-11-10 (changelog `docs/changelogs/2026-11-10-lambda-staging-deployment.md`). Since 2026-12-08 CD deploys it: every push to `main` that passes CI builds the image, migrates the staging database and switches the Lambda (see "CI/CD" below; changelog `docs/changelogs/2026-12-08-cd-staging.md`). Deploying by hand still works and is the rollback path. There is no production Lambda or production Neon project yet.

- **Function** `ask-my-pdf-staging`: `us-east-1`, `arm64`, 1024 MB, timeout 120 s, no VPC. Its execution role only allows writing CloudWatch Logs. The **Function URL** has auth `NONE` and invoke mode `RESPONSE_STREAM` (SSE streams through it; verified with the frontend). CORS is **not** configured on the Function URL: Django's `corsheaders` does it, and enabling both would send duplicate CORS headers. There is no API Gateway.
- **Image**: ECR private repo `ask-my-pdf` with tag immutability. The tag is the commit's short SHA (in CD: the first 7 characters of `GITHUB_SHA`), so each new image needs a new commit.
  - **Lifecycle rule** (since 2026-12-07): "Keep only the 10 newest images", `tagStatus: any`, `imageCountMoreThan 10`. It counts images, not deployments, so 10 newer pushes expire an image even if the Lambda still runs it.
  - The rule before it applied to untagged images only and never expired anything. Earlier docs said it kept the 2 newest; that was wrong. On 2026-12-08 ECR held 4 images: `e516b5c`, `fabad81`, `3592fa9`, `bd9f979`.
- **`Dockerfile`**:
  - Base `python:3.13-slim`.
  - AWS Lambda Web Adapter 1.1.0 copied to `/opt/extensions/lambda-adapter`. It turns Lambda events into HTTP requests to port 8080; `AWS_LWA_INVOKE_MODE=response_stream` makes it stream the response.
  - Dependencies: `uv sync --locked --no-dev --no-install-project` into `/app/.venv` (on `PATH`). The `uv` 0.9.15 binary and its cache are mounted for that step only, so neither is in the image (1.08 GB without that; 666 MB unpacked / ~133 MB compressed in ECR with it).
  - `COPY . .` copies the folder as it is on disk minus `.dockerignore`, untracked files included.
  - `RUN ... python manage.py collectstatic --noinput` fills `/app/staticfiles` (`STATIC_ROOT`) at build time. 157 files on 2026-11-11 (admin + DRF). Settings refuse to load without `SECRET_KEY` and the five `POSTGRES_*` values, so the `RUN` line sets dummy values in front of the command. They exist for that one command only, not in the image (they are visible in `docker history`, which is fine because they are fake). `collectstatic` does not import the URLconf or the views, so it needs no `OPENAI_API_KEY`; `manage.py check` does and fails without it. `.dockerignore` excludes a local `staticfiles/`, because `collectstatic` without `--clear` never deletes files, so stale laptop files would otherwise be served.
  - `CMD`: `gunicorn config.wsgi`, 1 sync worker, `--timeout 0`, `--no-control-socket`. gunicorn 25.1+ otherwise creates a control socket under `$HOME/.gunicorn/`, and Lambda's filesystem is read-only except `/tmp`.
  - **`--timeout 0` disables gunicorn's worker timeout, on purpose** (since `3592fa9`; it was `120`). An idle sync worker refreshes a heartbeat file roughly every `timeout / 2` seconds (`workers/sync.py`, `notify()`). The master kills any worker whose heartbeat is older than `timeout` (`arbiter.py`, `murder_workers`, `time.monotonic()`). Lambda freezes the environment between requests, so the worker cannot refresh it, but the clock keeps running. After more than 120 s frozen, the next request thawed the environment, and the master killed the healthy idle worker. The log showed `WORKER TIMEOUT`, then `Worker exiting`, then `was sent SIGKILL! Perhaps out of memory?`. That last text is gunicorn's wording for any SIGKILL; memory was 286 of 1024 MB. The request then waited ~5 s for a new worker to import the views: 6.4 s `Duration` with no `Init Duration`. Any finite timeout has the same problem, because environments can stay frozen for hours. Hung requests are still stopped by the **function timeout** (120 s): per AWS's docs, a timed-out invocation makes Lambda reset the environment, and the next invocation re-initializes it. Locally (`docker run`) there is no such cap.
  - Build with `--platform linux/arm64 --provenance=false`: Lambda rejects the provenance attestation manifest that buildx adds by default.
- **No `.env` in the image** (`.dockerignore` excludes `.env` and `.env.*`). `read_env` skips the missing file (it only logs at INFO), so every setting comes from the Lambda's environment variables. They were entered in the console:
  - `SECRET_KEY` (its own key, not the laptop's);
  - `DEBUG=False`;
  - `ALLOWED_HOSTS` = the Function URL host;
  - `CORS_ALLOWED_ORIGINS=http://localhost:3000` (the local frontend);
  - `CSRF_TRUSTED_ORIGINS`, which must contain `https://<Function URL host>` for the admin login (see "Admin" below);
  - the `POSTGRES_*` values: **pooled** host, `POSTGRES_SSLMODE=require`, `POSTGRES_CHANNEL_BINDING=require`, `POSTGRES_CONN_MAX_AGE=60`;
  - `DJANGO_LOG_LEVEL=INFO`;
  - `OPENAI_API_KEY`, `VOYAGE_API_KEY`, `ELEVENLABS_API_KEY`, `VOYAGE_RERANK_MODEL`.

  Do **not** add `LANGCHAIN_*`: `LANGCHAIN_TRACING_V2=true` makes the installed `langsmith` package send prompts, PDF text and questions to LangSmith.
- **Migrations are not run by the Lambda.** CD runs them inside the new image before the switch (see "CI/CD"). By hand: from the laptop through the direct host (see "Staging on Neon").
- **Deploying by hand** (a rollback, or when CD cannot run). A manual deploy is not recorded in GitHub's Deployments list, and the next CD run deploys over it. Do not push an image by hand for a commit that CD will deploy: CD finds the tag, skips its build, and deploys the laptop image, untracked files included. Rolled back by hand once, as a drill, on 2026-12-08: console to `3592fa9`, then back to `bd9f979`. The steps: commit, build with the new short SHA as tag, `docker push`, then `aws lambda update-function-code --function-name ask-my-pdf-staging --image-uri <registry>/ask-my-pdf:<sha> --query '{Status:LastUpdateStatus,CodeSha256:CodeSha256}'` and `aws lambda wait function-updated --function-name ask-my-pdf-staging`. Keep the `--query`: without it the command prints the whole function configuration, **every environment variable in plain text** (secret key, database password, API keys). Lambda resolves the tag to the image digest at update time. First used 2026-11-11 for `fabad81`. The console's **Image → Deploy new image** does the same and is fine for manual deploys. It stores the image by digest (`ask-my-pdf@sha256:...`), not by tag, so to see which commit is live, compare `aws lambda get-function --function-name ask-my-pdf-staging --query Code.ResolvedImageUri` with `aws ecr describe-images --repository-name ask-my-pdf --query 'imageDetails[].[imageTags[0],imageDigest]' --output text`. Never run `get-function` without `--query` either: its `Configuration` includes the environment variables. `CodeSha256` is the image digest without the `sha256:` prefix (checked 2026-12-08).
- **Static files (admin CSS/JS)** are served by WhiteNoise from inside the Lambda: `whitenoise.middleware.WhiteNoiseMiddleware` right after `SecurityMiddleware` (`CorsMiddleware` stays first), serving `STATIC_ROOT = BASE_DIR / "staticfiles"`. There is no S3 or CDN. Every static file is its own Lambda request, and the browser loads them in parallel. Lambda gives each environment one request at a time, so the first admin page after a quiet period can start several environments, each with its own cold start. Not measured. With `DEBUG=False` WhiteNoise reads `STATIC_ROOT` once at startup and sends `Cache-Control: max-age=60, public` (`whitenoise/middleware.py`: `max_age = 0` if `DEBUG`, else `60`). The default storage is used, not the hashed `CompressedManifestStaticFilesStorage`, so filenames carry no hash and cannot be cached for longer. With `DEBUG=True` (local) it serves straight from the apps' `static/` folders (`use_finders = settings.DEBUG`), so no local `collectstatic` is needed. Only a `DEBUG=False` run without a `staticfiles/` folder prints `UserWarning: No directory at: .../staticfiles/` (`whitenoise/base.py` `add_files`); it then serves no static files.
- **Admin**: the staging superuser was created from the laptop (`DJANGO_ENV_FILE=.env.staging python manage.py createsuperuser`), since users are rows in the shared Neon database. Login on the Function URL depends on `CSRF_TRUSTED_ORIGINS`. The Web Adapter talks plain HTTP to gunicorn and no `SECURE_PROXY_SSL_HEADER` is set, so `request.is_secure()` is false. Django's `CsrfViewMiddleware._origin_verified` therefore expects `http://<host>`, while the browser sends `Origin: https://<host>`, and the only other way to pass is an exact match in `CSRF_TRUSTED_ORIGINS`. Login worked on 2026-11-11 (user's report); the console value itself was not read.
- **Cold start.** The Web Adapter polls `GET /` until it gets any status from 100 to 499. That request is a 404, so every cold start logs `WARNING django.request: Not Found: /`, which is harmless. It is also the first request Django handles, so it is when the URLconf and the views (LangChain, OpenAI, Voyage, ElevenLabs, pypdf) get imported. That import time therefore counts as Lambda init. Measured 2026-11-10 with `GET /chats/api/` from the developer's laptop:
  - **Cold**: 6.5–7.3 s total. `Init Duration` 4.9 s, `Duration` 0.66 s, max memory 286 MB. Lambda bills the init time (`Billed Duration` 5.5 s).
  - **Warm**: 0.86–0.93 s.

  The very first request after the first deploy took 45 s; its cause was not confirmed (logs deleted).

  **Thawed** (a request to an environment that sat idle for a while) used to pay a ~5 s worker restart whenever the idle time exceeded 120 s (see `--timeout 0` above). Fixed in `3592fa9`. That was verified locally with `docker pause` / `docker unpause` (the same freezing): before the fix, `WORKER TIMEOUT` appeared right at the unpause; after it, one worker served the warm-up, warm and thawed requests. **Verified on Lambda on 2026-12-01** (`docs/changelogs/2026-12-01-lambda-thaw-verified.md`): two environments got a request after 172 s and 320 s idle. They took 45 ms and 57 ms `Duration` (warm ones: 25–44 ms), with no `Init Duration`, each served by the environment's one original worker. There was no `WORKER TIMEOUT` or `SIGKILL` since the deploy. Locally the thawed request still took 2.2 s, against 0.77 s warm, with no worker restart. Cause not identified (laptop-to-Neon network or connection setup are suspects, not confirmed); the Lambda `Duration`s above show no such delay.
- **Logs**: CloudWatch log group `/aws/lambda/ask-my-pdf-staging` (`aws logs tail /aws/lambda/ask-my-pdf-staging --since 30m`). In a database connection error, psycopg's IPv6 attempts fail with `Cannot assign requested address`, because Lambda outside a VPC has no IPv6 egress. Those lines are noise; the real error is on the IPv4 attempts. `Handling signal: term` followed by `Worker exiting (pid: 6)` is Lambda shutting an environment down: idle ones, and old ones after an update. That is normal. One log stream is one environment, and gunicorn's PIDs (master 5, worker 6) repeat in every environment. On 2026-11-23, an environment of the new image was shut down about 6 minutes after its last request.
- **Known gaps (unchanged on purpose for now):**
  - The URL is public and unauthenticated, with no reserved-concurrency cap, so anyone with the URL can spend API credit. The user chose to leave this until authentication is added.
  - The Function URL request limit is 6 MB (AWS docs), so larger PDF uploads will fail. Not tested.

### CI/CD (GitHub Actions)

`.github/workflows/ci.yml`, workflow `CI/CD`, two jobs:
- **`checks` (CI)**: added 2026-12-02 in `50ad5b5` (changelog `docs/changelogs/2026-12-02-ci-workflow.md`). Its first run (`46860721713`) passed in 37 s.
- **`deploy-staging` (CD)**: added 2026-12-08 in `bd9f979` (changelog `docs/changelogs/2026-12-08-cd-staging.md`). Its first run (`48085206231`) passed in 1 min 52 s.

- **Triggers**:
  - every `pull_request`, with no filter;
  - every push to `main`, except pushes whose changed files **all** match `**.md` or `docs/**` (`paths-ignore`, on `push` only).

  The filter is deliberately not on `pull_request`. A workflow skipped by a path filter leaves its required status checks pending, which would block a docs-only PR once branch protection requires `checks`.
- Workflow-level `permissions: contents: read`. The repo is public, so GitHub-hosted runner minutes are free.

#### Job `checks`

- **On `ubuntu-latest`**, `timeout-minutes: 15`, with a `pgvector/pgvector:pg16` service container: user and password `postgres`, database `ci`, reachable at `localhost:5432`, health-checked with `pg_isready`. The database is empty at the start of every run. Neon and AWS are never touched.
- **Steps, in order** (the first failure stops the job):
  1. `actions/checkout` with `persist-credentials: false`;
  2. `astral-sh/setup-uv` with `version: "0.9.15"` and `python-version: "3.13"`;
  3. `uv sync --locked` (includes the `dev` group, so ruff);
  4. `ruff check .`;
  5. `ruff format --check .`;
  6. `manage.py makemigrations --check --dry-run`;
  7. `manage.py migrate`: every migration from zero, including `CreateExtension("vector")`;
  8. `manage.py test`: 0 tests; Django prints `NO TESTS RAN` and still exits 0.
- **Env is all dummy values**, and no repository secrets are used: `SECRET_KEY`, the five `POSTGRES_*`, and `OPENAI_API_KEY=ci-dummy-not-a-real-key`.
  - The OpenAI dummy is required. `makemigrations` and `migrate` run Django's system checks before they start (`requires_system_checks = "__all__"`, `core/management/base.py`), and `test` runs them through its runner. The checks import the URLconf and the views, and the OpenAI clients built at import raise `openai.OpenAIError: Missing credentials` without a key.
  - `VOYAGE_API_KEY` is not needed. Nothing in CI calls a paid API.
- **The uv and Python versions must match the `Dockerfile`** (`ghcr.io/astral-sh/uv:0.9.15`, `python:3.13-slim`). Change both together.
- **Not in `checks`**: building the Docker image (only `deploy-staging` builds it, so a broken `Dockerfile` shows up after the push to `main`, and fails the deploy before the switch), `manage.py check --deploy`, and anything against Neon or AWS.

#### Job `deploy-staging`

- **When it runs.** `needs: checks` and `if: github.event_name == 'push' && github.ref == 'refs/heads/main'`. On pull request runs it shows as skipped. Merging a PR is a push to `main`, so it starts a new run: `checks` again, then the deploy.
- **Runner.** `ubuntu-24.04-arm` (free for public repos), so the `linux/arm64` image builds natively. `timeout-minutes: 20`.
- **Three locks.** All three must pass before the job gets AWS credentials:
  1. the `if:` above;
  2. GitHub **environment `staging`** (repository settings): deployment branches limited to `main`, no required reviewers, no `url` (it would publish the Function URL on the public Deployments page);
  3. the AWS role's trust policy (below).

  The job's own `permissions` (`contents: read`, `id-token: write`) replace the workflow-level block for this job. `checks` has no `id-token`, so CI can never obtain an OIDC token.
- **AWS access.** Role `ask-my-pdf-staging-github-deploy`, created 2026-12-07 in the console; maximum session 1 h.
  - **Trust policy:** `sts:AssumeRoleWithWebIdentity` from the OIDC provider `token.actions.githubusercontent.com`, with `StringEquals` on `aud = sts.amazonaws.com` and `sub = repo:jishnusaha/ask-my-pdf:environment:staging`.
  - **Its only policy,** inline `staging-deploy-permissions`:
    - `ecr:GetAuthorizationToken` on `*`;
    - on repository `ask-my-pdf`: `DescribeImages`, `BatchCheckLayerAvailability`, `InitiateLayerUpload`, `UploadLayerPart`, `CompleteLayerUpload`, `PutImage`, `BatchGetImage`, `GetDownloadUrlForLayer`;
    - on function `ask-my-pdf-staging`: `lambda:UpdateFunctionCode` and `lambda:GetFunctionConfiguration`.
  - **No `UpdateFunctionConfiguration`.** CD cannot change the Lambda's settings; those stay in the console (decision log, 2026-12-08).
  - **But it can read the Lambda's secrets.** `GetFunctionConfiguration` (needed by `wait function-updated`) returns the Lambda's environment variables, secrets included. So any step in a `staging` deploy run could read them.
- **Secrets** (environment `staging`, names only): `AWS_ACCOUNT_ID`, `NEON_DIRECT_HOST`, `NEON_DB_NAME`, `NEON_DB_USER`, `NEON_DB_PASSWORD`, `STAGING_FUNCTION_URL` (stored with a trailing `/`). There are no repository-level secrets. The Lambda's own settings and app secrets are not in GitHub.
- **One deploy at a time.** `concurrency: group: deploy-staging, cancel-in-progress: false`: a running deploy is never cancelled. A newer pending deploy replaces an older pending one. `checks` jobs still run in parallel.
- **Shell.** `defaults.run.shell: bash` makes every `run:` step `bash --noprofile --norc -eo pipefail`. `pipefail` matters for the ECR login pipe.
- **Steps, in order:**
  1. checkout (`persist-credentials: false`);
  2. `aws-actions/configure-aws-credentials` (role above, `role-session-name: ask-my-pdf-staging-deploy`, `mask-aws-account-id: true`);
  3. ECR login (`aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"`);
  4. `TAG` and `IMAGE` written to `$GITHUB_ENV`;
  5. `aws ecr describe-images` for the tag → step output `exists`:
     - `true` when the image is found;
     - `false` on `ImageNotFoundException`;
     - any other error fails the job;
  6. only if `exists == 'false'`: `docker buildx build --platform linux/arm64 --provenance=false`, then `docker push`;
  7. `docker run --rm ... "$IMAGE" python manage.py migrate`:
     - the Neon **direct**-host secrets are in this step's `env` only;
     - `POSTGRES_PORT=5432`, `POSTGRES_SSLMODE=require`, `POSTGRES_CHANNEL_BINDING=require`;
     - dummy `SECRET_KEY` and `OPENAI_API_KEY`;
  8. `aws lambda update-function-code` (with the `--query`), then `aws lambda wait function-updated`;
  9. smoke test: `curl -s` on `GET <Function URL>/chats/api/` must return `200`. It is cheap: it only reads the database.
- **What a failure leaves behind.**
  - A failure before step 8 leaves the old image serving.
  - A failure in step 9 leaves the new image live. Rollback is by hand (see "Deploying by hand"); automatic rollback is not built.
  - Re-runs are safe: step 5 finds the tag and step 6 is skipped. Verified 2026-12-08.
- **Timings, first run:** build+push 27 s, migrate 5 s, switch 13 s, smoke test 18 s (a cold start).
- **Logs are public** (the repo is public; any logged-in GitHub user can read them).
  - GitHub masks secrets by exact match only. So the smoke test's `curl` has no `-S`: the error text would show the bare host.
  - The account ID is masked by the action.
  - Never print the Lambda configuration.
- **Records of each deploy.**
  - GitHub creates a deployment record (repository sidebar → Deployments → `staging`).
  - CloudTrail shows the `UpdateFunctionCode` call under the session name `ask-my-pdf-staging-deploy`.

#### Both jobs

- **Actions are pinned by full commit SHA**, with the release as a comment:
  - `actions/checkout` v7.0.1 (`3d3c42e…`);
  - `astral-sh/setup-uv` v10.4.0 (`1db35dd…`);
  - `aws-actions/configure-aws-credentials` v6.3.2 (`dc15517…`).

  A tag can be moved to other code; a SHA cannot (decision log, 2026-12-02). Updating is manual:
  - pick the release;
  - look up its commit with `git ls-remote --tags https://github.com/<owner>/<repo> <tag>` (if two lines are printed, the one ending in `^{}` is the commit);
  - replace the SHA and the comment.

### Tests

There is **no test suite**. `chats/tests.py` holds only Django's stub comment and a commented-out `TestCase` import, so `python manage.py test` collects zero tests. When writing the first test, note that `ALLOWED_HOSTS` defaults to `["127.0.0.1"]` only: Django's test client sends `Host: testserver` and will be rejected with `DisallowedHost` unless the test overrides the host or `ALLOWED_HOSTS`.

### Environment variables

Loaded via `django-environ` from `.env` at project root, or from the file named by the shell variable `DJANGO_ENV_FILE` (relative to the project root) **instead** — never both. A `DJANGO_ENV_FILE` that does not exist raises `ImproperlyConfigured`; without that check `read_env` would skip it silently (it logs at INFO) and the server would start without the intended database settings. `.env.*` is gitignored.

Required (no default — startup fails if missing): `SECRET_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`. `OPENAI_API_KEY` is not read by `settings.py` — the OpenAI SDK picks it up from the environment, so it is required at request time rather than at startup. `VOYAGE_API_KEY` is likewise not read by `settings.py`: the `voyageai` SDK reads it from the environment when `reranker.py` is imported (django-environ's `read_env` has put `.env` into `os.environ` by then). Without it the server starts and answers still work, just without reranking (see the fail-open note above).

Optional: `DEBUG` (default `False`), `ALLOWED_HOSTS` (default `127.0.0.1`), `CSRF_TRUSTED_ORIGINS` (default `http://127.0.0.1:9001`; only matters for an admin login reached through another origin or over HTTPS terminated in front of Django, which is the Lambda case: there it must contain `https://<Function URL host>`. The API never checks CSRF), `CORS_ALLOWED_ORIGINS` (default `[]`, comma-separated), `ELEVENLABS_API_KEY` (default `""`; read as `settings.ELEVENLABS_API_KEY` for voice input — empty means ElevenLabs is skipped, so the server starts without it), `VOYAGE_RERANK_MODEL` (read as `settings.VOYAGE_RERANK_MODEL` → `config.RERANK_MODEL`; missing or empty means `rerank-3-lite`, so local and prod can run different models), `POSTGRES_SSLMODE` (default `prefer`; Neon: `require`), `POSTGRES_CHANNEL_BINDING` (default `prefer`; Neon: `require`), `POSTGRES_CONN_MAX_AGE` (int seconds, default `0`; `60` on the staging Lambda; Django's docs advise against it under `runserver`, which opens a new thread per request), `DJANGO_LOG_LEVEL` (root log level, default `WARNING`; see "Logging"). django-environ skips `.env` lines with spaces around `=` (it prints `Invalid line: ...` and the default is used), so write `VOYAGE_RERANK_MODEL=rerank-3-lite`.

---

*Last reviewed 2026-11-05 against `main` @ `8a93507`; the reranker parts against `448cea8` plus `docs/changelogs/2026-11-05-voyage-reranker-cleanup.md`; the database settings and Neon staging against `9d37456` plus `docs/changelogs/2026-11-06-neon-staging-database.md`; logging, the `Dockerfile` and the Lambda deployment against `e516b5c` plus `docs/changelogs/2026-11-10-lambda-staging-deployment.md` (the AWS setup was observed in the console and CLI output, not read from code); static files, WhiteNoise and the admin on Lambda against `fabad81` plus `docs/changelogs/2026-11-11-admin-static-files-whitenoise.md`; the gunicorn timeout against `3592fa9` plus `docs/changelogs/2026-11-23-gunicorn-timeout-lambda-freeze.md`, and its effect on Lambda against `docs/changelogs/2026-12-01-lambda-thaw-verified.md`; CI against `50ad5b5` plus `docs/changelogs/2026-12-02-ci-workflow.md`; CD, the ECR lifecycle rule and deploying by hand against `bd9f979` plus `docs/changelogs/2026-12-08-cd-staging.md` (the role, policy, lifecycle rule and GitHub environment were read back with the AWS CLI and GitHub's public API, not from code). Each section was verified by running it when that part was built; the commands and results are in `docs/changelogs/`. Not verified against real services: the ASGI buffering claim (read from `django/http/response.py`); that OpenAI `gpt-transcribe` accepts and uses the `keywords[]` fields; the real ElevenLabs out-of-credits error body; how well the LLM removes fillers in voice mode; a real `webm`/`mp4` browser recording; a live Voyage rerank call (the reranker was exercised with a mocked client only) and whether `RERANK_THRESHOLD = 0.5` suits its scores; on Lambda, a PDF upload, the 6 MB request limit, voice transcription, and how many environments the parallel static file requests of one admin page start; in CD, any failure path (a failing migrate or smoke test, a queued second deploy, AWS or the environment refusing another branch) and a deploy that applies a migration.*
