# Mutation Sweep

Generate every single-replacement mutant of the golden backgammon backend,
grade each through the REAL grader, and classify the outcome. Mechanical
mutation testing finds the mistakes a hand-written fault catalogue misses: a
mutant that **survives** (grades PASS) is a coverage gap no check sees, and a
mutant that is **killed** with a sentence naming the wrong function is a
misattribution (`true_elsewhere`). Two tools, data-driven, measure-only.

**Scope:** golden `src/game.ts`, `src/ai.ts`, `src/server.ts`
(`task/backgammon/golden/src/`). The page/frontend is OUT of scope — no
frontend code is mutated, and `src/test.ts` is not mutated.

## Two tools

- `generator.mjs` — Node ESM. Parses the golden sources with the TypeScript
  **5.6.3** compiler API (loaded from `grader/node_modules/typescript` via
  `createRequire`; no npm dependency) and emits single-replacement mutants.
  Every emitted `old` occurs exactly once in its file, `old !== new`, and the
  mutated file parses cleanly (`parseDiagnostics == 0`).
- `runner.py` (+ `__init__.py`, `__main__.py`) — `python3 -m tools.mutants`.
  Reuses `tools/faults` exclusively (`grade_row`, `build_copy`,
  `render_told`, `alloc_ports`, `_roster`, `_reap_group_stragglers`,
  `get_adapter`); nothing here reimplements grading, rendering, ports or the
  roster.

## The 7 mutation categories

| category | what it mutates | count |
|---|---|---|
| `arithmetic` | `+`↔`-`, `*`↔`/`, and numeric literal n±1 | 632 |
| `condition` | `if (cond)` → `if (true)` / `if (false)`; ternary `c ? a : b` → `a` / `b` | 330 |
| `statement` | delete an expression statement / `continue` / `break`; `return expr` → `return;` | 305 |
| `comparison` | `<`↔`<=`, `>`↔`>=`, `===`↔`!==` | 195 |
| `answer-shape` | return-TYPE breaks on the 17 spec functions: bool → `{value:x}`, number → `String(x)`, array → `[0]` / `[]`, object drop-field, named-word swap (`isRace` excluded) | 100 |
| `logic` | `&&`↔`||`, `!x` → `(x)`, `true`↔`false` | 99 |
| `server` | (server.ts only) `writeHead` status map, body drop-field, debug-effect delete | 53 |

Total **1714** mutants — game.ts 671 · ai.ts 480 · server.ts 563.

## Grading scopes

Each mutant becomes one or two grade tasks, graded at the CUMULATIVE phase-plan
check union (phase 1 = engine 33, phase 2 = AI 42, phase 3 = server 92):

| file | scopes graded | checks |
|---|---|---|
| `src/game.ts` | phase-1 (engine) **and** phase-3 (server) | 33 and 92 |
| `src/ai.ts` | phase-2 (AI) | 42 |
| `src/server.ts` | phase-3 (server) | 92 |

`game.ts` is graded at BOTH phase-1 and phase-3 (so 671 mutants → 1342 grade
tasks), which is why a `game.ts` mutant can survive the engine phase yet be
killed downstream by server/conformance — the "cross-scope" fact (26 mutants).

## Reproduce

```bash
node tools/mutants/generator.mjs    # write dev/reports/evidence-mutants/mutants.json
python3 -m tools.mutants            # grade every mutant; write results + summary
```

Runner options (`python3 -m tools.mutants`):

- `--mutants-json PATH` — path to `mutants.json` (default
  `dev/reports/evidence-mutants/mutants.json`).
- `--results-dir PATH` — where `results.json` / `results.jsonl` / `summary.json`
  go (default `dev/reports/evidence-mutants`).
- `--workers N` — concurrent grade workers, 1–8 (default 8).
- `--limit N` — grade only the first N tasks (sanity run).
- `--files game,ai,server` — restrict to a comma list of files.
- `--scopes phase-1,phase-2,phase-3` — restrict to a comma list of scopes.
- `--timeout SECONDS` — per-grade timeout passed to `grade_row` (default 180).
- `--keep` — keep the temp `work_root` (planted copies + grader logs).

Before any grade, each mutant is preflighted: `game.ts`/`ai.ts` via a
`node --experimental-strip-types` module import; `server.ts` via a boot on a
free temp port with `DEBUG_API=1` and a 6 s `/health` poll.

## Verdicts

A grade is classified `killed` (grader verdict `FAIL`, or any `failed_gates`, or
any visible told line), `survived` (`PASS` with no failed gates and no visible
told line), or `didnt_start`. A preflight failure, grader crash, ungradable
report or timeout is NEVER mislabeled killed/survived — it is `didnt_start`
with the failing gates preserved for judging. The one exception is a report
whose server broke mid-grade (`render_blocked`): it is `didnt_start` /
`grader_exception` ONLY when it carried no visible told line; when it carried
one, the plant is `killed` and the told line is recorded. `didnt_start` reasons:
`parse_error`, `plant_error`, `load_fail`, `boot_fail`, `timed_out`,
`grader_exception`, `grader_no_report`, `unclassified`.

## Where results live

`dev/reports/evidence-mutants/`:

- `mutants.json` — the 1714 mutants (id, file, line, category, kind, function,
  change, old/new).
- `results.json` / `results.jsonl` — 2385 per-task grade records (verdict,
  rendered told lines, failed gates, wall time).
- `summary.json` — totals: killed 1386 / survived 964 / didnt_start 35.
- `judging.json` — per-mutant/group judgements and killed-group dispositions.
- `classes.json` / `classes.md` — the 10 fix classes.

Run log: `dev/runs/mutants-1797945092.log`.

## Limits

- Golden code is modified ONLY inside temporary planted copies (`build_copy`);
  the real golden under `task/backgammon/golden/` is never edited, and
  `grader/`, `task/` and `harness/` are untouched.
- **Part 1 is measure-only** — no fixes, no commit. The fix classes below are
  PROPOSALS for a later order, not settled fixes; they live in
  `dev/reports/evidence-mutants/classes.json` / `classes.md` and the judging
  report `dev/reports/1797949821-WO-MUTATION-SWEEP-1-judging+classes.md`.

## Fix classes (proposals — later order)

Named in the judging stage, one fix each: **C1** WO-CONTRACT-RETURN-SHAPE (→
G40), **C2** WO-CHECKWIN-CLASSIFICATION (→ G10), **C3** WO-INITIAL-STATE-VALUES
(→ G01), **C5** WO-WINPROBABILITY-BOUNDS (→ G22), **C6**
WO-CUBE-POLICY-COVERAGE (→ G12). **C4** (unjudged functions), **C7/C8/C9**
(shared-helper / whole-chain attribution — `true_elsewhere`, no miss) and **C10**
(cross-scope coverage note) carry no fix. See the classes docs for owner /
waiters / evidence; do not treat these as settled.
