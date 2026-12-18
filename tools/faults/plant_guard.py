"""Refuse a planted row whose plant changes nothing in the rendered picture.

A row's plant is supposed to alter what the page draws (or which tagged
elements it exposes). A selector that matches nothing — like an `#off-tray`
rule on a page that only tags the tray with `data-testid` — leaves the page
byte-identical to the baseline and can never prove the grader tells it. This
module renders a baseline copy and a planted copy at `VIEWPORTS` and compares
the screenshot sha256 plus the `data-testid` inventory at each viewport.

The comparison helpers (`guard_applies`, `snapshots_identical`) are pure
and unit-testable with no browser; only `render_snapshot` shells out to
`tools/faults/plant_snapshot.mjs`.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_SCRIPT = ROOT / "tools" / "faults" / "plant_snapshot.mjs"

# Two widths so a media-query plant (e.g. P209 at max-width:1100px) is seen at
# the narrow width as well as the wide one, plus a short-height viewport so a
# `@media (max-height:700px)` plant is observed.
VIEWPORTS = [(1280, 800), (1000, 900), (1440, 648)]

NOOP_REASON = "plant changes nothing (no-op plant refused)"


def guard_applies(row: Mapping) -> bool:
    """Whether the no-op guard should check `row`'s plant.

    True ONLY for a pure-CSS plant: `plant` has a non-empty (non-whitespace)
    `css` string AND an empty/absent `replace`. Replace plants are skipped
    because they are structurally effective: `grade.py::_replace` SystemExits
    unless the `old` string occurs exactly once in the target file, so a
    replace either modifies the file or crashes the build — it can never be a
    silent no-op. A css+replace plant is likewise skipped (the replace already
    changes the build). Whole-page rows (`{"css": ""}`) and rows with no plant
    key are exempt: the board overlay itself is the fault they exercise.
    """
    plant = row.get("plant")
    if not isinstance(plant, Mapping):
        return False
    replace = plant.get("replace")
    if isinstance(replace, list) and replace:
        return False
    css = plant.get("css")
    return isinstance(css, str) and bool(css.strip())


def snapshots_identical(a: Mapping, b: Mapping) -> bool:
    """True iff two `{viewport: {png_sha256, testids}}` snapshots match.

    Every viewport key must appear in both; at each viewport the screenshot
    sha256 must be the same non-empty string and the `testids` must compare
    equal as sets (order and duplicates ignored). Malformed input is not
    identical.
    """
    if not isinstance(a, Mapping) or not isinstance(b, Mapping):
        return False
    if set(a.keys()) != set(b.keys()) or not a:
        return False
    for key, va in a.items():
        vb = b[key]
        if not isinstance(va, Mapping) or not isinstance(vb, Mapping):
            return False
        sha_a = va.get("png_sha256")
        sha_b = vb.get("png_sha256")
        if not isinstance(sha_a, str) or not sha_a or sha_a != sha_b:
            return False
        ids_a = va.get("testids")
        ids_b = vb.get("testids")
        if not isinstance(ids_a, list) or not isinstance(ids_b, list):
            return False
        if set(ids_a) != set(ids_b):
            return False
    return True


def _viewports_arg(viewports: Iterable[tuple[int, int]]) -> str:
    parts = [f"{int(width)}x{int(height)}" for width, height in viewports]
    if not parts:
        raise ValueError("render_snapshot needs at least one viewport")
    return ",".join(parts)


def render_snapshot(target_dir: Path, viewports) -> dict:
    """Render `target_dir` and return `{viewport: {png_sha256, testids}}`.

    Shells out to `tools/faults/plant_snapshot.mjs`, which boots the copy's
    server, drives Chromium and writes `{viewports: [{viewport, png_sha256,
    testids}]}`. Raises RuntimeError when node fails or the JSON is malformed.
    """
    target_dir = Path(target_dir)
    viewports = list(viewports)
    vp_arg = _viewports_arg(viewports)
    with tempfile.TemporaryDirectory(prefix="plant-snapshot-") as tmp:
        out_path = Path(tmp) / "snapshot.json"
        argv = [
            "node",
            str(SNAPSHOT_SCRIPT),
            str(target_dir),
            "--viewports",
            vp_arg,
            "--out",
            str(out_path),
        ]
        proc = subprocess.run(
            argv,
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(
                f"plant_snapshot failed for {target_dir} (exit {proc.returncode})"
                + (f": {detail[-2000:]}" if detail else "")
            )
        try:
            raw = json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"plant_snapshot wrote malformed JSON for {target_dir}: {exc}"
            ) from exc
    entries = raw.get("viewports") if isinstance(raw, dict) else None
    if not isinstance(entries, list) or not entries:
        raise RuntimeError(
            f"plant_snapshot JSON for {target_dir} has no nonempty 'viewports' list"
        )
    result: dict = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise RuntimeError(
                f"plant_snapshot JSON for {target_dir} has a non-object viewport"
            )
        key = entry.get("viewport")
        sha = entry.get("png_sha256")
        testids = entry.get("testids")
        if not isinstance(key, str) or not key:
            raise RuntimeError(
                f"plant_snapshot JSON for {target_dir} is missing 'viewport'"
            )
        if not isinstance(sha, str) or not sha:
            raise RuntimeError(
                f"plant_snapshot JSON for {target_dir} viewport {key!r} "
                "is missing 'png_sha256'"
            )
        if not isinstance(testids, list):
            raise RuntimeError(
                f"plant_snapshot JSON for {target_dir} viewport {key!r} "
                "is missing a 'testids' list"
            )
        if key in result:
            raise RuntimeError(
                f"plant_snapshot JSON for {target_dir} repeats viewport {key!r}"
            )
        result[key] = {"png_sha256": sha, "testids": list(testids)}
    wanted = {f"{w}x{h}" for w, h in viewports}
    missing = sorted(wanted - set(result))
    if missing:
        raise RuntimeError(
            f"plant_snapshot for {target_dir} omitted viewport(s) {missing}"
        )
    return result


def _differing_viewports(a: Mapping, b: Mapping) -> list[str]:
    keys = set(a) | set(b)
    differing = []
    for key in sorted(keys):
        one = {key: a.get(key)}
        two = {key: b.get(key)}
        if not snapshots_identical(one, two):
            differing.append(key)
    return differing


def plant_is_noop(row, baseline_dir: Path, planted_dir: Path) -> tuple[bool, str]:
    """Compare baseline and planted renders; return `(is_noop, reason)`."""
    baseline = render_snapshot(baseline_dir, VIEWPORTS)
    planted = render_snapshot(planted_dir, VIEWPORTS)
    if snapshots_identical(baseline, planted):
        return True, NOOP_REASON
    changed = _differing_viewports(baseline, planted)
    return False, f"plant changed the picture or tag inventory at {', '.join(changed)}"


def _self_test() -> int:
    """Pure smoke cases — no browser, no server, no grader."""
    failures: list[str] = []

    def check(name: str, got, want) -> None:
        print(f"{'PASS' if got == want else 'FAIL'} {name}")
        if got != want:
            failures.append(name)

    check(
        "css non-empty with no replace applies",
        guard_applies({"plant": {"css": "body{color:red}"}}),
        True,
    )
    check(
        "css whitespace only does not apply",
        guard_applies({"plant": {"css": " \n\t "}}),
        False,
    )
    check(
        "empty css whole-page row is exempt",
        guard_applies({"plant": {"css": ""}}),
        False,
    )
    check(
        "replace-only plant is skipped (structurally effective)",
        guard_applies({"plant": {"replace": [{"file": "a", "old": "x", "new": "y"}]}}),
        False,
    )
    check(
        "css plus replace is skipped",
        guard_applies(
            {
                "plant": {
                    "css": "body{color:red}",
                    "replace": [{"file": "a", "old": "x", "new": "y"}],
                }
            }
        ),
        False,
    )
    check(
        "empty replace with css still applies",
        guard_applies({"plant": {"css": "body{color:red}", "replace": []}}),
        True,
    )
    check("no plant key is exempt", guard_applies({"id": "x"}), False)
    check("null plant is exempt", guard_applies({"plant": None}), False)
    check(
        "empty css and empty replace is exempt",
        guard_applies({"plant": {"css": "", "replace": []}}),
        False,
    )

    snap = {
        "1280x800": {"png_sha256": "abc", "testids": ["bar", "board"]},
        "1000x900": {"png_sha256": "def", "testids": ["checker"]},
    }
    check(
        "identical snapshots",
        snapshots_identical(snap, snap),
        True,
    )
    check(
        "testid order ignored (set compare)",
        snapshots_identical(
            snap,
            {
                "1280x800": {
                    "png_sha256": "abc",
                    "testids": ["board", "bar", "board"],
                },
                "1000x900": {"png_sha256": "def", "testids": ["checker"]},
            },
        ),
        True,
    )
    check(
        "different png sha",
        snapshots_identical(
            snap,
            {
                "1280x800": {"png_sha256": "other", "testids": ["bar", "board"]},
                "1000x900": {"png_sha256": "def", "testids": ["checker"]},
            },
        ),
        False,
    )
    check(
        "different testid inventory",
        snapshots_identical(
            snap,
            {
                "1280x800": {"png_sha256": "abc", "testids": ["bar"]},
                "1000x900": {"png_sha256": "def", "testids": ["checker"]},
            },
        ),
        False,
    )
    check(
        "different viewport keys",
        snapshots_identical(
            snap,
            {"1280x800": {"png_sha256": "abc", "testids": ["bar", "board"]}},
        ),
        False,
    )
    check(
        "missing png sha is not identical",
        snapshots_identical(
            {"1280x800": {"testids": []}},
            {"1280x800": {"testids": []}},
        ),
        False,
    )

    print(f"self-test: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_self_test())
