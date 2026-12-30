# Operating it

## Bring it up

`make start` does this for you ([setup.md](setup.md)). By hand, once everything is installed and the two images are built:

```bash
node control/server.mjs                                        # control plane, http://127.0.0.1:8718
(cd dashboard && docker compose up -d)                         # board, http://127.0.0.1:8717
```

Before every start OpenDyno checks what the run needs (images, grader tools, the model's endpoint and key, disk) and
refuses with the fix instead of letting it fail halfway. `scripts/bench_preflight.py` asks the same by hand. The control
plane is the only process that writes; the board only reads from it.

## Models

A model is reached at any address that speaks the OpenAI API: a router, a vendor, or a server on your own machine. The
**Provider List** on the start screen has OpenRouter and OrcaRouter; **+** adds your own providers and models, and they stay
on the list (`config/providers.local.json`). Size and prices come from the provider's own list where it states them, and
otherwise you type them in once. A **Custom API** is an address for one run.

Keys go into `.env`, by hand or typed in on the start screen, and never come back out.

Each run keeps a copy of its model's address, size and prices (`model-card.json`), so a price that changes later doesn't
change an old result. Cost is every token at those prices. Thinking counts as output, and text from the cache costs its own
price or, where the provider names none, what input costs. Without a price the cost stays empty and everything else is
measured as usual.

Two settings in `.env` hold for every run and are part of its fingerprint. `BENCH_COMPACT_ABOVE`: a whole number from 1 to 99,
or `off`, default 70. OpenDyno cleans up the session's context before every new step, and inside a step once the context is
fuller than that; `off` never does. `BENCH_HELPERS`: `off` (the default) or how many helper agents may work at once, 1 to 8 or
`unlimited`. A start can say otherwise, with **Helpers at once** on the START screen or `HELPERS=` on the command line.

## Running

- **START** opens one screen: the model, the harness, the helpers, the tools, and a spend limit if you want one. **Copy as
  command** gives the same start for a terminal ([run.md](run.md)).
- **One start is one run,** in a folder of its own, with one result. Several can go at once, also of the same model.
- **A spend limit** ends the run once it has cost that much, helpers and clean-ups included. OpenDyno looks every half
  minute and can only count calls that are finished, so a run can go over by the calls it is in the middle of. What it did
  until then is kept as its result.
- **Stop** ends the run on screen and tears its containers down. A stopped run is listed as stopped, not as a result.
- **RUNS** has one line per run. Press a line for its whole fingerprint. Comparing them is up to you:
  [comparing.md](comparing.md).

## Dev mode: checking the grader while it runs

Turn **dev mode** on in the settings drawer. The cell then pauses after every grade, before the agent hears
anything:

- the **hold view** shows the lines the agent is about to be told and serves the exact build that was graded, so
  you can play it;
- **release** sends the lines and the run carries on.

If a line is wrong, stop the run, fix the grader, prove the fix ([CONTRIBUTING](../CONTRIBUTING.md)), rebuild the
grader image (refused while a run is in flight, paused ones included), and resume from the checkpoint of the
attempt that would have been told the wrong line. The agent never hears it.

The grader is also tested without a model run by the fault-plant suite (`python3 -m tools.faults`): it plants each
spec fault into a copy of the golden game, grades the copy with the real grader, and asserts the right check tells
first. Its engine+AI rows run as a fast tier in the default pytest command. The board phase (`--phase board`) is
opt-in and runs in its own slow tier, not in pytest.

## Resuming

Every graded attempt leaves a checkpoint. A run can resume from any of them: give the checkpoint folder, relative
to `runs/` or as an absolute path anywhere on disk. The resumed cell starts a fresh session on that code, with the
whole spec, and is marked as not a measurement.

## Reset and restore

**Reset** moves every run into a backup and starts a clean tree; **restore** brings a backup back. Both show a
preview first and need a confirmation. The board's history page reads the backups.

## The settings drawer

Refresh the worker image, the grader image, the control plane or the board; the custom tools; how much of the
machine grading may use; dev mode.

## Reference

- [run.md](run.md): starting, following and stopping a run from the command line.
- [comparing.md](comparing.md): how to compare runs yourself.
- [env-vars.md](env-vars.md): every setting, with the line that reads it.
- [live-stream.md](live-stream.md): the per-cell event record, `live.jsonl`.
- [custom-tools.md](custom-tools.md): adding your own buttons to the board's tool drawer.
- [architecture.md](architecture.md): the parts, a cell from start to finish, where a run writes.
- [SECURITY.md](../SECURITY.md): the isolation model and how to report a vulnerability.
- [CONTRIBUTING.md](../CONTRIBUTING.md): auditing the grader and proving a fix.
