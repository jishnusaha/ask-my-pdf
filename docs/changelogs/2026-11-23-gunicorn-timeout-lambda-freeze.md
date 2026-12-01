# 2026-11-23 — gunicorn worker timeout disabled: Lambda's freeze made it kill healthy idle workers

Session 2026-11-21 to 2026-11-23 on `main`, starting at `2dad39c`. Code commit `3592fa9`
(the user's own). The docs are in this entry's commit. The user ran every step themselves.

## What changed

**Code (`3592fa9`)**
- `Dockerfile`, step 7: the gunicorn `CMD` now passes `--timeout 0` instead of `--timeout 120`.
  A 3-line comment explains why. Nothing else in the image changed.

**Docs (this entry's commit)**
- `CLAUDE.md`, Deployment section:
  - the `CMD` bullet: `--timeout 0` and the mechanism behind it;
  - "Deploying a new image": the console deploy, the digest-to-tag lookup, and the delayed
    lifecycle expiry;
  - "Cold start": a "Thawed" paragraph;
  - "Logs": the `Handling signal: term` lines;
  - the footer.
- `README.md`:
  - "The image": a `--timeout 0` bullet;
  - "Push and deploy": the console alternative, and how to see which commit is live;
  - "What to expect": a shutdown-log bullet.
- `docs/decisions/DECISIONS.md`: a gunicorn timeout entry.

**Outside the repo (AWS, done by the user)**
- ECR: pushed `ask-my-pdf:3592fa9`, digest
  `sha256:8d9db575a84f0e480201497fdeabd527ee51dd9d0e3776b030a629cd1119a797`
  (135,277,630 bytes compressed).
- Lambda `ask-my-pdf-staging` switched to it from the console (**Image → Deploy new
  image**). `LastModified` is 2026-11-23T10:51:51Z, `LastUpdateStatus` `Successful`,
  architecture `arm64`. The console stored the image URI by digest, not by tag.
- No environment variable or Function URL setting was changed, as far as is known.

## Why

CloudWatch on 2026-11-21 showed this sequence at the start of one invocation:

```
[5] [CRITICAL] WORKER TIMEOUT (pid:6)
[6] [INFO] Worker exiting (pid: 6)
START RequestId: ...
[5] [ERROR] Worker (pid:6) was sent SIGKILL! Perhaps out of memory?
[8] [INFO] Booting worker with pid: 8
REPORT ... Duration: 6413.31 ms ... Max Memory Used: 286 MB
```

The `REPORT` line has no `Init Duration`, so Lambda considered this environment warm. But
the request took 6.4 s instead of ~0.9 s, because a new worker had to import the views.
Every request after more than 120 s idle paid that cost.

## How

**Diagnosis**, from the installed gunicorn 26.2.0 source:
- The master passes `timeout / 2.0` to the worker (`arbiter.py:730`).
- The idle sync worker calls `notify()` (it updates its heartbeat file) every time its
  `select` wait ends (`workers/sync.py`).
- `murder_workers` kills a worker whose heartbeat is older than `timeout`, measured with
  `time.monotonic()`. First it sends SIGABRT and logs `WORKER TIMEOUT`, then SIGKILL.
- "Perhaps out of memory?" is appended to **every** SIGKILL message (`arbiter.py`).
  Memory was 286 of 1024 MB.
- Lambda freezes the environment between invocations (AWS docs: "Lambda freezes the
  execution environment when the runtime and each extension have completed and there
  are no pending events"). A frozen worker cannot call `notify()`, but the monotonic
  clock keeps running, so the master's first check after a thaw finds the heartbeat
  too old.

**Fix:** `--timeout 0`. The gunicorn docs say: "Setting it to 0 has the effect of
infinite timeouts by disabling timeouts for all workers entirely". `murder_workers`
returns immediately when `self.timeout` is 0.

**Why no other number works:** environments can stay frozen for hours ("Lambda terminates
execution environments every few hours"), so any finite timeout can be exceeded.

**What still stops a hung request:** the function timeout (120 s). AWS's docs: "If the
Lambda function crashes or times out during the Invoke phase, Lambda resets the
execution environment"; the runtime and extensions are re-initialized with the next
invocation.

**Tradeoff:** under local `docker run` there is no function timeout, so a hung request
hangs until the container is stopped.

## Affected modules and behaviors

- Only the container's gunicorn. Local `runserver` does not use gunicorn, and the API,
  models, migrations and the RAG pipeline are unchanged.
- An idle worker now polls every 0.5 s while running (`workers/sync.py`:
  `self.timeout or 0.5`). On Lambda it uses no CPU while frozen.

## Intended outcome

A request after more than 120 s idle no longer restarts the worker. Signal: no
`WORKER TIMEOUT` / `SIGKILL` / second `Booting worker` in a log stream, and a thawed
request's `Duration` close to a warm one. It held locally. **On Lambda it has not been
observed yet** (see below).

> **Update 2026-12-01:** it held on Lambda too. See
> `docs/changelogs/2026-12-01-lambda-thaw-verified.md`.

## Verification

- **Local reproduction, before the fix** (image `ask-my-pdf:local`, `--timeout 120`,
  `--env-file .env.staging`). The user ran `docker pause amp`, `sleep 150`,
  `docker unpause amp`, then `curl /chats/api/`:
  - the log showed `WORKER TIMEOUT (pid:7)`, `Worker exiting`, `exited with code 1`,
    `Booting worker with pid: 17`, at the moment of the unpause, on a worker that had
    served no request yet;
  - the `curl` returned `200 4.344349s`. That also includes the first request's view
    import, because locally there is no Web Adapter readiness request. So the log line
    is the evidence, not the time.
- **Local, after the fix** (rebuilt image; `docker image inspect` shows
  `"--timeout","0"`), with a warm-up first:
  - curl results: `warm-up: 200 2.829498s`, `warm: 200 0.770764s`, then a 150 s pause,
    then `thawed: 200 2.198245s`;
  - `docker logs amp` showed a single `Booting worker with pid: 7` and no
    `WORKER TIMEOUT`, so one worker served all three.
  - The thawed request was still 1.4 s slower than the warm one, with no worker restart.
    **Cause not identified.** Suspects: the laptop-to-Neon network or connection setup
    after the pause. Neon's 5-minute suspend is unlikely, because the pause was 2.5 min.
- **Lambda after the deploy** (read on 2026-11-23 with `get-function --query`,
  `ecr describe-images` and `logs tail`, all read-only):
  - The live digest `8d9db575…` is the image tagged `3592fa9`; architecture `arm64`.
  - The new image's environment (log stream `b5d44a…`):
    - cold start at 10:52:11: `Init Duration: 4223.03 ms`;
    - 6 requests by 10:52:58, two of them 5.2 s and 4.9 s. Probably questions being
      answered, though the paths are not logged;
    - shut down by Lambda at 10:58:50 (`Handling signal: term`, `Worker exiting`).
  - No `WORKER TIMEOUT` or `SIGKILL` anywhere since the deploy.
  - Old `fabad81` environments (`2161f2…`, `ac6bde…`) were shut down the same way at
    10:55:19 and 11:00:19.
- Frontend against the deployed Lambda: data loads (user's report).

**Not verified:**
- **A thawed request on Lambda after more than 120 s idle, with the fix.** The new
  image's environment got no request after its 10:52:58 one before Lambda shut it down,
  so the case the fix is for has not happened there yet. The planned test is: a request,
  `sleep 180`, a request, then check that stream for `WORKER TIMEOUT`.
- The cause of the 2.2 s thawed request locally.
- A CORS failure the user saw once against the deployed URL: a red `200` with an empty
  response in DevTools. It went away; the cause was not identified.
- The `docker push` digest line itself was not seen. The digest above comes from ECR.

## Critical notes

- `aws lambda get-function` without `--query` prints the environment variables, like
  `update-function-code`. The documented commands keep `--query`.
- ECR held 3 images (`e516b5c`, `fabad81`, `3592fa9`) about 3 h after the push, despite
  the "keep 2 newest" lifecycle rule: expiry is not immediate. `e516b5c` will be expired.
  The rollback target is `fabad81`.
- Rollback: deploy `fabad81` again (console, or `update-function-code`). That brings back
  the timeout behavior. No data or schema is involved.
- Follow-ups:
  - run the Lambda idle test above;
  - the earlier ones are unchanged: the plan's D4 CI. CI must set a dummy
    `OPENAI_API_KEY`, because `makemigrations` and `check` import the views, and that
    raises `openai.OpenAIError: Missing credentials` without a key (observed 2026-11-11).
    Fix lint/format first: the `F401` in `chats/tests.py`, and 5 files that
    `ruff format --check` would change.
