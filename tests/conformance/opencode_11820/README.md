# opencode 1.18.20 conformance test

Proves the opencode adapter contract (`OpencodeHarness` over `ServeClient`)
against the REAL `.attach-client` opencode **1.18.20** binary, driven against a
scripted local OpenAI-format pretend model — no real model, no network, no
cost.

## Run (one command)

```sh
.venv/bin/python tests/conformance/opencode_11820/runner.py
```

Add `--keep` to keep the temp root (opencode log, config, session DB):

```sh
.venv/bin/python tests/conformance/opencode_11820/runner.py --keep
```

Exit code is `0` only when all eleven rows PASS; any FAIL exits `1` and prints
the observed value and verbatim error for that row. The runner prints the
eleven-row table and how an asked compaction is told from opencode's own.

## Files

- `pretend_model.py` — local stdlib HTTP server speaking the OpenAI Chat
  Completions wire format (`POST /v1/chat/completions`, `GET /v1/models`),
  scripted per row (answer / tool call / HTTP error / mid-stream hang / hang),
  recording every request and its usage.
- `opencode_config.py` — the isolated opencode config
  (`@ai-sdk/openai-compatible` provider `local-llm-proxy/testmodel`, context
  262144, output 32000; `harness.model_limits` reads the same two numbers from
  the pretend server's model list, as it does from the model proxy's), and the
  `opencode serve` child process (fresh temp root for `HOME`, XDG dirs,
  workdir and `OPENCODE_CONFIG`; free port; process-group cleanup).
- `runner.py` — starts the pretend model and opencode serves, drives the eleven
  rows with real HTTP calls and `OpencodeHarness`, asserts, cleans up children.

## Isolation

Every run uses a fresh temp root and free ports allocated by
`harness.free_port.allocate_free_host_port`. The child opencode gets its own
`HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, `XDG_STATE_HOME`,
`TMPDIR`, workdir and `OPENCODE_CONFIG`; `srv.stop()`/`model.stop()` run in
`finally` (SIGTERM then SIGKILL to the child process group). Nothing touches the
control plane, the board, the proxies, oMLX, containers or `runs/`.

## Row 8 injected limit

Row 8 ("never answers the compaction") needs `ServeClient.summarize` to fail
at its timeout without waiting 20 minutes. The runner patches
`harness.serve_client.SUMMARIZE_TIMEOUT_S` to **4.0 seconds** for that single
`harness.compact()` call only (restored in `finally`). The production value in
`harness/serve_client.py` (`SUMMARIZE_TIMEOUT_S = 1200.0`) is never changed.

## The eleven rows

1. Answers normally → `state` idle, `ended` finished.
2. Two requests in one turn (60,000 then 100,000 prompt with 90,000 cached +
   5,000 output) → `context().used == 105000`.
3. Fails once with 503 then answers → `state` busy the whole time.
4. Refuses for good → `ended` error carrying its text.
5. Stops mid-answer, we abort → `ended` aborted; `context().size` is the last
   true one (262144).
6. Answers the compaction → `compact()` completed; next request smaller; same
   handle; no extra turn.
7. Breaks/fails the compaction → `compact()` failed with a reason; session
   still works.
8. Never answers the compaction → `compact()` failed at the limit; idle
   afterwards. (`SUMMARIZE_TIMEOUT_S` is patched to 4.0s for this one call; see
   above.) On opencode 1.18.20 the `compact()` timeout part passes, but the
   session stays `busy` because opencode keeps the hung compaction in flight /
   auto-retrying — the runner reports the row FAIL rather than loosening it.
9. Size just below then just above opencode's self-compaction line (230144) →
   no self-compaction, then exactly one; turn still `finished`.
10. Nothing after a compaction → `context()` unknown (not an old number).
11. Reports the window → `context().size == 262144`.

## Usage mapping observed

`pretend_model.py` returns OpenAI `usage` with `prompt_tokens`,
`completion_tokens` and `prompt_tokens_details.cached_tokens`. opencode 1.18.20
records `info.tokens = {total, input, output, reasoning, cache:{read, write}}`
where `input = prompt_tokens - cached_tokens`, `cache.read = cached_tokens`,
`output = completion_tokens`, and `total = input + cache.read + output`. Row 2
therefore reports `input=10000, output=5000, cache.read=90000, total=105000`.
