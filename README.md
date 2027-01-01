<p align="center"><img src="docs/images/receipt.svg" width="400" alt="A receipt: your setup $7.00, your baseline $18.40, you saved $11.40"></p>

# See how much your agent setup saves you

Compare your setup with one agent alone, or one setup with another. OpenDyno gives every run the same big job and tells you what it cost. Put the two side by side, and you see what you save.

**Made for you if**

- you pay for a big model and hand the simple work to cheap or local ones
- you run local or free models and want to get the most out of them
- you build a harness, a skill or a memory system and want to show what it's worth

## How it works

1. **One big job.** A complete backgammon game in 14 steps: the rules, a computer player, the server, the board, and playing it all the way through.
2. **Your baseline first, a few times.** Take whatever you want to compare against: one agent alone, the setup you use today, or somebody else's. A model's temperature makes every run turn out a little differently, so a few runs show what's normal.
3. **Then your change, a few times too.** A cheaper helper, a new skill, another memory, or a whole different setup. Everything else stays the same.
4. **Fixed like in real life.** When something is off, the agent hears what a player would say: *"I clicked my checker on the bar and no hints appeared."* It fixes that and goes on until the whole game works.
5. **Counted to the last token.** Every agent and every helper, each at its own model's price. Put your runs beside your baseline's, and what's left is the difference your change makes.

## Why you can trust the number

<details>
<summary><b>Built for long-horizon tasks</b></summary>
<br>

What a setup is worth shows over hours, not in one answer: when the context fills up, when work goes to helpers, when something from step 2 matters in step 13. So OpenDyno measures one long job, from the first file to a finished game.

- **14 steps that build on each other.** The rules, a computer player, the server, nine pieces of the board, the gameplay, and everything wired together. A slip in an early step comes back in a later one.
- **One session from start to finish.** The context fills up, gets summed up and goes on, as in real work. You see how each setup copes with it.
- **Every step has to hold.** The next one starts when the last one works. When something breaks that worked before, the agent hears about it.
- **Hours of real work.** Our longest build so far took 1,289 model calls, 131 million tokens and almost 10 hours, and summed up its context 10 times on the way.

</details>

<details>
<summary><b>Deterministic feedback that answers like a user, with no LLM as a judge</b></summary>
<br>

After every try, code tests the rules, the computer player and the server, and then plays the game in a real browser: up to 333 checks. When something is off, the agent isn't told which test failed. It hears what a player would say:

> I clicked my checker on the bar and no hints appeared.

It has to find the cause by itself, as it would with your users.

- **Same fault, same words.** No model gives the verdict, and no model writes the feedback.
- **In the order a player runs into things.** Nobody mentions the doubling cube while the board doesn't open. The first thing that's wrong comes first, and the rest waits.
- **Two voices.** A player tells what you see on the page. A software team tells what's wrong underneath, and names the route or the field.
- **The checks are checked too.** They are tested on 663 games with one planted fault each, and on 226 correct games that are built differently and have to pass. Our own finished game has to pass every check before a new grader is used.

[How a failed check becomes a sentence](docs/problem-speak.md)

</details>

<details>
<summary><b>Every measurement mapped and measured</b></summary>
<br>

No number stands alone. Each one belongs to an agent, a model and a step, so you see where a saving comes from.

| Measured | Mapped to |
|---|---|
| **Tokens**, in five kinds: fresh, cached, cache writes, answers, thinking | every agent, every helper, every model |
| **Money** | each model's own price |
| **Context** | every model call: how full it was, and what each clean-up freed |
| **Time** | every step, with pauses and waiting left out |
| **Tries and failing checks** | every one of the 14 steps |

- **Every result says what it ran on.** The model and its price, the harness version, the grader, the prompts, the clean-up rule, the containers and the code go into one fingerprint. Same fingerprint, same conditions.
- **Luck is measured too.** The same setup never builds the same game twice. A few runs on each side show how far results lie apart by themselves, and a real saving is bigger than that.
- **Nothing is thrown away.** Every event, every report and the code of every try stay on your machine. Open any try and play it.

[What a run records, and where](docs/architecture.md) · [How to compare two setups](docs/comparing.md)

</details>

## See where you save it

<p align="center"><img src="docs/images/curve.svg" width="820" alt="Money spent from start to finished game: your baseline $18.40, your setup $7.00"></p>

Both sides, step by step. The gap between the lines is money you keep.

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
| Pi | 1.12.0 | the main agent waits for them, with Pi's own helper example | ✓ |
| Hermes | 1.1.2 | the main agent waits for them, all on one shared model | ✓ |

Every version passes the same tests on the real program before it joins this list. Using something else? [One adapter](docs/harness-contract.md) plugs it in.

**Your models**

- **Local:** LM Studio, Ollama, oMLX, vLLM, llama.cpp
- **Cloud:** every model on OpenRouter and OrcaRouter, or any other API that speaks the OpenAI format
- **Both together:** a big cloud model in the lead, cheap or local ones as helpers

**Your machine**

A Mac or Linux computer with Docker, Python 3.11+, Node 22+ and 6 GB of free disk space.

**Good to know**

- A full run takes a few hours. Every try is saved, so you can stop and go on later.
- The job is a backgammon game. You can [bring your own](challenges/TEMPLATE/README.md).
- Models without a price tag, like local ones, are counted in tokens and time.

## Try it

**Let your agent do it.** Tell it this:

> Get https://github.com/InevitablyCurious/OpenDyno and set it up with my own system. Follow docs/for-agents.md.

All it needs from you is the key for your models. Or do it yourself:

**1. Start it**

```bash
git clone https://github.com/InevitablyCurious/OpenDyno.git
cd OpenDyno
make start
```

The board opens in your browser.

**2. Add your tools**

Put your setup in one folder inside `setups/`, made for the harness version you want to test:

```
my-loop/
  opencode-2.7.0/     your helpers, skills, plugins, MCPs and rules
  install.sh          the programs they need
  .env                your key, and a model for each helper
```

`make check TOOLS=my-loop` tries every part and tells you in plain words what doesn't fit ([how](docs/setups.md)). Then press **START** and pick `my-loop`.

Want to try a cheaper helper? Change its line in `.env`, run again, and compare the receipts.

**3. Get your receipt**

Run your baseline a few times, then your setup. Watch them side by side, live:

<p align="center"><img src="docs/images/board.png" width="820" alt="The board: the baseline beside your setup, with every try, the context and every helper"></p>

## Help build it

Bring a harness, a new job, or a sharper check. [CONTRIBUTING.md](CONTRIBUTING.md) shows how, and the [docs](docs/architecture.md) show how it works inside.

OpenDyno is free and open source, under the [MIT license](LICENSE).
