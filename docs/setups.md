# Bring your tools

Your agent can do all of this for you: [for-agents.md](for-agents.md).

OpenDyno ships each harness in the version we validated. Your tools go into it when the agent's container is built. You
hand over three things, the same for every harness:

```
setups/my-loop/
  opencode-2.7.0/     your tools, laid out the way that harness expects them
  install.sh          the programs they need
  .env                a model for each helper
```

Then check it, and start:

```bash
make check TOOLS=my-loop
make run MODEL=openrouter/anthropic/claude-sonnet-5.6 TOOLS=my-loop
```

On the board, **START** lists every folder in `setups/` under **Tools**. A run checks a folder by itself if it isn't
checked as it is now.

The quickest way in is an example. It has two helpers, a rule, a skill, a plugin and an MCP server:

```bash
cp -R setups/examples/opencode setups/my-loop
```

`setups/` stays on your computer: git ignores it. OpenDyno never changes a file in it.

## The folder

A copy of your harness's own settings folder, made for that version. Its name says which.

| You use | opencode 2.7.0 | Pi 1.12.0 | Hermes 1.1.2 |
|---|---|---|---|
| Your folder today | `~/.config/opencode` | `~/.pi/agent` | `~/.hermes` |
| Helpers, a whole loop | `agent/`, or `agent` in `opencode.json` | `agents/` | `delegation` in `config.yaml` |
| Skills | `skill/` | `skills/` | `skills/` |
| Plugins | `plugin/` | `extensions/` | `plugins/`, switched on in `config.yaml` |
| MCP servers | `opencode.json` | `mcp.json` | `config.yaml` |
| Rules | `AGENTS.md` | `AGENTS.md` | `SOUL.md` |
| Memory | a plugin or an MCP server | an extension or an MCP server | `memories/`, or a plugin |

Today a run can use opencode and Pi. Hermes is next.

- **Links are followed.** Keep your tools where they are and link them in, if you like.
- **`node_modules` is left out:** it was made for your computer. What `package.json` names is installed for the container.
- **The lead** is the agent your harness starts with, like `default_agent` in `opencode.json`. It runs on the model you
  choose at the start.
- **Helpers may start helpers,** two levels deep. For a third level opencode needs `"experimental": { "subagent_depth": 3 }`
  in `opencode.json`.
- **All helpers may work at once,** unless the start names a number: **Helpers at once** on the START screen, or `HELPERS=3`.
  Take a small one if they run on a model on your own computer.
- **Nobody answers in a run.** A lead that waits for your go gets the same step again, and that costs turns.

## install.sh

One line for each program that isn't part of the harness, with a fixed version. It runs once, when the container is
built, with internet and without a key. No programs? Leave it empty.

```sh
npm install -g @colbymchenry/codegraph@1.0.1
apt-get update && apt-get install -y python3-pip && pip install --break-system-packages mcp-server-git==2026.12.25
```

**A run has no internet.** An MCP server that starts with `npx` or `uvx` would be fetched on the spot, so install it here
and start it by its name.

The project is always `/work`. A tool that has to get ready there does it in its own start command, for example
`cd /work; codegraph init; exec codegraph serve --mcp`. What it writes into a folder of its own like `/work/.codegraph` is
never graded and never saved as the agent's work.

## .env

One line for each helper, with the model it runs on, written the way `make models` shows it:

```
GATHER_MODEL=openrouter/deepseek/deepseek-v4.1-flash
IMPL_CODE_WRITER_MODEL=lm-studio/qwen3.6-35b-a3b
```

| Harness | Lines |
|---|---|
| opencode | one per helper: `agent/gather.md` is `GATHER_MODEL=`, `agent/impl/code-writer.md` is `IMPL_CODE_WRITER_MODEL=` |
| Pi | one per file in `agents/` |
| Hermes | `HELPERS_MODEL=`: its helpers share one model |

- **A helper without a line** runs on the lead's model. A model its own file names doesn't count: the line does.
- **Keys** come from OpenDyno's own `.env`. If a key isn't there, put it into this one. No key ever gets into the agent's
  container, where other people's tools run.
- **A server on your own computer,** like a memory server, goes into `UPSTREAM=http://localhost:8000`. In the container
  your tools find its address in the variable `UPSTREAM`. In `opencode.json` that is `{env:UPSTREAM}`.

## The check

`make check TOOLS=my-loop` costs nothing. It looks at the files, then starts the same container a run starts, with a
pretend model, and tries every part. It ends with `READY` and what arrived, or with a line for each thing that is wrong.
`make check` alone lists every folder and how it stands.

A Pi setup is live-checked too: the check starts Pi in that container over its own RPC protocol and proves every part
from the pretend model's requests.

| It says | Do this |
|---|---|
| `it needs one folder named after its harness and version` | name it like `opencode-2.7.0`, and have only one |
| `there is a key in ... line 12` | take it out. Keys belong in `.env` |
| `... points at your own computer` | that path isn't there in the container. Install the program in `install.sh` and call it by name |
| `... needs a program on your own computer` | nothing answers there. Name the server as `UPSTREAM=` in `.env` |
| `... has no fixed version` | write `@1.2.3` or `==1.2.3` behind the name |
| `install.sh stopped with exit code ...`, `the packages of package.json couldn't be installed` | the lines below it are the program's own words |
| `... is never read` | your harness doesn't know the file. Point to it from its settings, or take it out |
| `X_MODEL is in .env, but there is no such helper` | the helper has another name, or is gone |
| `X_MODEL: ... has no model ...` | `make models PROVIDER=... FIND=...` shows the names |
| `its tool ... doesn't start` | its command is wrong, or its program isn't in `install.sh` |
| `its tool ... starts but offers nothing` | many tools only work in the project: start with `cd /work` |
| `the MCP server ... never arrives` | a Pi setup: the server didn't start, or its namespace isn't listed as connected. Its command is wrong, or its program isn't in `install.sh` |
| `its plugin ... doesn't load` | mostly a package that `package.json` doesn't name |
| `helper ... never reached its model` | its file can't be read, or it is switched off |

A `READY` holds until you change something in the folder. A folder that wasn't ready is checked again at every start.

## What a run keeps

`runs/<the run>/variantA/cell-0000/setup/` has the folder and `install.sh` as they were, never `.env`. The fingerprint
holds what they were, and which agent ran on which model. A run that was stopped goes on only with the same setup.
