"""The proven harness versions: one registry, one refusal, one docs page.

A harness version OpenDyno has proven is listed here by name and version. A run
on any other version is refused by name before it starts, with the way to prove a
new one. ``docs/harness-versions.md`` is the plain-words twin of ``registry_docs``
and a test pins the two equal so they cannot drift.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The opencode version every run and the board's own client use. The one place it is
#: said: the images, the control plane (control/lib/validate.mjs) and the docs read it.
OPENCODE_VERSION = "2.7.0"

#: The Hermes version every run uses, its pinned git commit and the sha256 of
#: the makers' installer script the image runs at that commit.
HERMES_VERSION = "1.1.2"
HERMES_COMMIT = "d8778557d325ba4ad5c7da02ec9717c7e7b72e66"
HERMES_INSTALLER_SHA256 = (
    "80750f93ed5cf7a78ebebb58626dae41cc443f75d63feceb2f0051d10d15873e"
)


@dataclass(frozen=True)
class ProvenVersion:
    """What one proven harness version is, and what it cannot do."""

    harness: str
    version: str
    source: str
    source_spec: str
    source_checksum: str | None
    helper_kind: str
    helper_levels: int | None
    cant_do: tuple[str, ...]
    rows_date: str | None
    rows_result: str | None
    note: str
    cant_do_instead: tuple[str, ...] = ()


#: The proven versions, keyed f"{harness} {version}" (exact key lookup).
VERSIONS: dict[str, ProvenVersion] = {
    f"opencode {OPENCODE_VERSION}": ProvenVersion(
        harness="opencode",
        version=OPENCODE_VERSION,
        source=f"npm @opencode/cli@{OPENCODE_VERSION}",
        source_spec=f"@opencode/cli@{OPENCODE_VERSION}",
        source_checksum=(
            "sha512-tPsF4X3FBAcdcfKIanxLFDG8xv7N+zbMDErWo1/U+EqgKrwxbj5bF9km0MY4R"
            "he+RvUk26TBXRtGe/D4vq2AEA=="
        ),
        helper_kind="background",
        helper_levels=2,
        cant_do=(),
        rows_date="2026-12-29",
        rows_result=(
            "34/34 shared conformance rows PASS on real 2.7.0 (rows 1-12,33 "
            "single-agent; rows 13-32,34 helpers); golden re-capture unchanged "
            "(11 PASS + 1 SKIP recovery-cap-cutoff, 2.7.0 self-continues), "
            "OpenDyno model-facing text byte-identical; Part-A O-rows O1-O16 "
            "PASS; Part-B helper cases O1-O16 PASS (O1 three-phase golden text "
            "byte-identical with a helper in a phase; O2-O10 interactive "
            "real-binary drive; O11-O16 real-serve data/board rows); kept item "
            "5 (context size = five-kind sum, no total, reasoning not in "
            "output) and item 8 (compaction timing, no-token clean-up is no "
            "turn) proven on the real binary; in-container proofs PASS (helper "
            "background wake, stop-leaves-no-process, subagent=ask concurrency "
            "cap, supervised-shell 90s/background/persistent, kill_shell-by-pid "
            "no-wake)."
        ),
        note=(
            "Part A proven on the real 2.7.0 binary (one agent alone); Part B "
            "helpers (background, 2 levels) conformance-proven end-to-end: "
            "O1-O16 helper cases, kept-item 5/8 probes, and the in-container "
            "proofs all PASS. Helpers-start refusal removed; a helpers-off "
            "harness is still refused."
        ),
    ),
    "pi 1.12.0": ProvenVersion(
        harness="pi",
        version="1.12.0",
        source=(
            "pi-coding-agent 1.12.0 + the maker's examples/extensions/subagent "
            "(no add-ons by others)"
        ),
        source_spec="@earendil-works/pi-coding-agent@1.12.0",
        source_checksum=(
            "sha512-DI7YaoRnLoudJD1Foj+eN1aqTuXowMkM8Biix+IAstlSNPOMSdcESqQO8/"
            "YGLenf/JZOBzt5Cgc4FZs+ZANtXQ=="
        ),
        helper_kind="lead-waits",
        helper_levels=1,
        cant_do=(
            "no stop-one-helper",
            "no helper reuse",
            "no self-compaction report",
            "no event-connection cut",
            "no external permission hold",
            "does not report a leftover background helper process",
        ),
        cant_do_instead=(
            (
                "Pi cannot stop one helper alone; the only stop aborts the lead's "
                "subagent call and all its helpers together, and the run log records "
                "that whole-family stop."
            ),
            "Each helper call starts a fresh helper; nothing reuses a helper.",
            (
                "Pi has manual RPC compact, so OpenDyno cleans up at its own "
                "threshold and disables Pi's own silent compaction in settings."
            ),
            (
                "Events come over one RPC stdio stream; if that connection breaks "
                "the run ends as an instrument fault, never silently continuing."
            ),
            (
                "Pi has no permission gate: every helper the lead calls starts "
                "immediately, bounded only by the extension's own concurrency cap, "
                "never held for an external approval."
            ),
            (
                "Before grading, the run waits for any background program a helper "
                "left running, ends it inside the container, and says so in the "
                "run's log."
            ),
        ),
        rows_date="2026-12-29",
        rows_result=(
            "22/34 PASS; CANT rows 9,16,18,20,21,22,25,27,29-32 "
            "(25 = no background-job accounting)"
        ),
        note=(
            "Pi has no helpers of its own; OpenDyno uses the example its makers "
            "ship with it, and no add-ons by others. Helpers are capped at 3 "
            "inside Pi's extension, so 'unlimited' means 3 at once and a run "
            "asking for more is refused by name."
        ),
    ),
    "hermes 1.1.2": ProvenVersion(
        harness="hermes",
        version=HERMES_VERSION,
        source=(
            "NousResearch/hermes-agent 1.1.2 (installer --commit "
            "d8778557d325ba4ad5c7da02ec9717c7e7b72e66)"
        ),
        source_spec=f"hermes-install.sh@{HERMES_COMMIT}",
        source_checksum=HERMES_INSTALLER_SHA256,
        helper_kind="lead-waits",
        helper_levels=1,
        cant_do=(
            "no screen",
            "no self-compaction report",
            "no helper self-compaction report",
            "no helper reuse",
            "no event-connection cut",
            "no external permission hold",
            "lead waits (helpers are not background)",
            "one helper level (no nesting)",
            "one model (no per-helper window)",
            "no manual-compact summary on a short session",
            "no per-chunk helper progress (step-boundary events only)",
            "no session id on model requests",
            "no helper transcript",
            "no background-job accounting",
            "no per-request transcript totals (one assistant message per turn)",
        ),
        cant_do_instead=(
            (
                "The board mirrors the session via its own WS client "
                "(session.resume omit_messages) plus the hooks.outbound push; "
                "Hermes has no attachable TUI screen."
            ),
            (
                "OpenDyno compacts through session.mutate compress; Hermes's own "
                "auto-compression is switched off."
            ),
            (
                "Helpers are inline; Hermes does not report their compaction, and "
                "its compression is off."
            ),
            "Each delegate_task call starts a fresh helper; nothing reuses a helper.",
            (
                "Events come over one WS connection; if it breaks the run ends as "
                "an instrument fault, never silently continuing."
            ),
            (
                "Approval requests arrive as approval.request events and are "
                "answered through approval.respond inside the run."
            ),
            (
                "Helpers run inline while the lead waits; a helper's result returns "
                "only when its turn ends."
            ),
            (
                "Hermes helpers cannot spawn helpers; a run asking for deeper "
                "nesting is refused by name."
            ),
            "All helpers run on HELPERS_MODEL; there is no per-helper model or window.",
            (
                "OpenDyno's clean-up counts as done when Hermes finds nothing to "
                "compact (nothing_to_compact); its manual compress is "
                "message-count-gated."
            ),
            (
                "Helpers report progress at step boundaries (subagent.* events), "
                "never per streamed chunk, so a stall wait cannot tell a streaming "
                "helper from a silent one."
            ),
            (
                "Hermes stamps no session id on model requests, so the lead's "
                "conversation is not keyed by session id."
            ),
            (
                "Hermes does not expose a helper's transcript (empty by design); "
                "nesting is refused at the tool layer (a helper has no "
                "delegate_task)."
            ),
            (
                "Hermes does not account for a helper's background jobs; a "
                "container helper's pid is not visible to the host."
            ),
            (
                "Hermes's transcript is one assistant message per turn carrying the "
                "turn's summed usage, so per-request transcript totals cannot be "
                "matched to served requests."
            ),
        ),
        rows_date="2026-12-31",
        rows_result=(
            "34 shared conformance rows run on real 1.1.2: 15/34 PASS; FAIL rows "
            "none; CANT rows 6,7,8,9,10,18,20,21,22,23,24,25,27,28,29,30,31,32,34. "
            "The CANTs are honest Hermes limits: 6/7/8/10 = content-based "
            "session.mutate compress noops below ~8 messages; 20 = step-boundary "
            "helper progress only; 23 = no session id on model requests; 24 = helper "
            "transcript empty; 25 = no background-job accounting; 28 = one assistant "
            "message per turn (summed usage); 9/18/21/22/27/29/30/31/32/34 = no "
            "self-compaction report / no helper self-compaction / no helper reuse / "
            "no event reconnect / no external hold / lead-waits / one level / no "
            "per-helper window. S14 on Hermes PASS (3/3 slow tests). Rig 28/28. "
            "three-empty-start-runs PASS."
        ),
        note=(
            "Hermes 1.1.2 via its makers' installer at commit d8778557d325. Helpers "
            "inline (lead waits), one level, on HELPERS_MODEL, so all helpers share "
            "one model and there is no per-helper window. Its own context clean-up "
            "is switched off (compression disabled); OpenDyno compacts through "
            "session.mutate compress. Screen: none (board mirrors over WS + push). "
            "Proofs: the 34 shared rows were run on real 1.1.2 (15 PASS / 0 FAIL / "
            "19 CANT, reported honestly), S14 PASS, three-empty-start-runs PASS, and "
            "the rig is 28/28 (helpers route to their own provider on HELPERS_MODEL; "
            "bill to the last call)."
        ),
    ),
}


def proven_version(harness: str, version: str) -> ProvenVersion | None:
    """The proven entry for exactly ``harness`` ``version``, or None."""
    return VERSIONS.get(f"{harness} {version}")


def harness_version(harness: str) -> str | None:
    """The proven version for a harness name, or None.

    One proven version per harness today; returns its version string.
    """
    for entry in VERSIONS.values():
        if entry.harness == harness:
            return entry.version
    return None


def npm_pin(harness: str, version: str) -> tuple[str, str]:
    """The npm package@version and its registry integrity for a proven version.

    A harness image pins ``NPM_SPEC`` and checks ``NPM_CHECKSUM`` against the
    registry's ``dist.integrity`` before installing anything (see
    ``images/harness/Dockerfile``). Raises when the version is not proven or
    records no checksum — there is nothing to verify the install against.
    """
    entry = proven_version(harness, version)
    if entry is None:
        raise ValueError(f"harness version {harness} {version} is not proven")
    if entry.source_checksum is None:
        raise ValueError(
            f"harness version {harness} {version} records no source_checksum"
        )
    return entry.source_spec, entry.source_checksum


def hermes_install_pin(version: str) -> tuple[str, str]:
    """The (git commit, installer sha256) a Hermes image builds from.

    Hermes is not npm-installed; its image runs the embedded
    ``images/harness/hermes-install.sh`` at the pinned commit and verifies
    the script's sha256 first. Raises when the version is not proven or
    records no installer checksum.
    """
    entry = proven_version("hermes", version)
    if entry is None:
        raise ValueError(f"harness version hermes {version} is not proven")
    if entry.source_checksum is None:
        raise ValueError(
            f"harness version hermes {version} records no installer checksum"
        )
    return HERMES_COMMIT, entry.source_checksum


def refusal_text(harness: str, version: str) -> str | None:
    """Why a run must refuse ``harness`` ``version``, or None when proven.

    The refusal NAMES the version and says how to prove a new one: run the
    conformance rows against it. A version that fails row 17, 19, or any of
    29-32 is NOT proven and must not enter the list.
    """
    if proven_version(harness, version) is not None:
        return None
    return (
        f"harness version {harness} {version} is not proven — refusing to run "
        "it. To prove a new version, run the conformance rows against it "
        "(tests/conformance); a version that fails row 17, 19, or any of 29-32 "
        "is NOT proven and must not enter the list."
    )


def registry_docs() -> str:
    """The plain-words docs page, generated from VERSIONS."""
    lines = [
        "# Proven harness versions",
        "",
        (
            "This page is the single source of truth for the harness versions "
            "OpenDyno has proven. The same list lives in code "
            "(`harness/harness_versions.py`); this page is generated from it and "
            "a test fails if the two drift."
        ),
        "",
        (
            "A run refuses any harness version not listed here, naming the version "
            "and saying how to prove a new one: run the conformance rows against "
            "it (`tests/conformance`). A version that fails row 17, 19, or any of "
            "29-32 is NOT proven and must not enter the list."
        ),
    ]
    for entry in VERSIONS.values():
        levels = "unknown" if entry.helper_levels is None else str(entry.helper_levels)
        lines.extend(
            [
                "",
                f"## {entry.harness} {entry.version}",
                "",
                f"- Version: {entry.version}",
                f"- Source: {entry.source}",
                f"- Helper kind: {entry.helper_kind}",
                f"- Helper levels: {levels}",
            ]
        )
        if not entry.cant_do:
            lines.append("- Can't do: none recorded")
        else:
            for index, item in enumerate(entry.cant_do):
                instead = (
                    entry.cant_do_instead[index]
                    if index < len(entry.cant_do_instead)
                    else ""
                )
                if instead:
                    lines.append(f'- Can\'t do: "{item}" — instead: "{instead}"')
                else:
                    lines.append(f'- Can\'t do: "{item}"')
        if entry.source_checksum is not None:
            lines.append(f"- Source checksum: {entry.source_checksum}")
        if entry.rows_date is not None:
            lines.append(f"- Rows date: {entry.rows_date}")
        lines.append(f"- Rows result: {entry.rows_result}")
        lines.append(f"- Note: {entry.note}")
    return "\n".join(lines) + "\n"


def registry_json() -> dict:
    """The registry as a JSON-safe dict, for the handshake/control plane."""
    return {
        key: {
            "harness": entry.harness,
            "version": entry.version,
            "source": entry.source,
            "source_checksum": entry.source_checksum,
            "helper_kind": entry.helper_kind,
            "helper_levels": entry.helper_levels,
            "cant_do": list(entry.cant_do),
            "cant_do_instead": list(entry.cant_do_instead),
            "rows_date": entry.rows_date,
            "rows_result": entry.rows_result,
            "note": entry.note,
        }
        for key, entry in VERSIONS.items()
    }


__all__ = [
    "VERSIONS",
    "ProvenVersion",
    "harness_version",
    "hermes_install_pin",
    "npm_pin",
    "proven_version",
    "refusal_text",
    "registry_docs",
    "registry_json",
]
