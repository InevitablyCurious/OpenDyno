# opencode 2.7.0 conformance test

Proves the opencode adapter contract (`OpencodeHarness` over `ServeClient`)
against the REAL pinned opencode **2.7.0** binary, driven against a scripted
local OpenAI-format pretend model — no real model, no network, no cost.

The binary defaults to
`../programs/opencode-2.7.0/node_modules/@opencode/cli-darwin-arm64/bin/opencode`
beside this repo; override it with `OPENCODE_270_BIN`.

## Run (one command)

```sh
.venv/bin/python tests/conformance/opencode_270/runner.py
```

Rows 1-11 are the base conformance rows; rows 13+ drive helpers and are run
best-effort:

```sh
.venv/bin/python tests/conformance/opencode_270/runner.py --rows 1-11
.venv/bin/python tests/conformance/opencode_270/runner.py --rows 13-34
```

Add `--keep` to keep the temp root (opencode log, config, session DB):

```sh
.venv/bin/python tests/conformance/opencode_270/runner.py --keep
```

Exit code is `0` only when every selected row PASSes (or is CANT); any FAIL
exits `1` and prints the observed value and verbatim error for that row.

## Files

- `pretend_model.py` — re-export shim of `tests.conformance.shared.pretend_model`
  (local stdlib HTTP server speaking the OpenAI Chat Completions wire format,
  scripted per row; version-agnostic).
- `opencode_config.py` — the isolated opencode 2.7.0 config
  (`@ai-sdk/openai-compatible` provider `local-llm-proxy/testmodel`, context
  262144, output 32000, `tool_call: true`; `permission: {"*": "allow"}`) and
  the `opencode serve` child process: fresh temp root for `HOME`, XDG dirs,
  workdir and `OPENCODE_CONFIG`, a per-serve random `OPENCODE_SERVER_PASSWORD`,
  free port, readiness on authenticated `GET /api/session`, process-group
  cleanup.
- `driver.py` — `OpencodeDriver` over the 2.7.0 API (Basic auth on every call,
  `/api/session`, `/api/permission/request`, `/api/session/active`,
  `/api/event`, `POST /api/session/{sid}/permission/{rid}/reply`).
- `runner.py` — shared suite entry point (`suite_main`).

## Isolation

Every run uses a fresh temp root and free ports allocated by
`harness.free_port.allocate_free_host_port`. The child opencode gets its own
`HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, `XDG_STATE_HOME`,
`TMPDIR`, workdir, `OPENCODE_CONFIG` and `OPENCODE_SERVER_PASSWORD`;
`srv.stop()`/`model.stop()` run in `finally` (SIGTERM then SIGKILL to the child
process group). Nothing touches the control plane, the board, the proxies,
oMLX, containers or `runs/`.

## Row 8 injected limit

Row 8 ("never answers the compaction") needs the compaction timeout to fire
without waiting 20 minutes. The driver patches
`harness.serve_client.COMPACT_TIMEOUT_S` **and** the adapter module's imported
`COMPACT_TIMEOUT_S` to **4.0 seconds** for that single `harness.compact()` call
only (both restored in `finally`). The production value in
`harness/serve_client.py` (`COMPACT_TIMEOUT_S = 1200.0`) is never changed.
