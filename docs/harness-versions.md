# Proven harness versions

This page is the single source of truth for the harness versions OpenDyno has proven. The same list lives in code (`harness/harness_versions.py`); this page is generated from it and a test fails if the two drift.

A run refuses any harness version not listed here, naming the version and saying how to prove a new one: run the conformance rows against it (`tests/conformance`). A version that fails row 17, 19, or any of 29-32 is NOT proven and must not enter the list.

## opencode 1.18.20

- Version: 1.18.20
- Source: npm @opencode-ai/opencode@1.18.20
- Helper kind: lead-waits
- Helper levels: 1
- Can't do: does not report a leftover background helper process
- Source checksum: 7248bc19
- Rows date: 2026-12-29
- Rows result: 29/34 PASS; FAIL row 25 (honest: leftover background process not reported); CANT rows 29-32
- Note: lead-waits; depth 1; helper model = agent's own else lead's; rows 17 and 19 pass strict; goes out with the next order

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
