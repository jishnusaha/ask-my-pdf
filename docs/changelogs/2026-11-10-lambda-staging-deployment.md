# 2026-11-10 — Manual AWS Lambda deployment of staging (container image, Web Adapter, Function URL)

Plan: `docs/plan/deployment/neon-database-plan.md`. Session ran 2026-11-06 to 2026-11-10
on `main`, starting at `86f4d8b`. The user did every step themselves (files, commands and
console) to learn the flow before automating it. The code commits are the user's own.

## What changed

**Code and config (commits `187356c` … `e516b5c`)**
- `pyproject.toml` / `uv.lock`: `gunicorn>=26.2.0` (locked 26.2.0). Commit `187356c`.
- `config/settings.py`: new `LOGGING` (`5107b0c`):
  - one `StreamHandler` (stderr), format `%(levelname)s %(name)s: %(message)s`;
  - the `django` logger at `INFO` with `propagate: False`;
  - root level from the new optional env variable `DJANGO_LOG_LEVEL` (default `WARNING`).
- `.dockerignore` (new, `1988a84`): `.env`, `.env.*`, `.venv`, `__pycache__`/`*.pyc`,
  `.ruff_cache`, `.git`, `.vscode`, `.claude`, `docs`, `media`.
- `docs/plan/deployment/neon-database-plan.md` committed (`e30cda5`).
- `Dockerfile` (new, `e516b5c`):
  - base `python:3.13-slim`;
  - AWS Lambda Web Adapter 1.1.0 at `/opt/extensions/lambda-adapter`;
  - `AWS_LWA_INVOKE_MODE=response_stream`;
  - `uv sync --locked --no-dev --no-install-project`, with `uv` 0.9.15 and its cache
    mounted for that step only;
  - `CMD gunicorn config.wsgi --bind 0.0.0.0:8080 --workers 1 --timeout 120 --no-control-socket`.

**Docs (this entry's commit)**
- `CLAUDE.md`:
  - new "Deployment (AWS Lambda, staging only)" section;
  - a "Logging" bullet;
  - Docker build/run commands;
  - `DJANGO_LOG_LEVEL` in the env variable list;
  - fixed three statements that were no longer true: "there is no `LOGGING` setting"
    (twice) and "`gunicorn` is not in `pyproject.toml`";
  - the footer.
- `README.md`:
  - new "Deployment (AWS Lambda)" section;
  - Tech Stack rows;
  - Project Structure (`Dockerfile`, `.dockerignore`, `docs/plan/deployment/`);
  - the reranking logging sentence and the streaming deployment note corrected;
  - `DJANGO_LOG_LEVEL` row;
  - roadmap items.
- `docs/decisions/DECISIONS.md`: Lambda packaging entry.

**Outside the repo (AWS, done by the user in the console and CLI)**
- An IAM user for the CLI, and a monthly AWS budget of $1.
- ECR private repo `ask-my-pdf` (`us-east-1`):
  - tag immutability on;
  - lifecycle rule keeping the 2 newest images;
  - image tagged with the git short SHA.
- Lambda `ask-my-pdf-staging`:
  - container image, `arm64`, 1024 MB, timeout 120 s, no VPC;
  - the execution role created by Lambda (CloudWatch Logs only). Lambda also added a
    repository policy on the ECR repo for `lambda.amazonaws.com`.
- Function URL: auth `NONE`, invoke mode `RESPONSE_STREAM`, no CORS on the URL.
- Environment variables entered in the console. Names only, and values described
  without secrets in `CLAUDE.md` "Deployment".
  - Three `LANGCHAIN_*` keys were removed (LangSmith tracing would send prompts and PDF
    text to a third party).
  - `POSTGRES_CONN_MAX_AGE=60` and `DJANGO_LOG_LEVEL=INFO` were added.
  - `CORS_ALLOWED_ORIGINS=http://localhost:3000` for the local frontend.

## Why

Learn the deployment flow by hand, from writing the `Dockerfile` to a working Lambda,
before automating it in CI/CD (plan D4/D5). Staging first; production gets its own
Neon project and Lambda later.

## How

- **Container image, not a zip.** The dependency tree is too large for a zip package.
  The Web Adapter lets the unchanged Django/WSGI app run behind Lambda.
- **Function URL, not API Gateway.** It is free, and it supports response streaming.
  The HTTP API buffers responses. The REST API can stream, but it costs per request and
  adds nothing this app needs today.
- **CORS in Django only.** `django-cors-headers` already exists and works locally too.
  Configuring CORS on the Function URL as well would send duplicate headers.
- **gunicorn: one sync worker.** Lambda gives each environment one request at a time.
  `--no-control-socket` because gunicorn 25.1+ creates `$HOME/.gunicorn/gunicorn.ctl`
  by default, and Lambda's filesystem is read-only except `/tmp`. The local run showed
  "Control socket listening at /root/.gunicorn/gunicorn.ctl" until the flag was added.
- **Image size.** The first build was 1.08 GB, because the `uv` binary (44 MB) and its
  cache (271 MB) were in the image. Mounting them with `RUN --mount` brought it to
  666 MB unpacked (ECR shows 132.77 MB compressed).
- **`--provenance=false`**: Lambda does not accept the attestation manifest that `buildx`
  adds by default.
- **Logging.** With `DEBUG=False`, Django's default config prints nothing for request
  errors; it mails `ADMINS`, which is unset. A 500 on Lambda would have left no
  traceback in CloudWatch.
- **Rejected for now:** keeping docs and build files out of the image via `.dockerignore`
  (a few KB, the user's call), and a reserved-concurrency cap (until authentication
  exists, the user's call).

## Affected modules and behaviors

- Local runs: `LOGGING` now prints `django.request` warnings and errors, with tracebacks,
  to the console. `DJANGO_LOG_LEVEL` is optional, so existing `.env` files keep working.
- No change to the API, models, migrations or the RAG pipeline.
- Staging traffic now reaches Neon staging from Lambda, as well as from the laptop.

## Intended outcome

The staging API is reachable through the Function URL, with streaming intact. Signal:
`GET /chats/api/` returns 200 from Neon staging, and the local frontend pointed at the
URL shows answers token by token. Both held on 2026-11-10.

## Verification

- Local image: `docker run --rm -p 9001:8080 --env-file .env.staging ask-my-pdf:local`
  started gunicorn 26.2.0 (sync worker, no control socket line). `curl` returned
  `HTTP/1.1 200 OK`, `Server: gunicorn`, with data from Neon staging. Also checked
  `uv: not in image` and `cache: not in image` with `docker run … sh -c 'which uv …'`.
- Lambda, first requests: three `500`s (45.5 s, 1.04 s, 0.93 s). CloudWatch showed
  `psycopg.OperationalError … password authentication failed`: a copy-paste error in
  the `POSTGRES_USER`/`POSTGRES_PASSWORD` console values. After the user fixed them,
  `GET /chats/api/` returned 200 with the staging chat list.
- Cold vs warm (`curl -w %{time_total}`, `GET /chats/api/`):
  - cold 6.50 / 6.94 / 7.33 s;
  - warm 0.86 / 0.92 / 0.93 s;
  - one cold REPORT line: `Duration 656.44 ms`, `Billed Duration 5539 ms`,
    `Max Memory Used 286 MB`, `Init Duration 4881.61 ms`.
- Streaming: the local frontend (`NEXT_PUBLIC_API_URL` = Function URL, page at
  `http://localhost:3000`) showed the answer arriving token by token, and the chat list
  loaded. That also confirms CORS works (user's report).
- Logging levels (2026-11-10, settings loaded with dummy values and an empty env file,
  no `.env` read):
  - `DJANGO_LOG_LEVEL` unset: `chats.*` and `httpx` at WARNING;
  - `INFO` / `DEBUG`: both follow the variable;
  - `django.request`: INFO in all three cases.
- Docs: every changed statement in `CLAUDE.md` and `README.md` was checked against
  `config/settings.py`, `Dockerfile`, `.dockerignore`, `pyproject.toml` and `uv.lock`
  at `e516b5c`.
- `uv run ruff check .`: 1 error, the known `F401` in `chats/tests.py` (unchanged).

**Not verified:**
- A PDF upload, re-upload or voice transcription through Lambda.
- The 6 MB request limit (AWS docs).
- `/admin/` on Lambda.
- `aws lambda update-function-code`: the first image was chosen in the console.
- The cause of the 45 s first request (its logs were deleted before it was read).
- Whether `ANTHROPIC_API_KEY` was removed from the Lambda env as advised (the app never
  reads it).

## Critical notes

- **Public, unauthenticated URL, no concurrency cap.** Anyone with the URL can read every
  chat and spend OpenAI, Voyage AI and ElevenLabs credit. Keep the URL out of the repo
  and out of public places, set provider spending limits, and add authentication (or at
  least reserved concurrency) before production.
- **Lifecycle rule counts images.** Two pushes without a deploy can expire the image the
  Lambda runs. CI/CD should deploy every image it pushes.
- The ECR repository policy that Lambda created allows every Lambda function in the
  account to pull, plus `ecr:SetRepositoryPolicy` / `ecr:DeleteRepositoryPolicy`.
  Narrow it to `ecr:BatchGetImage` and `ecr:GetDownloadUrlForLayer`, and to
  `arn:aws:lambda:us-east-1:<account-id>:function:ask-my-pdf-*`, when setting up CI/CD.
- Rollback: point the Lambda at the previous image tag (still in ECR while the lifecycle
  rule keeps it). The image build does not touch the database.
- Follow-ups:
  - the plan's Progress list and its D5 heading ("blocked on the Lambda packaging
    decisions"; packaging is now decided);
  - cold start tuning: more memory also gives more CPU;
  - production Neon project + `ask-my-pdf-prod`;
  - D4 CI, D5 CD.
