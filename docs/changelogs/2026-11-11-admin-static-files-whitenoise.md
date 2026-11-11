# 2026-11-11 — Admin static files served by WhiteNoise on Lambda; staging superuser; first CLI deploy

Follows `docs/changelogs/2026-11-10-lambda-staging-deployment.md`, which listed "`/admin/`
static files are not served" as a known gap. Code commit `fabad81` (the user's own); the
docs are in this entry's commit. The user did every step themselves.

## What changed

**Code and config (`fabad81`)**
- `pyproject.toml` / `uv.lock`: `whitenoise>=6.12.0` (locked 6.12.0; supports Django 6.0
  and Python 3.13 per its PyPI classifiers).
- `config/settings.py`:
  - `"whitenoise.middleware.WhiteNoiseMiddleware"` right after `SecurityMiddleware`.
    `CorsMiddleware` stays first.
  - `STATIC_ROOT = BASE_DIR / "staticfiles"`. The storage setting is unchanged: the
    default storage, not `CompressedManifestStaticFilesStorage`.
- `Dockerfile`: new step 6 after `COPY . .`:
  ```
  RUN SECRET_KEY=build POSTGRES_DB=x POSTGRES_USER=x POSTGRES_PASSWORD=x \
      POSTGRES_HOST=x POSTGRES_PORT=5432 \
      python manage.py collectstatic --noinput
  ```
  The start command became step 7.
- `.gitignore`: `staticfiles/`. `.dockerignore`: `staticfiles`.

**Docs (this entry's commit)**
- `CLAUDE.md`, Deployment section:
  - the `collectstatic` build step;
  - "Deploying a new image";
  - "Static files";
  - "Admin";
  - `CSRF_TRUSTED_ORIGINS` in the Lambda env list and the env variable list;
  - the known gap removed;
  - the footer.
- `README.md`:
  - Tech Stack row;
  - "The image";
  - the local `curl -I` static file check;
  - "Push and deploy" rewritten with the commands actually used (plus `--query`, `wait`,
    rollback);
  - the `CSRF_TRUSTED_ORIGINS` value on Lambda;
  - an Admin bullet in "What to expect";
  - the env table row.
- `docs/decisions/DECISIONS.md`: static files entry.

**Outside the repo (AWS / Neon, done by the user)**
- A superuser in the Neon staging database:
  `DJANGO_ENV_FILE=.env.staging python manage.py createsuperuser`.
- ECR: image `ask-my-pdf:fabad81` pushed, digest
  `sha256:3a5d5a8f6c4afe594a9a2fdfd845f13230928349e64b4e9beaebea56a63d2f28` (manifest
  2276 bytes). ECR now holds 2 images, the lifecycle rule's maximum.
- Lambda `ask-my-pdf-staging` switched to `fabad81` with `aws lambda update-function-code`
  and `aws lambda wait function-updated`. This was the first CLI deploy; the first image
  was chosen in the console.
- No Lambda environment variable was changed.

## Why

With `DEBUG=False` Django serves no static files, and nothing else on Lambda did. The admin
HTML loaded, but every `/static/...` request reached Django's URL routing and got a 404, so
the page had no CSS. There was also no staff user on staging.

## How

- **WhiteNoise, not S3 + CloudFront.** Only the admin uses static files (the UI is the
  separate Next.js app), and it has one user. S3 + CloudFront would add a bucket, a CDN,
  and an upload step in the build for that one person.
- **`collectstatic` at build time.** The files go into the image, so changing a static
  file needs a new image, as any code change already does.
  - Settings require `SECRET_KEY` and the five `POSTGRES_*` values, so the `RUN` line
    passes dummies in front of the command, not as `ENV`. They are not set in the
    final image. They are visible in `docker history`, which is fine because they are fake.
  - `collectstatic` does not import the URLconf or the views, so it needs no
    `OPENAI_API_KEY` (checked: `--dry-run` with dummy values worked).
    `manage.py check` does import them and raised `openai.OpenAIError: Missing
    credentials`, so it must not be added to the build.
- **`staticfiles` in `.dockerignore`.** `collectstatic` without `--clear` adds and
  overwrites but never deletes. A `staticfiles/` folder from the laptop would otherwise
  be copied in, and stale files would be served.
- **Default storage, not the Manifest storage.** It keeps a local `DEBUG=False` run from
  breaking on a missing manifest. The cost is that filenames carry no hash, so WhiteNoise
  sends `max-age=60` instead of a long cache.
- **CSRF on the admin login.** Before the deploy, the review of
  `CsrfViewMiddleware._origin_verified` showed:
  - `request.is_secure()` is false behind the Web Adapter (plain HTTP to gunicorn, no
    `SECURE_PROXY_SSL_HEADER`);
  - so Django expects `Origin: http://<host>` while the browser sends `https://<host>`;
  - the login therefore passes only if `CSRF_TRUSTED_ORIGINS` contains the `https://`
    Function URL.

  The login worked without changing anything, so the console value set on 2026-11-10 must
  already contain it. That is inferred: the value was not read.

## Affected modules and behaviors

- Every request now passes through `WhiteNoiseMiddleware` first.
  - For paths outside `/static/` it does nothing.
  - For `/static/` paths it answers before URL routing, sessions, CSRF and auth, and adds
    `Cache-Control: max-age=60, public`.
  - It also serves those files for any `Host` header: it answers before `CommonMiddleware`
    calls `get_host()`, so `ALLOWED_HOSTS` is not checked. These are public static files,
    so nothing leaks.
- With `DEBUG=False`, WhiteNoise reads `STATIC_ROOT` once at startup. It serves nothing if
  the folder is missing, and warns `No directory at: ...`. Local `DEBUG=True` serves
  straight from the apps' `static/` folders and needs no `collectstatic`
  (`whitenoise/middleware.py`: `use_finders` and `autorefresh` both default to `DEBUG`).
- No change to the API, the models, migrations or the RAG pipeline.

## Intended outcome

`/admin/` on the Function URL is styled and a staff user can log in. Signal: the styled
login page, a successful login, and `200 text/css` for `/static/admin/css/base.css`.
Held on 2026-11-11 (see below).

## Verification

- With dummy settings values and an empty `DJANGO_ENV_FILE` (no `.env` read, no database):
  - `uv run python manage.py collectstatic --noinput --dry-run` →
    `157 static files copied to '/Users/.../ask-my-pdf/staticfiles'` (dry run, nothing
    written; no `staticfiles/` folder afterwards);
  - settings print `STATIC_URL /static/`, `STATIC_ROOT .../ask-my-pdf/staticfiles`.
- `uv run ruff check .`: 1 error, the known `F401` in `chats/tests.py`.
- WhiteNoise defaults read in the installed 6.12.0 source:
  - `max_age = 0` if `DEBUG` else `60`;
  - the `No directory at` warning only when not `autorefresh`.
- Local image (user's report): built, run with `--env-file .env.staging`; the admin page
  at `http://127.0.0.1:9001/admin/` was styled in the browser.
- `docker push` printed `fabad81: digest: sha256:3a5d5a8f… size: 2276` (pasted by the user).
- Lambda (user's report): `update-function-code`, then `wait function-updated`. After
  that the admin on the Function URL was styled, and login with the new superuser worked.
- `git show --stat fabad81`: exactly the 6 files above.

**Not verified:**
- That the `CodeSha256` from `update-function-code` matched the push digest (output not seen).
- The `curl -I` headers on Lambda (`Content-Type`, `Cache-Control`); only the browser
  result was reported.
- How many environments the parallel static requests of one cold admin page start, and
  how long that first load takes.
- The `CSRF_TRUSTED_ORIGINS` value on the Lambda (inferred from the working login).

## Critical notes

- **`update-function-code` without `--query` prints every Lambda environment variable in
  plain text** (secret key, database password, API keys). The documented command keeps
  `--query`. CI/CD must not log the full output either.
- **ECR holds 2 images now, the lifecycle rule's maximum.** The next push expires the
  `e516b5c` image. Rollback to it is possible only until then. After that, the rollback
  target is `fabad81`.
- The admin is reachable on a public URL. Its password is the only protection there, and
  there is no rate limit on login attempts.
- Rollback for this change: point the Lambda at the previous image. No database change
  was made, except the new superuser row.
- Follow-ups (unchanged from 2026-11-10): the plan's Progress list and its D5 heading; D4
  CI, D5 CD; production; ECR policy tightening; authentication.
