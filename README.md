<p align="center"><img src="docs/images/receipt.svg" width="400" alt="A receipt: your setup $7.00, one agent alone $18.40, you saved $11.40"></p>

# See how much your agent setup saves you

OpenDyno gives the same big job to one agent alone and to your setup. Both build a complete, working game. You get the receipt.

**Made for you if**

- you pay for a big model and hand the simple work to cheap or local ones
- you run local or free models and want to get the most out of them
- you build a harness, a skill or a memory system and want to show what it's worth

## How it works

1. **One big job.** A complete backgammon game in 14 steps: the rules, a computer player, the server, the board, and playing it all the way through.
2. **Built twice.** Once by one agent alone, once by your setup. Same start, same finish line.
3. **Fixed like in real life.** When something is off, the agent hears what a player would say: *"I clicked my checker on the bar and no hints appeared."* It fixes that and goes on until the whole game works.
4. **Counted to the last token.** Every agent and every helper, each at its own model's price.

## Why you can trust the number

| | A usual benchmark | OpenDyno |
|---|---|---|
| **The job** | many small tasks | one big job, start to finish |
| **The work** | graded once | feedback, fix, again, until it works |
| **The judge** | tests, or another AI | code that plays the game |
| **What it measures** | the model | your whole setup: harness, helpers, models, memory, skills |

## See where you save it

<p align="center"><img src="docs/images/curve.svg" width="820" alt="Money spent from start to finished game: one agent alone $18.40, your setup $7.00"></p>

The same two builds, step by step. The gap between the lines is money you keep.

## What do you use to save context?

Every one of these promises savings. Find yours, and see what it really brings.

| | You use | OpenDyno shows you |
|---|---|---|
| **Load less** | Skills (`SKILL.md`) | what loading know-how on demand saves |
| | Instruction files (`AGENTS.md`, `CLAUDE.md`) | what your rules cost on every call |
| | Code maps and search, like codegraph or Serena | how much less gets read |
| | MCP servers and tools | what the tool list itself takes up |
| **Keep it small** | Compaction | when it ran, and what it freed |
| | Pruning plugins, like context-mode | how full the context stays |
| | Output trimmers, like RTK | how much noise the model never sees |
| | Short-answer styles, like Caveman | what fewer words are worth |
| | Fresh starts and loops, like Ralph | what a clean start saves |
| **Share the work** | Helpers and orchestration | what every single helper used |
| | Cheap or local models for the simple work | each model at its own price |
| | Model routers | where each call went, and what it cost |
| **Remember** | Memory, like claude-mem or Honcho | what it saves, minus what it costs to run |
| | Plans and notes in files | what picking up where you left off saves |
| **Pay less** | Prompt caching | fresh and cached tokens, side by side |
| | Thinking level | what more thinking buys you |

## Works with what you use

**Your harness**

| Harness | Version | How its helpers work | Tested |
|---|---|---|---|
| opencode | 2.7.0 | in the background, and helpers can have helpers | ✓ |
| Hermes | 1.1.2 | in the background | ✓ |
| Pi | 1.12.0 | the main agent waits for them, with Pi's own helper example | ✓ |

Every version passes the same tests on the real program before it joins this list. Using something else? [One adapter](docs/harness-contract.md) plugs it in.

**Your models**

- **Local:** LM Studio, Ollama, oMLX, vLLM, llama.cpp
- **Cloud:** every model on OrcaRouter
- **Both together:** a big cloud model in the lead, cheap or local ones as helpers

**Your machine**

A Mac or Linux computer with Docker, Python 3.11+, Node 22+ and 6 GB of free disk space.

**Good to know**

- A full run takes a few hours. Every try is saved, so you can stop and go on later.
- The job is a backgammon game. You can [bring your own](challenges/TEMPLATE/README.md).
- Models without a price tag, like local ones, are counted in tokens and time.

## Try it

**1. Start it**

```bash
git clone https://github.com/InevitablyCurious/OpenDyno.git
cd OpenDyno
make start
```

The board opens in your browser.

**2. Add your tools**

Put your setup in one folder, made for the harness version you want to test:

```
my-loop/
  opencode-2.7.0/     your helpers, skills, plugins, MCPs and rules
  install.sh          the programs they need
  .env                your key, and a model for each helper
```

`make check` tries every part and tells you in plain words what doesn't fit. Then press **+ RUN** and pick `my-loop`.

Want to try a cheaper helper? Change its line in `.env`, run again, and compare the receipts.

**3. Get your receipt**

OpenDyno builds the game once with one agent alone and once with your setup. Watch both, live:

<p align="center"><img src="docs/images/board.png" width="820" alt="The board: one agent alone beside your setup, with every try, the context and every helper"></p>

## Help build it

Bring a harness, a new job, or a sharper check. [CONTRIBUTING.md](CONTRIBUTING.md) shows how, and the [docs](docs/architecture.md) show how it works inside.

OpenDyno is free and open source, under the [MIT license](LICENSE).
