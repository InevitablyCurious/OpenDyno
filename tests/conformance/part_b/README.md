# Part B conformance rows (`tests/conformance/part_b/`)

Part B is the work-order row set O1-O16 WITH the helper cases, run against
the REAL opencode 2.7.0 binary, the real `ChallengeRunner` and the scripted
pretend model, in isolated temp folders. Helpers are spawned through
opencode's own `subagent` tool; each helper's model requests are routed to
their own pretend-model queue by the `[H<N>]` marker 2.7.0 puts in the
helper's first user message.

Nothing here touches the control plane, the board, the proxies, oMLX,
containers or `runs/`; every serve gets a fresh temp root with its own
HOME/XDG dirs/workdir/port/password, and every process and temp tree is
reaped in a `finally` block. No secret or per-run password is printed.
`probe_item5_item8.py` is the standalone kept-item 5/8 probe and is not part
of the O-table.

## Run the full table

```bash
.venv/bin/python -m tests.conformance.part_b.run_part_b
```

Prints one line per row, in order:

```
O<n> <PASS|FAIL|CANT> <one-line evidence>
```

Exit code is 0 when no row is `FAIL`, 1 otherwise.

## Run the individual row modules

```bash
# Golden rows O1 (helper in a phase) and O13 (helpers on the board)
.venv/bin/python -m tests.conformance.part_b.golden_rows

# Real-binary serve-drive rows O2-O10 (real serve + ChallengeRunner + helper)
.venv/bin/python -m tests.conformance.part_b.serve_drive_rows

# Real-serve data rows O11, O12, O14, O15, O16 (real 2.7.0 serve + pretend model)
.venv/bin/python -m tests.conformance.part_b.data_rows
```

`golden_rows` exposes `row_o1_helper()`, `row_o13_helper()`;
`serve_drive_rows` exposes `row_o2_helper()` through `row_o10_helper()`;
`data_rows` exposes `row_o11_helper()`, `row_o12_helper()`, `row_o14_helper()`,
`row_o15_helper()`, `row_o16_helper()`. Each returns
`{"row", "status", "evidence"}`.

## What each row proves and at what level

| row | helper case | level |
| --- | --- | --- |
| O1 | `golden_rows.row_o1_helper` — golden scenario `part-b-o1-helper-in-phase`: lead's first turn calls `subagent`, helper writes `src/engine.ts` with the real write tool; OpenDyno's own model-facing text byte-identical to `phase-pass-at-once.json` | real-binary interactive (golden capture) |
| O2 | `serve_drive_rows.row_o2_helper` — stop/resume with a helper at work (background shell pid killed, resume on the same session) | real-binary interactive |
| O3 | `serve_drive_rows.row_o3_helper` — helper cut off at the output limit; lead unaffected | real-binary interactive |
| O4 | `serve_drive_rows.row_o4_helper` — a connection dies in a helper; we say nothing to the lead | real-binary interactive |
| O5 | `serve_drive_rows.row_o5_helper` — relay loop error in a helper + its loop-kill marker | real-binary interactive |
| O6 | `serve_drive_rows.row_o6_helper` — service off while a helper works | real-binary interactive |
| O7 | `serve_drive_rows.row_o7_helper` — hung command in a helper | real-binary interactive |
| O8 | `serve_drive_rows.row_o8_helper` — a helper's own ~20 s background command keeps the turn open | real-binary interactive |
| O9 | `serve_drive_rows.row_o9_helper` — a helper leaves a background server; nobody woken | real-binary interactive |
| O10 | `serve_drive_rows.row_o10_helper` — helper clean-up (manual / auto / nothing-to-compact / bad-form) | real-binary interactive |
| O11 | `data_rows.row_o11_helper` — conversation with helpers: live API == disk DB == served model on turns, tokens, tools; helper model separate | real serve |
| O12 | `data_rows.row_o12_helper` — production Part-A permission bans hold for helpers too; offered tools have no websearch/subagent/question | real serve |
| O13 | `golden_rows.row_o13_helper` — real serve helper turn -> real helper record (`_emit_helper_records` / `_helpers_turn_metrics`) -> real board reducer (`readCell`); mirror leg: `cellServePassword` reads the side file + `TuiMirror` gives main and helper the same cell password and a throw-away temp home | real serve + unit-seam |
| O14 | `data_rows.row_o14_helper` — three concurrent real serves with helpers, one per model id, isolated HOME/XDG/port/password; own model + prompt, no cross-contamination | real serve |
| O15 | `data_rows.row_o15_helper` — old 1.x doors answer 200 `text/html`; `NonJsonResponse` rejects by name (new `/api/info` still JSON 2.7.0) with a helper active | real serve |
| O16 | `data_rows.row_o16_helper` — grep for forbidden strings, old-door identifiers and person/machine paths over the copy tree; only frozen grader files remain | unit-seam (grep) |

## Notes

- Every row runs against the real 2.7.0 binary; O9 patches only the
  background-server/stall timeout constants so the real serve settles in
  seconds rather than minutes.
- O13's board leg runs `node` against `control/board/sources/timeline.mjs`
  `readCell`; the mirror leg is unit level (no board server, no opencode TUI).
- O16 reports hits in frozen grader paths verbatim rather than editing them.
- The 2.7.0 binary on macOS is a single process per `serve`; `serve.stop()`
  kills the process group it started.
