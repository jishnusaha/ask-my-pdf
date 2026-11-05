# 2026-11-05 — Remove three unused dependencies

Follows `6a5ae13` (Voyage reranker). Dependency change plus one README badge; no code change.

## What changed

- `pyproject.toml` — removed `langchain`, `langchain-postgres`, `psycopg2-binary`.
- `uv.lock` — 12 packages left the lock: `langchain`, `langchain-postgres`,
  `psycopg2-binary`, `langgraph`, `langgraph-checkpoint`, `langgraph-prebuilt`,
  `langgraph-sdk`, `ormsgpack`, `sqlalchemy`, `asyncpg`, `greenlet`,
  `psycopg-pool`. No package was added and no remaining package changed version
  (compared lock files before and after).
- `README.md` — LangChain badge `1.3.x` → `1.x`. `1.3.x` was the removed
  `langchain` meta-package (1.3.11); what stays is `langchain-core` 1.4.8,
  `langchain-openai` 1.3.3 and `langchain-text-splitters` 1.1.2 (`uv.lock`).

## Why

Smaller deployment image for the planned AWS Lambda deployment (container image).
None of the three is imported by the app:

- The app imports `langchain_openai`, `langchain_core` and
  `langchain_text_splitters`, never the `langchain` meta-package.
- Vector search uses `pgvector.django` (`CosineDistance` in `embedder.py`), not
  `langchain-postgres`.
- Django's PostgreSQL backend imports `psycopg` (v3) first and only falls back to
  `psycopg2` (`django/db/backends/postgresql/base.py`). It was already using
  psycopg 3.3.4, so `psycopg2-binary` was a second, unused driver.

## How

- **Dependency graph, not imports alone:** in `uv.lock`, each of the three is
  required only by the project itself. Computing the closure without them shows
  no remaining package needs any of the 12 removed packages; `psycopg`, `pgvector`
  and `numpy` stay.
- **Lazy imports in packages that stay:** `langchain_openai/chat_models/base.py`
  has three `from langchain…` lines, all inside docstring examples
  (`with_structured_output`, `ChatOpenAI`). `langsmith/env/_runtime_env.py`
  imports `langchain` inside `try/except` (version reporting only). The other
  hits (`langchain_core` stores/usage/configurable, `langchain_openai`
  middleware/tools, `pgvector.psycopg2`/`pgvector.sqlalchemy`,
  `django.contrib.postgres`) are modules this app never imports.
- Removed with `uv remove langchain langchain-postgres psycopg2-binary`.

## Affected modules and behaviors

None in the app. The DB driver is unchanged (psycopg 3). The LangChain prompt,
chain and structured-output code paths come from `langchain_core` and
`langchain_openai`, which stay.

## Intended outcome

A smaller install with the same behavior. The signal that it worked: the app
starts and answers normally; a `ModuleNotFoundError` for one of the removed
packages would mean it did not.

## Verification

All without paid API calls:

- `python manage.py check` → `System check identified no issues (0 silenced).`
- `python manage.py migrate --check` → exit 0 (no unapplied migrations).
- Imported all 14 `chats` modules plus `config.urls` and `config.wsgi`; none of
  `langchain`, `langchain_postgres`, `psycopg2`, `sqlalchemy`, `asyncpg`,
  `langgraph` ended up in `sys.modules`.
- `connection.Database` → `psycopg 3.3.4` (same as before the removal).
- A real pgvector query through the ORM
  (`order_by(CosineDistance("embedding", <fake 1536-dim vector>))[:3]`) → 3 rows.
- Offline pipeline pieces: `chunk_pages` (4 chunks from 1,000 words), tiktoken
  counting, system-prompt token count (220), `render_answer`, the key-terms
  structured-output chain builds, `_clean_terms`.
- Test client, `Host: 127.0.0.1`: `GET /chats/api/` 200 (count 3),
  `GET /chats/api/11/messages/` 200 (count 8), `GET /chats/api/11/chunks/` 200
  (count 37).
- `uv run ruff check .` → only the pre-existing `F401` in `chats/tests.py`.

**Unverified:** a real streamed answer, upload, re-upload and transcription
(they call OpenAI / Voyage / ElevenLabs). These use only packages that stay, but
were not run end to end.

## Critical notes

- Rollback: restore `pyproject.toml` and `uv.lock` from the previous commit and
  run `uv sync`.
- Do not add `psycopg2-binary` back "for Django": Django already uses psycopg 3,
  and having both just ships two drivers.
