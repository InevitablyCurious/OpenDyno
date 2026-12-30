"""The proven harness versions: one registry, one refusal, one docs page.

A harness version OpenDyno has proven is listed here by name and version. A run
on any other version is refused by name before it starts, with the way to prove a
new one. ``docs/harness-versions.md`` is the plain-words twin of ``registry_docs``
and a test pins the two equal so they cannot drift.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProvenVersion:
    """What one proven harness version is, and what it cannot do."""

    harness: str
    version: str
    source: str
    source_checksum: str | None
    helper_kind: str
    helper_levels: int | None
    cant_do: tuple[str, ...]
    rows_date: str | None
    rows_result: str | None
    note: str


#: The proven versions, keyed f"{harness} {version}" (exact key lookup).
VERSIONS: dict[str, ProvenVersion] = {
    "opencode 1.18.20": ProvenVersion(
        harness="opencode",
        version="1.18.20",
        source="npm @opencode-ai/opencode@1.18.20",
        source_checksum="7248bc19",
        helper_kind="lead-waits",
        helper_levels=1,
        cant_do=("does not report a leftover background helper process",),
        rows_date="2026-12-29",
        rows_result=(
            "29/34 PASS; FAIL row 25 (honest: leftover background process not "
            "reported); CANT rows 29-32"
        ),
        note=(
            "lead-waits; depth 1; helper model = agent's own else lead's; rows 17 "
            "and 19 pass strict; goes out with the next order"
        ),
    ),
    "pi 1.12.0": ProvenVersion(
        harness="pi",
        version="1.12.0",
        source=(
            "pi-coding-agent 1.12.0 + the maker's examples/extensions/subagent "
            "(no add-ons by others)"
        ),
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
        rows_date="2026-12-29",
        rows_result=(
            "22/34 PASS; FAIL row 25 (honest: leftover background process not "
            "reported); CANT rows 9,16,18,20,21,22,27,29-32"
        ),
        note=(
            "Pi has no helpers of its own; OpenDyno uses the example its makers "
            "ship with it, and no add-ons by others."
        ),
    ),
}


def proven_version(harness: str, version: str) -> ProvenVersion | None:
    """The proven entry for exactly ``harness`` ``version``, or None."""
    return VERSIONS.get(f"{harness} {version}")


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
        cant_do = "; ".join(entry.cant_do) if entry.cant_do else "none recorded"
        lines.extend(
            [
                "",
                f"## {entry.harness} {entry.version}",
                "",
                f"- Version: {entry.version}",
                f"- Source: {entry.source}",
                f"- Helper kind: {entry.helper_kind}",
                f"- Helper levels: {levels}",
                f"- Can't do: {cant_do}",
            ]
        )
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
            "rows_date": entry.rows_date,
            "rows_result": entry.rows_result,
            "note": entry.note,
        }
        for key, entry in VERSIONS.items()
    }


__all__ = [
    "VERSIONS",
    "ProvenVersion",
    "proven_version",
    "refusal_text",
    "registry_docs",
    "registry_json",
]
