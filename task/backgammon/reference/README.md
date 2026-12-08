# Reference, not given to the model

`CONTRACT.md` was the master specification for the backgammon task: the full
interface and every behavioural requirement. It moved out of `scaffold/` on
2026-09-15 and was retired entirely on 2026-09-19, when its rules were
relocated into the five build prompts in `../prompts/`.

The five build prompts in `../prompts/` are now the complete specification —
file and function names, board and state shapes, routes, page tags, and the
exact wording tests search for. They deliberately do NOT state the rules of
backgammon: an unambiguous game rule is the model's to know (P-032), so the
prompts leave movement, hitting, bar entry, bear-off, dice usage (including the
higher-die rule), the doubling cube and win classification to the model, and
the grader checks standard backgammon — the team's line states the rule when a
build breaks one. There is no separate spec file any more.

If you change what the tests require, change the prompts too.

## Authoring a check — gotchas (2026-09-29)

Three traps when writing a new grader check for this task, earned the hard way.

**Testid enumeration misses runtime-assigned testids.** A `grep -rn "data-testid"` over the golden finds only literal HTML attributes — the board's `checker` testid has no such attribute; it is assigned at runtime via `dataset.testid` (`golden/public/app.js:82` and `:166`, `el.dataset.testid = "checker"`), and the only `data-testid="checker"` a grep returns is a comment (`app.js:163`). Enumerate testids by reading the code, not by grepping for `data-testid=`.

**`grader/feedback.json` and `failures/*.md` are two hand-maintained copies.** The `.md` files are the runtime source; `feedback.json` is a byte-mirror read by preflight/tests. There is no committed sync script — a check that adds complaint text must write BOTH (677 keys / 1354 one-line files as of 2026-12-07), or the mirror test desyncs preflight from the runtime.

**`[aspect: X]` / `[needs: ids]` / `[setup]` / `[brief]` are assertion-message tokens, not file headers.** They live inside the `.spec.ts` assertion message (e.g. `core.spec.ts:1029`); a `failures/*.md` file is a single one-line complaint with the aspect encoded in the filename (`F-47.undo.md` → key `F47.undo`, transform at `harness/adapters/challenge/feedback.py:124-137`). A new check therefore touches several surfaces at once: the `.spec.ts` assertion, `failures/F-<GATE>.md` + `-repeat.md` (plus `F-<GATE>.<aspect>.md` + `-repeat.md` for a new aspect), `feedback.json`, and a `checks.json` stage for a new token. A `[needs: ids]`-only step that can fail while its named checks pass (it tests a different seam than they do) must carry its own `[aspect: …]`; a `[setup]` step is never told — a failing one whose needs passed raises a grader alarm. A `[needs: ids]`-only step that legitimately carries no aspect must be pinned in `tests/test_needs_only_steps.py` by its exact needs-set and sentence (72 sets / 103 sentences / 229 sites today), or the guard fails. An aspect that names its situation (`[aspect: x]`) but has no `F-<gate>.<aspect>.md` line is a grader alarm the run survives (the step is withheld, never told, never the gate's general line); only a gate with no line at all raises.
