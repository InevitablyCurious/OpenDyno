# Part A conformance rows (`tests/conformance/part_a/`)

Part A is the work-order row set O1-O16 without the helper cases, run against
the REAL opencode 2.7.0 binary, the real `ChallengeRunner` and the scripted
pretend model, in isolated temp folders. Nothing here touches the control
plane, the board, the proxies, oMLX, containers or `runs/`; every serve gets a
fresh temp root with its own HOME/XDG dirs/workdir/port/password, and every
process and temp tree is reaped in a `finally` block. No secret or per-run
password is printed.

## Run the full table

```bash
.venv/bin/python -m tests.conformance.part_a.run_part_a
```

Prints one line per row, in order:

```
O<n> <PASS|FAIL|CANT> <one-line evidence>
```

Exit code is 0 when no row is `FAIL`, 1 otherwise.

## Run the individual row modules

```bash
# Data rows O11, O12, O14, O15, O16 (real 2.7.0 serve + pretend model)
.venv/bin/python -m tests.conformance.part_a.data_rows

# Real-binary serve-drive rows O2, O3, O8
.venv/bin/python -m tests.conformance.part_a.serve_drive_rows
```

`data_rows` exposes `row_o11()`, `row_o12()`, `row_o14()`, `row_o15()`,
`row_o16()`; `serve_drive_rows` exposes `row_o2()`, `row_o3()`, `row_o8()`.
Each returns `{"row", "status", "evidence"}`.

## What each row proves and at what level

| row | how | level |
| --- | --- | --- |
| O1 | golden re-capture: `.venv/bin/python tests/conformance/golden/run_capture.py` (11 PASS + 1 SKIP recovery-cap-cutoff); `run_part_a` checks the 11 `tests/conformance/golden/data/*.json` captures exist | real 2.7.0 (reference) |
| O2 | `serve_drive_rows.row_o2` — real serve + real `ChallengeRunner._abort_family`, background shell pid killed, resume on the same session | real 2.7.0 + runner |
| O3 | `serve_drive_rows.row_o3` — golden `part-a-o3-cap-cutoff-always` (three cut-offs -> failed) | real 2.7.0 + runner |
| O4 | golden `recovery-dead-connection` moment `recovery-connection` | real 2.7.0 (captured) |
| O5 | golden `recovery-loop-error` moment `recovery-loop` | real 2.7.0 (captured) |
| O6 | golden `recovery-service-off` + unit/time-injection tests (`test_a_service_that_is_off_is_waited_for.py`, `test_provider_outage_recovery.py`) | real capture + unit |
| O7 | golden `recovery-hung-command` moment `recovery-stall` | real 2.7.0 (captured) |
| O8 | `serve_drive_rows.row_o8` — golden `part-a-o8-background-20s` (background result wakes the same turn) | real 2.7.0 + runner |
| O9 | unit/seam: `test_a_background_server_is_quiet_cancelled_and_its_pid_killed` + `docker_worker.kill_shell` (in-container no-wake needs Docker, denied) | seam/unit |
| O10 | golden `compact-before-phase` + `compact-above-line` moments | real 2.7.0 (captured) |
| O11 | 100-turn (~400-message-scale) conversation; live API == disk DB == served model on turns, tokens, tools; read/write/edit/shell ran | real 2.7.0 + pretend model |
| O12 | production Part-A permission bans (from `worker_config.build_worker_opencode_config`); offered tools have no websearch/subagent/question | real 2.7.0 + pretend model |
| O13 | control `node --test` 624 + dashboard `node --test` 368 + mirror-home safety (`control/tui.test.mjs`) + old-language grep over control+dashboard | unit/fixture (no live board server) |
| O14 | three concurrent real serves, one per model id, isolated HOME/XDG/port/password; own model + prompt, no cross-contamination | real 2.7.0 + pretend model |
| O15 | old 1.x doors answer 200 `text/html`; `NonJsonResponse` rejects by name (new `/api/info` still JSON 2.7.0) | real 2.7.0 |
| O16 | grep for the retired version string, the `opencode` + `-ai` package name and old doors over the copy tree and `harness/` | grep over repo tree |

## Notes

- O11 takes ~30 s (100 turns, `delay_s` 0.1); O3/O8 run the golden
  `run_capture` drives (~15 s / ~25 s). Budget ~90 s for the whole table.
- O16 runs the literal forbidden-string grep over the copy repo root
  excluding `.git`, `__pycache__`, `node_modules` and the gitignored
  `golden-11820-reference` backup; hits in untracked/conformance files
  outside `tests/conformance/part_a/` are reported, not edited.
- The 2.7.0 binary on macOS is a single process per `serve`; `serve.stop()`
  kills the process group it started.
