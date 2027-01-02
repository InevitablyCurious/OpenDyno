# Setting it up with somebody's own system

For the agent that does it. Somebody told you: get OpenDyno and make it run with my system. This is the whole way, in
order.

## 1. Get it and start it

```bash
git clone https://github.com/InevitablyCurious/OpenDyno.git
cd OpenDyno
nohup make start > start.log 2>&1 &
```

The first start builds two containers and takes ten to twenty minutes. Most agents don't let a command run that long, so it
runs in the background here. Read `start.log` now and then. It is done when it says `The board is at http://...`.

If something is missing on this computer, such as Docker, it says what. Put that right and run `make start` again: it goes on
where it was. If OpenDyno runs on this computer already, it says in which folder. Use that one, unless they want a second.

## 2. Find their system

Ask which one they mean, or look where their harness keeps it (`~/.config/opencode` for opencode). If it is a project of its
own, read how it installs itself. You need to know:

- which agent leads, and which are its helpers
- the model each of them runs on
- the programs it needs, such as MCP servers and command line tools
- the settings it asks for

OpenDyno runs one version of each harness: today opencode 2.7.0, Pi 1.12.0 and Hermes 1.1.2. A system made for another
version may need changes. Make them in the folder below, never in their own files.

## 3. Make the folder

`setups/<name>/`, laid out as [setups.md](setups.md) says. Copy their files or link to them. Take what belongs to the system
and leave out the rest: other agents, backups, `provider` entries, keys.

What is easily forgotten:

- **Who leads.** `"default_agent": "<name>"` in `opencode.json`. Without it opencode's own agent leads, and theirs may never
  be asked.
- **A line for every helper** in `.env`. One without a line runs on the lead's model.
- **Helpers of helpers.** opencode lets them go two levels deep, and a helper below that can't start any. For a third level
  add `"experimental": { "subagent_depth": 3 }` to `opencode.json`.
- **How many at once.** OpenDyno lets all their helpers work at the same time. If those run on a model on their own computer,
  that can be too much for it: start with a small number, like `HELPERS=3`, or tell them to pick one on the START screen.
- **Waiting for a person.** Nobody answers in a run. A lead that asks before it starts gets the same step again, and that
  costs turns. If their system has such a rule, tell them. They decide whether the folder's copy should say "start right
  away".

## 4. The keys are theirs

You never need to see one. `make providers` shows which are set. For one that is missing, ask them to press **START** on the
board, pick the provider and paste it there, or to put it into `.env` in this folder.

## 5. Check it

```bash
make check TOOLS=<name>
```

It costs nothing and tries every part in the container a run uses. Do what each line says
([what they mean](setups.md#the-check)) until it says `READY`. Then read the notes below it: they are allowed, but may not be
what somebody wants.

## 6. Hand it over

Tell them what you put in and what you left out, which helper runs on which model, and that it is `READY`.

A run takes hours and costs money, so start one only if they asked for it. They press **START** and pick the folder under
**Tools**, or you start it:

```bash
make run MODEL=<provider>/<model> TOOLS=<name> LIMIT=20
```

[run.md](run.md) has every setting, how to follow a run, and what to do when it says no.

**Change nothing else in here.** The folder and `.env` are theirs. If OpenDyno itself seems wrong, say so and leave it: its
code is part of every result's fingerprint.

## 7. If their system is Pi (pi 1.12.0)

Only what is different from opencode:

- **Helpers** are `agents/*.md` files, not `agent`/`agents` in `opencode.json`. A helper's model can go in the leading `---`
  block of its file as `model: <provider/model>`, or as a `<NAME>_MODEL=` line in `.env`. The `.env` line wins; with no line
  a helper runs on the lead's model.
- **MCP servers** live in `mcp.json` under `{ "mcpServers": { ... } }`, not `mcp.servers`.
- **How many at once.** Helpers are capped at 3 inside Pi's extension. `unlimited` means that same 3, and a run asking for
  more is refused by name.
- **The board.** Pi's lead reads along on a private copy of its session inside the cell (its helpers have no session file, so their steps show as text); its live events, helpers and results come through the board too.
- **Version.** Pi runs one version, 1.12.0 (opencode is 2.7.0).

## 8. If their system is Hermes (hermes 1.1.2)

Only what is different from opencode:

- **Helpers** are delegated in `config.yaml` (`delegation`), all on one model: a `HELPERS_MODEL=` line in `.env`. With no
  line they run on the lead's model. Helpers are inline — the lead waits for them — and one level deep.
- **Rules** live in `SOUL.md`, not `AGENTS.md`. Skills and plugins go in `skills/` and `plugins/`, switched on in
  `config.yaml`; MCP servers live in `config.yaml` too.
- **Memory.** A memory can be `memories/` in the folder, or a plugin, but a run starts empty: the folder's `memories/`,
  learned skills, earlier chats, timers and task boards don't come along — only `SOUL.md`, a cleaned `config.yaml`,
  your own skills, plugins and hooks, and the keyless provider files `mem0.json`/`honcho.json` (if you use one of
  Hermes's own memory providers) do (what's left out stays home and is left out of the cell image too).
  A service outside goes in `.env` as `UPSTREAM=`
  ([setups.md](setups.md)).
- **Thinking level.** Set it in `config.yaml` under `agent.reasoning_effort`.
- **The board.** Hermes's lead and helpers run their screen in the container — the shipped TUI resumed with
  `HERMES_TUI_RESUME`; a helper's screen is a read-only replay of its finished steps, not a live stream (the shipped
  gateway refuses `lazy`). Its live events, helpers and results come through the board, and the board shows a
  "Learning" pill while its background review runs after a turn.
- **Version.** Hermes runs one version, 1.1.2.
