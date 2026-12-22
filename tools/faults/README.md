# Fault-Plant Suite

Plant a spec fault into a copy of the golden backgammon game, grade the copy
with the REAL grader using the phase's own check selection, render the actual
told sentence (first AND repeat) with the harness's own code, and assert the
expectation. One command, data-driven, additive.

## One command

```bash
python3 -m tools.faults
```

Runs the whole catalogue across the three backend phases (engine, AI, server)
plus the board and piece phases when asked for, and prints a per-row verdict
plus a summary. Options:

- `--phase {engine,ai,server,board,piece,all}` — restrict to one phase (default
  `all`). `--phase all` deliberately stays engine + AI + server; the board phase
  is OPT-IN with `--phase board` (see "Board phase (part B)") and the piece
  phase with `--phase piece` (see "Piece phase").
- `--id ROW_ID` — run a single row (a board row needs `--phase board --id <ID>`
  and a piece row `--phase piece --id <ID>` — `--id` alone does not load the
  board or piece catalogues).
- `--jobs N` — rows graded concurrently (default `min(4, cpu)`).
- `--server-jobs N` — max concurrent server-phase rows (default `2`; each
  server row boots a server, runs Playwright conformance, and launches
  chromium). Never more than `--jobs`.
- `--board-jobs N` — max concurrent board-phase rows (default `3`, ~2 h for the full phase; each board
  row boots a server and renders chromium and takes minutes). Never more than
  `--jobs`.
- `--timeout SECONDS` — per-row wall-clock timeout in seconds (default per
  phase: `180` for engine/AI/server, `900` for board, `300` for piece; `0`
  disables).
- `--strict` — an XPASS (a known finding that now passes) fails the exit code.
- `--keep` — keep the planted copies under `tools/faults/.work` (gitignored).
- `--json-out PATH` — also write a JSON list of per-row results.

The fast tier (engine + AI rows, no browser) is the pytest entry
`tests/test_fault_plants_fast.py`: one test per row, collected by default.

## Concurrency model

Rows are graded in THREE isolated tiers, never mixed. The fast tier (engine + AI
rows, no browser) runs first on a pool of `--jobs` workers, submitted in
catalogue order; once every fast future has been consumed and that pool has
exited, each fast-tier grader's process group is checked once and, if it still
holds a live member, killed by process group (and its whole tree) and logged as a
straggler. Only then does the server tier start, in its OWN pool of
`--server-jobs` workers (default `2`, and never above `--jobs`), submitted in
catalogue order and reaped the same way when it drains. Only after the server
tier has drained does the board tier run, last, in its own pool of
`--board-jobs` workers (default `3`, never above `--jobs`), reaped the same way.
A server or board row therefore never shares the machine with a batch of
fast-tier graders. (Phase isolation is hygiene, not the root-cause fix: the
intermittent `SERVER-STATE-LASTROLL` stall survives isolation and is PORT-BOUND —
see "The port-bound stall" below.)

There is no shared semaphore any more: each tier's pool bounds its own
concurrency, and `--server-jobs` / `--board-jobs` are simply those pools' sizes.
Every row is graded exactly once, up front, and the results stay in catalogue
order (result at position `i` is for `rows[i]`), so a row's verdict does not
depend on which pass it lands in.

Teardown. The grader runs in its own session (`start_new_session=True`), so its
PID is also its process-group id, and that id travels back with the row's grade.
On the timeout path the runner SIGKILLs the grader's whole process group — the
`node report.mjs` process plus every child it spawned, including detached
vitest/playwright workers — while the grader is still alive, so its PID is still
valid. On a normal exit the grader tears down its own children (server stop +
per-runner group reap); the runner then performs one honest drain per phase,
after that phase's pool has fully drained: `ps -axo pgid=,stat=` names every
member of the row's group, and a group with any NON-ZOMBIE member left is killed.
That zombie check is the point — a SIGKILLed child still answers
`os.kill(pid, 0)` until its parent reaps it, so a bare `killpg(pgid, 0)` probe
would report a lingering zombie as alive.

## Board phase (part B)

The board phase is the fourth phase, and it is OPT-IN.
`python3 -m tools.faults --phase board` runs the board catalogue; `--phase all`
does NOT include it. Part A's engine + AI + server contract (132 rows) is
deliberately unchanged, so a default run stays exactly what it was.

Board rows carry `layer` (an int `1`..`3`) and grade with BOTH the grader's
`--layer N` and the row's cumulative `--checks-file` (the 92-id backend union,
written by `run_grader`); the grader's scope is the UNION of the two
(`grader/gate-results.mjs` `gateInScope`: the layer puts the page gates in
scope, the checks file carries the backend set — a checks file does NOT subsume
the layer). The grader grades
layers 1..N and reports gates above `N` as `not_graded`. The four board phases
map to a layer: phase-plan index 4 → layer 1, 5 → layer 2, 6 → layer 3, 7 →
layer 3.

Board rows run in their own slow tier, after the fast (engine/AI) and server
tiers, on a pool capped by `--board-jobs` (default `3`, never above `--jobs`).
They never share the machine with the fast graders and never run at `--jobs`
concurrency — a board row runs conformance + backend + frontend in one grader
process and takes minutes.

**Deadline.** A board row's per-row timeout defaults to 900 s, not the 180 s of
engine/AI/server rows, because that one grade runs all three parts. The number is
not a guess: 12 of 174 healthy grades in the corpus took over 60 s (a cluster at
~71.5 s, one 104 s, two at 376 s and 642 s), and a 60 s deadline blanked three.
The evidence is the conformance-budget comment in `grader/report.mjs` (commit
`a7ce409`).

**Split loader.** Board rows do not live in one catalogue file. They are split
one file per phase — `catalogue/board-l1.json`, `board-l2.json`,
`board-l3.json`, `board-wire.json` — so four authors can write beside each other
without touching one file. `load_all(["board"])` concatenates every
`catalogue/board-*.json` in sorted filename order.

**Layer-1 baseline.** A real layer-1 build genuinely draws no pieces, but a
golden-derived L1 copy draws its 30 checkers, so the layer-1 F91 gate
(`drawn === 0`) fails and masks whatever the L1 plant should be told by. A row
may set `"baseline": "no-pieces"` (layer-1 board only): the copy is graded with
its checker elements hidden (`display: none`), so the board draws no pieces, F91
passes, and an L1 plant is told by its intended check instead of being masked.
This is phase-honest — it reproduces what a layer-1 build actually does (no piece
rendering) — it is NOT a way to weaken a check.

## Piece phase

The piece phase (`--phase piece`) grades the picture checks for the board
pieces: piece 1 (P101–P110) and piece 2 (the bar and the off tray, graded
P101–P110 plus P201–P210 — piece 1's rules must still hold, plus the bar/off-tray
checks P201–P210). P109 is the board-colour check, P210 the bar+tray colour
check, and P110 the page + frame colour check (flat spec: board `#1E6B4A`, bar
`#4A2C17`, tray `#9C7A54`, page `#0F1720`, frame `#6B4423`; "within 2 steps" =
±2 per RGB channel). It is OPT-IN like board — `--phase all` does NOT include
it. A piece row:

- names its piece checks explicitly in `checks` (a list of P-ids, taken
  verbatim by `PieceAdapter` — no cumulative phase scope, no `layer`);
- carries a `board` field, the page folder under `tools/boards/` (e.g.
  `piece-1/01-light`, `piece-2/01-light`) that `build_copy` overlays into the
  copy's `public/`;
- runs in the board tier (capped by `--board-jobs`), with a 300 s per-row
  timeout (`PIECE_ROW_TIMEOUT_S`), and is NOT retried (only a server-phase
  timeout is retried);
- uses `expect` `pass` / `told` / `unmeasured` (see below); a `told` row
  asserts `text.measured` — phrases matched word-boundary against the runtime
  first line, i.e. what the check measured — rather than `must`.

### No-op plant guard (piece phase)

A piece row that plants a pure-CSS change (`plant.css` only, no `replace`) is
refused up front if it changes nothing in the rendered picture. The guard
(`tools/faults/plant_guard.py`, wired through `grade.py::build_copy(…,
apply_plant=False)` and `run.py::_judge`) builds a baseline copy without the
plant, renders baseline and planted at 1280×800 + 1000×900 + 1440×648
(`plant_snapshot.mjs`, full-page screenshots), and compares the screenshot
sha256 and the `data-testid` inventory — NOT the full DOM, so a legitimate
non-visual plant (a hidden `data-testid="bar"` div) is not refused, and a
testid-removing plant still changes pixels. A no-op plant is reported
`plant_refusal` → FAIL, never retried. The guard applies only to
`phase == "piece"` pure-CSS plants: an empty `{"css": ""}` is exempt, and a
`replace` plant is structurally effective (`_replace` errors unless the needle
occurs exactly once), so neither is refused. `FAULT_PLANT_GUARD=0` disables it.
The snapshot renders the opening page only (no seeded bar/off state), so a
`plant.css` keyed on stateful selectors like `[data-loc="bar"]` /
`[data-loc="off"]` matches nothing and is refused as a no-op — express a P9
size/shape fault as an `app.js` `render()` `replace` instead.

### Colour-fault rows

`catalogue/piece-colour.json` holds the board/tray colour-fault rows: P109
(board colour) and P210 (bar/tray colour) planted with wrong hexes, a
many-colours repeating-gradient, a continuous-gradient fade, and a see-through
rgba. The P110 page/frame colour breaks live in `piece-p110.json` (two
page-colour, two page-fade, two frame-colour breaks + a no-frame PASS row), and
P110 is wired into every piece row's `checks`. Two partly-covered rows (aspect
`covered`, measured "something else lies over") live in `piece-2-breaks.json`;
the pre-existing fully-covered rows stay aspect `none` (buried → "nothing
changed"). The full piece catalogue is 410 rows — the piece-1/piece-2 page and
colour rows (split across `piece-pages/place/presence/shape.json`,
`piece-2-boundary/breaks/pages.json`, `piece-colour.json`), the P110 and
P2-golden rows (`piece-p110.json`, `piece-2-golden.json`), one golden-planted
row per P3–P9 told key plus one good row each
(`piece-3.json`..`piece-9.json`), and the just-inside/just-outside boundary
rows for every `limits.ts` entry.

## The conformance trigger and the state-row wedge

A server row grades through the Playwright conformance runner **because its
check selection names conformance gates, not because the runner is invoked
unconditionally**. `checks: 3` is the cumulative union of phases 1..3, and
phase 3 (`task/backgammon/prompts/phase-plan.json`) names `REQ-BIND/*`,
`REQ-API/*`, `REQ-STATE/state.{x}`, `REQ-STATE/state.off.white`,
`REQ-STATE/state.points.length` and `REQ-DEBUG/*`. Engine (phase 1) and AI
(phase 2) rows name only backend G/E ids, so they never run conformance.
`report.mjs` dispatches conformance only when `phaseSelected("conformance")`
is true — i.e. only when at least one named check is a conformance gate.

Fixed (conformance deadline + row budget). The conformance runner was once
unbounded: it had no `grader/golden-timings.json` entry, so its deadline was the
900 s flat timeout and a wedged runner was never self-reaped. It now runs the
resolved playwright binary directly (not `npx`) under an explicit deadline —
`CONFORMANCE_STARTUP_ALLOWANCE_MS` 20 s + `CONFORMANCE_CEILING_MS` 880 s,
clamped to the 900 s runner timeout (`grader/report.mjs`). The ceiling is
generous on purpose: a healthy conformance in the corpus re-grades can be slow —
12 of 174 healthy grades took over 60 s (a cluster at ~71.5 s, one 104 s, two at
376 s and 642 s) — and a 60 s deadline blanked three of them.

The port-bound stall (open risk). After the backend-file scoping (engine/AI rows
stop booting servers their checks never use) and the capture skip
(`BENCH_SKIP_CAPTURE`), one residual flake remains: under a full run,
`SERVER-STATE-LASTROLL`'s FIRST attempt can still burn its 180 s budget stalling
in `server-path-integrity.test.ts` (the last server-booting file, a fresh server
per `beforeEach`) on repeated `api()` 30 s timeouts. The stall is PORT-BOUND — a
retry on the same port re-stalls (2/2), a retry on a fresh port passes (2/2),
both retries alone. The fresh-port retry (a second `2×len(rows)` allocation) is
what turns the intermittent TIMEOUT into a recovered PASS; two consecutive full
runs are `79 PASS` with one `FLAKE-RETRY` each. The stall's exact mechanism is
UNIDENTIFIED — not the candidate server (a one-line `lastRoll` plant), not
keep-alive (a `Connection: close` header did not clear it), not leaked processes,
not CPU/memory/fd/port exhaustion, not `npx` startup, not phase mixing. The
same family now also hits BOARD rows (two flaked in the 67-row run, one more in
the seven-fix verification) — board rows are NOT auto-retried, so a board
TIMEOUT is a manual fresh-port `--phase board --id <ID>` re-run, never a raised
budget. The suite accommodates it with the retry rather than weakening any row
or check; a
genuine hang is still reaped by the grader's own deadlines (the 6 s `/health`
wait, the 30 s `api()` timeout, and the conformance budget).

## Row schema (`fault-plant-row-v2.2`)

The catalogue is DATA in a per-phase JSON file
`tools/faults/catalogue/<phase>.json` (never `.jsonl` — that extension is
gitignored), except `board`, which is split per layer (see "Board phase (part
B)"). Each file is a JSON array of rows. A row:

| field | required | meaning |
|---|---|---|
| `id` | yes | stable id, unique across the suite (e.g. `ENGINE-BAR-BLACK`); also the pytest test id |
| `phase` | yes | `engine` \| `ai` \| `server` \| `board` \| `piece` \| `class` |
| `board` | piece only | the page folder under `tools/boards/` (e.g. `piece-1/01-light`, `piece-2/01-light`) that `build_copy` overlays into the copy's `public/` |
| `layer` | board only | int `1`..`3`, required for `phase: "board"` and rejected for every other phase — the layer the row grades at |
| `baseline` | no | optional `"no-pieces"` — the layer-1 board baseline only (see "Board phase (part B)") |
| `rule` | yes | one sentence, in words — the rule the row proves |
| `axis` | no | `side` \| `difficulty` \| `none` (default `side`) — which axis the row varies over |
| `side` | axis=side | `white` \| `black` \| `both` \| `n-a` |
| `difficulty` | axis=difficulty | `easy` \| `medium` \| `hard` \| `all` |
| `spec` | yes | doc/code citation (one line) |
| `plant` | yes | how the fault is planted (below) |
| `checks` | yes | which phase selection to grade with (below) |
| `expect` | yes | what must happen (below) |
| `flaky_signature` | no | optional flake signature for the one-retry: `"boot-health-timeout"` (opt in), `null` (never retry), or absent (auto-detect). Never affects the per-row timeout. |

The bump from v2 → v2.1 is ADDITIVE: every existing v2 row remains valid (no
field removed or changed). The bump from v2.1 → v2.2 is ADDITIVE too: it adds
the board `layer` field (an int `1`..`3`, required for `phase: "board"` and
rejected for other phases) and the optional `baseline` field (`"no-pieces"`,
layer-1 board only) — no field removed or changed.

### `axis` (v2)

A row that varies over the side to play uses `axis: "side"` (the default — a v1
row with just `side` keeps working) plus a `side`. A row that varies over AI
difficulty drops `side` and sets `axis: "difficulty"` with
`difficulty: "easy" | "medium" | "hard" | "all"` (a difficulty-comparison or
every-difficulty rule uses `"all"`). A rule with no side/difficulty axis (a meta
rule, or a line-completeness finding) sets `axis: "none"` and omits both.

### `plant`
- `replace`: list of `{file, old, new}` — exact-text replacement; `old` must
  occur EXACTLY ONCE in `file` (else the row errors, never mis-plants). `file`
  is a path inside the golden copy (e.g. `src/game.ts`).
- `css`: string appended to `public/style.css`.
- `kind: "copy"` + `files`: `{dest_rel: src_path}` — copy pre-built faulty files
  over the golden copy (for multi-file / non-replace plants).

### `checks`
- an int phase-plan index `K` → grade with the CUMULATIVE union of phases 1..K
  (phase 1 = engine, 2 = AI, 3 = server), read from
  `task/backgammon/prompts/phase-plan.json`. Same as `{"phase": K}`.
- a board row still writes the matching phase-plan index (`4`..`7`); its grade
  is scoped by `--layer N` UNION the cumulative `--checks-file` (the page gates
  enter scope via the layer, the backend set via the checks file — see "Board
  phase (part B)").
- a list of check ids → grade exactly those.

### `expect` — exactly one of:
1. `{"pass": true}` — a correct-but-different plant; must grade PASS with
   nothing told.
2. `{"told": {"check": "G49", "aspect": "entries", "stage": 11}, "text": {...}}` —
   the check (gate token), its aspect (or null), and the stage of the FIRST
   telling (no earlier stage may tell anything). `text`: `{must: [...],
   must_not: [...]}` substrings (see Matching semantics below) plus `measured:
   [...]` (a piece row's assertion that the runtime first line names the
   planted measurement, word-boundary matched like `must`); `text.first` /
   `text.repeat` add first-only / repeat-only phrases on top of the base.
3. A KNOWN finding (xfail) — exactly one of two shapes:
   - with an owning check (the check exists but its line is not yet right):
     `{"told": {"check": "G22", "stage": 17}, "text": {...}, "xfail": {...}}`
   - with NO owning check yet (the honest shape for a coverage gap):
     `{"told": null, "should_own": "...", "text": {...}, "xfail": {...}}`

   The row is EXPECTED to fail today: it reports FINDING while the claimed
   check does not speak, or while a `text` phrase is absent (or, for a `told:
   null` row, nothing is told). It flips to XPASS (loud) once a check with a
   true line lands. It must fail for the right reason — a missing phrase or a
   non-speaking check — never because the row is malformed. No blanket xfail:
   every xfail cites `class` + `finding`. `should_own` says in words what check
   should own the rule (e.g. `"G22 (or a G22.bounds aspect) asserts each
   board's winProbability is in [0, 1]"`).
4. `{"unmeasured": {"check": "<id>", "aspect": "<aspect>"}}` (aspect optional)
   — a piece-phase boundary row: the check is expected to leave that look
   unmeasured (the picture sits in the just-acceptable band) and report no
   plain fault. PASS when the report's `unmeasured` lists that check (and the
   named aspect, when one is given) and nothing is told; FAIL if a plain fault
   was also told, or the look was not unmeasured.

## Matching semantics

`must` / `must_not` phrases are matched word-boundary-aware, never as bare
substrings: case-insensitive, whitespace-normalised (runs of whitespace collapse
to one space), and boundary-anchored at both ends with `(?<!\w)` / `(?!\w)`
(word-character edges — deliberately not `\b`, so anchors like `/api/state`,
`6->2`, `move-chooser` still match). Consequences:

- a single-word needle never matches inside a longer word (`"hit"` does not
  match `"white"`; `"agree"` does not match `"disagree"`);
- a multi-word needle must match as a whole phrase;
- punctuation and word-boundary neighbours are preserved (`"move-chooser"`,
  `"6->2"` still match);
- the told line is the grader's `observed` string, truncated to 400 chars and
  suffixed with `…` — a phrase whose tail is cut by that boundary is NOT matched
  (half a phrase is not the phrase), so anchors must sit within the untruncated
  prefix.

`text.first` / `text.repeat` ADD to the base `must` / `must_not` (additive
merge): the base applies to BOTH passes, `first` adds first-only phrases, and
`repeat` adds repeat-only phrases. A first-only fragment never leaks into the
repeat assertion, and vice versa.

## Timeout, retry, and verdicts

**Per-row timeout.** Every row runs under a wall-clock budget, `--timeout
SECONDS` (default per phase — `180` for engine/AI/server rows, `900` for board
rows; `0` disables). When a row's grader exceeds the
budget, the runner kills the grader's WHOLE process group — the `node
report.mjs` process and every child it spawned, including the grader's
detached vitest/playwright workers — so no orphan survives. The row is
reported as **`TIMEOUT`** with the elapsed seconds and the last log lines of
its `<row>-report.json.log`. `TIMEOUT` is its own verdict, distinct from
`FAIL`: it is never counted as a pass (a server-phase boot/port timeout is
retried once; an engine/AI/board timeout is not).

**One flake retry (narrow).** A row is retried AT MOST once, and only when its
failure signature is the grader's own boot/health wait timing out — i.e. a
rendered line with aspect `boot` (check `G16.boot`) whose text carries
`no /health came up within 6000ms` (the grader's 6-second `/health` wait under
load), or a report problem `observed` carrying `SERVER NOT UP` + `no /health
came up within 6000ms`. The same hang also surfaces as a wall-clock overrun: a
SERVER-phase row that exceeds its `--timeout` wall-clock budget (its grader
hung — e.g. the playwright conformance phase under `--jobs` concurrency) is
also retried AT MOST once, because that hang is the boot/port flake
manifesting; the retry runs alone after the concurrent grading drains, so it
recovers. A NON-server-phase row's `TIMEOUT` is NOT retried — only a
server-phase row is eligible for the boot/port retry, so an engine/AI or board
timeout stands. The retry runs on a FRESH port block (a second
allocation the run reserves up front) and a FRESH copy of the golden (every
`grade_row` already copies it), so a stall bound to the first attempt's port
state — the mechanism is still unidentified — cannot follow the retry. The retry is still reported explicitly — a
`FLAKE-RETRY <id> first=<first failure detail>` line — and counted in the
summary. It NEVER fires for an assertion mismatch, a wrong line, or an unknown
error. If the retry passes, the row is `PASS`; if the retry fails again, the
row is `FAIL`. A row can opt out of the RETRY (via `flaky_signature: null`)
but can never opt out of the TIMEOUT.

**Verdicts.**

| verdict | meaning |
|---|---|
| `PASS` | the row's expectation held. |
| `FAIL` | a real mismatch: the told check/aspect/stage or a required/forbidden phrase did not hold. |
| `FINDING` | an expected (xfail) coverage gap, reported for its stated reason; never a failure. |
| `XPASS` | a known finding that now passes (a grader fix landed without promoting the row); fails only under `--strict`. |
| `TIMEOUT` | the row exceeded its `--timeout` wall-clock budget and was killed (a non-pass); a server-phase boot/port hang is retried once (reported as `FLAKE-RETRY`), an engine/AI/board timeout is not. |
| `FLAKE-RETRY` | not a terminal verdict: a note that a boot/port flake was retried once (and the outcome is whatever the retry produced). |

## One full example row

```json
{
  "id": "ENGINE-BAR-BLACK",
  "phase": "engine",
  "rule": "A black checker on the bar re-enters on the die value itself (point `die`, not `25 - die`).",
  "side": "black",
  "spec": "golden/src/game.ts:159",
  "plant": {
    "replace": [
      {"file": "src/game.ts",
       "old": "const entry = player === \"white\" ? 25 - die : die;",
       "new": "const entry = player === \"white\" ? 25 - die : 25 - die;"}
    ]
  },
  "checks": 1,
  "expect": {
    "told": {"check": "G49", "aspect": "entries", "stage": 11},
    "text": {
      "must": ["black to play a 4 and 5", "bar to 21 and bar to 20"],
      "must_not": ["white to play", "bar to 4 and bar to 5"]
    }
  }
}
```

## How to add a row

1. Pick the rule, the side, and the smallest plant that breaks it (one
   exact-text replace in `src/game.ts` is the reliable form; confirm the needle
   is unique with `grep -c` first).
2. Append a row object to `tools/faults/catalogue/<phase>.json` (board rows go
   in the matching `catalogue/board-*.json` — see "Board phase (part B)") per the
   schema.
3. Run `python3 -m tools.faults --id <ID>` (add `--phase board` for a board row) and copy the rendered told line's
   stable, slot-independent phrases into `expect.text.must` / `must_not` (never
   a dice value; the anchor must sit within the 400-char observed truncation).
   First-only phrases go under `text.first`, repeat-only under `text.repeat` —
   base phrases apply to both passes.
4. Run the fast tier:
   `.venv/bin/python -m pytest tests/test_fault_plants_fast.py -q`.

## How to add a phase (parts B and C)

Parts B and C are written against the v2.2 row schema (see Row schema above).

Part B (the four board phases, browser) is IMPLEMENTED: `BoardAdapter`,
`--phase board`, the `--board-jobs` slow tier, the 900 s board deadline, the
`layer` and `baseline` fields, and the split `board-*.json` loader all exist —
board rows are data (see "Board phase (part B)"). Part C (class rules, meta) is
still a seam: `get_adapter` raises with the part that will fill it.

When the class phase lands, it is ROWS plus one adapter, never a new runner:

1. A new **adapter** in `tools/faults/adapters.py` (e.g. a `ClassAdapter` that
   runs no grader subprocess), then map the phase name in `PHASE_KIND`. The
   `Adapter` ABC (`select_checks` / `build_argv` / `layer_for`) is the contract.
   The live grader argv is built in `tools/faults/grade.py:run_grader`, NOT
   `Adapter.build_argv` (which has zero callers); a board row's `--checks-file`
   (the cumulative union) and `--layer N` are wired there via the adapter's
   `layer_for(row)`.
2. New **rows** in `tools/faults/catalogue/class.json` with `"phase": "class"`.
   Keep slow rows out of the pytest fast tier (under `tools/faults/`, never a
   `test_*.py` under `tests/`).

## Ports

The grader clears its port by KILLING whatever listens there, so the runner never
hands out a block that touches the host's own service ports (`8700-8729`,
`4545`) or any block already listening. Prove it:
`python3 -c "import sys; sys.path.insert(0,'.'); from tools.faults.ports import self_test; self_test()"`.
Each row grades in its own temp copy and its own port block; temp copies are
removed unless `--keep`.

## Constraints

This suite plants faults and reports findings. It never edits the grader, the
golden engine, the prompts, checks.json, or the harness — findings only, no
fixes.

> **Run one suite process at a time.** Ports are allocated inside one `python -m tools.faults` process; two started side by side can pick the same port, and a row then fails because its server never came up (12-11: a board row read "exited with code 1 … ECONNREFUSED ::1:8900" — an artefact, not a finding). Use `--jobs` / `--board-jobs` for parallelism instead.
