# 2026-11-05 — Voyage AI reranker reviewed; model name from env; cross-encoder kept as reference only

Follows `448cea8` ("Add voageai hosted reranker"), which switched `reranker.py` to
the Voyage AI API but left the old implementation and its dependency in place.

## What changed

**Code**
- Kept `chats/services/rag/reranker(ms-marco).py` as reference code, at the user's
  request. Its content is unchanged except for a 3-line header saying that it is
  reference only, that nothing imports it, that `sentence-transformers` is not
  installed, and that its threshold was `3`. The parentheses make it unimportable
  as a module anyway.
- `config/settings.py`: new `VOYAGE_RERANK_MODEL = env("VOYAGE_RERANK_MODEL",
  default="") or "rerank-3-lite"`. Missing and empty both fall back to
  `rerank-3-lite` (the user's choice), so `VOYAGE_RERANK_MODEL=` cannot send an
  empty model name to the API.
- `chats/services/rag/config.py`: `RERANK_MODEL = settings.VOYAGE_RERANK_MODEL`
  (was the hardcoded `"rerank-3"`). The default model is therefore now
  `rerank-3-lite`, not `rerank-3`.
- `pyproject.toml` / `uv.lock`: `uv remove sentence-transformers`. That also drops
  torch, transformers, scipy, scikit-learn, sympy, networkx, safetensors and the
  rest of the tree (−534 lock lines). `uv` also uninstalled `langchain-anthropic`
  from `.venv`. It was a stray install, never in `uv.lock`, and nothing imports it.
- `chats/services/rag/config.py`: removed the commented-out ms-marco threshold and
  fixed the comments ("voyegai"; "see below" pointed at nothing).
- `chats/services/rag/reranker.py`: comment only. It now says that `max_retries`
  is the total attempt count in voyageai 0.5.0.
- `chats/services/rag/pipeline.py`: comment only ("cross-encoder" → "reranker scores").

**Docs**
- `README.md`: features, flow diagram, tech stack, project tree, RAG table, and the
  Reranking section are rewritten for Voyage: threshold `0.5`, fail-open fallback,
  worst-case latency, and the note that the scores log is not printed. Also: a
  third-party data note (questions and chunk text go to Voyage AI),
  `VOYAGE_API_KEY` in prerequisites, the `.env` example and the env table, and the
  ~80MB HuggingFace download note is removed.
- `CLAUDE.md`: the startup note (about 1 s, no model load), the ask data flow, the
  `config.py` / `reranker.py` rows, the singleton note (the key is read when the
  client is constructed), new fail-open and retry/timeout notes, the debug-log
  note, Voyage credit in the unauthenticated-API bullet, `VOYAGE_API_KEY` under
  environment variables, and the footer.
- `CLAUDE.md`: corrected an existing inaccuracy. "Each request logs `STT provider: …`"
  is logged at INFO, which is never printed, because there is no `LOGGING` setting.
- `CLAUDE.md` / `README.md` describe the current state only: no mention of what was
  replaced. The reference file is listed as reference-only, so nobody mistakes it
  for live code. `VOYAGE_RERANK_MODEL` is in the `.env` example and the env tables,
  with the no-spaces-around-`=` caveat.
- `.claude/agent-memory/implementer/live-testing-traps.md`: the startup time is
  now about 1 s.
- `docs/decisions/DECISIONS.md`: new entry on the hosted, fail-open reranker.

## Why

The user asked for a review of the new hosted reranker. Follow-up requests: keep the
old implementation as reference but uninstall its dependencies; read the model name
from `.env` so local and prod can use different models; and keep the docs free of
history.

## Review findings on `reranker.py` (as of `448cea8`)

The implementation is good to go. Checked against the installed `voyageai` 0.5.0 source:
- `voyageai.Client()` with no key does not raise. `_BaseClient.__init__` catches
  `AuthenticationError`, and `rerank()` raises it at call time, which the broad
  `except` turns into the fallback. A missing key cannot break startup.
- `rerank-3` is a current model on Voyage's reranker docs page (32K context).
- `result.results` is sorted by score, and `r.index` maps back into `chunks`.
  `retrieve_chunks` returns a `list`, so indexing does not re-query.
- `max_retries=2` means 2 attempts in total (`tenacity.stop_after_attempt`), with
  one retry only on `RateLimitError` / `ServiceUnavailableError` / `Timeout` and a
  1–2 s backoff. Worst case is roughly 20 s before the fallback. The timeout is
  per phase in `requests`, so this is not a hard cap.
- The `logger.debug("rerank scores: …")` line never prints: there is no `LOGGING`
  setting, so only WARNING and above reach the console (observed). The failure
  traceback (`logger.exception`) does print.

## Intended outcome

Every ask reranks through Voyage, and the app runs without torch. Signal: a question
answers normally, and no `Voyage rerank failed` traceback appears in the server log.
If that traceback appears on every ask, check `VOYAGE_API_KEY`.

## Verification

- Offline check with `client.rerank` mocked (no Voyage call):
  `PYTHONPATH=$PWD uv run python <scratch>/rerank_check.py`. Output:
  `filter+map: ['c3', 'c0']` (scores .9/.6/.2, threshold 0.5, original indices
  kept), `all below threshold: ['c4']`, `api error: ['c0'..'c4']` (fallback, 5
  chunks), `empty: []`, `attempts with max_retries=2: 2`. Run before and after
  removing `sentence-transformers`, with the same result.
- `uv run python manage.py check`: "System check identified no issues", 1.3 s total.
- `runserver 9011 --noreload`: `GET /chats/api/` returned 200 within 1 s, and the
  log had no errors or tracebacks.
- `uv run ruff check .`: only the known `F401` in `chats/tests.py`.
  `ruff format --check chats/services/rag/` flags `parser.py`, which this session
  did not touch (the warning was already there).
- Logging levels under project settings: DEBUG and INFO are not printed; WARNING
  and `exception` are.
- Model name: `config.RERANK_MODEL` was `'rerank-2.5'` with
  `VOYAGE_RERANK_MODEL=rerank-2.5` in the process environment, and `'rerank-3-lite'`
  with it empty or missing. The mocked rerank call received `model='rerank-3-lite'`.
  `import sentence_transformers` → `ModuleNotFoundError` (stays uninstalled).
- **`.env` problem found:** django-environ prints
  `Invalid line: VOYAGE_RERANK_MODEL = "rerank-3-lite"`. Spaces around `=` are not
  accepted, so that line is skipped and the value comes from the fallback.
  `.env` was not readable from this session, so the user has to fix it.
  `rerank-3-lite` happens to be the default, so behavior is the same until a
  different model is set that way.

**Unverified:** a live Voyage rerank call (skipped to avoid paid API use), the
real score scale, and whether `RERANK_THRESHOLD = 0.5` is a good cut-off.

## Critical notes

- Every question (or its rewritten form) and its retrieved chunk text now go to
  Voyage AI, a third party. Mention this in the privacy policy.
- Reranking fails open. A wrong or expired `VOYAGE_API_KEY` degrades answer quality
  quietly: the answers keep coming and only the server log shows the problem.
- Follow-up: add a `LOGGING` setting (at least INFO for `chats`) so that the
  `STT provider` lines and the `rerank scores` tuning line become visible, then
  tune `RERANK_THRESHOLD` from real scores.
- Prod must set `VOYAGE_RERANK_MODEL` explicitly if it should run `rerank-3`;
  otherwise it silently uses `rerank-3-lite`.
- Rollback: revert this commit, then run `uv sync`. To run the reference
  cross-encoder instead, `uv add sentence-transformers` (brings torch back) and
  move its code into `reranker.py`.
