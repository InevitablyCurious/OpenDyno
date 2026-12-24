# Backgammon challenge — the documents

The design and the proof behind the bundled backgammon challenge: what the agent builds, how the grader judges it, and how a failure becomes the words the agent reads. Read [decisions.md](decisions.md) first if you want to know why it is built this way.

| Page | Question it answers | Waits for |
|---|---|---|
| [decisions.md](decisions.md) | Why the challenge, the grader and the feedback are built the way they are. | Written now. |
| challenge.md | What the agent builds, and what it is given. | The first whole run that finishes with no grader stop. |
| grader.md | How a build is judged. | The first whole run that finishes with no grader stop. |
| feedback.md | How a failure becomes the words the agent reads. | The first whole run that finishes with no grader stop. |
| proof.md | How we know the grader is right. | The first whole run that finishes with no grader stop, and its results. |
| checks/ | The reference for every check, built by a script. | The script that maps every check, and the first whole run that finishes with no grader stop. |

The pages not written yet carry a placeholder in place of their text, so whoever opens them next is told what they must cover.

> **PLACEHOLDER: challenge-01, the challenge page**
> **Waits for:** the first whole run that finishes with no grader stop
> **Must contain:** what the agent builds and what it is given — the starting files, the spec in parts, nothing else; why backgammon — known rules, real state, a server, an AI, a page a person can judge by eye; the 14 phases, what each asks for and what must work before the next starts; what the spec fixes and what it leaves free — if something is graded the spec states it with its number, and plain game rules are the agent's to know; what the challenge does and does not exercise in an agent, being honest that it is one task in one domain
> **Get it from:** task/backgammon/prompts/ (chunk-*.md, pieces/, phase-plan.json) and README.md
> **Done when:** about 1,200 words, every claim sourced, and it reads in the voice of README.md
> **Then:** delete this block

> **PLACEHOLDER: grader-01, how a build is judged**
> **Waits for:** the first whole run that finishes with no grader stop
> **Must contain:** what it promises — the same build always gets the same verdict, a page that meets the spec's words never fails, and the grader may be looser than the words but never stricter; the order of work — conformance first, then the phase's own checks, then everything built earlier again; how the engine, the AI and the server are judged, including positions the grader sets up and turns played through; how a page is judged — why the picture is measured and not the markup, how a part is found by hiding it and comparing pictures, why exact colours are in the spec, the two allowances for exact words and for ranges and where they come from, the window sizes looked at; one mistake one complaint — how a check waits on the ones it depends on; what happens when something can't be measured — our own finished game is graded at the same moment to find out whose fault it is; what it does not judge and why
> **Get it from:** grader/ (checks.json, conformance/, frontend/, pieces/, limits.ts), and docs/problem-speak.md
> **Done when:** about 3,000 words, a diagram of one round of grading that is also explained in words, and every principle carries a real example
> **Then:** delete this block

> **PLACEHOLDER: feedback-01, the feedback oracle**
> **Waits for:** the first whole run that finishes with no grader stop
> **Must contain:** what the oracle is, and why the agent is not shown the assertion — one real failure, the raw assertion set beside the sentence; the rule everything serves — every sentence is true for the build it was told about; who is speaking, the player or the team, and how that is decided; what is told first and what waits; how a sentence is put together — the check's aspect, the measured value, the spec's own words handed back, the first and the repeat wording; the two ways of troubleshooting — rolling back work that broke something, and fixing what is not right yet — with what each message contains in order; what is never told, and what the operator hears instead; the proposed split with docs/problem-speak.md, where the design moves here and problem-speak.md keeps the practical guide
> **Get it from:** task/backgammon/prompts/failures/ and repair/, grader/feedback.json, grader/voices.json, docs/problem-speak.md, harness/adapters/challenge/feedback.py
> **Done when:** about 2,000 words, a diagram of the two troubleshooting paths that is also explained in words, and every sentence rule carries a real example
> **Then:** delete this block

> **PLACEHOLDER: proof-01, how we know the grader is right**
> **Waits for:** the first whole run that finishes with no grader stop, plus its proof-run results
> **Must contain:** the four kinds of evidence and what each can and cannot show — planted mistakes, random good and bad boards, the finished game graded over and over, and saved builds graded again after a change; why the evidence never uses the benchmarked model's own code; the results as tables read from result files, each with its date and commit; what went wrong and was found, including the rounds that were not clean; known gaps, named one by one; threats to validity — one challenge, a public spec and grader a future model may have seen, checks written by the same people who wrote the spec; anything that still waits for a result carries a placeholder
> **Get it from:** tools/faults/ and tools/boards/, the result files under docs/backgammon/results/, and the fix register (private)
> **Done when:** about 1,500 words, every number read from a result file, and every gap named
> **Then:** delete this block

> **PLACEHOLDER: checks-01, the check reference**
> **Waits for:** the script in tools/docs/ that maps every check, and the first whole run that finishes with no grader stop
> **Must contain:** one page per phase, one entry per check, each with its number and plain name; what it verifies and how; the spec sentence it comes from, quoted; when it fails, with its number where it has one; which moment it is told at and which voice tells it; the sentence the agent reads, first time and repeat, for each aspect; what it waits on; and the planted test cases that prove it, by name and count; never written by hand — built by the script, which reads only the files the grader itself uses and prints "not recorded" where the source has no answer
> **Get it from:** grader/checks.json, grader/feedback.json, grader/voices.json, grader/layers.json, task/backgammon/prompts/ (chunk-*.md, pieces/), and the tools/docs/ script
> **Done when:** the script's output is committed and a test fails when the committed pages differ from a rebuild
> **Then:** delete this block
