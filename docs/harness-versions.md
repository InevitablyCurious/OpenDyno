# Proven harness versions

This page is the single source of truth for the harness versions OpenDyno has proven. The same list lives in code (`harness/harness_versions.py`); this page is generated from it and a test fails if the two drift.

A run refuses any harness version not listed here, naming the version and saying how to prove a new one: run the conformance rows against it (`tests/conformance`). A version that fails row 17, 19, or any of 29-32 is NOT proven and must not enter the list.

## opencode 2.7.0

- Version: 2.7.0
- Source: npm @opencode/cli@2.7.0
- Helper kind: background
- Helper levels: 2
- Can't do: none recorded
- Source checksum: sha512-tPsF4X3FBAcdcfKIanxLFDG8xv7N+zbMDErWo1/U+EqgKrwxbj5bF9km0MY4Rhe+RvUk26TBXRtGe/D4vq2AEA==
- Rows date: 2026-12-29
- Rows result: 34/34 shared conformance rows PASS on real 2.7.0 (rows 1-12,33 single-agent; rows 13-32,34 helpers); golden re-capture unchanged (11 PASS + 1 SKIP recovery-cap-cutoff, 2.7.0 self-continues), OpenDyno model-facing text byte-identical; Part-A O-rows O1-O16 PASS; Part-B helper cases O1-O16 PASS (O1 three-phase golden text byte-identical with a helper in a phase; O2-O10 interactive real-binary drive; O11-O16 real-serve data/board rows); kept item 5 (context size = five-kind sum, no total, reasoning not in output) and item 8 (compaction timing, no-token clean-up is no turn) proven on the real binary; in-container proofs PASS (helper background wake, stop-leaves-no-process, subagent=ask concurrency cap, supervised-shell 90s/background/persistent, kill_shell-by-pid no-wake).
- Note: Part A proven on the real 2.7.0 binary (one agent alone); Part B helpers (background, 2 levels) conformance-proven end-to-end: O1-O16 helper cases, kept-item 5/8 probes, and the in-container proofs all PASS. Helpers-start refusal removed; a helpers-off harness is still refused.

## pi 1.12.0

- Version: 1.12.0
- Source: pi-coding-agent 1.12.0 + the maker's examples/extensions/subagent (no add-ons by others)
- Helper kind: lead-waits
- Helper levels: 1
- Can't do: "no stop-one-helper" — instead: "Pi cannot stop one helper alone; the only stop aborts the lead's subagent call and all its helpers together, and the run log records that whole-family stop."
- Can't do: "no helper reuse" — instead: "Each helper call starts a fresh helper; nothing reuses a helper."
- Can't do: "no self-compaction report" — instead: "Pi has manual RPC compact, so OpenDyno cleans up at its own threshold and disables Pi's own silent compaction in settings."
- Can't do: "no event-connection cut" — instead: "Events come over one RPC stdio stream; if that connection breaks the run ends as an instrument fault, never silently continuing."
- Can't do: "no external permission hold" — instead: "Helpers are capped at 3 inside Pi's extension; a run asking for more is refused by name."
- Can't do: "does not report a leftover background helper process" — instead: "Before grading, the run waits for any background program a helper left running, ends it inside the container, and says so in the run's log."
- Source checksum: sha512-DI7YaoRnLoudJD1Foj+eN1aqTuXowMkM8Biix+IAstlSNPOMSdcESqQO8/YGLenf/JZOBzt5Cgc4FZs+ZANtXQ==
- Rows date: 2026-12-29
- Rows result: 22/34 PASS; FAIL row 25 (honest: leftover background process not reported); CANT rows 9,16,18,20,21,22,27,29-32
- Note: Pi has no helpers of its own; OpenDyno uses the example its makers ship with it, and no add-ons by others. Helpers are capped at 3 inside Pi's extension, so 'unlimited' means 3 at once and a run asking for more is refused by name.
