# 2026-12-02 — CI on GitHub Actions: lint, format, migration checks and tests on every push

Plan step D4 (`docs/plan/deployment/neon-database-plan.md`). Session 2026-12-01 to
2026-12-02 on `main`. Code commit `50ad5b5` (the user's own; the user created the file
and pushed). The docs are in this entry's commit. Preceded by the ruff cleanup in
`9438107` (`docs/changelogs/2026-12-01-ruff-cleanup.md`).

## What changed

**Code (`50ad5b5`)**
- `.github/workflows/ci.yml` (new). Workflow `CI`:
  - triggered by `push` to `main` and by every `pull_request`;
  - `permissions: contents: read`; one job, `checks`, on `ubuntu-latest`,
    `timeout-minutes: 15`;
  - service container `pgvector/pgvector:pg16`: `POSTGRES_USER`/`POSTGRES_PASSWORD`
    `postgres`, `POSTGRES_DB` `ci`, port `5432:5432`, health check `pg_isready -U postgres`
    (5 s interval and timeout, 10 retries);
  - job env, all dummies: `SECRET_KEY=ci-dummy-secret`, `POSTGRES_DB=ci`,
    `POSTGRES_USER`/`POSTGRES_PASSWORD=postgres`, `POSTGRES_HOST=localhost`,
    `POSTGRES_PORT="5432"`, `OPENAI_API_KEY=ci-dummy-not-a-real-key`;
  - steps:
    1. `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1),
       `persist-credentials: false`;
    2. `astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d` (v10.4.0),
       `version: "0.9.15"`, `python-version: "3.13"`;
    3. `uv sync --locked`;
    4. `uv run ruff check .`;
    5. `uv run ruff format --check .`;
    6. `uv run python manage.py makemigrations --check --dry-run`;
    7. `uv run python manage.py migrate`;
    8. `uv run python manage.py test`.

**Docs (this entry's commit)**
- `CLAUDE.md`: a new "CI (GitHub Actions)" section; the Commands note and the Deployment
  intro mention CI; the footer.
- `README.md`: a new "CI (GitHub Actions)" section; the project tree; the Deployment
  intro; the plans list (CI done, CD open).
- `docs/plan/deployment/neon-database-plan.md`:
  - status line;
  - D4 marked done, with the billing facts;
  - its wrong "no API key needed" guess corrected;
  - a note on D5 that the packaging is decided and steps 1 and 3 need rewriting;
  - the Unverified list and Progress.
- `docs/decisions/DECISIONS.md`: a CI entry.

## Why

Plan step D4: catch lint errors, formatting, a model change without its migration, and a
migration that fails on an empty database, before any code reaches staging or
production. It is also the base for D5 (CD), which will deploy only after CI passes.

## How

- **Every command was run locally first, the way CI runs them** (2026-12-01):
  - a `git archive HEAD` copy of the repo, so no `.env`;
  - `env -i` with only the dummy values;
  - a throwaway `pgvector/pgvector:pg16` container on port 55432, deleted afterwards.
- **Dummy `OPENAI_API_KEY`:**
  - Without it, `manage.py check` failed with `openai.OpenAIError: Missing credentials`;
    with a dummy, it passed.
  - `makemigrations` and `migrate` run the system checks before they start
    (`requires_system_checks = "__all__"`, `django/core/management/base.py:459`). `test`
    runs them through `DiscoverRunner.run_checks`.
  - `VOYAGE_API_KEY` was left unset; nothing failed.
- **Versions matched to the `Dockerfile`:** uv `0.9.15`, Python `3.13`. `pyproject.toml`
  only says `>=3.13`, and there is no `.python-version`, so without `python-version`
  uv could pick a newer Python than the Lambda runs.
- **Actions pinned by full commit SHA.**
  - Latest releases on 2026-12-01: checkout v7.0.1 (2026-07-20) and setup-uv v10.4.0
    (2026-11-20).
  - The SHAs were resolved through the GitHub API and re-checked with `git ls-remote`.
    Both tags are lightweight, so the SHA is the commit.
  - The inputs used (`persist-credentials`, `version`, `python-version`) were read from
    each action's `action.yml` at those SHAs. `persist-credentials` defaults to `true`.
  - Tradeoff: no automatic updates; bumping an action is a manual edit.
- **Triggers:** `push` is limited to `main` because the user pushes straight to `main`.
  `pull_request` covers branches. A `push` on every branch plus `pull_request` would run
  twice for a branch with an open PR.
- The user was new to CI and YAML, so the session also covered the concepts (workflow,
  job, step, runner, service, `uses`/`with`, tags versus SHAs).

## Affected modules and behaviors

- No runtime change: the app, the image and the Lambda are untouched.
- Every push to `main` now starts a run on GitHub. A red run blocks nothing yet; there is
  no branch protection and no CD.
- `uv sync --locked` fails CI when `uv.lock` is out of date with `pyproject.toml`.

## Intended outcome

A broken lint, format, missing migration or failing migration shows as a red ✗ on the
commit within about a minute of the push. Signal: green runs on clean commits, and a
red run when one of those breaks.

## Verification

- **Local simulation, 2026-12-01** (setup described under "How"):
  - `ruff check .` → `All checks passed!`, exit 0;
  - `ruff format --check .` → `36 files already formatted`, exit 0;
  - `makemigrations --check --dry-run` → `No changes detected`, exit 0;
  - `migrate` → every migration `OK`, through `chats.0004_chat_key_terms`, exit 0; then
    `pg_extension` had `vector` and `django_migrations` had 4 `chats` rows;
  - `test` → `Found 0 test(s)`, `Ran 0 tests`, `NO TESTS RAN`, exit 0.
- **First GitHub run**, read through the public API
  (`/repos/jishnusaha/ask-my-pdf/actions/runs`):
  - run `46860721713`, event `push`, branch `main`, head `50ad5b5`;
  - `completed` / `success`, job `checks` 37 s;
  - per step: Initialize containers 16 s, checkout 1 s, setup-uv 1 s, `uv sync` 3 s,
    ruff check and format 0 s each, makemigrations 5 s, migrate 3 s, test 2 s, all
    `success`.
  - The user reported "all passed".
- `git ls-remote --tags` on both actions printed the SHAs in the file. `actions/checkout`'s
  `v7` tag currently points to the same commit as `v7.0.1`.
- `git rev-parse HEAD` equals `origin/main`: `50ad5b5` is pushed.
- `GET /repos/jishnusaha/ask-my-pdf/branches/main` → `"protected": false`, so a red run
  blocks nothing.
- The staging Lambda (read-only, while correcting the plan's D5 note): 0 aliases, only
  `$LATEST`, and the Function URL is on the unqualified function.

**Not verified:**
- The step log text of the GitHub run. Downloading logs needs authentication; only the
  conclusions and timings were read.
- A failing run: no check has been broken on purpose to see a red ✗.
- That the uv cache is saved and restored between runs (`enable-cache` defaults to
  `auto`, which is on for GitHub-hosted runners).
- Tests that use the database. There are none, so Django has not yet created a test
  database in CI.

## Critical notes

- No secrets are in the workflow, and none should be added to this job. The `postgres`
  password belongs to a container that exists only during the run.
- Rollback: delete `.github/workflows/ci.yml`. Nothing else depends on it yet.
- When the `Dockerfile`'s uv or Python version changes, change `ci.yml` in the same
  commit.
- Follow-ups:
  - D5 (CD): rewrite its steps 1 and 3 for the container image; GitHub OIDC role; ECR
    push; migrate Neon through the direct host; `update-function-code`; smoke test. The
    plan's `concurrency` rule stays.
  - Optional: branch protection requiring `checks` to pass, once pull requests are used.
  - Optional: Dependabot for the pinned actions.
