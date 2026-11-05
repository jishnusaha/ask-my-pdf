# 2026-11-05 — Remove the Django template frontend (backend-only repo)

Follows `8a93507`. Code and docs.

## What changed

**Deleted**
- `chats/views.py` (`ChatListView`, `ChatDetailView`, `sidebar_context`).
- `chats/templates/chats/` (`base.html`, `upload.html`, `chat.html`).
- `chats/templatetags/` (`chat_extras.py`, the `render_answer` template filter).

**Edited**
- `chats/urls.py` — only `path("api/", include("chats.api.urls"))`. The
  `chat_list` and `chat_detail` route names are gone.
- `chats/services/rag/parser.py` — `render_answer` docstring: its output is the
  `content_html` field of API responses, not the chat template. No code change.
- `CLAUDE.md` and `README.md` — describe the current backend-only setup and
  nothing else. Second pass at the user's request: no mention of the removed
  templates or when they were removed, no history inside the docs.
  - Both: the intro says the repo is the API and the UI is the Next.js app;
    port 9001 is explained as "where the frontend expects the API"; the
    `CSRF_TRUSTED_ORIGINS` description is corrected (see Critical notes).
  - `CLAUDE.md`: URL structure says only `/admin/` and `/chats/api/` are routed
    (template-view table removed); the rendering note names one renderer
    (`content_html`); the SSE note is written for any client; the
    pagination/CSRF/scoping notes no longer mention the sidebar or templates;
    the `018a895` commit reference and the "kept from the original prompt"
    history are dropped. The seven per-step `*Verified …*` footers are merged
    into one dated line pointing to `docs/changelogs/`. That line still lists
    every claim never checked against a real service, so nothing unverified
    reads as verified.
  - `README.md`: UI-only feature bullets and the "Frontend" tech-stack row are
    removed; the flow diagram text says "client" instead of browser and
    `content_html` instead of the template filter; the project structure drops
    `views.py`/templates/templatetags and lists `admin.py`; the streaming and
    citation sections are written for any client; the roadmap items no longer
    narrate the move. Typos in the Mermaid diagram are fixed ("emmeding",
    "embeding").
- `docs/decisions/DECISIONS.md` — new entry; it supersedes the 2026-09-07
  "template views are GET-only" entry.

**Not changed:** `config/settings.py` (`TEMPLATES` and `STATIC_URL` are still
needed by the admin and DRF's browsable API; `CSRF_TRUSTED_ORIGINS` is still
read by the admin login), `.vscode/launch.json` (still `runserver 9001`), the
past changelogs and `.claude/plan/*.md` (history), `docs/plan/voice-mood/` (it
already treated the templates as out of scope).

## Why

User request: the UI now lives in `ask-my-pdf-frontend`, so the templates are no
longer needed here. That repo's `CLAUDE.md` says it "replaces the Django
templates that used to live in the backend repo", and a search of it found only
`/chats/api/...` calls to this backend.

## How

Delete the three UI paths. Keep `chats/urls.py` as a one-line include instead
of moving `chats.api.urls` into `config/urls.py`, so the URL prefix and the
`api_*` route names stay exactly the same.

## Affected modules and behaviors

- `GET /chats/` and `GET /chats/<pk>/` → 404 (were HTML pages).
- API, admin, migrations, RAG and voice services are unchanged. No async tasks,
  webhooks or analytics are involved.

## Intended outcome

The repo serves only the API and the admin, and the Next.js frontend keeps
working. If the frontend gets a 404 on any `/chats/api/...` call, this change
broke it.

## Verification

All through `manage.py shell` with the Django test client against the dev
database. No paid API calls.
- `uv run python manage.py check` → `System check identified no issues (0 silenced).`
- `reverse("chat_list")` / `reverse("chat_detail")` → `NoReverseMatch`. All six
  `api_*` names reverse to the same URLs as before (`/chats/api/`,
  `/chats/api/1/messages/`, `.../messages/stream/`, `.../reupload/`,
  `.../chunks/`, `.../transcribe/`).
- `GET /chats/` → 404, `GET /chats/11/` → 404.
- `GET /chats/api/?limit=1`, `/chats/api/11/messages/?limit=1`,
  `/chats/api/11/chunks/?limit=1` → 200.
- `GET /admin/login/` → 200.
- Browsable API (`Accept: text/html`) → 200, HTML rendered.
- `POST /messages/stream/` with `mode: "loud"` → 400
  `{"mode":["\"loud\" is not a valid choice."]}`.
- `POST /transcribe/` with no file → 400.
- Admin-login CSRF, `enforce_csrf_checks=True`, wrong credentials:
  - same-origin on `127.0.0.1:8000` → 200;
  - same-origin on `127.0.0.1:9001` → 200;
  - `Origin: http://localhost:3000` → 403.
- `uv run ruff check .` → only the pre-existing `F401` in `chats/tests.py`.
- `ruff format --check` flags `chats/services/rag/parser.py`. This also fails
  on the `HEAD` version, so it is not from this change.

**Unverified:** the Next.js frontend was not run against this change. Its
`/chats/api/...` URLs are unchanged, so it should be unaffected.

## Critical notes

- **Doc correction.** CLAUDE.md and README said plain `runserver` (port 8000)
  "does not match" `CSRF_TRUSTED_ORIGINS`. The test above shows that claim was
  wrong: same-origin admin login passes on any port, and the API never checks
  CSRF. Port 9001 is a convention, kept because the frontend's CLAUDE.md
  sets `NEXT_PUBLIC_API_URL=http://127.0.0.1:9001` (its `.env.example` still
  says `:8000`).
- **Rollback.** `git revert` restores the views, templates and routes. Nothing
  else depends on them.
- No security change. The API stays unauthenticated, as before.
