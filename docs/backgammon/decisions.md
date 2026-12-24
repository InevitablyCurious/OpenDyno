# Decisions

The choices that shaped the backgammon challenge, its grader and its feedback. These are written for an engineer who is new to the project and sceptical of it. Each entry gives the problem, the options, what we chose, why, and what it cost or what is still open. Where we got something wrong, we say so. Only decisions that are proven and in use are here; anything still being built is a placeholder at the end.

## No model writes the verdict or the feedback

The problem is that an LLM judge adds a second stochastic system on top of the agent being measured. When a run gets worse, you can't tell whether the harness changed for the worse or the judge liked it less.

We chose a deterministic grader. Every check is a fixed assertion in code; every verdict comes from running that code. No model writes the verdict, and no model writes the sentence the agent reads.

The reason is trust. A benchmark is only worth as much as the grader behind it, and the research we read found an AI judge rating fourteen of fifteen visibly broken figures "perfect" because the screenshot hid the flaws ([Interaction Scaling](https://arxiv.org/abs/2607.11598)).

It cost us a lot: checking "does it look right" without a model is the hard part of the whole project. Early on, the assertion text leaked into the told line, which gave away the rule.

## A person's words instead of assertions

The raw assertion is an answer key. A line like "expected the hint element to have three children, found zero" hands the agent the check id, the selector and the expected count, and an agent can then satisfy the markup without implementing the behaviour.

We chose to tell the agent what a person would say. The sentences are written ahead of time by people and looked up when a check fails. The same fault produces the same words every time.

The reason is that we are measuring behaviour, not the ability to read test output. The agent has to find the surface and trace the cause, which is the skill under test.

The cost is hundreds of sentences that all have to stay true. The first "repeat" line appended the assertion text and leaked the rule; we replaced it with a second person's report instead.

## Only the earliest failing moment is told

A build that fails deep in the game usually fails everything before it too. A wall of faults is not something the agent can act on.

We chose to tell only the earliest failing moment, and to hold the later findings back until the earlier moment passes.

The reason is that a player never reaches the doubling cube if the board won't draw. Telling a fault the player can't reach yet wastes the round and points the agent at the wrong layer.

The cost is that the agent fixes one layer at a time, which is slower than a batch.

## No limit on attempts

The problem is that a cap on attempts turns the measurement into "how far in so many tries", not "can it build it at all".

We chose no cap. The run grades after every attempt and carries on until the phase passes or the cell ends for a real reason — budget, a full context, a grader alarm.

The reason is that capability is the thing being measured, so a round count is something we observe, never something we declare.

The cost is that a weak model can burn budget circling a fault, so money is the real bound, not a counter.

## Conformance before grading

The checks read the build through names, tags, routes and a debug route. If those are wrong, every downstream check misreads the build and blames the wrong thing.

We chose to confirm the contract first — the app starts, the names and routes exist, the debug route does what the spec says — before grading the phase's own checks. A refused setup is told first, once.

The reason is that one broken name otherwise shows up as twenty wrong symptoms in later checks.

The cost is that a build that fails the contract is told about the contract, not about the visual fault yet. For a while the conformance step still drove the page in the backend phases, where there is no page to grade, and ate the time budget.

## A server fault is told by the player and the team

The problem is that a page check alone can catch a server fault and tell it in the player's voice — "I clicked and nothing happened" — which points the agent at the page code when the server is what is broken.

We chose to tell a server fault in both voices at the same stage: the player says what they saw, and the team names the route or field.

The reason is that a line being true is not enough; it has to point at the cause. A player only sees the symptom.

The cost is two lines for one fault. For several rounds a hints failure that was really a server fault was told only in the player's voice, and the agent fixed the wrong place.

## Backend phases graded as they are built

The problem was that the engine, the AI and the server were built but never graded until the page was playable, so a broken engine hid until the very end of a long build.

We chose to grade each backend phase as it is built: the engine, then the AI, then the server, before the page work starts.

The reason is that catching a wrong engine early saves rebuilding everything that gets built on top of it.

The cost is new checks that reach the engine and the AI directly, without a server in the way. Originally nothing graded the backend until the late gameplay layer, and the first whole runs surfaced engine faults one at a time.

## One big page, then layers, then nine small pieces

The problem is that a weaker model gets lost building the whole page at once.

We chose to build the page in nine small pieces. Each piece is one thing a player can see, committed before the turn ends, and graded on its own before the next piece starts.

The reason is that a small piece with a clear grade is fixable, and a broken whole page is not.

The cost is nine phases instead of one, plus a roll-back choreography around them. The first cut was one stage, then three layers, and the pieces only came after the model kept circling a page it could not finish.

## Rolling back when a piece breaks an earlier one

The problem is that the agent builds a later piece and breaks something that already worked.

We chose to roll back to the last good build and build the piece again, and to give two distinct troubleshooting messages: one for "you broke what worked", one for "this is not right yet".

The reason is that fixing forward on a broken base wastes rounds, and the commit history is the safety net.

The cost is that the agent loses the new work on a roll-back. The first roll-backs carried no build prompt or keep-list, so the agent rebuilt from nothing and cycled on the same piece.

## Measure the drawn picture, not the markup

The problem is that a check which reads tags and boxes reports faults nobody can see. A part drawn on a canvas has no tag, and a covered element still reads as present.

We chose to read the rendered picture. A tag says where to look; what is drawn is read from the pixels, by hiding the part and comparing pictures.

The reason is that the player sees pixels, not markup, and a benchmark that grades the markup is measuring the wrong thing.

The cost is that pixel reading is slower and harder to get right. For a long time many checks read boxes and told false lines about parts that were actually drawn on screen.

## Exact colours in the spec

The problem is that "readable", "greyed out" and "standing out" cannot be graded without a number, and a number invented inside the grader drifts from what the agent was told.

We chose to put exact flat colours in the spec — a hex for each part — and to grade that exact colour.

The reason is that if a build is graded on a colour, the spec must state it; the grader may be looser than the words, never stricter.

The cost is less aesthetic freedom for the agent. We once graded faintness by comparing one thing against another, and two different correct builds read differently.

## Fix classes of wrong sentences, not single ones

The problem is that a wrong line is rarely unique; it is one instance of a pattern that repeats across many checks.

We chose to name the class, fix the shared rule, and prove the fix across the whole class before moving on.

The reason is that fixing one instance leaves the class alive somewhere else, and the same fault comes back under a different check.

The cost is that each fix is slower, but each one is structural. We spent weeks chasing single lines before we built the register that groups every fix by class.

## Planted mistakes before model runs

The problem was that every model run surfaced one new grader gap, so the run itself was the bug finder.

We chose to plant each fault into a copy of the reference game, grade it with the real grader, and require the right line to be told first — before any model run meets it.

The reason is that a run should be the final check, not the place we discover the grader is wrong.

The cost is a large catalogue to build and keep in step with the checks. What is still open: many checks still have no planted case, so the suite is not complete and a gap can still slip through to a run.

## New page checks instead of patching old ones

The problem was that the old page checks were built to read boxes, and patching them one at a time kept the box-reading assumptions underneath.

We chose to rebuild the visual grader piece by piece from the research, with new checks per piece, and to retire the old ones.

The reason is that the picture is what is being judged, and a check that reads boxes can never get there.

The cost is a full rebuild of the page grader. We shipped the old checks first and had to retire them later, which meant two graders existed for a while.

## A whole-game player as the last check

The problem is that passing every check one at a time does not prove the game plays to the end.

We chose a whole-game play-through as the last check: a driver that clicks like a player, queues the dice, and referees every roll and move against the server until someone wins.

The reason is that the only proof of "playable to completion" is to play it.

The cost is a driver that has to be efficient and clean up on every exit path. The driver existed but was not wired into the roster for a while, so the rule it proves sat ungraded.

## Game rules stay out of the spec

The problem is that writing the rules of backgammon into the spec is both a hint and dead weight, and the model already knows them.

We chose that the spec states only what is graded, with its number. Plain rules of the game are the agent's to know, and when a build breaks one, a team line states the broken rule.

The reason is that the challenge measures the build, not whether the agent can read a rule book, and a rule nobody grades protects nothing.

The cost is that when the agent breaks a rule, the line has to state it plainly.

## Sentences never lean on what was said before

The problem is that "like I asked" points back at a spec the agent may have lost to compaction, and the spec is not in its folder.

We chose never to refer back. A line says what is wrong, or the spec's own words come back word for word, or both.

The reason is that a compacted agent cannot look up what was said before, and the line has to stand on its own.

The cost is longer lines. Early lines pointed back at the brief, and they broke the moment the agent was compacted.

> **PLACEHOLDER: decisions-01, one limit per measurement**
> **Waits for:** the first whole run that finishes with no grader stop
> **Must contain:** the problem (a measurement could return "can't tell" and pause or void a cell), the options (narrow the unsure bands, give every measurement one limit, grade our own finished game at the same moment), what was chosen, why, and what it cost
> **Get it from:** grader/pieces/limits.ts and the result file of the first whole run that finishes with no grader stop
> **Done when:** every claim has a source, and the entry reads like the ones above
> **Then:** delete this block
