# Comparing runs

OpenDyno gives you the result of one run: how far it came, what it cost, and a fingerprint of what it ran on. What you
compare it with, and working that out, is yours. You write down what you did and what came out, like any measurement.

You can compare whatever you like: one agent against a whole loop, your loop against its next version, the same setup on a
cheaper model.

1. **Run what you have, a few times.** The same model on the same task never does exactly the same thing twice. Three runs show
   you how far apart its results lie. That is the least a change has to beat.
2. **Change one thing.** The model, a tool, a setting. Change two and you won't know which one did it.
3. **Run that a few times too.** You can start several at once.
4. **Write down every run,** also the bad ones: the result, the cost, the fingerprint. `make runs JSON=1` gives you all of them as
   data.
5. **Finished first, then cheap.** A run that costs half and stops at step 6 saved nothing. Compare what runs cost once they
   got equally far.
6. **Look at the spread, not at the best run.** If the two groups overlap, you haven't found a difference yet. Run more.

## What to count

Cost is the number most people want. Beside it, look at `turns` (how often the model was asked), `tokens`
(everything it read and wrote), `context_peak` (how full it got) and `seconds`. If your change has costs of its own that don't
go through the run's model, such as a server that calls another model, add them yourself.

## What the fingerprint tells you

Same fingerprint, same conditions. Change one thing, and it is another one. So your two groups have two fingerprints, and
`fingerprint.json` in each run's folder shows every part: what you changed should be the only thing that differs.

| Part | What counts |
|---|---|
| The job | what the agent is told, the starter files, the example solution |
| The grader | every file, how its container is built, and every program in there with its version |
| The harness | which one, in which version |
| The agent's container | how it is built, and every program in there with its version |
| OpenDyno | its own code that drives a run |
| The model | name, address, context size, longest answer, prices |
| The settings | thinking effort, when the context is cleaned up, how many helpers at once and how deep they go |
| Your tools | every file in the folder, `install.sh` and what it installs, which agent runs on which model |
| The limits | steps in one try, time for one command, how long the agent may stay silent |
| The container's size | processors, memory, processes |

**Written down beside it, without a say:** when and where a container was built, the commit, the names you gave your provider
and your folder, the address of a model on your own computer, a spend limit, dev mode, and your computer.

A container you build again next week gives the same fingerprint, as long as the same programs go in. System programs get an
update now and then, and that counts. `programs-agent.txt` and `programs-grader.txt` beside `fingerprint.json` list every
program, so you can see which one it was.

**What it can't see:** a provider changing the model behind a name, and a number somebody changed afterwards.
