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
- Can't do: "no external permission hold" — instead: "Pi has no permission gate: every helper the lead calls starts immediately, bounded only by the extension's own concurrency cap, never held for an external approval."
- Can't do: "does not report a leftover background helper process" — instead: "Before grading, the run waits for any background program a helper left running, ends it inside the container, and says so in the run's log."
- Source checksum: sha512-DI7YaoRnLoudJD1Foj+eN1aqTuXowMkM8Biix+IAstlSNPOMSdcESqQO8/YGLenf/JZOBzt5Cgc4FZs+ZANtXQ==
- Rows date: 2026-12-29
- Rows result: 22/34 PASS; CANT rows 9,16,18,20,21,22,25,27,29-32 (25 = no background-job accounting)
- Note: Pi has no helpers of its own; OpenDyno uses the example its makers ship with it, and no add-ons by others. Helpers are capped at 3 inside Pi's extension, so 'unlimited' means 3 at once and a run asking for more is refused by name.

## hermes 1.1.2

- Version: 1.1.2
- Source: NousResearch/hermes-agent 1.1.2 (installer --commit d8778557d325ba4ad5c7da02ec9717c7e7b72e66)
- Helper kind: lead-waits
- Helper levels: 1
- Can't do: "no screen" — instead: "The board mirrors the session via its own WS client (session.resume omit_messages) plus the hooks.outbound push; Hermes has no attachable TUI screen."
- Can't do: "no self-compaction report" — instead: "OpenDyno compacts through session.mutate compress; Hermes's own auto-compression is switched off."
- Can't do: "no helper self-compaction report" — instead: "Helpers are inline; Hermes does not report their compaction, and its compression is off."
- Can't do: "no helper reuse" — instead: "Each delegate_task call starts a fresh helper; nothing reuses a helper."
- Can't do: "no event-connection cut" — instead: "Events come over one WS connection; if it breaks the run ends as an instrument fault, never silently continuing."
- Can't do: "no external permission hold" — instead: "Approval requests arrive as approval.request events and are answered through approval.respond inside the run."
- Can't do: "lead waits (helpers are not background)" — instead: "Helpers run inline while the lead waits; a helper's result returns only when its turn ends."
- Can't do: "one helper level (no nesting)" — instead: "Hermes helpers cannot spawn helpers; a run asking for deeper nesting is refused by name."
- Can't do: "one model (no per-helper window)" — instead: "All helpers run on HELPERS_MODEL; there is no per-helper model or window."
- Can't do: "no manual-compact summary on a short session" — instead: "OpenDyno's clean-up counts as done when Hermes finds nothing to compact (nothing_to_compact); its manual compress is message-count-gated."
- Can't do: "no per-chunk helper progress (step-boundary events only)" — instead: "Helpers report progress at step boundaries (subagent.* events), never per streamed chunk, so a stall wait cannot tell a streaming helper from a silent one."
- Can't do: "no session id on model requests" — instead: "Hermes stamps no session id on model requests, so the lead's conversation is not keyed by session id."
- Can't do: "no helper transcript" — instead: "Hermes does not expose a helper's transcript (empty by design); nesting is refused at the tool layer (a helper has no delegate_task)."
- Can't do: "no background-job accounting" — instead: "Hermes does not account for a helper's background jobs; a container helper's pid is not visible to the host."
- Can't do: "no per-request transcript totals (one assistant message per turn)" — instead: "Hermes's transcript is one assistant message per turn carrying the turn's summed usage, so per-request transcript totals cannot be matched to served requests."
- Source checksum: 80750f93ed5cf7a78ebebb58626dae41cc443f75d63feceb2f0051d10d15873e
- Rows date: 2026-12-31
- Rows result: 34 shared conformance rows run on real 1.1.2: 15/34 PASS; FAIL rows none; CANT rows 6,7,8,9,10,18,20,21,22,23,24,25,27,28,29,30,31,32,34. The CANTs are honest Hermes limits: 6/7/8/10 = content-based session.mutate compress noops below ~8 messages; 20 = step-boundary helper progress only; 23 = no session id on model requests; 24 = helper transcript empty; 25 = no background-job accounting; 28 = one assistant message per turn (summed usage); 9/18/21/22/27/29/30/31/32/34 = no self-compaction report / no helper self-compaction / no helper reuse / no event reconnect / no external hold / lead-waits / one level / no per-helper window. S14 on Hermes PASS (3/3 slow tests). Rig 28/28. three-empty-start-runs PASS.
- Note: Hermes 1.1.2 via its makers' installer at commit d8778557d325. Helpers inline (lead waits), one level, on HELPERS_MODEL, so all helpers share one model and there is no per-helper window. Its own context clean-up is switched off (compression disabled); OpenDyno compacts through session.mutate compress. Screen: none (board mirrors over WS + push). Proofs: the 34 shared rows were run on real 1.1.2 (15 PASS / 0 FAIL / 19 CANT, reported honestly), S14 PASS, three-empty-start-runs PASS, and the rig is 28/28 (helpers route to their own provider on HELPERS_MODEL; bill to the last call).
