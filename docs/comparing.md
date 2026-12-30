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

**What the fingerprint tells you.** Two runs with the same fingerprint ran under the same conditions. Between your two groups it
differs, because you changed something. `fingerprint.json` in each run's folder lists every part, so you can see that the thing
you changed is the only thing that did. It says what was run. It can't show that nobody changed a number afterwards, and it
can't see a provider changing the model behind a name.

**What to count.** Cost is the number most people want. Beside it, look at `turns` (how often the model was asked), `tokens`
(everything it read and wrote), `context_peak` (how full it got) and `seconds`. If your change has costs of its own that don't
go through the run's model, such as a server that calls another model, add them yourself.
