# 2026-12-01 — gunicorn `--timeout 0` verified on Lambda: thawed requests no longer restart the worker

Session on `main` at `89899dd`. Docs only; no code, image or AWS setting changed. Closes the
open item "a thawed request on Lambda" from
`docs/changelogs/2026-11-23-gunicorn-timeout-lambda-freeze.md`.

## What changed

- `CLAUDE.md`, Deployment → Cold start, the "Thawed" paragraph: "Not yet observed on
  Lambda" replaced with today's result. The footer now cites this entry, and its "Not
  verified" list no longer names the thawed request.
- `docs/changelogs/2026-11-23-gunicorn-timeout-lambda-freeze.md`: a dated pointer to this
  entry under "Intended outcome". The original text is kept.

## Why

The fix in `3592fa9` (`--timeout 0`) had only been verified locally with `docker pause`.
After the deploy on 2026-11-23, staging got no traffic until today, so no environment had
received a request after more than 120 s idle, the case the fix is for.

## How

The user used the deployed app from the browser on 2026-12-01 (07:28–08:42 UTC). That
traffic happened to include the case. No dedicated test was run; it was found in the logs:

- One CloudWatch log stream is one environment.
- For each `START` line, the idle time is its timestamp minus the previous `REPORT` line's
  timestamp in the same stream. Over 120 s counts as a thawed request.

## Verification

All read-only, with the `personal` profile, in `us-east-1`, from 2026-11-23T10:52Z (the
deploy) on:

- `aws logs filter-log-events --log-group-name /aws/lambda/ask-my-pdf-staging
  --filter-pattern '?"WORKER TIMEOUT" ?SIGKILL' --query 'length(events)'` → `0`.
- `filter-log-events` with `--filter-pattern '?START ?REPORT ?"Booting worker"'`, then the
  idle times computed per stream. Per environment:

  | Stream | Requests | `Booting worker` | Thawed requests (idle → `Duration`) |
  |---|---|---|---|
  | `b5d44aed` (2026-11-23) | 6 | 1 | none |
  | `0e9fcf2d` | 1 | 1 | none |
  | `8f722453` | 6 | 1 | none |
  | `568ee8e9` | 1 | 1 | none |
  | `1e37fbf3` | 1 | 1 | none |
  | `61e8a2d7` | 3 | 1 | 320 s → 56.67 ms |
  | `e2f5920e` | 15 | 1 | 172 s → 44.67 ms |
  | `68923f00` | 4 | 1 | none |
  | `62be5757` | 7 | 1 | none |

  Both thawed `REPORT` lines have no `Init Duration`. Warm requests in the same two streams
  took 25.43–43.68 ms. Before the fix, the same case took 6413.31 ms and logged
  `WORKER TIMEOUT` (2026-11-21).

Other observations from the same logs:

- 8 cold starts today, `Init Duration` 3.8–7.2 s. The 7.2 s one (`0e9fcf2d`) was the first
  after 8 days without traffic; why it was slower than the usual 4–5 s was not
  investigated.
- Cold starts came in groups: 2 environments at 07:28 (workers booted about 7 s apart), 4
  at 07:51 and 2 at 08:39 (each within about 1.5 s). That fits a page sending several
  requests at once while Lambda gives each environment one request at a time. The request
  paths are not logged, so which page sent them is not known.
- Idle environments were shut down by Lambda 5.8–11.8 minutes after their last request
  (`Handling signal: term`, `Worker exiting`; 7 environments, including `b5d44aed` on
  2026-11-23).

**Not verified:**

- The client-side time of the thawed requests. `Duration` is Lambda's server-side time.
- The cause of the 2.2 s thawed request seen locally on 2026-11-23. It did not appear in the
  Lambda `Duration`s.

## Critical notes

- No rollback is needed: nothing was deployed or changed.
- Next: the plan's D4 CI. First fix lint and format: the `F401` in `chats/tests.py`, and
  the files `ruff format --check` would change. CI also needs a dummy `OPENAI_API_KEY`,
  because `check` and `makemigrations` import the views.
