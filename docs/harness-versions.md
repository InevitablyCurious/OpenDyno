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
- Rows result: 13/13 shared conformance rows (1-12,33) PASS on real 2.7.0; golden re-capture 11 PASS + 1 SKIP (recovery-cap-cutoff, 2.7.0 self-continues), OpenDyno model-facing text byte-identical; Part-A O-rows O1-O16 PASS (O6 24h-outage and O9 in-container no-wake legs at unit/time-injection/seam level, Docker denied; O13 board/mirror at unit/fixture level, control 624 + dashboard 368); helpers not yet conformance-proven (Part B).
- Note: Part A proven on the real 2.7.0 binary (one agent alone): contract rows, golden re-capture, O-rows O1-O16. Helpers (rows 13-32, 34) are conformance-proven in Part B; helpers stay off until then.

## pi 1.12.0

- Version: 1.12.0
- Source: pi-coding-agent 1.12.0 + the maker's examples/extensions/subagent (no add-ons by others)
- Helper kind: lead-waits
- Helper levels: 1
- Can't do: no stop-one-helper; no helper reuse; no self-compaction report; no event-connection cut; no external permission hold; does not report a leftover background helper process
- Source checksum: sha512-DI7YaoRnLoudJD1Foj+eN1aqTuXowMkM8Biix+IAstlSNPOMSdcESqQO8/YGLenf/JZOBzt5Cgc4FZs+ZANtXQ==
- Rows date: 2026-12-29
- Rows result: 22/34 PASS; FAIL row 25 (honest: leftover background process not reported); CANT rows 9,16,18,20,21,22,27,29-32
- Note: Pi has no helpers of its own; OpenDyno uses the example its makers ship with it, and no add-ons by others.
