# How it's built

Setting OpenDyno up by hand, step by step, and a map of the docs: [setup.md](setup.md).

## The parts

| Part | What it does |
|---|---|
| `harness/` | Runs a **cell**: one agent session building the app through every phase, graded after every attempt. Isolation, fingerprints, cost, the live record, checkpoints. |
| `grader/` | The checks: `conformance/` (the names, routes and debug route the spec fixes), `backend/` (vitest, against the engine, the AI and the server), `frontend/` (Playwright, against the page), and `fixtures/golden-game.ts` (a byte-identical copy of the reference engine, baked here because the grader image's build context is `grader/` alone and cannot see `task/`). `report.mjs` runs them and writes one report. The only part that grades against the reference build. |
| `task/` | The bundled challenge (backgammon): the starting files, the spec in chunks (`prompts/chunk-*.md`), the told lines (`prompts/failures/`), the spec passages handed back (`prompts/respec/`), and the reference build (`golden/`, never shown to the agent). |
| `challenges/` | The template for writing your own challenge. A challenge is its own git repo; backgammon is the worked example that ships here. |
| `control/` | The control plane (`:8718`), the only process that reads run files or changes anything: start, stop, pause, resume, reset, rebuild. |
| `dashboard/` | The board (`:8717`), read-only; every panel reads from the control plane. |
| `images/` | The worker image (the agent's harness) and the grader image; the network sidecar that is a cell's only way out. |
| `setups/` | A person's own tools, one folder each ([setups.md](setups.md)); `examples/` to copy from. |
| `tools/` | The fault-plant suite (`tools/faults/`, one command `python3 -m tools.faults`) that plants each spec fault into a copy of the golden game, grades it with the real grader under that phase's own check selection, and asserts the right check tells first — 109 data rows across the three backend phases (engine/AI/server), 68 board rows (opt-in `--phase board`), plus a default-collected pytest fast tier (engine+AI) — and the class-matrix tool for auditing the grader. |

## A cell, start to finish

1. A fresh worktree from the challenge's starting files, in its own containers, with a network that only reaches
   its model.
2. **Phase by phase.** Each phase hands the agent its chunk of the spec. The agent writes code until it says it's
   done or a limit stops it.
3. **Grade.** The grader runs on a clean copy of the agent's code. The report lists every failing check with
   what it observed.
4. **Stage and tell.** The findings are staged by moment ([problem-speak](problem-speak.md)), the earliest
   failing moment is turned into lines, and the agent gets them and another attempt. A phase passes when its
   checks pass, and the next phase starts.
5. **Checkpoint.** Every graded attempt leaves its code under `checkpoints/cp-NN/tree`, so any attempt can be
   replayed, played on the board, or resumed from.
6. The cell ends when the last phase passes, or a limit is reached.

In **dev mode** the cell pauses after every grade, before the agent is told anything, so the lines can be checked
against the build. The board's hold view plays the exact build that was graded.

## Where a run writes

```
runs/<tree>/<provider>/<model>/run-<n>/   one start
  model-card.json                         the model as it was used: address, size, prices
  manifest.json                           what was started, and when
  variantA/cell-0000/                     the run itself
```

The last folder holds `fingerprint.json` (everything the result depends on, and `programs-*.txt` beside it), `cost.json` (tokens in every
category, cache included, and wall time), `live.jsonl` (every event, as it happened), `attempt-N-report.json`
and `attempt-N-board.png` for every grade, the per-suite grader logs, and `checkpoints/`.

Beside it, `agent-events.jsonl` holds what the agent did, step by step, with how much of its context
each step had used. The board's PROGRESS section is drawn from that file and `live.jsonl`.

## Measuring

- **One run, one result:** how far it came, what it cost, and a fingerprint. OpenDyno never sets two runs against each
  other; how to do that yourself is in [comparing.md](comparing.md).
- **Counted per run:** whether each step passed and in how many attempts, the checks still failing, tokens in every category
  (cache included), turns, the most context held, time without pauses, and the cost: every token at the price in the run's model
  card.
- **The fingerprint** covers everything the result depends on, and nothing else ([the list](comparing.md#what-the-fingerprint-tells-you)).
  A container counts by its recipe and by every program in it with its version (`harness/programs.py`), not by when it was built.
  Same fingerprint, same conditions.
- **What it cannot see:** a provider changing the weights behind a model's name. It also does not prove the grader is right.
- **Runs that measured nothing** (stopped, an infrastructure fault, a grader alarm) say so, and never show a zero.
