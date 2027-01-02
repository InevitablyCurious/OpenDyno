# Running it from the command line

Everything the board's START does, for a terminal, a script or an agent. Both go through the control plane, with the
same checks and the same refusals. This page is all you need.

One command is one run and gives one result: what the run cost and a fingerprint of what it ran on. OpenDyno never
compares two runs for you. [comparing.md](comparing.md) says how to do that well.

## Before the first run

```bash
make start
```

This sets up what is missing, starts the control plane and opens the board. It needs Docker, Node 22 and Python 3.11.

Keys live in `.env` in this folder, one per line, under the name `make providers` shows:

```
OPENROUTER_API_KEY=sk-or-...
```

A key never goes into a command. The start screen can save one too; the file is the same.

## Start a run

**With a model from the Provider List.** Size and prices come from the provider.

```bash
make providers                                  # who is on the list, and which keys are set
make models PROVIDER=openrouter FIND="claude"   # what they offer, with size and price
make run MODEL=openrouter/anthropic/claude-sonnet-5.6 LIMIT=20
```

**With any other OpenAI-compatible address,** such as Ollama, LM Studio, vLLM, llama.cpp or a router of your own.
You say how big the model is, and what it costs if you want to see a cost.

```bash
make run URL=http://localhost:11434/v1 MODEL=qwen3.6:35b CONTEXT=131072
make run URL=https://llm.example.com/v1 KEY=EXAMPLE_API_KEY MODEL=big-model CONTEXT=200000 PRICE_IN=2 PRICE_OUT=10
```

| Setting | Needed | What it is |
|---|---|---|
| `MODEL` | always | `<provider>/<model>` from the list, or with `URL` the name the address uses for it |
| `URL` | for an address of your own | where the API lives, up to and including `/v1`. `localhost` is this machine |
| `KEY` | if the address wants one | the NAME of the key in `.env`, never the key itself |
| `CONTEXT` | with `URL` | how many tokens fit into the model at once |
| `OUTPUT` | no | the longest answer in tokens. Default: 32000, or a quarter of the context if that is less |
| `PRICE_IN`, `PRICE_OUT` | no | dollars per million tokens. Leave them out and the cost stays empty; `0` means free |
| `PRICE_CACHE_READ`, `PRICE_CACHE_WRITE` | no | the same for text the model has seen before. Left out, it costs what input costs |
| `LIMIT` | no | dollars. The run stops once its finished calls have cost this much; the call it is in then can still come on top. Needs `PRICE_IN` and `PRICE_OUT`, or a listed model with prices |
| `HARNESS` | no | `opencode`, `pi` or `hermes`, the three proven today ([harness-versions.md](harness-versions.md)) |
| `HELPERS` | no | how many helper agents may work at once: `1` to `8`, `unlimited`, or `off`. One that only waits for its own helpers doesn't count. A model on your own computer has to serve them all at the same time, so keep the number small there. Left out, `BENCH_HELPERS` in `.env` says it; without that line it's off, or `unlimited` for `TOOLS` with helpers, which can't do without |
| `TOOLS` | no | your own tools: the name of a folder in `setups/` ([setups.md](setups.md)). Its helpers run on the models its `.env` names |
| `CHALLENGE` | no | which game to build, if you added one of your own ([challenges](../challenges/README.md)) |
| `PREVIEW=1` | no | say what the run would do and stop there |
| `JSON=1` | no | answer with data instead of words. Works with every command on this page |

`make run` first shows what will happen, then checks that everything is ready, then starts. That takes up to a minute.
It ends when the run is going, not when it is done: a whole run takes hours.

```
model: anthropic/claude-sonnet-5.6 from OpenRouter (https://openrouter.ai/api/v1)
context: 1,000,000 tokens
price per million tokens: in $2, out $10, cache read $0.1, cache write $2.5
harness: opencode
tools: none
spend limit: the run stops at $20
clean-up: before every new step, and inside a step once the context is more than 70% full
helpers: off, the agent works alone

Started: 1798601854/openrouter/anthropic-claude-sonnet-5-6/run-1::0
```

The name after `Started` is the run. You can start several at once; each is on its own.

One more setting holds for every run and lives in `.env`: `BENCH_COMPACT_ABOVE`, when the context is cleaned up.
[env-vars.md](env-vars.md) has them all. A thinking level that your setup names counts too; nobody set one, and the
model's own default holds ([setups.md](setups.md#a-thinking-level)).

With `HARNESS=pi`, OpenDyno compacts at its own threshold. Pi cannot report its own clean-ups, so the start's data
carries a warning that the stop after two self-compactions before one grade cannot count them. A `LIMIT` still stops
the run at the spend line, and the bill comes from Pi's own session record (JSONL), helpers included.

A Pi run's lead reads along on a private copy of its session inside the cell — a screen control opens with a
private models.json at a dead baseUrl and `PI_OFFLINE=1`, so it makes no model request and never writes the run's
file; its helpers have no session file, so their steps show as text. The start's harness data still says
`helper_view: "none"`. The board shows a Pi cell from its live stream record — its phases, gates, helpers,
compactions, heartbeat and end — and has no opencode event feed to subscribe to: its agent-event rows and per-step
context come from the harness reading Pi's own RPC stream.

With `HARNESS=hermes`, OpenDyno cleans up at its own threshold through Hermes's own command. Its helpers run inline —
the lead waits for them — one level deep, all on the one `HELPERS_MODEL`. A Hermes run's lead and helpers run their
screen in the container — the shipped TUI resumed with `HERMES_TUI_RESUME`; a helper's screen is a read-only replay
of its finished steps, not a live stream (the shipped gateway refuses `lazy`). The start's harness data still says
`helper_view: "text"`. The board shows it from its live stream record, with a "Learning" pill while the background
review runs after a turn.
[harness-versions.md](harness-versions.md) lists what Hermes cannot do, honestly.

A Hermes bill is read from Hermes's own `state.db` and counts all five token kinds — fresh, cached, cache writes,
answers and thinking — for the lead, every helper, the background review and any title call, plus the clean-up summary
the run captures through Hermes's own push. Cached tokens are priced at the cached rate, thinking at the answer rate. A
Hermes run's `context_peak` is `null` (Hermes doesn't keep it); a request still in flight when the run stopped can be
answered by the provider but never reaches the bill.

## With your own tools

```bash
make check                     # every folder in setups/, and whether it is ready
make check TOOLS=my-loop       # try every part of one; costs nothing, about half a minute
make run MODEL=openrouter/anthropic/claude-sonnet-5.6 TOOLS=my-loop
```

[setups.md](setups.md) says what goes into the folder and what to do about each thing the check can say. `make run` checks
a folder first when it isn't checked as it is now, and starts nothing while something is wrong.

## Follow it, stop it, read the result

```bash
make runs                      # every run: how far it is, what it cost, its fingerprint
make run-stop RUN=<name>       # stop one, with the name make runs shows
```

A run is over when `make runs` no longer says `running`. What it used and cost is added up when it is over. In
`make runs JSON=1` each run has:

| Field | What it is |
|---|---|
| `run` | its name |
| `setup` | the folder in `setups/` it worked with, or `null` |
| `outside_service` | the server outside the container the tools used, or `null` when there was none or it points at this computer (`localhost`, a loopback address, `host.docker.internal`). Its own bill is not in `cost_usd` |
| `running` | still going |
| `passed` | the whole game is built and every check is green |
| `step`, `steps` | the last step that passed, and how many there are |
| `ending` | what ended it before the last step: `spend limit reached` or `out of context`. That is a result too. Else `null` |
| `why_not` | why its numbers are no result (stopped, started from a save, ...), else `null` |
| `cost_usd` | dollars, `null` when a price is not known |
| `tokens`, `turns`, `context_peak`, `seconds` | everything the model read and wrote, how often it was asked, the most context it held, time without pauses |
| `fingerprint` | the code of what it ran on. Same code, same conditions; [everything that counts](comparing.md#what-the-fingerprint-tells-you) |

`null` always means "not known", never zero. Everything a run left behind is in `runs/<name without ::0>/`: `model-card.json`
is the model as it was used, `variantA/cell-0000/cost.json` the numbers step by step, `fingerprint.json` beside it what went
into the code.

If **dev mode** is on (the ☰ menu on the board), a run waits after every grade until someone releases it there. Turn it
off for runs nobody watches.

## When it says no

A command that is refused ends with exit code 1 and says why; a setting it doesn't know is exit code 2.

| It says | Do this |
|---|---|
| `OpenDyno doesn't answer at ...` | `make start` |
| `The OpenDyno that runs here works in ...` | there are two on this computer. Use `make` in the folder it names |
| `... needs a key: X is not set yet` | put `X=...` into `.env`. No restart needed |
| `... doesn't accept the key X` | the key is wrong, or out of credit |
| `... doesn't answer at ...` | the model's server is off, or the address is wrong. Try `curl <URL>/models` |
| `there is no provider "..."` | `make providers` lists them. Anything else goes with `URL=` |
| `... has no model "..."` | `make models PROVIDER=... FIND=...` |
| `how many tokens fit into the model at once?` | add `CONTEXT=`; the number is on the model's page or in its server's settings |
| `a spend limit needs the price of ...` | add `PRICE_IN=` and `PRICE_OUT=`, or leave `LIMIT` out. With `TOOLS`, every helper's model needs a price too |
| `my-loop is NOT READY` | the lines below it say what is wrong: [setups.md](setups.md#the-check) |
| `"X" can't be used yet. Possible today: opencode, pi, hermes` | pick a proven harness. [harness-versions.md](harness-versions.md) lists them |
| `my-loop is made for opencode, and this start is on pi` | start with the harness the folder is made for, or use a folder for this one |
| `This run was made on a different opencode or version and cannot be resumed — start a new run.` (the harness's own name appears there: `pi` or `hermes` for those), or `This run was made on an older opencode and cannot be resumed — start a new run.` | a saved run resumes only on the same harness and version, and onto the same outside server |
| `Not ready for a run: worker image / grader image ...` | `make start` rebuilds what is outdated |
| `Not ready for a run: control plane / board ...` | `make stop`, then `make start` |
| `'...' is running and changes what a run is measured with` | a rebuild is going on. Wait for it, then start again |

## Keep a provider or a model of your own

What the "+" on the start screen adds is saved in `config/providers.local.json`. You can write it by hand. `price` is
dollars per million tokens, `null` is "not known".

```json
{
  "providers": [
    { "id": "lm-studio", "name": "LM Studio", "base_url": "http://localhost:1234/v1", "key": null }
  ],
  "models": {
    "lm-studio": [
      { "id": "qwen/qwen3.6-35b-a3b", "context": 131072, "output": null, "price": { "in": 0, "out": 0, "cache_read": null, "cache_write": null } }
    ]
  }
}
```

Then `make run MODEL=lm-studio/qwen/qwen3.6-35b-a3b`. A model only needs its own entry if the provider's list doesn't say how
big it is. A provider can offer just some of what it lists: `"only": { "purpose": "bench" }` keeps the entries that say so.
