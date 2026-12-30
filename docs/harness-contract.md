# Plugging in a new harness

## What this is

OpenDyno owns the compaction rule: when to compact the session before the next message goes out. A
harness — opencode today, Hermes, Pi or another later — plugs in behind one small contract. The harness states what
it is and what it can do, and exposes a few operations the rule can call. The rule never reads the harness's own
message shapes, field names, error names or event names; it only asks the contract. This page says what a harness
must state, what it must do, and how to prove it.

The rule itself is short. A new build phase always starts compacted. Inside a phase (a problem to fix, a step
handed over again, a roll-back) the agent keeps what it has tried, so compact only when the context is strictly over
the line:

```
used × 100 > line × size
```

Exactly at the line does not compact; one token over does. The line is `BENCH_COMPACT_ABOVE` — a whole number
1–99, or `off` (never compact). Not set means 70. A compaction attempt that fails is retried once; if it fails
again the run ends as an infrastructure fault, never sends anyway. Two self-compactions (ones the harness does by
itself) before one grade end the run. OpenDyno's own compaction never counts toward that stop.

## What a harness must STATE

One statement, plain values, for this harness on this model:

| Field | Type | Meaning |
|---|---|---|
| `name` | text | what the harness is called, e.g. `opencode` |
| `version` | text | read from the **running** harness, not from our build file |
| `reports_size` | yes/no | it can answer `context()` |
| `can_compact` | yes/no | it can do `compact()` |
| `self_compaction` | `reported` / `never` / `unreported` | whether we can count what it does by itself |
| `self_compacts_at` | tokens, or none | its own compaction line for this model |

`self_compaction` has three meanings: `reported` — the harness compacts itself at a known line, so give that line
in `self_compacts_at`; `never` — it never compacts by itself, so no line is needed; `unreported` — it may compact
by itself but won't say when, so OpenDyno can't count those compactions. The statement is believed only after it
passes the conformance test (below), never on its word alone.

## What a harness must DO

The adapter is a plain class with these operations:

| Operation | Returns | Guarantee |
|---|---|---|
| `open(title)` | a stable session handle | the handle never changes, even if the harness renames its own id underneath |
| `send(session, text)` | nothing | accepted, or an error; never sent twice |
| `state(session)` | `busy` or `idle` | **`idle` means it will do nothing more by itself.** Retrying, waiting, compacting and continuing by itself are all `busy` |
| `ended(session)` | `Ended(status, text)` | `status` is `finished`, `error` or `aborted`; `text` is the error text for the last turn only |
| `context(session)` | `Context(used, size)` | tokens, or `None` for unknown; a **finished** turn without a size raises `TurnSizeMissing` and ends the run |
| `compact(session)` | `CompactResult(status, reason, used_before)` | ONE attempt, waits until it is over; `status` is `completed` only with proof from the harness; never starts another turn; the session is `idle` afterwards, also when it failed |
| `self_compactions(session)` | a list of `SelfCompaction(size_before, duration_ms)` | the completed **unasked** compactions in this session, oldest first; it only grows; `None` for a number the harness doesn't give |
| `abort(session)` | nothing | the session is `idle` afterwards |

### What `used` and `size` mean exactly

`used` is the tokens of the newest **completed** model request in the main session: prompt plus output, cached
tokens and thinking included, as the model server counts them. It is never a sum over several requests, never a
title call, a summary call or a sub-agent. It must come from **after** the latest compaction — if there is no such
request yet, the answer is `None` (unknown), never an old number. A request that was aborted or failed states no
size, so the completed one before it stands. It is not exactly the size of the next request
(that adds the new message and may drop old thinking); the space left below the line absorbs the difference.

`size` is the model's **full** window. A harness that reports a reduced one translates it back in its adapter, so
`size` is always the whole window the model was configured with.

## Capabilities and refusals

What the rule needs depends on whether it is on (a percentage) or `off`:

| Item | Rule on | Rule `off` |
|---|---|---|
| `open`, `send`, `state`, `ended`, `abort` | required | required |
| `context` | **required** | optional; missing: the start screen says not reported |
| `compact` | **required** | not needed; a harness without a compaction command can run |
| `self_compactions` | **required**: `reported` or `never` | optional; missing: the "two self-compactions before one grade" stop can't work, and the start screen says so |
| `self_compacts_at` | required, unless `never` | optional, only shown |

Two things refuse the run before it starts, by name:

- **A missing required item** for the rule in force. The refusal names the item and what to do about it (for
  example, a harness that cannot compact is told to run with `BENCH_COMPACT_ABOVE=off`). Nothing is replaced by
  something else behind the scenes.
- **A percentage at or above the harness's own line.** If the rule's line is 88% of 262,144 (230,686 tokens) and
  the harness compacts itself at 230,144 tokens, the harness would always act first and the rule would never do
  anything. The refusal gives both numbers.

**At cell start, before the first brief**, OpenDyno performs a handshake: it asks the running harness for its
version and its window, and compares them with what was confirmed at start. A difference stops the run. This costs
no model tokens.

## How to prove it

The conformance test runs a real harness against a scripted pretend model server — no real model, no cost, exact
numbers — and checks eleven rows:

1. A normal answer ends `idle`, `finished`.
2. Two requests in one turn: 60,000, then 100,000 prompt (90,000 cached) plus 5,000 output — `used` is 105,000, not the sum, not without the cache, not without the output.
3. A request fails once with 503, then answers — `state` is `busy` the whole time.
4. A request is refused for good — `ended` is `error`, with its text.
5. A turn stops mid-answer and is aborted — `ended` is `aborted`; the size is the last true one.
6. A compaction is answered — `completed`; the next request is really smaller; the handle is the same; no extra turn.
7. A compaction breaks off or fails — `failed` with a reason, and the session still works.
8. A compaction is never answered — `failed` at the time limit; the session is idle afterwards.
9. A size is reported just below, then just above the harness's own line — no self-compaction, then exactly one; the turn still ends `finished`.
10. Nothing follows a compaction — `context()` is unknown, not an old number.
11. The window is reported — `size` equals the window we configured.

Rows 6 to 8 are left out for a harness that states it can't compact; that harness runs only with the rule off.
The conformance test for opencode lives in `tests/conformance/opencode_11820/`.

> The opencode 1.18.20 adapter passes all eleven. Row 8 is the adapter's own work: left alone, opencode goes on
> retrying a compaction that never answered, so the adapter aborts it before it says `failed`.

For our own fast tests the rule is proven against a **fake harness**: a small class with the same operations and a
scripted list of sizes and endings — no Docker, no network. It covers the rule's cases: 69.9%, exactly 70%, 70%
plus one token, unknown, `off`; the same behaviour for build, repair, roll-back and board phases; a compaction
that fails once, then twice; one asked compaction plus one self-compaction must **not** end the run while two
self-compactions must; no compaction after the last turn; every refusal by name; and the same percentage giving
the same fingerprint, another one a different one.

## Reference implementations

- `harness/harness_contract.py` — the contract itself: the statement fields, the result types, and
  `check_capabilities(stmt, pct=..., size=...)`, which returns the refusals and warnings described above.
- `harness/adapters/opencode_harness.py` — opencode's adapter, the worked reference: how its fields map onto the
  contract, how it proves a compaction, and how it reads the running version and window.
- `harness/compaction_rule.py` — the rule's small arithmetic and `BENCH_COMPACT_ABOVE` parsing.
