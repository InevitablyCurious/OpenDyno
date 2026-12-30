# Golden request captures

This directory holds a **capture rig** that records every model-facing request the
OpenDyno challenge runner sends through `opencode serve`, plus the golden JSON files
produced by running it. The golden JSON is a **reference**: diff a future
(version-bumped) run against it to see exactly how the model-facing surface changed.

No production code is modified here. Everything lives under `tests/conformance/golden/`.

## What the rig captures, and how

The rig runs the **real** pieces and scripts only the ones that cannot run on the host:

- **Real `ChallengeRunner`** (`harness/adapters/challenge/runner.py`) — the actual
  benchmark loop: the build phase drives, the grader loop, the feedback/repair rounds,
  the recovery classification and the compaction send-point rule.
- **Real host `opencode serve`** process, launched by `serve.py` from whatever binary
  is resolved (see [Re-running](#re-running-against-a-newer-opencode-eg-270)). It is
  isolated under a fresh temp root (`HOME`, XDG dirs, `opencode.json`, workdir, log);
  nothing touches the control plane, the board, proxies, containers or `runs/`.
- **Real scripted pretend model** (`tests/conformance/shared/pretend_model.py`) — a
  local HTTP server speaking the OpenAI Chat Completions wire format. It answers from
  a per-scenario script and records every request it receives.
- **Scripted seams only** (patched late-bound on `harness.adapters.challenge`, see
  `rig.py` `patch_seams`):
  - `DockerCell` → `HostOpencodeCell`, a host stand-in that starts the real
    `opencode serve` instead of a Docker container.
  - `_run_gate_report` → `scripted_grader`, a list of `PASS`/`FAIL` verdicts, because
    the real grader runs in a Docker image that is not available here.
  - Docker residue checks and `docker rm -f` are no-ops.

So every piece of model-facing text comes from the runner's Python code plus the real
opencode binary; only the grader verdicts and the model's answers are scripted.

### Moments

Every harness prompt sent through `ServeClient.send_prompt` is recorded with a semantic
**moment** label and the model request count *before* it was sent (`rig.py`
`RigState.record_prompt_marker`). `export.py` tags each recorded request with the last
marker that preceded it:

| moment label | what it labels |
| --- | --- |
| `phase-K-build` | the phase-K build prompt (matched from the build-step header) |
| `phase-K-build-handover-N` | the N-th unbuilt-nudge re-drive of phase K |
| `phase-K-feedback-attempt-A` | the A-th feedback/repair prompt of phase K |
| `recovery-<kind>` | one of the recovery nudges (`cut-off`, `cap-cutoff`, `connection`, `loop`, `stall`) |
| `compact-<phase>` | opencode's `POST /session/{sid}/summarize` model request (a compaction), labeled with the drive phase whose send point asked for it: `compact-initial-chunk-2` (new build phase) or `compact-feedback-1` (in-phase feedback round over the line) |

A compaction is the harness's own send-point call: `_compact_before_send` →
`compact_if_needed` → `should_compact` (`harness/compaction_rule.py`). A new build
phase always compacts when the session holds more than 0 tokens; inside a phase it
compacts only when the context is **strictly** over the line
(`used * 100 > line * size`). The harness then posts `/session/{sid}/summarize`, which
is a real model call: opencode sends the summarization prompt
(`You are a context summarization agent…` + `Here is the conversation so far: …`) to
the same pretend model, and persists a completed `summary: true` assistant message.
That summarize request is captured in the golden JSON under its `compact-*` moment.

## Golden data schema

Each file under `data/` is:

```json
{
  "scenario": "<scenario name>",
  "requests": [
    {
      "seq": 2,
      "t_ms": 0,
      "moment": "phase-1-build",
      "seq_within_moment": 1,
      "method": "POST",
      "path": "/v1/chat/completions",
      "model": "testmodel",
      "messages": [ ... ],
      "tools": [ ... ],
      "time": 1767...
    }
  ]
}
```

Per request:

| field | meaning |
| --- | --- |
| `seq` | the pretend model's global request sequence number (includes `GET /models`, so the first chat request is usually `seq=2`) |
| `t_ms` | milliseconds since the first recorded chat request |
| `moment` | semantic label of the harness prompt (or compaction) that preceded the request |
| `seq_within_moment` | 1-based counter within one moment (a tool-call follow-up shares its moment with the tool-call request) |
| `method` | HTTP method (`POST`) |
| `path` | request path (`/v1/chat/completions`) |
| `model` | the `model` field the request carried |
| `messages` | the full OpenAI `messages` array the model saw (system, user, assistant, tool) |
| `tools` | the tool surface the model saw. A normal request exposes the opencode 2.7.0 tool list; opencode 2.7.0 also sends its tool array on the summarize request (the previous opencode version sent `null` there) |

`GET /models` catalog probes and non-JSON bodies are skipped by `export.py`
`recorded_requests`. One golden file is written per scenario to `data/<scenario>.json`.

## Scenarios

12 scenarios (`run_capture.py` `SCENARIOS`), grouped as 3 phase + 7 recovery +
2 compaction:

### Phase scenarios (3)

| scenario | scripted verdicts | what it proves |
| --- | --- | --- |
| `phase-pass-at-once` | `PASS` | The phase-1 build prompt with the model calling the real `write` tool (creating `src/engine.ts`) and the follow-up answer: one clean pass, two build-moment requests. |
| `phase-fail-then-pass` | `FAIL`, `PASS` | A failed grade produces the real first-round feedback/repair prompt (GOAL/PROBLEM preamble, team header, failure line, constraints) before the pass. |
| `phase-fail-again` | `FAIL`, `FAIL` | A second failure produces the repeat-round feedback prompt (`it still doesn't come to 167`); stops after `feedback-2`. |

### Recovery scenarios (7)

| scenario | what it proves |
| --- | --- |
| `recovery-step-without-code` | A plain answer with no tool call leaves `_code_state` unchanged, so the harness prepends the **unbuilt nudge** and re-drives (two handovers). |
| `recovery-cut-off` | A 400 relay stream death (`relay_stream_incomplete`) is classified terminal and re-driven with the `cut-off.md` resume nudge. |
| `recovery-cap-cutoff` | `finish_reason=length` at the 32,000 output cap → `cap-cutoff.md`. (Best effort: skipped if this transcript shape cannot be produced.) |
| `recovery-dead-connection` | A provider-outage error is classified terminal; after the service wait comes back, the drive continues with `connection.md`. |
| `recovery-loop-error` | A 400 `relay_loop_detected` error → `loop.md`. |
| `recovery-hung-command` | A bash tool call running past the lowered stall bound → `stall.md`. |
| `recovery-service-off` | The same provider outage with the service never coming back: the capture stops during `_wait_for_service`, before any nudge is sent to the model. |

### Compaction scenarios (2)

| scenario | what it proves |
| --- | --- |
| `compact-before-phase` | With `compact_line=70`, phase 1 builds clean and passes; phase 2's `new_phase=True` drive fires `POST /session/{sid}/summarize` **before** its build prompt. The golden JSON carries the summarize request as `compact-initial-chunk-2` (system: context summarization agent; user: the conversation wrapper) followed by the `phase-2-build` request. Stops after `initial-chunk-2`. |
| `compact-above-line` | With `compact_line=70`, phase 1's follow-up reports ~190,200 tokens (above the line 70 × 262,144 / 100 = 183,500.8; below opencode's own self-compaction line 222,823 = 85% of the context window). Grade 1 `FAIL` starts the feedback round; its send point (`new_phase=False`) sees `used*100 > line*size` and summarizes **before** the feedback prompt. The summarize request is `compact-feedback-1`, ordered before `phase-1-feedback-attempt-1`. Stops after `feedback-1`. |

`run_capture.py` validates every request (moment, `t_ms`, messages, tools/schema),
checks the recovery nudge texts, the compaction request content and ordering, the
`step=self-compact status=compacted` progress line, each scenario's expected moment,
and that no output contains a forbidden version string.

## Re-running against opencode 2.7.0

The rig targets opencode 2.7.0: it starts whatever binary `OPENCODE_BIN_PATH` points
at (default: the bundled 2.7.0 binary at
`<repo>/../programs/opencode-2.7.0/node_modules/@opencode/cli-darwin-arm64/bin/opencode`).

1. The default binary is the 2.7.0 host binary above; no path needs to be supplied.
   To use another build, set `OPENCODE_BIN_PATH` to it.
2. Run the whole suite from the repo root:

   ```sh
   OPENCODE_BIN_PATH=/absolute/path/to/2.7.0/opencode \
     .venv/bin/python tests/conformance/golden/run_capture.py
   ```

   (The rig sets `BENCH_CONTROL_PROXY_URL` and `BENCH_PROXY_PURPOSE` itself for the
   pretend model, and restores any prior values afterwards — no proxy or env setup is
   needed.)

3. The run regenerates every file in `data/` for the scenario list and prints a
   per-scenario report plus `RESULT: PASS (all 12 scenarios verified)` when every
   validation passed. To run a subset, pass scenario names:

   ```sh
   .venv/bin/python tests/conformance/golden/run_capture.py compact-before-phase compact-above-line
   ```

4. **Diff the new golden JSON against the reference golden JSON.** The reference in
   `data/` (captured on the pinned opencode version) is what a 2.7.0 run is compared
   against: same file names, same moment sequence, same `messages`/`tools` surface
   unless 2.7.0 intentionally changed it.

### Version-sensitive piece

`build_opencode_config` in `serve.py` writes the isolated 2.7.0 `opencode.json`
(top-level `$schema`, `model`, an `@ai-sdk/openai-compatible` provider block with
`options.baseURL`/`options.apiKey`, model `limit` + `tool_call: true`, a
`permission` block whose helper gate key is `subagent`, and
`compaction.background: false` matching the production worker config so the
engine's background compaction pass does not pre-empt the harness's send-point
compaction). `OpencodeServeProcess` also
sets a per-serve `OPENCODE_SERVER_PASSWORD` and checks readiness with Basic auth
(`opencode:<password>`) on `GET /api/session`. That config schema and auth handshake
are the parts of the rig that change between opencode versions. If a new version
refuses to start or loads a different provider shape, adjust `build_opencode_config`
(and the launch flags in `OpencodeServeProcess.start`) and note the change; the rest
of the rig (the runner, the pretend model, the export and the moment markers) is
version-neutral.

Two other version-dependent surfaces worth knowing when reading a diff:

- The summarize prompt wording is opencode's. `run_capture.py` checks that the
  summarize request is opencode's summarization call (the previous opencode
  version: a dedicated summarization system prompt plus a `Here is the
  conversation so far:` wrapper; 2.7.0: the normal agent system prompt plus a
  `You MUST summarize the conversation above` user message) and that its
  immediate user message is not the build header / feedback preamble, so a
  reworded prompt is flagged rather than silently accepted.
- opencode's own self-compaction threshold (85% of the context window) is why
  `compact-above-line` keeps its ~190k-token context below it; if a version changes
  that arithmetic, re-check the numbers before regenerating.

## Files

- `serve.py` — isolated opencode config, state dirs, and `serve` child process.
- `rig.py` — host seams, scripted grader, drive wrapper, `run_capture()` entry.
- `scenarios.py` — `ScenarioSpec` (verdicts, stop point, model script, `compact_line`,
  expected moment) and the 12 scenario definitions.
- `export.py` — turns the pretend model's recorded requests into golden JSON.
- `run_capture.py` — runs the scenarios, validates, writes `data/*.json`.
- `data/` — the golden JSON references.
