# OpenDyno

**A/B testing for the thing around the model.**

A dyno holds an engine at a known load so you can measure what a change did. OpenDyno does that for AI coding agents.

Pin the model, the task, the grader and the words the agent is told. Run the agent. Change one thing — a memory system, a context strategy, a tool, a loop guard, a prompt. Run it again. Compare the two.

The difference is the answer to the question every harness author is really asking: **did my change make the agent build better, or did it just make it busier?**

> **Status: working proof of concept.** A cell builds, grades, tells, retries and finishes end to end; the board, fingerprints, cost records, live mirror and checkpoints work. The grader is still being audited, and no run should be treated as a published measurement yet. Treat a difference as evidence to inspect, not a verdict.

## Why I built this

I wanted a benchmark that answered questions I could act on:

- Did the changes to this system help the agent make fewer mistakes?
- Did it reach the same quality in fewer turns, tokens, or dollars?
- Did it help on a long, multi-phase build — not a one-shot puzzle?
- Could I watch the run while it happened?
- Could I swap one module in or out and compare A to B without rebuilding the world?

What existed was built for a different job: leaderboards, one-shot coding puzzles, raw terminal output, and an LLM reading logs and deciding the score. Terminal output is a terrible measurement surface. A Python traceback tells you the harness crashed, not whether the agent built the thing. An LLM judge adds a second stochastic system to the experiment.

So I built the bench I wanted. It is a small but real build task, a code grader, and a fixed feedback channel. The model is the main stochastic part left. Repeated baselines are how you measure what remains.

## How it works

- **Variant A** is the harness as it is today. Run it, and every completed, non-void A cell that produced a cost total becomes a baseline on that exact setup.
- **Variant B** is the same setup with one component swapped. The first shipped adapter is an opencode plugin: baked into the worker image but loaded only in B.
- Both arms hold the model, the challenge, the grader, the feedback and the measurement fixed. The swapped component is the only difference.

A **cell** is one agent session building the app through every phase, graded after every attempt.

![How OpenDyno compares variant A and variant B: a fixed setup feeds a baseline arm and a swapped-component arm, and the difference is read against the baseline average](docs/diagrams/ab-comparison.svg)

## What makes it different

### A code grader, not an LLM judge

The grader does not ask a model whether the build works. It boots it, plays it, and checks it: conformance checks for the names, routes and debug seam the spec fixes; backend checks in vitest against the engine and server; page checks in Playwright against the real DOM.

One grade is **257 checks across 20 moments** in the bundled challenge. No model writes the verdict, and no model writes the feedback.

### The agent never sees the test

A raw assertion is an answer key:

```text
F12 expected [data-testid="hint"] to have 3 children, found 0
```

That line gives away the check id, the selector, the expected count and the shape of the DOM. An agent optimised for passing checks can add a `div` with three children and never implement hints.

Problem-speak describes the same fault the way a person would:

> I clicked my checker on the bar and no hints appeared.

The agent has to find the bar, trace the click, and implement the hint logic. That is the behaviour being measured.

Feedback is a fixed artifact, not a runtime summary. The same fault produces the same words every time; measured values are included when a number is what the agent needs; the spec's own passage comes back when the agent keeps missing a rule. Only the earliest failing moment is told, so the agent fixes the board before it hears about the doubling cube.

The lines never say *grader*, *gate*, *benchmark*, *test suite* or *assertion* — a guard in `tests/` enforces that. The agent is never told it is being measured, and the feedback stays a constant across A and B.

### One change, at any layer of the loop

The target is a general swap surface: the agent harness or runtime, AGENTS.md and SKILL.md packs, plugins, MCP servers, tool sets, memory, prompts, feedback delivery, orchestration and stop rules — anything that shapes the loop between the model and the work. Each is an adapter into the same measurement.

The first shipped adapter is an opencode plugin. Both variants run on one worker image; the plugin is installed in that image but listed only in a variant B cell's config, and variant A never loads it. A B cell on a vanilla image refuses to start. That is the first seam, not the boundary.

The model and the challenge (including its rules and spec) are baseline settings. The compaction mode — `off`, `after-build`, or `every-idle`, the last compacting at the end of every troubleshooting drive and the default for dev and board-started runs while the CLI stays `off` — is held fixed within a comparison so it cannot confound the swap; a change that targets compaction is run as its own baseline. Everything else is a candidate for the one variable.

A plugin variant can bring its own server, its own settings, a ready command that waits for background work, and a cost command that reports its own model spend. [docs/variants.md](docs/variants.md) walks through a memory system as the first worked example; the roadmap widens the adapters from there.

### A result is not one run

The board does not pick a favourite baseline. Every completed, non-void variant A cell on a fingerprint that produced a cost total joins the average, and a B cell's Δ is measured against that average. Adding a baseline is the only thing that moves it.

Missing data stays missing: an unmeasured token count is `null`, never a fabricated zero. A run whose instrument failed is marked **void** and excluded, never scored as a failure. A cell with no fingerprint belongs to no baseline family.

A single A and a single B can produce a Δ. It is a weak reading. Run A more than once and the noise floor gets tighter — the board accumulates baselines rather than rationing them.

### You can watch it happen

The board shows the run while it is running:

- a **read-only TUI mirror** of the agent's actual `opencode attach` terminal, so you can see what it is doing without touching its session;
- a per-cell **`live.jsonl`** event stream: phase starts, gate verdicts as they land, attempts, token spend per turn, heartbeats;
- a gate wall, a token ticker, build phases and the live cost;
- the screenshot of every graded attempt, and the ability to play the exact build that was graded.

The control plane (`:8718`) is the only process that writes. The board (`:8717`) only reads.

### It is built for long work

The bundled challenge builds in **14 phases**: engine, AI, server, nine board pieces, gameplay, then wiring and verification. After every attempt, all 257 checks run again on a clean copy of the agent's code.

There is no fixed retry cap. A cell keeps working until it passes, runs out of context or budget, or is stopped. Context compaction is recorded when it happens. Every graded attempt leaves a **checkpoint**, so any attempt can be replayed, played on the board, or resumed.

In **dev mode** the run pauses after every grade, before the agent hears anything. The hold view shows the exact lines it is about to be told and serves the exact build that was graded. If a line is wrong, you stop, fix the grader, and resume from that checkpoint. The agent never hears it.

### The change's own cost is measured

A memory system that calls its own models can look cheap if you only count the agent's tokens. `BENCH_VARIANT_COST_CMD` is read before and after each B cell, and the growth is recorded as the change's own cost.

The agent side records input, output, reasoning, cache reads, cache writes, turns, wall time, context peak and compaction — per phase and per cell, in `cost.json`.

### Isolation is part of the measurement

Every cell runs in its own containers, from a fresh worktree, on a network whose only way out is a sidecar that reaches the model and — in B — the change's own server. Builds played from the board run in the grader image with no internet and no host access.

A fault in that machinery is counted as excluded, never as a zero.

### Any model

Local behind an OpenAI-compatible proxy (oMLX, LM Studio, vLLM, llama.cpp), or cloud through OrcaRouter. The model list and its context limits are read live from the proxy, not copied into the repo.

The bench was built and tuned on **Qwen3.6-35B-A3B-MLX-8bit** through opencode. A model of similar capability — tool calling, a large context window, able to work for tens of turns without losing the thread — is the right starting point.

## What you can put on the dyno

The target is anything that shapes the loop between the model and the work:

| Layer | What a variant can change |
|---|---|
| **Harness / runtime** | the agent runtime, its turn loop, its tool protocol |
| **Instructions** | AGENTS.md, system prompts, spec delivery |
| **Skills** | SKILL.md packs, procedures, checklists |
| **Plugins and hooks** | lifecycle hooks, permission modes, tool interception |
| **MCP servers and tools** | tool sets, how they are described, what they can reach |
| **Memory and context** | long-term memory, retrieval, notes files, context selection |
| **Orchestration** | sub-agents, delegation, retry and repair, stop rules |
| **Feedback** | how the agent is told after each attempt, in whose voice, at what detail |
| **Self-verification** | agents that run their own tests or look at their own screen |

The first shipped adapter is an opencode plugin, because that is the smallest seam that lets the whole loop be measured today. The roadmap widens that seam to the rest of the table. The measurement rule does not change: hold the model, challenge, grader, feedback and fingerprint fixed; swap one component; compare.

## What you measure

| Axis | What the run records |
|---|---|
| **Quality** | phases passed, checks passed and still failing, attempts needed, whether the build finished |
| **Cost** | input, output, reasoning, cache read, cache write, turns, wall time |
| **Context** | peak context, compactions and when they happened |
| **The change** | its own model calls, tokens and running cost, recorded separately |
| **Validity** | fingerprint match, void/excluded status, whether the two cells are comparable at all |

The board's single-number Δ is turns against the fingerprint's baseline average. Tokens, cache, wall time and context peak are shown per cell and per phase rather than subtracted into a number that would compare different units.

## How a run works

![One cell from start to finish: isolate, build in phases, grade 257 checks, then either pass to the next phase or tell the first fault, checkpoint, and retry](docs/diagrams/run-pipeline.svg)

1. **Isolate.** A fresh worktree from the challenge's starting files, in its own containers, on a sidecar-only network.
2. **Build in phases.** The agent gets its slice of the spec for each phase: engine, AI, server, then the board in nine pieces, then gameplay, then wiring and verification.
3. **Grade.** After every attempt, the whole suite runs against the agent's code, on a clean checkout, in a container.
4. **Conformance first.** The app must start, the names and routes the spec fixes must exist, and a position set through the debug route must play like one reached by play. If those fail, that is all the agent hears.
5. **One moment at a time.** Findings are staged by the moment a person meets them. The earliest failing moment is told; later faults wait their turn.
6. **Tell, retry, checkpoint.** The agent reads the problem-speak, plus the spec passage when it keeps missing a rule, and gets another attempt. Every graded attempt is saved.
7. **Finish or stop.** The cell ends when the last phase passes, the context or budget runs out, or an operator stops it.

## Quick start

### You need

- Git, Docker with Compose v2, Python 3.11+, Node 22+.
- A model: local behind an OpenAI-compatible endpoint, or cloud through OrcaRouter.
- A few GB of disk for the worker and grader images, plus run artifacts.

### 1. Install

```bash
git clone https://github.com/InevitablyCurious/OpenDyno.git
cd OpenDyno

python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
(cd grader && npm ci)

.venv/bin/python scripts/rebuild_worker_image.py
.venv/bin/python scripts/rebuild_grader_image.py
```

The grader build also grades the reference build and refuses to promote an image that cannot pass its own checks, so the first build takes a while.

### 2. Connect a model

**Local.** The model is served through the local model proxy on `:4545`, tagged for benchmark use. Put its key in `.env`:

```bash
cp .env.example .env
# set LOCAL_LLM_PROXY_API_KEY
```

**Cloud.** Put an OrcaRouter key in the environment or in `config/cloud.env`:

```bash
export ORCAROUTER_API_KEY=...
# or: echo 'ORCAROUTER_API_KEY=...' > config/cloud.env
```

Check the setup:

```bash
.venv/bin/python scripts/bench_preflight.py --model <alias>
# or
.venv/bin/python scripts/bench_preflight.py --cloud --provider <provider> --model <model>
```

Preflight prints **GO** with the exact launch command, or **NO-GO** naming the fix. Use `--variant b` when checking a B setup.

### 3. Start the control plane and the board

```bash
node control/server.mjs            # control plane, http://127.0.0.1:8718
(cd dashboard && docker compose up -d)   # board, http://127.0.0.1:8717
```

Leave the control plane running. It is the only process that writes.

## Your first result

1. **`+ BASELINE`** picks the model and the challenge and runs your harness as it is. That first cell is a baseline. Run it again if you can: each completed cell joins the same fingerprint's average and tightens the noise floor.
2. **`+ run`** starts variant B with the plugin baked into the worker image. A Δ appears once the B cell closes against at least one baseline on the same fingerprint.
3. **Read the board.** If the fingerprints differ, or either side is void, there is no comparison — and the board says why instead of inventing a number.
4. **Stop, resume, inspect.** Stop tears down the cell's containers. Dev mode pauses before every feedback round so you can inspect and play the exact build. Any graded attempt can be resumed from its checkpoint.

Today's plugin adapter is not part of the first run: a B cell on a vanilla image refuses to start. [docs/variants.md](docs/variants.md) shows that first shape — the plugin, its server, its settings and its cost hook — and the roadmap widens the swap surface from there.

## The bundled challenge

Backgammon against a computer opponent: an engine, a server, a page, a doubling cube, and an AI with three difficulties.

It is big enough to need real work, small enough to finish, and nobody's novel invention — so the agent is graded on building, not on guessing what we meant. A sample local cell took about 22 minutes on a 35B model, reached 85 turns, and passed all 257 checks on its second grade. Those numbers are from one early run, not a published measurement; your model, hardware and challenge will differ.

The challenge is the worked example, not the product. To write your own — spec, scaffold, reference solution and grading suite — start from [challenges/TEMPLATE](challenges/TEMPLATE/README.md). A challenge is its own git repo; [challenges/README.md](challenges/README.md) explains how it is loaded.

## What a run leaves behind

```text
runs/<tree>/
  manifest.json
  local/<provider>/<backend>/<model>/
    variantA/cell-NNNN/          the baselines
    variantB/cell-NNNN/          the cells with the change in
```

Each cell folder holds:

- `fingerprint.json` — everything the result depends on;
- `cost.json` — tokens by category, cache, turns, wall time, context peak, compactions;
- `live.jsonl` — every event, in order, as it happened;
- `attempt-N-report.json` and `attempt-N-board.png` for every grade;
- the grader logs, and `checkpoints/cp-NN/tree` for every graded attempt.

A run also writes the **results ledger**, so a completed measurement is not lost when the run tree is rotated.

## Origin

OpenDyno started as a hobby project, built to test **Qwen3.6-35B-A3B-MLX-8bit** running on **opencode**.

Every grading problem was checked by hand against the build it described. Over the course of development I ran more than a thousand backgammon games through the system. It turned out to be a good challenge: not too hard, not too easy, with enough real work to give the model a surface to improve on — and enough failure modes to make the harness visible.

The model is not the point. The instrument is. If you have a memory system, a context strategy, or an orchestration loop you think helps, put it on the dyno and show the difference.

## Status and roadmap

- **Done:** the run loop, board, fingerprints, cost records, live mirror, checkpoints and resume work end to end.
- **Now:** finish the grader audit. Every check, finding and told line is being checked against the build it describes. Until that settles, a run is evidence to inspect, not a final measurement.
- **Next:** run the first published baseline set, with its spread visible, and exercise the first variant B through the plugin adapter.
- **Then:** widen the swap surface beyond the first plugin adapter — more plugin kits, harness and runtime adapters, AGENTS.md and SKILL.md packs, MCP servers, tool sets, memory and orchestration loops, and any other component of the coding loop. Each becomes a variant kit under the same fingerprint and feedback rules.
- **Later:** broaden the corpus with a second challenge, so the instrument is not tied to backgammon or one component.

## Documentation

| Page | What it covers |
|---|---|
| [docs/architecture.md](docs/architecture.md) | The parts, a cell from start to finish, where a run writes. |
| [docs/operating.md](docs/operating.md) | Running, stopping, resuming, dev mode, reset and restore. |
| [docs/variants.md](docs/variants.md) | How a variant B change gets in, including its server, settings and cost hooks. |
| [docs/problem-speak.md](docs/problem-speak.md) | How a failed check becomes the words the agent reads, and the rules every line follows. |
| [docs/live-stream.md](docs/live-stream.md) | The per-cell event record, `live.jsonl`. |
| [docs/env-vars.md](docs/env-vars.md) | Every setting, with the line that reads it. |
| [docs/custom-tools.md](docs/custom-tools.md) | Adding your own buttons to the board's tool drawer. |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Auditing the grader and proving a fix. |
| [SECURITY.md](SECURITY.md) | The isolation model and how to report a vulnerability. |
| [challenges/README.md](challenges/README.md) | How a challenge is loaded; it is its own git repo. |
| [dashboard/README.md](dashboard/README.md) | The board, its tests, and viewing it from another machine. |

## Repository layout

```text
harness/     runs the agent through the phases and records everything
grader/      the checks (conformance, backend, frontend) and the problem-speak lines
task/        the bundled backgammon challenge: starting files, spec chunks, reference build
challenges/  a template for writing your own challenge
variants/    example variant kits (a memory system today)
control/     the control plane, the only process that writes
dashboard/   the board, read-only
images/      worker and grader containers, and the network sidecar
scripts/     entry points: run, rebuild, preflight
tools/       the class-matrix tool for auditing the grader
tests/       the instrument's own tests
config/      local settings: model keys, dev mode, cloud credentials
data/        results ledger and custom-tool job history
docs/        how it's built, the problem-speak rules, operating it, variants
```

## Contributing

The best way in is still: clone it, run it, and audit the grader.

Everything rests on one promise: every line the agent is told is true for the build it was told about. When a line is wrong, the run measures the grader, not the harness. The most useful work is checking that pipeline — from a check, to its finding, to the words the agent reads. [CONTRIBUTING.md](CONTRIBUTING.md) shows how, including the class-matrix tool that proves a fix across a whole class of failure.

## License

MIT. See [LICENSE](LICENSE).
