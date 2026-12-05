# grader/driver — the whole-game driver

A standalone harness that plays one complete backgammon game through the built
app: it queues deterministic dice, clicks the page like a player, referees every
roll/move/board against the app's own `POST /api/state`, and reports whether the
game reaches a declared winner. It is a future **final-stage layer-3 check**
(whole-game play through the real UI) — it is **not yet wired into the roster,
`checks.json`, or the layer map.**

## File layout

- `driver.mjs` — CLI: `--seed`, `--target`, `--json`, `--workdir`, `--headless`, `--max-wall-ms`, `--log`.
- `game.mjs` — the loop: read state → decide → click → referee → record; cleanup in `finally`.
- `lib/prng.mjs` — seeded dice source (mulberry32); same seed = same dice script.
- `lib/referee.mjs` — verification of rolls, moves (predicted board delta + one die consumed), and drawn-board-vs-state.
- `lib/runtime.mjs` — safe port pick, golden server boot, headless browser, click plumbing, DOM board read, teardown.
- `make-plants.mjs` — builds the three planted-fault copies under `dev/runs/` (idempotent).
- `prove.mjs` — the acceptance proof: determinism, plants caught, clean golden passes, efficiency/leaks.

## How to run

```sh
# Build the planted-fault copies (idempotent)
node grader/driver/make-plants.mjs

# Play the golden, seed 12345, machine-readable result
node grader/driver/driver.mjs --seed 12345 --json

# Other flags
node grader/driver/driver.mjs --seed 12345 --target dev/runs/plant-click-noop \
  --json --workdir dev/runs/my-work --headless 0 --max-wall-ms 300000 \
  --log dev/runs/my-run.log

# Acceptance proof: full (~15-20 min, 8 driver runs) or smoke (~4 runs)
node grader/driver/prove.mjs
node grader/driver/prove.mjs --smoke
```

`--json` prints exactly one JSON line and exits 0 on a win, 1 otherwise; failure
artifacts (screenshot, last-50-steps, dice script) are written under `--workdir`
only when the run fails.

## What it checks each step

- Every roll is verified against the server reply (opening roll, normal roll, doubles expansion).
- Every move is verified by the predicted board delta and exactly one die consumed.
- The drawn board is compared with `/api/state` at the start, after each move, and after each computer turn.
- One double is offered and answered (declined or accepted) when `canDouble`.
- The win popup appears and **New Game** resets to `openingRoll`.
- A no-progress detector (20 unchanged steps) and a 5-minute global clock bound the game.
- RSS is sampled per step (start/mid/end, monotonic-climb flag).
- Cleanup runs in `finally` on success, failure, and throw.
- On failure only: `failure.png`, `steps.json` (last 50 steps), `dice-script.json`.
- `prove.mjs` re-measures all of it: two same-seed runs must agree exactly; the three plants must be caught; the golden must win; and three post-run leak checks cover processes, ports, temp dirs, and log size.

## Deliberate non-coverage

- **Reload / fast-forward / destination-first clicks** — the driver does not reload the page, fast-forward animations, or click a destination before a source.
- **Hint affordances** — it uses the hints the app draws but does not judge their styling.
- **White-vs-black win direction** — the driver plays white with a deterministic greedy strategy and verifies the app; it does not require white to win.
- **Doubles/opening-tie frequency** — the seeded dice source may or may not hit doubles or an opening tie; the game it plays is whatever the seed draws.
