# OpenDyno

**A/B testing for the thing around the model.**

You built something for coding agents — a memory system, a skill pack, a context strategy, a plugin, a loop guard. You think it helps. You have no way to know whether it makes the agent build better, or just makes it busier.

Benchmarks score models. Tests score code. LLM judges add a second stochastic system. Nothing holds the model, the task, the grader and the feedback fixed and measures what *your* change did to the build.

OpenDyno is a dyno for that loop. Pin the model, challenge, grader and the words the agent is told. Run the agent through a long build. Change one component. Run again. Compare.

*Status: working proof of concept. The run loop, grader, board and checkpoints work end to end; the grader is being audited line by line before any run is called a published measurement.*

**Contents** — [The idea](#the-idea) · [How the measurement works](#how-the-measurement-works) · [What you can put on the dyno](#what-you-can-put-on-the-dyno) · [What you measure](#what-you-measure) · [How to measure](#how-to-measure) · [The open framework](#the-open-framework) · [Quick start](#quick-start) · [Docs](#documentation)

## The idea

The grader is a deterministic code oracle — no model writes the verdict and no model writes the feedback. It boots the build, plays it, and runs checks against the engine, server and real DOM.

A raw assertion is an answer key:

```text
F12 expected [data-testid="hint"] to have 3 children, found 0
```

That line gives away the check id, the selector, the expected count. An agent optimised for checks can satisfy the markup without implementing hints.

OpenDyno tells the agent what a person would say:

> I clicked my checker on the bar and no hints appeared.

The agent has to find the bar, trace the click, and implement the hint logic. That is the behaviour being measured. The same fault produces the same words every time, and feedback never names the grader, a test or an assertion. It is a fixed part of the experiment, identical in both arms.

## How the measurement works

1. **One cell, one build.** Every cell runs in its own containers, from a fresh copy of the starting files, on a network whose only way out is a sidecar. The bundled challenge is a 14-phase backgammon build — engine, AI, server, nine board pieces, gameplay, wiring.
2. **Grade after every attempt.** The whole suite runs against a clean copy of the agent's code after every try. The earliest failing moment is told; later faults wait. A piece that breaks an earlier one is rolled back to the last good build. There is no retry cap. Every graded attempt leaves a checkpoint.
3. **Tell the truth, in human words.** Feedback is staged by the moment a player meets the app. Page failures speak in a player's voice; code failures speak as a team, naming the route or the field. A failure can carry its own aspect, wait on a check it depends on, quote what was measured, or hand back the spec's own words. When a check cannot attribute a failure to the build, the run raises an alarm instead of telling the agent a false line.
4. **Every result records what it ran on.** Prompts, scaffold, reference build, grader, harness, model, compaction line, images and commit are recorded when the cell starts. A changed grader, prompt pack or image starts a new baseline instead of silently mixing old results with new.
5. **A baseline is an average, not a pick.** Every completed baseline on the same setup joins its average. Their spread is the noise floor. A variant B swaps one component, and its own model calls are counted separately from the agent's.

The rules behind every told line are in [docs/problem-speak.md](docs/problem-speak.md); how the suite proves a line true is in [CONTRIBUTING.md](CONTRIBUTING.md).

## What you can put on the dyno

Anything that shapes the loop between the model and the work: harness or runtime, instructions and prompt packs, skills, plugins and hooks, MCP servers and tools, memory and context, orchestration and stop rules, feedback delivery, self-verification.

The first shipped adapter is an opencode plugin: baked into one worker image for both arms, loaded only in the B cell's config. A change with its own server reaches it through the cell's sidecar; its settings come in by name; a ready hook waits for background work; a cost hook records its model spend. The harness never looks inside the change.

## What you measure

| Axis | What the run records |
|---|---|
| **Quality** | phases passed, checks passed and still failing, attempts, whether the build finished |
| **Cost** | input, output, reasoning, cache reads and writes, turns, wall time |
| **Context** | peak context, compactions and when they happened |
| **The change** | its own model calls, tokens and running cost, recorded separately |
| **Validity** | whether the two cells ran on the same setup and are comparable |

## How to measure

- **Baseline first, more than once.** Every completed baseline joins the average; their spread is the noise floor.
- **Change one thing.** Hold the model, challenge, grader, feedback and compaction fixed.
- **Judge quality and cost together.** Better build wins. Same build in fewer turns or tokens wins. More turns for the same build loses. Δ is turns — read tokens, cache, wall time and context peak beside it.
- **Charge the change.** Count its own tokens and wait for its background work to finish.
- **Read the spread, not one delta.** A single A/B is a hint. An average of several is a result.

## The open framework

The backgammon challenge is the worked example, not the product. A challenge is its own git repo — starting files, spec in chunks, reference build and grading suite — starting from [challenges/TEMPLATE](challenges/TEMPLATE/README.md). The swap seam is designed to take the rest of the list above.

The goal is a measurement framework anyone can contribute to: bring a component as a variant, write a challenge, or help audit the grader's truthfulness. It is being built in the open and opened for contribution once the proof of concept lands.

Where it stands: the run loop, board, records and checkpoints work end to end. The grader audit is in progress. Next are the first published baseline set and the first variant through the plugin adapter, then more adapters and a second challenge.

## Quick start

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

Then **+ BASELINE** runs your harness as it is; **+ run** starts variant B. Running, dev mode, stopping, resuming and variants are in [docs/operating.md](docs/operating.md) and [docs/variants.md](docs/variants.md).

## Documentation

| Page | What it covers |
|---|---|
| [docs/architecture.md](docs/architecture.md) | The parts, a cell from start to finish, where a run writes. |
| [docs/problem-speak.md](docs/problem-speak.md) | How a failed check becomes the words the agent reads, and the rules every line follows. |
| [docs/variants.md](docs/variants.md) | How a variant B change gets in, with its server, settings, ready and cost hooks. |
| [docs/operating.md](docs/operating.md) | Running, stopping, resuming, dev mode, reset and restore. |
| [docs/live-stream.md](docs/live-stream.md) | The per-cell event record. |
| [docs/env-vars.md](docs/env-vars.md) | Every setting, with the line that reads it. |
| [challenges/README.md](challenges/README.md) | How a challenge is loaded; start from `challenges/TEMPLATE`. |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Auditing the grader and proving a fix. |
| [SECURITY.md](SECURITY.md) | The isolation model and how to report a vulnerability. |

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

## Contributing

The best way in is still: clone it, run it, and audit the grader. Everything rests on one promise — every line the agent is told is true for the build it was told about. When a line is wrong, the run measures the grader, not the harness. [CONTRIBUTING.md](CONTRIBUTING.md) shows how, including the class-matrix tool that proves a fix across a whole class of failure.

You can also put a harness on the dyno ([docs/variants.md](docs/variants.md)) or write a challenge ([challenges/TEMPLATE](challenges/TEMPLATE/README.md)). The framework opens for contribution once the proof of concept lands.

## Origin

OpenDyno started as a hobby project built to test **Qwen3.6-35B-A3B-MLX-8bit** running on **opencode**. Over development, more than a thousand backgammon games were run through it — enough real work to expose the failure modes that make a harness visible. The model is not the point. The instrument is.

## License

MIT. See [LICENSE](LICENSE).
