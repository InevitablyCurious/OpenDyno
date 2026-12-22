"""Catalogue loader and validator for the fault-plant suite.

Most phases live in one JSON file per phase under `catalogue/<phase>.json`, each
holding a list of rows. (Never `.jsonl` — that extension is gitignored.) The
board phase is instead split into per-layer files that all match
`catalogue/board-*.json` (`board-l1.json`, `board-l2.json`, `board-l3.json`,
`board-wire.json`, …); every match is a JSON list of rows and they are
concatenated in sorted filename order. Every row is validated here before any
consumer sees it: a row that cannot be graded exactly as written is a suite row
that measures nothing, so it is refused loudly.

Row schema (`fault-plant-row-v2.2`):

    id         nonempty str, unique within the suite
    phase      one of VALID_PHASES
    layer      board rows only, required there: an int in 1..3 (absent — or
               null — for every other phase)
    baseline   optional; one of BASELINES. "no-pieces" (the board rendered with
               no pieces in play) is the layer-1 board baseline only
    rule       nonempty str, one sentence: the rule the row proves
    axis       one of VALID_AXES (default "side"): the axis the row varies over
    side       one of VALID_SIDES, required when axis == "side"
    difficulty one of VALID_DIFFICULTIES, required when axis == "difficulty"
    spec       str (may be empty, but the key must be a str)
    plant      how the fault is planted: at least one of
                 replace: [{file, old, new}, ...]  exact-text replacement
                 css:     str                      appended to public/style.css
                 kind:    "copy" with files: {dest_rel: src_path}
    checks     the grade scope: an int phase index K (>= 1), `{"phase": K}`, or a
               nonempty list of check ids. The int form is normalized IN PLACE to
               `{"phase": K}` — the one mutation this module makes.
    expect     exactly one of:
                 {"pass": True}
                 {"told": {...}, "text": {...}?}
                 {"told": {...}, "text": {...}?, "xfail": {...}}
                 {"told": null, "should_own": "...", "text": {...}, "xfail": {...}}
                 {"unmeasured": {"check": "<id>", "aspect": "<aspect>"}}
                   (aspect is optional)
"""

import json
from pathlib import Path

SCHEMA = "fault-plant-row-v2.2"
CATALOGUE_DIR = Path(__file__).resolve().parent / "catalogue"
VALID_PHASES = {"engine", "ai", "server", "board", "piece", "class"}
BASELINES = {"no-pieces"}
VALID_SIDES = {"white", "black", "both", "n-a"}
VALID_AXES = {"side", "difficulty", "none"}
VALID_DIFFICULTIES = {"easy", "medium", "hard", "all"}


def load_catalogue(phase: str) -> list[dict]:
    """The validated rows of one phase's catalogue, or [] when it is absent.

    Every phase but board lives in `catalogue/<phase>.json`. The board phase is
    split per layer: every `catalogue/board-*.json` is loaded and concatenated
    in sorted filename order.
    """
    if phase not in VALID_PHASES:
        raise ValueError(
            f"unknown phase {phase!r}; expected one of {sorted(VALID_PHASES)}"
        )
    if phase == "board":
        paths = sorted(CATALOGUE_DIR.glob("board-*.json"))
    elif phase == "piece":
        paths = sorted(CATALOGUE_DIR.glob("piece-*.json"))
    else:
        paths = [CATALOGUE_DIR / f"{phase}.json"]
    rows: list[dict] = []
    for path in paths:
        rows.extend(_load_rows(path))
    return rows


def _load_rows(path: Path) -> list[dict]:
    """The validated rows of one catalogue file, or [] when it is absent/empty."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return []
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc})") from exc
    if not isinstance(raw, list):
        raise ValueError(
            f"{path} must hold a JSON list of rows, not {type(raw).__name__}"
        )
    for position, row in enumerate(raw):
        try:
            validate_row(row)
        except ValueError as exc:
            raise ValueError(f"{path}: row {position}: {exc}") from exc
    return raw


def load_all(phases: list[str] | None = None) -> list[dict]:
    """The validated rows of every named phase (default: every phase file present)."""
    if phases is None:
        named: list[str] = []
        for path in sorted(CATALOGUE_DIR.glob("*.json")):
            stem = path.stem
            if stem.startswith("board-"):
                phase = "board"
            elif stem.startswith("piece-"):
                phase = "piece"
            elif stem in VALID_PHASES:
                phase = stem
            else:
                raise ValueError(
                    f"{path} is not a known phase catalogue; "
                    f"expected one of {sorted(VALID_PHASES)}"
                )
            if phase not in named:
                named.append(phase)
    else:
        named = list(phases)
    rows: list[dict] = []
    for phase in named:
        rows.extend(load_catalogue(phase))
    return rows


def validate_row(row: dict) -> None:
    """Raise ValueError on any schema violation; otherwise leave the row (see note).

    The single exception is `checks`: the int form is rewritten in place to
    `{"phase": K}` so downstream code sees one shape.
    """
    if not isinstance(row, dict):
        raise ValueError(f"row is {type(row).__name__}, expected an object")

    row_id = row.get("id")
    if not isinstance(row_id, str) or not row_id.strip():
        raise ValueError("`id` must be a nonempty string")
    where = f"row {row_id!r}"

    _require_member(row, "phase", VALID_PHASES, where)
    _validate_layer(row, where)
    _validate_baseline(row, where)
    _require_text(row, "rule", where, nonempty=True)
    _validate_axis(row, where)
    _require_text(row, "spec", where, nonempty=False)
    _validate_plant(row.get("plant"), where)
    _validate_checks(row, where)
    _validate_expect(row.get("expect"), where)
    _validate_flaky_signature(row, where)


def _validate_layer(row: dict, where: str) -> None:
    """`layer` is required on board rows (int 1..3) and refused on every other."""
    if row.get("phase") == "board":
        layer = row.get("layer")
        if isinstance(layer, bool) or not isinstance(layer, int) or not 1 <= layer <= 3:
            raise ValueError(
                f"{where}: board rows require `layer` in 1..3, got {layer!r}"
            )
        return
    if row.get("layer") is not None:
        raise ValueError(
            f"{where}: `layer` is only valid for phase board, got {row.get('layer')!r}"
        )


def _validate_baseline(row: dict, where: str) -> None:
    """`baseline` is optional; "no-pieces" is the layer-1 board baseline only."""
    baseline = row.get("baseline")
    if baseline is None:
        return
    if not isinstance(baseline, str) or baseline not in BASELINES:
        raise ValueError(
            f"{where}: `baseline` must be one of {sorted(BASELINES)}, got {baseline!r}"
        )
    if baseline == "no-pieces" and not (
        row.get("phase") == "board" and row.get("layer") == 1
    ):
        raise ValueError(
            f'{where}: `baseline` "no-pieces" is the layer-1 board baseline only '
            f"(it needs phase board and layer 1); got phase {row.get('phase')!r} "
            f"and layer {row.get('layer')!r}"
        )


def _validate_flaky_signature(row: dict, where: str) -> None:
    """`flaky_signature` is optional: absent or null (never retry) or a
    nonempty string naming the flake signature. The value-set is not restricted
    here, so a future signature needs no schema change."""
    if "flaky_signature" not in row:
        return
    sig = row.get("flaky_signature")
    if sig is None:
        return
    if not isinstance(sig, str) or not sig.strip():
        raise ValueError(
            f"{where}: `flaky_signature` must be a nonempty string or null"
        )


def _require_member(row: dict, key: str, allowed: set[str], where: str) -> None:
    value = row.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(
            f"{where}: `{key}` is {value!r}; expected one of {sorted(allowed)}"
        )


def _validate_axis(row: dict, where: str) -> None:
    axis = row.get("axis", "side")
    if not isinstance(axis, str) or axis not in VALID_AXES:
        raise ValueError(
            f"{where}: `axis` is {axis!r}; expected one of {sorted(VALID_AXES)}"
        )
    if axis == "side":
        _require_member(row, "side", VALID_SIDES, where)
    if axis == "difficulty":
        difficulty = row.get("difficulty")
        if not isinstance(difficulty, str) or difficulty not in VALID_DIFFICULTIES:
            raise ValueError(
                f"{where}: `difficulty` is {difficulty!r}; expected one of "
                f"{sorted(VALID_DIFFICULTIES)}"
            )


def _require_text(row: dict, key: str, where: str, *, nonempty: bool) -> None:
    value = row.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{where}: `{key}` must be a string")
    if nonempty and not value.strip():
        raise ValueError(f"{where}: `{key}` must be a nonempty string")


def _validate_plant(plant: object, where: str) -> None:
    if not isinstance(plant, dict):
        raise ValueError(f"{where}: `plant` must be an object")
    has_replace = "replace" in plant
    has_css = "css" in plant
    is_copy = plant.get("kind") == "copy"
    if not (has_replace or has_css or is_copy):
        raise ValueError(
            f'{where}: `plant` must have `replace`, `css`, or `kind: "copy"`'
        )
    if has_replace:
        _validate_replace(plant["replace"], where)
    if has_css and not isinstance(plant["css"], str):
        raise ValueError(f"{where}: `plant.css` must be a string")
    if is_copy:
        files = plant.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError(
                f'{where}: `kind: "copy"` needs a nonempty `files` object '
                "(dest_rel -> src_path)"
            )
        for dest, source in files.items():
            if not isinstance(dest, str) or not dest.strip():
                raise ValueError(f"{where}: `plant.files` dest {dest!r} is not a path")
            if not isinstance(source, str) or not source.strip():
                raise ValueError(
                    f"{where}: `plant.files[{dest!r}]` must be a nonempty path"
                )
    elif "files" in plant:
        raise ValueError(f'{where}: `plant.files` only belongs with `kind: "copy"`')


def _validate_replace(replace: object, where: str) -> None:
    if not isinstance(replace, list) or not replace:
        raise ValueError(f"{where}: `plant.replace` must be a nonempty list")
    for position, edit in enumerate(replace):
        if not isinstance(edit, dict):
            raise ValueError(f"{where}: `plant.replace[{position}]` must be an object")
        for key in ("file", "old"):
            value = edit.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"{where}: `plant.replace[{position}].{key}` must be a "
                    "nonempty string"
                )
        new = edit.get("new")
        if not isinstance(new, str):
            raise ValueError(
                f"{where}: `plant.replace[{position}].new` must be a string "
                "(it may be empty for a deletion)"
            )


def _validate_checks(row: dict, where: str) -> None:
    if "checks" not in row:
        raise ValueError(f"{where}: `checks` is required")
    checks = row["checks"]
    if isinstance(checks, bool):
        raise ValueError(f"{where}: `checks` must not be a boolean")
    if isinstance(checks, int):
        if checks < 1:
            raise ValueError(f"{where}: `checks` phase index must be >= 1")
        row["checks"] = {"phase": checks}
    elif isinstance(checks, dict):
        if set(checks) != {"phase"}:
            raise ValueError(
                f'{where}: `checks` object must be exactly {{"phase": K}}, '
                f"got keys {sorted(checks)}"
            )
        k = checks["phase"]
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise ValueError(f"{where}: `checks.phase` must be an int >= 1")
    elif isinstance(checks, list):
        if not checks:
            raise ValueError(f"{where}: `checks` list must be nonempty")
        for check in checks:
            if not isinstance(check, str) or not check.strip():
                raise ValueError(
                    f"{where}: `checks` entry {check!r} must be a nonempty string"
                )
    else:
        raise ValueError(
            f'{where}: `checks` must be an int phase index, {{"phase": K}}, '
            f"or a list of check ids, not {type(checks).__name__}"
        )


def _validate_expect(expect: object, where: str) -> None:
    if not isinstance(expect, dict):
        raise ValueError(f"{where}: `expect` must be an object")
    has_pass = "pass" in expect
    has_told = "told" in expect
    has_xfail = "xfail" in expect
    has_unmeasured = "unmeasured" in expect
    if not (has_pass or has_told or has_unmeasured):
        raise ValueError(
            f"{where}: `expect` must carry `pass`, `told`, or `unmeasured` "
            "(and optionally `xfail`)"
        )
    if has_unmeasured:
        if has_pass or has_told or has_xfail:
            raise ValueError(
                f"{where}: `expect.unmeasured` cannot combine with pass/told/xfail"
            )
        _validate_unmeasured(expect["unmeasured"], where)
        return
    if has_pass:
        if has_told or has_xfail:
            raise ValueError(f"{where}: `expect.pass` cannot combine with told/xfail")
        if expect["pass"] is not True:
            raise ValueError(f"{where}: `expect.pass` must be True")
        return
    _validate_told(expect["told"], where)
    if has_xfail:
        _validate_xfail(expect["xfail"], where)
    if "text" in expect:
        _validate_text(expect["text"], where)
    if expect["told"] is None:
        if "should_own" not in expect:
            raise ValueError(
                f"{where}: `expect.told: null` needs a `should_own` string "
                "(what check should own this, described)"
            )
        _require_text(expect, "should_own", where, nonempty=True)
        if "text" not in expect:
            raise ValueError(
                f"{where}: `expect.told: null` needs a `text` block to assert "
                "the correct line"
            )


def _validate_unmeasured(unmeasured: object, where: str) -> None:
    if not isinstance(unmeasured, dict):
        raise ValueError(f"{where}: `expect.unmeasured` must be an object")
    check = unmeasured.get("check")
    if not isinstance(check, str) or not check.strip():
        raise ValueError(
            f"{where}: `expect.unmeasured.check` must be a nonempty string"
        )
    aspect = unmeasured.get("aspect")
    if aspect is not None and (not isinstance(aspect, str) or not aspect.strip()):
        raise ValueError(
            f"{where}: `expect.unmeasured.aspect` must be a nonempty string or null"
        )


def _validate_told(told: object, where: str) -> None:
    if told is None:
        return
    if not isinstance(told, dict):
        raise ValueError(f"{where}: `expect.told` must be an object or null")
    check = told.get("check")
    if not isinstance(check, str) or not check.strip():
        raise ValueError(f"{where}: `expect.told.check` must be a nonempty string")
    stage = told.get("stage")
    if isinstance(stage, bool) or not isinstance(stage, int) or stage < 1:
        raise ValueError(f"{where}: `expect.told.stage` must be an int >= 1")
    aspect = told.get("aspect")
    if aspect is not None and (not isinstance(aspect, str) or not aspect.strip()):
        raise ValueError(
            f"{where}: `expect.told.aspect` must be a nonempty string or null"
        )


def _validate_text(text: object, where: str) -> None:
    if not isinstance(text, dict):
        raise ValueError(f"{where}: `expect.text` must be an object")
    # `must` quotes the line's own fixed words; `measured` is what the check has to
    # have put in it, so a row also proves the number told is the one planted.
    for key in ("must", "must_not", "measured"):
        if key in text:
            _validate_str_list(text[key], f"{where}: `expect.text.{key}`")
    for key in ("first", "repeat"):
        if key not in text:
            continue
        override = text[key]
        if not isinstance(override, dict):
            raise ValueError(f"{where}: `expect.text.{key}` must be an object")
        for inner in ("must", "must_not"):
            if inner in override:
                _validate_str_list(
                    override[inner], f"{where}: `expect.text.{key}.{inner}`"
                )


def _validate_str_list(value: object, label: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list of strings")
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(f"{label} entry {entry!r} must be a nonempty string")


def _validate_xfail(xfail: object, where: str) -> None:
    keys = {"class", "finding", "note"}
    if not isinstance(xfail, dict) or set(xfail) != keys:
        raise ValueError(
            f"{where}: `expect.xfail` must have exactly class/finding/note, "
            f"got {sorted(xfail) if isinstance(xfail, dict) else type(xfail).__name__}"
        )
    for key in sorted(keys):
        value = xfail[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{where}: `expect.xfail.{key}` must be a nonempty string")
