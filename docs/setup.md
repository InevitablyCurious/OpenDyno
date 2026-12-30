# Setting it up by hand

`make start` does all of this for you, and skips what is done already. `make stop` ends it. Its logs are in
`runs/.start/`. Another port: `BENCH_DASH_PORT=8727 BENCH_CONTROL_PORT=8728 make start`.

By hand:

Needs Git, Docker Compose v2, Python 3.11+, Node 22+, and a model: a router's key, or a server of your own that speaks the OpenAI API.

```bash
git clone https://github.com/InevitablyCurious/OpenDyno.git
cd OpenDyno
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
(cd grader && npm ci)
.venv/bin/python scripts/rebuild_worker_image.py
.venv/bin/python scripts/rebuild_grader_image.py
```

Check the setup:

```bash
.venv/bin/python scripts/bench_preflight.py
```

Start the control plane and the board:

```bash
node control/server.mjs                       # http://127.0.0.1:8718
(cd dashboard && docker compose up -d)        # http://127.0.0.1:8717
```

Then press **START** on the board and choose a model, or start from a terminal: [run.md](run.md). One start is one run
and gives one result. How to compare several is in [comparing.md](comparing.md).

## The docs

| Page | What it covers |
|---|---|
| [for-agents.md](for-agents.md) | The whole way for an agent: get it, start it, and set it up with somebody's own system. |
| [setups.md](setups.md) | Your own tools: what goes into the folder, and what the check says. |
| [run.md](run.md) | Starting, following and stopping a run from the command line. Written so an agent can do it from this page alone. |
| [comparing.md](comparing.md) | How to compare runs yourself, and what the fingerprint tells you. |
| [architecture.md](architecture.md) | The parts, a cell from start to finish, where a run writes. |
| [problem-speak.md](problem-speak.md) | How a failed check becomes the words the agent reads, and the rules every line follows. |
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
control/     the control plane, the only process that writes
dashboard/   the board, read-only
images/      worker and grader containers, network sidecar
setups/      your own tools, one folder each; examples/ to copy from
scripts/     entry points: preflight, rebuild, run
tools/       fault-plant suite and class matrices for auditing the grader
tests/       the instrument's own guards
docs/        how it's built, the problem-speak rules, operating it
```
