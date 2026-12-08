# AskMyPDF

Backend for an AI-powered PDF chat application, built with Django, Django REST Framework and LangChain. Upload any PDF and instantly start a conversation with it.

This repository is the REST API. The user interface is the separate Next.js app `ask-my-pdf-frontend`.

AskMyPDF uses a RAG (Retrieval-Augmented Generation) pipeline to extract, chunk, and embed your document into a vector database, then retrieves the most relevant context to answer your questions accurately — grounded strictly in the content of your PDF.

![Python](https://img.shields.io/badge/Python-3.13-blue)
![Django](https://img.shields.io/badge/Django-6.x-green)
![LangChain](https://img.shields.io/badge/LangChain-1.x-orange)
![pgvector](https://img.shields.io/badge/pgvector-PostgreSQL-336791)

---

## Features

- Upload a PDF and process it in one step
- Chat with your PDF using natural language — answers stream in token-by-token as they are generated (Server-Sent Events)
- Resume previous chats — full conversation history preserved
- Re-upload an updated PDF to an existing chat — unchanged chunks are detected by content hash and reused, avoiding redundant embedding API calls
- Answers grounded strictly in PDF content, no hallucination
- Inline page citations — every answer cites the exact PDF pages it draws from, rendered as badges
- Markdown-formatted answers (bold, lists, code) rendered server-side to safe HTML (`content_html`)
- Query rewriting for accurate retrieval on follow-up questions
- Hosted reranking (Voyage AI) to filter and reorder chunks by true relevance
- Token budget management to handle long conversations safely
- REST API — everything is exposed under `/chats/api/` (JSON, plus a Server-Sent Events stream for answers)
- Voice mode (backend API) — speech-to-text for spoken questions (ElevenLabs, with OpenAI as fallback), document key terms as spelling hints, short spoken-style answers, and filler-word cleaning for search

---

## How it works

```
PDF Upload
  → extract text page by page              (pypdf)
  → split into overlapping chunks           (LangChain RecursiveCharacterTextSplitter)
  → compute SHA-256 hash per chunk
  → batch embed chunks                      (OpenAI text-embedding-3-small)
  → extract key terms from the first pages  (gpt-4.1-mini; hints for speech-to-text, [] on failure)
  → store chunks + vectors + hashes + key terms in DB   (pgvector)

PDF Re-upload (existing chat)
  → extract + split + hash new chunks
  → compare hashes against stored chunks
  → reuse stored embeddings for unchanged chunks (no API call)
  → embed only new/changed chunks           (OpenAI text-embedding-3-small)
  → atomically replace all chunks           (chat history preserved)
  → re-extract key terms from the new PDF

Voice Question (voice mode, optional)
  → record one audio file in the frontend
  → POST /transcribe/ → speech-to-text      (ElevenLabs scribe_v2 with key terms; OpenAI gpt-transcribe fallback)
  → the text is sent as a normal question with mode = "voice"

User Question  (mode = "text" or "voice")
  → rewrite query using chat history        (resolves pronouns; voice mode always rewrites and also removes fillers)
  → embed rewritten query
  → similarity search → top 5 chunks        (pgvector cosine distance)
  → rerank chunks by relevance              (Voyage AI reranker; original question in text mode, cleaned query in voice mode)
  → trim chat history to fit token budget   (oldest messages dropped first)
  → build prompt with context + history     (voice mode: spoken-style prompt, no Markdown)
  → generate answer with inline [Page N] citations   (gpt-4.1-mini)
  → stream answer tokens to the client      (Server-Sent Events; /messages/stream/)
  → save to chat history                    (once the answer is complete; original question, with its mode)
  → render markdown + citation badges as HTML         (parser.render_answer — content_html in the final
                                                        SSE event and in GET /messages/)
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Django, Django REST Framework |
| AI / LLM | LangChain, OpenAI (gpt-4.1-mini, text-embedding-3-small) |
| Reranker | Voyage AI rerank API (`voyageai` SDK; model set by `VOYAGE_RERANK_MODEL`, default `rerank-3-lite`) |
| Speech-to-text | ElevenLabs Scribe v2 (`elevenlabs` SDK), OpenAI gpt-transcribe as fallback (`openai` SDK) |
| Vector Store | pgvector (PostgreSQL) |
| PDF Parsing | pypdf |
| Package Manager | uv |
| App server | gunicorn (inside the container image) |
| Static files | WhiteNoise (serves the admin's CSS/JS from Django itself; no S3 or CDN) |
| Deployment | AWS Lambda container image (arm64) + AWS Lambda Web Adapter, Function URL with response streaming; Neon Postgres (staging) |

---

## Project Structure

```
ask-my-pdf/
├── config/                   # project settings
│   ├── settings.py
│   ├── urls.py
│   ├── wsgi.py               # used by runserver / gunicorn (streaming relies on WSGI)
│   └── asgi.py               # Django default; not used (see Streaming Answers)
├── chats/                    # main app
│   ├── models.py             # Chat, DocumentChunk, ChatMessage
│   ├── admin.py              # registers the three models in /admin/
│   ├── urls.py               # mounts api/ → /chats/api/
│   ├── api/                  # DRF API layer
│   │   ├── __init__.py
│   │   ├── serializers.py    # ChatSerializer, ChatMessageSerializer, ChatCreateSerializer, TranscribeSerializer, etc.
│   │   ├── views.py          # ChatListCreateAPIView, MessageListAPIView, MessageStreamAPIView, ChatReuploadAPIView, TranscribeAPIView, ChunkListAPIView
│   │   └── urls.py           # all routes under /chats/api/
│   ├── services/
│   │   ├── rag/
│   │   │   ├── __init__.py
│   │   │   ├── config.py           # model name, token limits, llm instance
│   │   │   ├── prompts.py          # query rewriter, answer generation and key-term prompts (text + voice versions)
│   │   │   ├── types.py            # Pydantic models: PageData, ChunkData, KeyTerms
│   │   │   ├── key_terms.py        # key-term extraction + cleaning (speech-to-text hints)
│   │   │   ├── query_rewriter.py   # query rewriting for retrieval (+ filler removal in voice mode)
│   │   │   ├── reranker.py         # Voyage AI reranking + filtering
│   │   │   ├── reranker(ms-marco).py  # reference only: local cross-encoder, not imported
│   │   │   ├── generate_response.py # prompt building + streaming LLM call
│   │   │   ├── pipeline.py         # orchestrates the ask_stream() flow
│   │   │   ├── parser.py           # PDF text extraction + answer/citation rendering
│   │   │   ├── embedder.py         # chunking + embedding + retrieval
│   │   │   └── ingestor.py         # atomic DB save
│   │   └── voice/
│   │       ├── __init__.py
│   │       └── transcriber.py      # transcribe(): ElevenLabs, OpenAI fallback
├── docs/
│   ├── changelogs/           # one file per working session
│   ├── decisions/
│   │   └── DECISIONS.md      # architectural decisions and rejected alternatives
│   └── plan/
│       ├── deployment/       # Neon + AWS Lambda deployment plan
│       └── voice-mood/       # voice-mode plan (overview, backend, frontend)
├── .github/workflows/ci.yml  # CI/CD: checks on every push and PR; deploys main to staging
├── Dockerfile                # AWS Lambda container image (Web Adapter + gunicorn)
├── .dockerignore             # keeps .env files and local caches out of the image
├── docker-compose.yml        # local PostgreSQL + pgvector
├── .env
└── manage.py
```

---

## Getting Started

### Prerequisites

- Python 3.13+
- Docker (for PostgreSQL with pgvector, and for building the Lambda image)
- OpenAI API key
- Voyage AI API key for reranking (without it, answers still work but chunks are not reranked)
- Optional, for voice input: an ElevenLabs API key (without it, speech-to-text uses OpenAI only)

### 1. Clone the repository

```bash
git clone https://github.com/jishnusaha/ask-my-pdf
cd ask-my-pdf
```

### 2. Start PostgreSQL with pgvector

```bash
docker compose up -d
```

`docker-compose.yml`:

```yaml
services:
  db:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_DB: ${POSTGRES_DB}
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    ports:
      - ${POSTGRES_PORT}:5432
    volumes:
      - db_data:/var/lib/postgresql/data

volumes:
  db_data:
```

### 3. Install dependencies

```bash
uv sync
```

### 4. Configure environment

`.env`:

```env
OPENAI_API_KEY=sk-...
VOYAGE_API_KEY=...
SECRET_KEY=+dg...
DEBUG=False
POSTGRES_DB=app
POSTGRES_USER=postgres
POSTGRES_PASSWORD=postgres
POSTGRES_HOST=localhost
POSTGRES_PORT=9002
ALLOWED_HOSTS=127.0.0.1
CSRF_TRUSTED_ORIGINS=http://127.0.0.1:9001
CORS_ALLOWED_ORIGINS=http://localhost:3000
# optional — voice input (speech-to-text); leave empty to skip ElevenLabs
ELEVENLABS_API_KEY=
VOYAGE_RERANK_MODEL=rerank-3-lite
```

### 5. Run migrations

```bash
python manage.py migrate
```

### 6. Start the server

```bash
python manage.py runserver 9001
```

Pass the port explicitly: plain `runserver` binds port 8000, but the frontend expects the API at `http://127.0.0.1:9001`.

### Optional: run against the Neon staging database

Staging is a separate [Neon](https://neon.com) project (Postgres 16). Its settings live in `.env.staging`, which is gitignored like `.env`. Create it by copying `.env` and replacing the database lines with the values from Neon's **pooled** connection string (the host contains `-pooler`):

```env
POSTGRES_DB=neondb
POSTGRES_USER=<user>
POSTGRES_PASSWORD=<password>
POSTGRES_HOST=<host with -pooler>
POSTGRES_PORT=5432
POSTGRES_SSLMODE=require
POSTGRES_CHANNEL_BINDING=require
```

`DJANGO_ENV_FILE=.env.staging` makes any command use that file instead of `.env`:

```bash
# migrations: through the direct host (the same host without -pooler)
POSTGRES_HOST=<host without -pooler> DJANGO_ENV_FILE=.env.staging python manage.py migrate

# check the result, then run the server, through the pooled host
DJANGO_ENV_FILE=.env.staging python manage.py showmigrations
DJANGO_ENV_FILE=.env.staging python manage.py runserver 9001
```

A `POSTGRES_HOST=...` in front of a command overrides the file for that command, because values already set in the shell are never replaced by the file. On a new Neon database, run `ALTER DATABASE neondb SET timezone TO 'UTC';` once in Neon's SQL editor: its default is `GMT`, and Django would otherwise send `SET TIME ZONE` on every connection through the pooler.

The API is at `http://127.0.0.1:9001/chats/api/` (`ALLOWED_HOSTS` defaults to `127.0.0.1` only, so `localhost` is rejected unless you add it). For the UI, run the frontend with `NEXT_PUBLIC_API_URL=http://127.0.0.1:9001` and add its origin to `CORS_ALLOWED_ORIGINS`. The Django admin is at `/admin/` and needs a staff user (`python manage.py createsuperuser`).

---

## CI/CD (GitHub Actions)

`.github/workflows/ci.yml` runs on every pull request and on every push to `main`. A push that only changes Markdown files (`**.md`) or `docs/` starts no run.

### CI: the `checks` job

A fresh Ubuntu machine with an empty Postgres + pgvector database (`pgvector/pgvector:pg16`) runs these commands, in this order, and stops at the first failure:

```bash
uv sync --locked                                         # exact versions from uv.lock
uv run ruff check .                                      # lint
uv run ruff format --check .                             # formatting
uv run python manage.py makemigrations --check --dry-run # a model change without its migration
uv run python manage.py migrate                          # every migration, on an empty database
uv run python manage.py test                             # no tests yet: passes with "NO TESTS RAN"
```

Run the same commands locally before pushing to catch failures early. `migrate` needs the Docker database running.

- **No real secrets.** CI sets dummy values for `SECRET_KEY`, the `POSTGRES_*` settings (pointing at its own throwaway database) and `OPENAI_API_KEY`. The OpenAI key is fake: Django only needs one to exist, because its startup checks import the views, which create the OpenAI clients. Nothing in CI calls a paid API.
- **Same versions as the Lambda image:** uv `0.9.15` and Python `3.13`, as in the `Dockerfile`. When you change one, change the other.
- **Actions are pinned by commit hash**, e.g. `actions/checkout@3d3c42e… # v7.0.1`. Tags like `v7` can be moved to different code, and a commit hash cannot. To update an action, find the release's commit with `git ls-remote --tags https://github.com/actions/checkout <tag>` and replace both the hash and the comment.
- Results are in the repository's **Actions** tab. Click a run, then a job, to see every step's output.

### CD: the `deploy-staging` job

After `checks` passes on a push to `main` (never on a pull request), a second job deploys to the staging Lambda. It runs on an ARM machine (`ubuntu-24.04-arm`), so the `arm64` image builds natively:

1. **Logs in to AWS without stored keys.** GitHub gives the job a short-lived signed token (OIDC). AWS exchanges it for temporary credentials of the IAM role `ask-my-pdf-staging-github-deploy`.
2. **Logs Docker in to ECR.**
3. **Builds and pushes the image**, tagged with the commit's first 7 characters. If that tag is already in ECR (a re-run), the build is skipped and the existing image is used.
4. **Runs `python manage.py migrate` inside the new image** against the Neon staging database's direct host. If it fails, the job stops and the old code keeps running.
5. **Switches the Lambda to the new image** (`update-function-code`, then `wait function-updated`).
6. **Smoke test:** `GET /chats/api/` must return 200. It only reads the database, so it costs no API credit.

What keeps it locked down:
- **Three checks before the job gets AWS access:**
  - the job's `if:` (push to `main` only);
  - the GitHub environment `staging` (only the `main` branch may use it);
  - the role's trust policy (it accepts only tokens from this repository's `staging` environment).
- **What the role may do:** push and pull the `ask-my-pdf` image and update the code of `ask-my-pdf-staging`. It cannot change the Lambda's settings, which stay in the Lambda console. It can read them, environment variables included, because waiting for the update needs `GetFunctionConfiguration`.
- **Secrets on GitHub** (environment `staging`): the AWS account ID, the Neon direct host, database name, user and password, and the Function URL. The app's own secrets (secret key, API keys, pooled database credentials) live only in the Lambda's environment variables.
- **One deploy at a time** (`concurrency`). A running deploy is never cancelled.
- **The logs are public** (public repository). Secrets are masked, and no step prints the Lambda's configuration.

Every deploy appears under **Deployments → staging** on the repository page. If a deploy turns out bad, roll back by hand (see [Deploy by hand (rollback)](#deploy-by-hand-rollback)). Automatic rollback is on the plans list.

**Rule for migrations:** `migrate` runs while the old code is still live, so every migration must work with the code deployed before it. Add columns with `db_default=` or `null=True`, and remove or rename columns in two deploys. See section 8 of `docs/plan/deployment/neon-database-plan.md`.

---

## Deployment (AWS Lambda)

Staging runs on AWS Lambda as a container image and uses the Neon staging database. Every push to `main` that passes CI is deployed to it automatically (see [CI/CD](#cicd-github-actions) above). Production (its own Neon project and Lambda) is not set up yet; see `docs/plan/deployment/neon-database-plan.md`.

```
Browser / frontend
  → Lambda Function URL            (public HTTPS URL, auth NONE, invoke mode RESPONSE_STREAM)
  → AWS Lambda Web Adapter         (Lambda extension: turns the event into an HTTP request)
  → gunicorn on port 8080          (1 sync worker)
  → Django                         (same code as local)
  → Neon Postgres, pooled host     (TLS required)
```

### The image

- `Dockerfile` builds on `python:3.13-slim` and copies the Web Adapter into `/opt/extensions/`. `AWS_LWA_INVOKE_MODE=response_stream` makes the adapter stream responses, so the answer streaming works through Lambda.
- Dependencies are installed with `uv sync --locked --no-dev` into `/app/.venv`. `uv` itself and its download cache are only mounted during that step, so they are not part of the image.
- `python manage.py collectstatic` runs during the build and copies the static files (admin CSS/JS) into `/app/staticfiles`. WhiteNoise serves them from there, because Django serves no static files with `DEBUG=False`. The settings need a secret key and database values to load, so the build passes dummy values to that one command only; `collectstatic` never uses them.
- gunicorn runs with `--no-control-socket`, because Lambda's filesystem is read-only except `/tmp`.
- gunicorn also runs with `--timeout 0`, which turns off its worker timeout. Lambda freezes the environment between requests, so the worker cannot send its heartbeat. With a timeout, the next request after a few idle minutes found the worker "timed out": gunicorn killed it and started a new one, which cost about 5 s. Lambda's own function timeout (120 s) still stops requests that hang.
- `.dockerignore` keeps `.env` and `.env.*` out of the image. On Lambda, every setting comes from the function's environment variables. It also keeps out a local `staticfiles/`, so the image only has the files the build collected.

### Build and test locally

The image targets Linux on ARM (`arm64`), the architecture the Lambda uses:

```bash
docker buildx build --platform linux/arm64 --provenance=false -t ask-my-pdf:local .
docker run --rm -p 9001:8080 --env-file .env.staging ask-my-pdf:local
curl -i http://127.0.0.1:9001/chats/api/
curl -I http://127.0.0.1:9001/static/admin/css/base.css   # 200, Content-Type: text/css
```

`--provenance=false` is required: Lambda rejects the extra attestation manifest that `buildx` adds by default.

### Deploy by hand (rollback)

CD normally does this. By hand you need it for a rollback, or when CD cannot run.

The image goes to a private ECR repository, `ask-my-pdf`. Tags are immutable, and the tag is the git commit (`git rev-parse --short HEAD`), so every new image needs a new commit. A lifecycle rule keeps the 10 newest images.

Commit first: the tag comes from `HEAD`, so an image built from uncommitted changes would carry the previous commit's tag. Don't push an image by hand for a commit that CD will deploy: CD finds the tag, skips its own build, and deploys your laptop's image, untracked files included.

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGISTRY=$ACCOUNT.dkr.ecr.us-east-1.amazonaws.com
TAG=$(git rev-parse --short HEAD)
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
docker buildx build --platform linux/arm64 --provenance=false -t "$REGISTRY/ask-my-pdf:$TAG" .
docker push "$REGISTRY/ask-my-pdf:$TAG"
aws lambda update-function-code --function-name ask-my-pdf-staging \
  --image-uri "$REGISTRY/ask-my-pdf:$TAG" --region us-east-1 \
  --query '{Status:LastUpdateStatus,CodeSha256:CodeSha256}'
aws lambda wait function-updated --function-name ask-my-pdf-staging --region us-east-1
```

- **Keep the `--query` on `update-function-code`.** Without it the command prints the whole function configuration, including every environment variable in plain text (secret key, database password, API keys).
- `CodeSha256` in its output is the image digest that `docker push` printed (`digest: sha256:...`), without the `sha256:` prefix (checked 2026-12-08). `wait function-updated` returns when the new image is live.
- The lifecycle rule counts images, not deployments: after 10 newer pushes, an image is deleted even if the Lambda still runs it.

Rollback: run the same `update-function-code` with the previous tag, as long as it is still in ECR. To find the previous good image, look under **Deployments → staging** on GitHub for the newest entry with an earlier commit than the bad one (a re-run adds a second entry for the same commit). A manual deploy is not recorded there, and the next push to `main` deploys over it.

The Lambda console can deploy too: **Image → Deploy new image → Browse images**, pick the tag, keep the architecture `arm64`. The console stores the image by digest instead of by tag. To see which commit is live:

```bash
aws lambda get-function --function-name ask-my-pdf-staging --region us-east-1 --query Code.ResolvedImageUri
aws ecr describe-images --repository-name ask-my-pdf --region us-east-1 --query 'imageDetails[].[imageTags[0],imageDigest]' --output text
```

Keep the `--query` on `get-function` too: its full output includes the environment variables.

### Lambda settings (staging)

| Setting | Value |
|---|---|
| Function | `ask-my-pdf-staging`, `us-east-1`, `arm64` |
| Memory / timeout | 1024 MB / 120 s |
| Function URL | auth `NONE`, invoke mode `RESPONSE_STREAM`, no CORS (Django's `django-cors-headers` handles it) |
| Execution role | basic: writes CloudWatch Logs only |
| Logs | CloudWatch log group `/aws/lambda/ask-my-pdf-staging` |

Environment variables are the same as in [Environment Variables](#environment-variables), with these values:
- `ALLOWED_HOSTS` = the Function URL host;
- `CSRF_TRUSTED_ORIGINS` = `https://` + the Function URL host (needed for the admin login, see below);
- `CORS_ALLOWED_ORIGINS` = the frontend's origin;
- `POSTGRES_HOST` = Neon's **pooled** host;
- `POSTGRES_SSLMODE` and `POSTGRES_CHANNEL_BINDING` = `require`;
- `POSTGRES_CONN_MAX_AGE=60`;
- `DEBUG=False`;
- `DJANGO_LOG_LEVEL=INFO`.

The Lambda does not run migrations. CD runs them before each deploy, inside the new image, through Neon's direct host. To run them by hand, use your machine, as in the staging section above.

### What to expect

- **Cold start.** A request that finds no running environment waits for one to start. Measured on staging: about 6.5–7 s in total, of which about 4.9 s is Python and Django loading (Lambda's `Init Duration`). Requests to an environment that is already running ("warm") took about 0.9 s for `GET /chats/api/`. The init time is billed.
- Each cold start logs `WARNING django.request: Not Found: /`. That is the Web Adapter checking that the app is up: any answer, a 404 included, means "ready".
- `Handling signal: term` followed by `Worker exiting` in the logs is Lambda shutting down an idle or outdated environment. That is normal.
- **The staging URL is public and unauthenticated**, like the API itself, and has no concurrency cap: anyone with the URL can spend OpenAI, Voyage AI and ElevenLabs credit. Keep the URL private, and set spending limits on those accounts.
- Lambda limits a request body to 6 MB, so PDFs larger than that cannot be uploaded through the Function URL (not tested yet).
- **Admin.** `/admin/` works on the Function URL, styled.
  - Create the staff user from your machine: `DJANGO_ENV_FILE=.env.staging python manage.py createsuperuser`. Users are rows in the Neon database, which the Lambda shares.
  - The login needs `CSRF_TRUSTED_ORIGINS` to contain the `https://` Function URL. The browser sends an `https://` origin, but Django sees the request as plain HTTP from the Web Adapter.
  - Each CSS/JS file is a separate Lambda request. On the first page load after a quiet period, these parallel requests can start extra environments, so that load can be slow.

---

## Data Models

```
Chat
  ├── title
  ├── key_terms        ← list of terms from the PDF, speech-to-text hints ([] for chats created before voice mode)
  └── created_at

DocumentChunk
  ├── chat (FK)
  ├── content          ← raw text, source of truth
  ├── page_number
  ├── chunk_index
  ├── content_hash     ← SHA-256 of content, used for re-upload deduplication
  └── embedding        ← 1536-dim vector (pgvector)

ChatMessage
  ├── chat (FK)
  ├── role             ← "user" or "assistant"
  ├── mode             ← "text" or "voice": whether voice mode was on for the turn (set on both rows)
  ├── content
  └── created_at
```

---

## RAG Pipeline

The pipeline is organized as a clean package under `chats/services/rag/`, each file with a single responsibility:

| File | Responsibility |
|---|---|
| `config.py` | Model name, token limits, rerank model / threshold / fallback count, shared LLM instance |
| `prompts.py` | `ChatPromptTemplate`s for query rewriting and answer generation (each with a text and a voice version, built from shared pieces) and for key-term extraction |
| `types.py` | Pydantic models `PageData`, `ChunkData`, `KeyTerms` |
| `key_terms.py` | Extracts up to 40 key terms per PDF and cleans them so both speech-to-text providers accept them |
| `query_rewriter.py` | Rewrites follow-up questions into standalone retrieval queries; in voice mode also removes filler words |
| `reranker.py` | Voyage AI scoring, reordering, and filtering of retrieved chunks; falls back to vector order if the API call fails |
| `reranker(ms-marco).py` | Reference code only: a local cross-encoder reranker. Not imported; its `sentence-transformers` dependency is not installed |
| `embedder.py` | Chunks (with SHA-256 hashing), embeds (skips pre-populated embeddings), and retrieves document chunks via pgvector |
| `generate_response.py` | Builds prompt with token-aware history trimming, streams the LLM answer (`generate_response_stream`) |
| `ingestor.py` | `ingest_chunks` atomically creates a new Chat + chunks; `reingest_chunks` replaces chunks on an existing Chat with embedding reuse |
| `parser.py` | Extracts text from PDF page by page (pypdf); renders answers (markdown + `[Page N]` citations) into safe HTML (`content_html`) |
| `pipeline.py` | Orchestrates `ask_stream()`: rewrite → retrieve → rerank → stream the answer piece by piece → save once complete (both rows with the turn's `mode`) |

### Query Rewriting

Follow-up questions like *"what did it say about the deadline?"* are rewritten into standalone queries like *"What are the project deadlines mentioned in the document?"* before retrieval. This resolves pronoun references and dramatically improves vector search accuracy. The rewritten query is used only for search — the original question is what the answer model sees and what is saved in the conversation.

In text mode the first question of a chat is not rewritten (there is no history to resolve). In voice mode the rewrite always runs, also for the first question, and also removes filler words, repeats and false starts: *"um so what about the, uh, the second method"* is searched as *"What is the second method compared in the paper?"*, while the spoken version is shown and saved.

### Reranking

After retrieval, the question and the retrieved chunks are sent to Voyage AI's hosted reranker (model from `VOYAGE_RERANK_MODEL`, default `rerank-3-lite`), which scores each `(query, chunk)` pair together — unlike the bi-encoder embedder which encodes them separately. This produces more accurate relevance scores. Chunks with a `relevance_score` below `RERANK_THRESHOLD = 0.5` are filtered out entirely. If all chunks are filtered, the top-ranked chunk is kept as a fallback. In text mode the chunks are scored against the original question; in voice mode against the filler-free rewritten query, since fillers add noise to the scores.

If the Voyage call fails for any reason (missing or wrong `VOYAGE_API_KEY`, timeout, 5xx, rate limit), the error is logged and the question is answered with the first `RERANK_FALLBACK_K = 5` chunks in vector order. The question still gets an answer. The client uses a 10 s timeout and 2 attempts in total (one retry, only on rate limit / 503 / timeout), so a hanging Voyage API delays the first answer token by roughly 20 s before the fallback kicks in; the timeout applies to connecting and to each wait for data separately, so it is not a hard cap. The threshold is a starting point. The scores are logged at `DEBUG` level (`rerank scores: [...]`) for tuning. They are printed only with `DJANGO_LOG_LEVEL=DEBUG`, which also prints the DEBUG output of every library (`httpx`, `openai`, …). By default (`WARNING`) only warnings and errors are printed; the rerank-failure traceback is one of them.

Every question (or its rewritten form) and the text of its retrieved chunks are sent to Voyage AI, a third party — mention this in the privacy policy alongside OpenAI.

### Token Budget Guard

Before calling the LLM, the pipeline counts the tokens of the system prompt (which contains the retrieved context) and the current question, and gives chat history whatever is left of a fixed budget: `TOKEN_LIMIT` (128,000) minus `TOKEN_BUFFER` (2,000, reserved for the answer — it is also the answer's `max_tokens`). If the history does not fit, the oldest messages are dropped first. Retrieved chunks are never dropped, since they are the primary source of truth.

### Streaming Answers

A client asks with `POST /chats/api/<pk>/messages/stream/` with `{"question": "...", "mode": "text"}` (`mode` is optional, default `"text"`; `"voice"` selects the spoken-style answer prompt and filler cleaning). It returns a `text/event-stream` response instead of one JSON body. Rewrite, retrieval and reranking run first; then each fragment the LLM produces is sent immediately as a Server-Sent Event:

```
event: token
data: {"delta": "Revenue grew"}

event: done
data: [{...user message...}, {...assistant message, with content_html...}]
```

- **`token`** events carry raw text, to be shown as plain text while it arrives.
- **`done`** carries the two saved messages (same shape as `GET /messages/` results: `id`, `role`, `mode`, `content`, `content_html`, `created_at`); a client swaps the raw text for the server-rendered `content_html`, so citation badges look identical to saved history.
- **`error`** replaces `done` if generation fails, with a generic message.
- Messages are saved only once the answer is complete. If the client disconnects mid-answer, nothing is saved.
- Invalid questions or an invalid `mode` (400) and unknown chats (404) are rejected as normal JSON errors before the stream starts.
- Read it with `fetch()` + `response.body.getReader()` rather than `EventSource`, because `EventSource` cannot send a POST body.

Streaming is the only way to ask a question. `/chats/api/<pk>/messages/` only lists messages (`GET`); a `POST` there returns 405.

**Deployment note:** the streaming view is synchronous and relies on a WSGI server, and each question holds a worker for the duration of the answer. On a normal server, use a threaded server such as `gunicorn config.wsgi --worker-class gthread --threads 8`. On AWS Lambda the image runs a single sync gunicorn worker: Lambda gives each environment one request at a time and handles more requests by starting more environments. Under an ASGI server (uvicorn/daphne), Django would buffer the whole answer before sending it, silently disabling streaming.

### Source Citations

Each retrieved chunk is injected into the prompt with a `[Page N]` marker, and the answer-generation prompt instructs the model to cite the source page inline (e.g. `Revenue grew 12% [Page 4].`) after any statement drawn from the context — only for pages that actually appear in the retrieved chunks, and never on a "not found" answer. The raw answer (markdown + `[Page N]`) is saved as-is in `ChatMessage.content`, then `parser.render_answer()` converts it to safe, escaped HTML, rendering the markdown and turning each `[Page N]` into a citation badge (`<span class="citation">`). That HTML is the `content_html` field of assistant messages in API responses (`GET /messages/` and the `done` event); the frontend styles the badges.

### Voice Mode (backend)

Voice is a layer around the same RAG pipeline, not a second pipeline. The backend provides three pieces; the recording, playback and turn handling live in the Next.js frontend.

- **`mode` on every turn.** The ask request takes `"mode": "voice"`. It is stored on both messages of the turn and returned by the API. It means "voice mode was on", not "the question was spoken" — in voice mode the user can still type. Voice mode uses a spoken-style answer prompt (a few short plain sentences, no Markdown, same `[Page N]` citation rules) and the filler-cleaning rewrite described above.
- **Key terms.** At upload and re-upload, one extra LLM call picks up to 40 terms from the first pages (names, technical words, acronyms) and stores them on the chat. They are passed to speech-to-text as spelling hints. If extraction fails, the upload still succeeds with an empty list; chats created before this feature have none.
- **`POST /chats/api/<pk>/transcribe/`.** Multipart, one file field `audio` (`webm`, `mp4`, `m4a` or `wav`, max 5 MB). Returns `{"text": "..."}` (`""` when nothing was said). The audio is never stored.
  - Provider order: **ElevenLabs Scribe v2** first, **OpenAI `gpt-transcribe`** as fallback. ElevenLabs is skipped when `ELEVENLABS_API_KEY` is empty, and for 6 hours after it reports no credits left.
  - Neither SDK retries (each retry is billed and keeps the user waiting); the fallback is the recovery path.
  - If both providers fail: `503 {"detail": "Voice input is unavailable right now, please type your question."}`.

**Before deploying voice input:**
- The ElevenLabs free plan is for **non-commercial use only** and asks for an attribution line in the app.
- Users' recordings are sent to ElevenLabs and, on fallback, to OpenAI — mention this in the privacy policy.
- The endpoint is unauthenticated with no rate limit, like the rest of the API: set a spending limit on the OpenAI account.
- Behind nginx, raise `client_max_body_size` (default 1 MB) to at least 5 MB, or uploads fail with 413.

---

## Environment Variables

| Variable | Description |
|---|---|
| `OPENAI_API_KEY` | Your OpenAI API key (read by the OpenAI SDKs, not by `settings.py`) |
| `VOYAGE_API_KEY` | Voyage AI key for reranking (read by the `voyageai` SDK when the server starts, not by `settings.py`). If it is missing, the server still starts, every rerank call fails and is logged, and answers use vector order |
| `SECRET_KEY` | Django secret key (required) |
| `DEBUG` | Optional, default `False` |
| `POSTGRES_DB` | PostgreSQL database name |
| `POSTGRES_USER` | PostgreSQL username |
| `POSTGRES_PASSWORD` | PostgreSQL password |
| `POSTGRES_HOST` | PostgreSQL host (e.g. `localhost`) |
| `POSTGRES_PORT` | Host port for PostgreSQL (e.g. `9002`; Docker maps it to the container's `5432`) |
| `POSTGRES_SSLMODE` | Optional, default `prefer` (TLS if the server offers it, otherwise unencrypted). Set `require` for Neon, which then refuses any connection without TLS |
| `POSTGRES_CHANNEL_BINDING` | Optional, default `prefer`. `require` ties the password check to the TLS connection (staging on Neon uses it); it only works together with TLS |
| `POSTGRES_CONN_MAX_AGE` | Optional, default `0` (a new database connection per request). Seconds to keep a connection for reuse; `60` on Lambda only |
| `DJANGO_LOG_LEVEL` | Optional, default `WARNING`. Log level for the app and third-party libraries (`INFO` also shows which speech-to-text provider answered; `DEBUG` shows rerank scores and is noisy). Django's own `django` logger is always `INFO`, so request errors and their tracebacks are printed even with `DEBUG=False` |
| `DJANGO_ENV_FILE` | Set in the shell, not in a file. Env file to read **instead of** `.env` (e.g. `.env.staging`); nothing is merged. A file that does not exist stops startup |
| `ALLOWED_HOSTS` | Comma-separated list of allowed hosts (e.g. `localhost,127.0.0.1`) |
| `CSRF_TRUSTED_ORIGINS` | Optional, default `http://127.0.0.1:9001`. Only used by the admin login when it is reached through a different origin or through HTTPS that ends before Django (as on Lambda, where it must contain the `https://` Function URL); the API does not check CSRF |
| `CORS_ALLOWED_ORIGINS` | Optional, comma-separated origins allowed to call the API from a browser (e.g. the Next.js frontend at `http://localhost:3000`); default none |
| `ELEVENLABS_API_KEY` | Optional. ElevenLabs key for voice input; empty means speech-to-text goes straight to OpenAI |
| `VOYAGE_RERANK_MODEL` | Optional. Voyage reranker model, e.g. `rerank-3-lite` or `rerank-3`; missing or empty means `rerank-3-lite`. Lets local and prod use different models |


---

#  Application Flow

```mermaid
flowchart TD
Start --> |Create New Chat| B[Submit PDF File]
B --> C[Extract PDF Text]
C --> D[Create Chunks + Compute Hashes]
D --> E[Embed All Chunks]
E --> KT[Extract Key Terms]
KT --> F[Save To DB]
F --> A1[User Ask Question]

Start --> |Resume Previous Chat| A1

Start --> |Re-upload PDF| R1[Submit Updated PDF]
R1 --> R26[Extract PDF Text]
R26 --> R2[Create Chunks + Compute Hashes]
R2 --> R3[Match existing embedding by hash]
R3 --> |Hash found with embedding| R4[Reuse Stored Embedding]
R3 --> |Hash not found| R5[Embed Chunk]
R4 & R5 --> R6[Atomically Replace Chunks]
R6 --> R7[Re-extract Key Terms]
R7 --> A1

A1 --> |Voice mode: spoken question| V1[Record Audio]
V1 --> V2[Transcribe - ElevenLabs, OpenAI fallback]
V2 --> |mode = voice| B1

A1 --> B1[Rewrite Query - voice mode also removes fillers]
B1 --> C1[Embed Rewritten Query]
C1 --> D1[Vector Search]
D1 --> E1[Retrieve Top-K Chunks]
E1 --> F1[Rerank Chunks]
F1 --> |Token Budget| G1[Trim Chat History]
G1 --> H1[Build Prompt]
H1 --> |LLM Call|I1[Generate Answer]
I1 --> |Stream tokens - SSE| S1[Show Answer As It Is Generated]
S1 --> J1[Save Messages]
J1 --> K1[Send Saved Messages - SSE done event]

```

---


## API Endpoints

All endpoints are under `/chats/api/`. The API is unauthenticated (no auth, no CSRF check, no rate limit).

| Method | URL | Description |
|---|---|---|
| `GET` | `/chats/api/` | List all chats |
| `POST` | `/chats/api/` | Upload a PDF and create a new chat |
| `GET` | `/chats/api/<pk>/messages/` | List all messages for a chat |
| `POST` | `/chats/api/<pk>/messages/stream/` | Send a question (`question`, optional `mode`: `"text"` or `"voice"`) — streams the answer as Server-Sent Events (`token` …, then `done` with `[user, assistant]`, or `error`). The only way to ask. |
| `POST` | `/chats/api/<pk>/reupload/` | Replace the PDF for an existing chat |
| `GET` | `/chats/api/<pk>/chunks/` | List stored chunks (paginated, `limit`/`offset`) |
| `POST` | `/chats/api/<pk>/transcribe/` | Speech-to-text for one recorded question (multipart `audio`); returns `{"text": "..."}`, or 503 if every provider fails |

All three `GET` list endpoints are paginated (`limit`/`offset`, 20 per page by default). Every message includes `mode`.

---

## Future Improvement Plans

- [x] Source citation with page numbers
- [x] Re-upload updated PDF with content-hash deduplication
- [x] REST API for every operation
- [x] Streaming responses (Server-Sent Events)
- [x] Voice mode (speech-to-text with fallback, key-term hints, spoken-style answers)
- [x] AWS Lambda deployment (staging)
- [x] CI (GitHub Actions: lint, format, migration checks, tests)
- [x] CD to staging (GitHub Actions: build, migrate, deploy, smoke test)
- [ ] Production environment (its own Neon project, Lambda, and a deploy approval step)
- [ ] Automatic rollback in CD: if the smoke test fails after a deploy, switch the Lambda back to the image that was live before it
- [ ] Multi-PDF support per chat
- [ ] User authentication
- [ ] Export chat history