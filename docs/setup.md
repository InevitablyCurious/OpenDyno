# Setting it up by hand

`make start` does all of this for you, and skips what is done already. `make stop` ends it. Its logs are in
`runs/.start/`. Another port: `BENCH_DASH_PORT=8727 BENCH_CONTROL_PORT=8728 make start`.

By hand:

Needs Git, Docker Compose v2, Python 3.11+, Node 22+, and a model — local behind an OpenAI-compatible proxy, or cloud through OrcaRouter.

```bash
git clone https://github.com/InevitablyCurious/OpenDyno.git
cd OpenDyno
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
(cd grader && npm ci)
.venv/bin/python scripts/rebuild_worker_image.py
.venv/bin/python scripts/rebuild_grader_image.py
```

Connect a model in `.env` or `config/cloud.env`, then check the setup:

```bash
.venv/bin/python scripts/bench_preflight.py --model <alias>
```

Start the control plane and the board:

```bash
node control/server.mjs                       # http://127.0.0.1:8718
(cd dashboard && docker compose up -d)        # http://127.0.0.1:8717
```

Then **+ BASELINE** runs your harness as it is; **+ run** starts variant B. Running, dev mode, stopping, resuming and variants are in [docs/operating.md](operating.md) and [docs/variants.md](variants.md).

## How to measure

- **Baseline first, more than once.** Every completed baseline joins the average; their spread is the noise floor.
- **Change one thing.** Hold the model, challenge, grader, feedback and compaction fixed.
- **Judge quality and cost together.** Better build wins. Same build in fewer turns or tokens wins. More turns for the same build loses. Δ is turns — read tokens, cache, wall time and context peak beside it.
- **Charge the change.** Count its own tokens and wait for its background work to finish.
- **Read the spread, not one delta.** A single A/B is a hint. An average of several is a result.

## The docs

| Page | What it covers |
|---|---|
| [architecture.md](architecture.md) | The parts, a cell from start to finish, where a run writes. |
| [problem-speak.md](problem-speak.md) | How a failed check becomes the words the agent reads, and the rules every line follows. |
| [variants.md](variants.md) | How a variant B change gets in, with its server, settings, ready and cost hooks. |
| [operating.md](operating.md) | Running, stopping, resuming, dev mode, reset and restore. |
| [live-stream.md](live-stream.md) | The per-cell event record. |
| [env-vars.md](env-vars.md) | Every setting, with the line that reads it. |
| [challenges/README.md](../challenges/README.md) | How a challenge is loaded; start from `challenges/TEMPLATE`. |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Auditing the grader and proving a fix. |
| [SECURITY.md](../SECURITY.md) | The isolation model and how to report a vulnerability. |

## Repository layout

```text
harness/     runs a cell through the phases and records everything
grader/      the checks and the problem-speak lines
task/        the bundled backgammon challenge: scaffold, spec chunks, reference build
challenges/  the template for writing your own challenge
variants/    example variant kits
control/     the control plane, the only process that writes
dashboard/   the board, read-only
images/      worker and grader containers, network sidecar
scripts/     entry points: preflight, rebuild, run
tools/       fault-plant suite and class matrices for auditing the grader
tests/       the instrument's own guards
docs/        how it's built, the problem-speak rules, operating it, variants
```
