# The live event stream

**One append-only file per run. The benchmark's only live surface for a UI.**

```
runs/<tree>/<provider>/<model>/run-<n>/variantA/cell-0000/live.jsonl
```

**One stream per CELL, beside that cell's own artifacts** — the harness opens it
in `ChallengeRunner.run_cell` via `LiveStream.for_run(run_dir)`, where
`run_dir` is the cell directory. This file said `runs/<run-id>/live.jsonl` until
2026-08-29, and both dashboard readers believed it: they joined the filename
onto the campaign directory (the one holding `manifest.json`, above the cell),
opened a path that never exists, and reported *"no live.jsonl yet"* for
the entire life of every run — a reason indistinguishable from a run that never
wrote one. **Readers must resolve the path, never construct it**;
`control/board/sources/_runtime.mjs::cellLiveStreamPath` is the one resolver,
addressed by the cell (`run_dir`, `sequence_index`) — never "the newest stream
in the campaign", which changes with every write whenever several models each
have a cell in flight (the serial gate is per model: one cell in flight per
model, and different models may run concurrently) — and
`scripts/bench_preflight.py::check_live_stream` blocks a launch when any cell's
stream on disk does not resolve from that cell's own address.

Every panel that wants to show something *while a run is happening* reads this
file and nothing else. It exists because the alternative — reading
`manifest.status.jsonl` and `predicate-outcomes.jsonl` — cannot work: the first
is appended once per **completed cell**, and the second is written after the
**whole campaign exits**. Both are post-mortem artifacts. Asking them to be live
is what made the learning panel read `unresolved` for entire runs and held the
gate wall to one update per cell.

## The contract is backend-neutral

The stream is the same for any change put on the dyno: a reader never needs to know
what was changed to read a cell's record.

## Envelope

Every line is one JSON object.

| Field | Always | Meaning |
|---|---|---|
| `v` | yes | Envelope version. `1`. Bumped only for a breaking change. |
| `ts` | yes | Unix ms when the record was emitted. |
| `kind` | yes | One of the core kinds, or `ext`. |
| `run_id` | when known | The run this belongs to — the harness `run_label` (`cumulative-{seq:04d}-{variant}-{model}`), NOT the control-plane launch-record `run_id` (a uuid, now durable — it names the launch record `runs/<tree>/launches/<run_id>.json`) nor `manifest.run_id` (the manifest parent-dir basename). |
| `cell_seq` | on cell-scoped records | Which cell in the campaign. |
| `session_id` | on cell-scoped records | **The join key.** Present from `cell.start`. |

Unknown fields are ignored by readers. Adding a field or a core kind is **not**
a breaking change; readers must tolerate both.

## Core kinds — the harness owns these

| `kind` | Emitted when | Carries |
|---|---|---|
| `run.start` | campaign opens | `task`, `roster` |
| `cell.start` | before any work in a cell | `cell_seq`, `session_id`, `variant`, `model`, `helper_view` (`"screen"` for opencode, `"text"` for Hermes, `"none"` for Pi), and for an opencode cell `serve_host_port`, `serve_url` (a Pi or Hermes cell has neither) |
| `phase.start` | a build chunk or feedback round opens | `phase`, `phase_total` (the whole number of phases in the run's plan), `context_window` (the model's, in tokens) |
| `gate.result` | **one gate produces a verdict, at the moment it does** | `id`, `status`, `attempt`, `duration_ms` |
| `attempt.end` | a feedback round closes | `attempt`, `verdict`, `conformed`, `failed`, `told`, `withheld`, `unevaluated`, `stage`, `stage_name` |
| `piece.commit` | a piece turn's worktree is committed (model first, harness if it left changes) | `who`, `from_commit`, `to_commit`, `turn_kind` |
| `piece.good` | a piece phase passed and was tagged/snapshotted good | `tag`, `commit`, `who` |
| `piece.rollback` | a piece broke an earlier one and rolled back | `who`, `from_commit`, `to_commit`, `reason` |
| `pause.start` | an operator pause opens | `pause_kind` (`round`\|`final`\|`rollback`\|`instrument-fault`), `attempt`, `max_attempts` (always `null` — there is no round cap) |
| `pause.end` | an operator pause is released | `pause_kind`, `attempt`, `held_s` (this pause's seconds) |
| `cell.end` | cell reaches a terminal state | `verdict`, `terminal_reason` |
| `backend` | a backend announces itself | `ns`, `name`, `version` |
| `heartbeat` | **every 15s while a cell is live** | `phase`, `attempt`, `since_ms` |
| `compaction` | a compaction is over, written **after** the result | `who`, `status`, `size_before`, `line`, `duration_ms` |
| `helper` | **as it happens** — a helper starts, ends, or has worked for another quarter of a minute; and one whole-truth line for every helper when the turn is over | `helper_id`, `round`, `parent_id`, `name`, `agent`, `model` (the model that answered this helper's newest request, as the harness reported it; null = unknown), `level` (1 = the lead's direct helper, 2 = a helper's helper), `state`, `started_at`, `ended_at`, `used`, `size`, `tokens` (the helper's own transcript metrics `{input, output, reasoning, cache_read, cache_write, turns}`, plus `cost_usd` when known; absent/null when unknown), `error`, `lead_waiting`; `session_id` is ALWAYS the lead's |
| `review` | **as it happens** — a background review starts (`working`) and ends (`finished`), or is cut (`cut`) — superseded by the next message, aborted, or the 10-min hold | `state`, `started_at`, `ended_at`; `session_id` is the lead's |

`gate.result` is per gate, per attempt, **as it happens** — that is what lets a
gate wall fill in during a run rather than snapping to a finished state at cell
end.

> **`helper` is written while the turn goes on, and once more when it is over.**
> A watch beside the wait looks who works every two seconds
> (`harness/helpers_watch.py`): a helper that starts or ends gets its line then,
> one that goes on working gets one every quarter of a minute, one that hasn't changed gets
> none. When the wait comes back, every helper gets one whole-truth line. The
> newest line wins — a lost line is healed by the next. `tokens`
> is what the helper has used so far, summed over all its calls: `{input, output,
> reasoning, cache_read, cache_write, turns}`, plus `cost_usd` only when the
> harness put a price on it itself; the key is absent (or null) when unknown — never 0 and
> never a guess. The helper's own id is `helper_id`; `session_id` is always the
> lead's.

> **`compaction` is written after the result, both kinds.** `who` is `opendyno`
> (OpenDyno asked for the compaction) or `harness` (the harness compacted
> itself, unasked). `status` is `done` or `failed` for an asked compaction; a
> harness self-compaction is always `done` (a failed self-compaction is not
> observable and is never invented). `size_before` is the token count before it,
> `line` is the rule's percentage (an int) — the key is ALWAYS present and is
> `null` only when the rule is off — and `duration_ms` is how long it took. For the
> harness's own, size and time are the harness's numbers; one it doesn't give is left out.

> **`method` marks a troubleshooting round.** On a troubleshooting round (any
> round after a phase's first build grade), `gate.result`, `attempt.end`,
> `phase.start`, `piece.rollback` and the attempt report each carry
> `method: "roll-back"` or `method: "non-roll-back"`; a build round carries no
> `method`. `roll-back` means this round rolled the build back to the last good
> tag and rebuilt, `non-roll-back` means ordinary feedback — so a reader can
> tell at a glance whether a round rewound or just asked for changes.

> **`run.models` is per-model token totals.** Beside `run.tokens` (whole-DB,
> five categories) and `run.helpers` (the helpers' share: the same five
> categories plus `turns`, null when the cell had no helpers), the board's
> status-stream source carries `run.models`: the per-model breakdown read
> verbatim from `cost.json` `phases.total.models` (each model ->
> `{input_tokens, output_tokens, reasoning_tokens, cache_read_tokens,
> cache_write_tokens, turns, agents, price}`), null when the stamp carries none.

> **`serve_url`/`serve_host_port` is the agent attach, not the built app.** On
> `cell.start` those fields name the cell's opencode AGENT live-view (the
> `opencode --server` endpoint) — not the graded backgammon app. The built app's
> live address is persisted only in the play registry (`runs/servers/<pid>.json`
> → `GET /api/play`) after an operator clicks Play. Do not wire "view the built
> app" to `cell.serve_url`. (And `attempt.end`'s `told`/`withheld`/`unevaluated`
> are the three repair counts; the board surfaces only `withheld`.)

> **A Pi cell has no opencode serve — its screen is control's read-along, not the
> harness's.** Pi's lead runs over one RPC stdio stream inside the cell
> (`harness/adapters/pi_harness.py`), not an `opencode --server` endpoint, so a
> Pi cell's `cell.start` carries no `serve_url` or `serve_host_port`. The start's
> harness data says `helper_view: "none"` — the harness has no native screen
> surface and no opencode event feed to subscribe to. The live records in
> `live.jsonl` are written by the harness itself (`harness/live_stream.py`) for
> all three harnesses, so a Pi cell still has its phases, gates, helpers,
> compactions, heartbeat and end there — and those are what the board shows for
> it. Per-helper context flows through the same `helper` records as opencode:
> each carries the helper's `used` and `size`, folded by the board's timeline.
> The run's neutral agent-event transcript (`agent-events.jsonl`) is fed two
> ways: control folds an opencode cell's `/api/event` subscription into it
> (`control/cell-feeds.mjs`), while for a Pi cell — which has no such
> subscription — the harness reads Pi's RPC stream host-side and appends the
> same neutral BoardEvent rows itself (`harness/agent_events.py`): the lead's
> `session.step.started` and `session.step.ended` rows carrying
> `context: {sent, used}` for the PROGRESS context curve, and
> `session.tool.called`/`session.tool.success`/`session.tool.failed` and
> `session.reasoning.delta` rows for the agent-event feed.
>
> **A screen for a no-screen harness is control's, decided in one module.**
> `control/screens.mjs` answers, for every harness and agent, a `mode` — `screen`,
> `text` or `none`. A Pi lead reads along on a private copy of its session file
> inside the cell (opened with the full `pi-coding-agent` bundle path, a private
> models.json at a dead baseUrl and `PI_OFFLINE=1`, so it makes zero model
> requests and never writes the run's file); a Pi helper has no session file, so
> its steps are shown as text from the lead session's recorded
> `toolResult.details.results[].messages[]`. `/api/tui` answers a `mode` and the
> board renders on `mode` alone — the old `helper_view === "screen"` gate is
> gone; `harness` and `helper_view` still ride the wire as facts but nothing
> branches on them. `cell-feeds` no longer flags a running no-serve cell as
> disconnected: a harness with no opencode serve is "no fault yet", and
> `connected` goes false only when a feed actually faulted.

> **`pause.start`/`pause.end` are the operator pause.** The `round` and `final`
> kinds are the dev-mode pause-after-grade (WO-PAUSE-AFTER-GRADE): `round` fires
> after a graded pass (before the feedback is sent), `final` fires once at run
> end, and both are emitted only when the run's `pause_after_grade` flag is on,
> so a normal run never sees them. The `rollback` kind is a piece phase's
> `"rollback": "ask"` pause — it fires even when the run does not pause after
> every grade, and releasing it sends the roll-back line and continues.
> `instrument-fault` fires when the harness cannot tell whose fault a failure is:
> the model is told nothing and the operator is asked. Releasing the pause grades
> again — it never ends the run and never voids it; only stopping the run ends
> it. Both the `rollback` and `instrument-fault` pauses carry `why` in the
> operator-pause hold record (hold-ui.json), not in the live record itself.

## Liveness comes from `heartbeat`, and from nothing else

Every other kind marks a **transition**, and transitions are precisely what a
wedged cell stops producing. A stream of them can say what happened; it cannot
say whether anything is still happening. One build phase has been observed
running **86 model turns** without emitting a transition record of any kind.

Before this kind existed, four surfaces each invented their own liveness proxy
out of whatever was within reach:

| Surface | Proxy it invented | How it lies |
|---|---|---|
| header status | harness log mtime | silent for whole build phases |
| Episode ticker | serve event feed | gaps between mapped events; reconnects |
| `can_start` gate | `ps` scan | cannot tell working from wedged |
| TUI mirror | `Boolean(this.child)` | the capture's liveness, not the cell's — a dead attach client still holds a child until it exits, and a text/none agent has no screen capture to report at all |

All four answer a different question from the one being asked, and the first
one put `CELL STALLED — SILENT 21:49` in the header of a cell that was mid-turn
with its own event ticker scrolling beside it.

**The harness is the only component that knows whether it is mid-drive,
mid-grade, or stuck.** So it says so on a fixed clock, and every consumer reads
that one record. `stalled` then means *the heartbeat stopped*, which is true by
construction.

> **Resolved (WO-HDR-FIX-01) — the dashboard migrated.** The topbar was the one
> documented exception, and it is gone. The dashboard no longer derives
> `stalled` from the launch log's mtime: `control/board/sources/run-log.mjs` now sets
> `state: terminal ? "complete" : "running"` and keeps `log_silent_s` as a debug
> fact with **no rendering verdict**. `reconcileRunLiveness`
> (`control/board/run-liveness.mjs`) now consumes the producer's `state` in both
> directions — a stated stall lands carrying `heartbeat_age_s` as the verdict
> evidence, a live verdict corrects a board-claimed stall, and a dead process
> still overrides — and the STALLED chip renders `heartbeat_age_s`, never
> `log_silent_s`. A live-but-quiet cell (a long build phase) now stays `running`
> while its log silence climbs.

Three rules for a reader:

1. **A fresh heartbeat means alive.** No other signal may override it.
2. **A stale heartbeat means stalled.** 15s against a 900s threshold is 60
   missed beats — a slow disk or a GC pause cannot reach it.
3. **NO heartbeat in the stream means UNKNOWN — never stalled.** A cell from a
   harness that predates this kind, or one whose stream could not be written,
   has not reported anything. Asserting a wedge from its absence is how the
   defect above happened. Absence is its own state, exactly as it is for
   `state: "unavailable"` on the stats surface.

## Extension records — anyone owns these

```json
{"v":1,"ts":1787938355696,"kind":"ext","ns":"acme.plugin",
 "type":"insession.capture","session_id":"ses_abc",
 "data":{"marks":3,"trajectories":1}}
```

- `ns` — your namespace. Use a dotted name you control (`acme.plugin`,
  `acme.recall`). Two backends can run side by side without collision.
- `type` — your event name, scoped inside your `ns`.
- `data` — **opaque**. The harness does not read, validate, or promise anything
  about it. That opacity is what lets you ship telemetry the benchmark has never
  heard of.

A UI renders namespaces it recognises natively and unknown ones generically, so
a third-party backend gets on screen without patching the benchmark **or** the
dashboard.

## How a backend joins

The harness exports the path into the cell environment. Anything that can append
a line can participate, in any language:

| Variable | Meaning |
|---|---|
| `BENCH_LIVE_STREAM` | Absolute path to the stream. **Absent means no telemetry is wanted — carry on, do not error.** |
| `BENCH_LIVE_STREAM_NS` | The namespace to stamp. Lets an operator run two backends without either hardcoding a name. |

```python
import json, os, time

path = os.environ.get("BENCH_LIVE_STREAM")
if path:
    rec = {
        "v": 1,
        "ts": int(time.time() * 1000),
        "kind": "ext",
        "ns": os.environ.get("BENCH_LIVE_STREAM_NS", "acme.recall"),
        "type": "recall.served",
        "data": {"hits": 3},
    }
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
```

Python callers inside the harness can use `harness.live_stream.LiveStream`
(`LiveStream.from_env()` returns `None` when the variable is absent).

## Rules that are not negotiable

1. **Telemetry never kills a run.** Every write is best-effort. A failed write is
   dropped and counted, never raised.
2. **Append-only, one JSON object per line.** No rewrites, no truncation, no
   seeking. A run that dies mid-cell leaves a valid prefix, not a corrupt file.
3. **One line per write**, opened `O_APPEND` and flushed, so the harness and any
   number of backends interleave whole lines instead of shredding each other's.
4. **`session_id` is on the first line of a cell.** It is the join key for every
   consumer, and consumers guessing it is the exact defect this replaces.
5. **The stream lives with the run artifacts, never inside a change's own state
   directory** — hosting it there would make the cell go dark and hide the one
   surface meant to show it while it runs.
