# Problem-speak

How a failed check becomes the words the agent reads, and the rules that keep every one of those words true.

## The promise

Every line the agent is told is true for the build it was told about, says what is wrong in terms the agent can
act on, and comes out the same way every time the same fault shows up. When a line breaks that promise, the run
measures the grader instead of the harness. Most of the machinery below exists to keep the promise.

## The choreography

Checks are grouped into **moments**, in the order a person meets the app: the game opens, the board's shape, the
buttons, the pieces, the first roll, the hints, moving a piece, the dice, the computer's turn, hitting, the bar,
bearing off, the doubling cube, game over, playing again (`grader/checks.json`, `stages`).

After each attempt the agent hears **only the earliest moment that still fails**. Later findings wait. A fault
deep in the game is not reported while the board itself is wrong, the same way a player never gets that far.

**Conformance comes first.** Before anything else: the app starts, the names, tags and routes the spec fixes are
there, and the debug route does what the spec says. Checks use the debug route only to set a legal start of a
turn, then play to the position they judge, with real rolls, moves and End Turn, so a build that keeps its own
record of the turn is never judged on a state it never produced (a guard holds every check to that). If the route
refuses a setup, that refusal is told first, once, by the team, instead of as twenty symptoms in later checks.
Where a check measures a part through its tag, conformance also confirms the tag sits on what the page draws: the
bar's and the off tray's tags on the elements that draw the whole bar and the whole tray, read from the picture.
Every later check then trusts that box.

**Pieces.** The page is built in nine small pieces, each graded on its own, then gameplay and wiring. A piece that
breaks an earlier one is rolled back to the last good build and built again. A check from an earlier phase that
breaks again later is told, under its own opener: it was working, and it isn't now.

## Two voices

- **The player** says what a person sees and does on the page: "When I roll a double, more than two dice show
  up." No function names, no file names, no rule stated as a rule.
- **The software team** says what an integration team finds on the code underneath, and may name routes, fields
  and the brief's functions: "Their checks of your server: after the last move is played, with nothing left to
  play, your server's state still says turnOver is false."

A check that looks at code is the team's. A page check is the player's unless it is listed in
`grader/voices.json`.

## A line per situation

A check can fail in more than one way. Each way is an **aspect**, and each aspect has its own pair of lines: the
first time it is told, and a shorter repeat. An assertion names its aspect in its message:

```ts
expect(state.turnOver, "[aspect: stuckstate] a turn stuck on the bar answered turnOver false").toBe(true);
```

That finding is told with the lines in `task/backgammon/prompts/failures/<gate>.stuckstate.md` and
`…stuckstate-repeat.md`. A failing step with no aspect falls to the check's general line, so a step that can fail
for a reason the general line doesn't describe must carry an aspect of its own.

**Measured values.** A line can quote what the check measured with `{measured}`: the assertion message's first
line, markers removed. "hard won 3 of 25 games against easy's 20" beats "hard isn't stronger than easy". A model
that has been compacted can't look up what "the thresholds" were; the line gives the numbers.

**Name the answer that failed.** A check that judges several engine answers in one scene must build its measured clause
from the answer that actually failed, never reuse one answer's clause for all of them — a build wrong in a different
answer would be told something false about the answer it got right. A clause may describe only what the failing call
returned (plus the scene the grader itself built from the position and roll), never a function that did not fail, and
it must be true for every build that fails the check, not just the observed one. A clause must never be a double
negative ("doesn't offer no … move at all"); when the engine offers nothing, name the move the grader computed from
its own scene.

**Name every turn that breaks it.** When a clause lists the engine's turns, it must name every listed turn that
breaks the rule — faults first, the correct turn last — and never drop one: a turn with no moves reads `a turn that
plays nothing`. A clause that named only the correct turn told the model what it got right, never the fault.

**Quote the engine in its own order.** When a fragment names a turn the engine listed, quote the engine's own moves
in the engine's own order — a both-dice turn reads `a turn that uses both the 2 and the 5 (6 to 11, then 6 to 8)`,
with the moves generated from the engine's return, never hand-written or reordered to match a report's paraphrase.

**Judge only what was offered.** A check judges only what the build actually produced. When the move or answer a
case is built on is not offered, that case asserts nothing — it passes silently, never a fall-through into
assertions against a board that never changed, and never a `not_run`. The line such a fall-through would tell
describes something that never happened; and because a check that sits early is told first, that invented line
outranks the true finding owned by the check that asks *should this move have been offered* — which tells its own
line at its own stage. A check never fails a build for not producing something it was never asked for, and never
asserts a fault another check owns.

**Judge against the reference, not the build's own part.** A check that reads one part's answer through another
part's rules — the move-chooser through the engine's legal moves — must judge against the reference part (the
golden engine), never the build's own, so one part's fault is never told as another's. A move the reference
forbids is the move-chooser's fault only if the build's own engine would not offer it either; if the build's own
engine offers it, the finding is attributed to the engine, never the AI.

**What I see.** A player line can say what the check saw with `{seen|…}`, filled from the assertion's `[seen: …]`
marker in a player's words (`grader/frontend/player-words.ts`): "I find the difficulty setting and the New Game button
somewhere else on the page", or "the ones along the top reach only about a quarter of the way down the board …". The
words after the `|` are said when the check could not measure. A size is said against the whole board, not a target
alone: a model told "about nine-tenths of the way" three rounds running crept from 38% to 50%, measuring against the
wrong box.

**Never "like I asked".** A line never points back at what the agent was told before ("like I asked", "the way I
asked"). An agent that has been compacted may no longer hold it, and the spec is not in its folder. The line says
what is wrong, or the spec's own words come back with it (below), or both.

**The spec's own words.** When an assertion judges a rule the spec states, it carries `[brief]`, and the spec's
passage for that check (`task/backgammon/prompts/respec/<gate>.md`) is handed back word for word alongside the
line. When the agent swings between two halves of one rule, the passage carries both halves.

**Every stack's count, in words.** A told line that names a board position states every stack's count in words —
never a bare point number. `white on 13 (2) and 8` reads as two white checkers on 8, because the lone checker on
8 carried no count and the `8` attached to the `(2)` on 13; a model built the wrong board from that line and
concluded there was no bug. Say `2 white checkers on 13 and 1 on 8; 1 black checker on 6`. Points of one colour
are grouped, later counts elided as `and 1 on 8`; singular and plural agree with the count; the bar and the
borne-off counts are stated per colour; a colour with no checkers reads `no white checkers`, never a bare
`nowhere`.

**Name the side to play.** A line that states a board position names every stack's count per colour, but not
whose turn it is — and a line that then says `… and a 2 and 5 to play, your engine offers the 2 (6 to 8)` does not
say whether those are white's dice or black's. A model told that line set the position up for the wrong side and
answered a different question. Say whose move it is, in one shared form: `… and black to play a 2 and 5, your
engine offers …`, `… and white to play a 3, …` — one `a` before the first die, dice joined ` and `, doubles `a 4
and 4`. The form is built by the single helper `toPlay(side, dice)` in `grader/lib/harness.ts`, so every new check
inherits it, and `tests/test_to_play_side.py` fails if a hand-written `a N … to play` dice clause reappears.

**Say "each on its own, not both".** When a rule means *each number can be played on its own, but not both in the
same turn*, say exactly that — never `when only one of the two numbers can be used`, which reads as *one of the
numbers is blocked*. The two cases are different: the bigger number genuinely blocked means only the smaller can
be played; either number playable on its own but not both means the bigger alone is a legal turn. A model told the
ambiguous phrase misread it as "blocked" and rewrote the wrong half of its engine.

## Steps that wait on other checks

- **`[needs: X Y]`**: this step only means something if checks X and Y pass. If either failed, this finding is
  held back and theirs is told instead. A needed check sits at the same or an earlier moment. A step can wait on a
  check yet judge a different seam — the named check reads the engine or the AI directly, while the step goes
  through the server or the page — so the step can fail even when its check passes. Such a step must carry its own
  `[aspect:]` line saying what it saw, and never fall back to the check's general line.
- **`[setup]`**: this step only sets the scene, and is never told. If the check that owns the step failed, the
  finding waits on it. If that check passed and the setup still failed, the grader itself is wrong: the run stops
  with a **grader alarm** instead of telling the agent anything. A step that fails for the grader's reasons — it
  cannot attribute the roller, there is no backdrop or piece paint to compare against, or a sampled paint did not
  read — is a `[setup]` step: an alarm to the operator, never a told line.

## What is never told

- The grader's internals: requirement ids, test titles, assertion text, "expected … to be …".
- A check that didn't finish (a timeout says nothing about its subject).
- An aspect that names its situation (`[aspect: x]`) but has no `<gate>.x` line of its own is a grader alarm the
  run survives: the step is withheld, never falls to the check's general line, and the other findings still tell.
  Only a gate with no line at all stops the run. A `[setup]` failure whose owner passed pauses for the operator,
  and releasing the pause grades again — it never ends the run and never voids it; only stopping the run ends it.
- A vague line. There is no catch-all: a check with no line of its own is a build error. A failing grade with
  nothing true to tell stops the run with a grader alarm.

## The guards

`tests/` holds the rules above as tests, among them:

- player lines name no function and state no rule ("should be", "instead of"), and don't restate the check's
  title;
- every aspect in the suite has both lines;
- a needed check sits at the same or an earlier moment, with no cycles;
- every check has a moment and a voice;
- a step that names a check and carries neither `[aspect:]` nor `[setup]` must be pinned by its exact needs-set
  and sentence in `tests/test_needs_only_steps.py` — a new such step, or a new sentence on an already-pinned set,
  breaks the suite;
- the lines files and `grader/feedback.json` agree.

## Adding or changing a line

1. Find the assertion, and give the situation its own `[aspect: name]` if it has none.
2. Write `<gate>.<aspect>.md` and `<gate>.<aspect>-repeat.md` under `task/backgammon/prompts/failures/` (the
   gate written `G-24`, `F-46`), and mirror them in `grader/feedback.json`.
3. Write what was seen or measured. For the player, what a person saw; for the team, the field or the number and
   the brief's rule.
4. Prove it on a class matrix ([CONTRIBUTING.md](../CONTRIBUTING.md)), then run the tests.
