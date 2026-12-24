"""Command-line entry point for ``python3 -m tools.docs``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m tools.docs",
        description="Inspect the docs and build the grader check map.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    map_parser = subparsers.add_parser(
        "map",
        help="write the check map and gap report",
    )
    map_parser.add_argument(
        "--out",
        type=Path,
        default=REPO / "tools" / "docs" / ".work",
        metavar="DIR",
        help="directory for the four output files (default: tools/docs/.work)",
    )

    placeholders_parser = subparsers.add_parser(
        "placeholders",
        help="list open placeholders in the docs pages",
    )
    placeholders_parser.add_argument(
        "--docs",
        type=Path,
        default=REPO / "docs",
        metavar="DIR",
        help="docs directory to scan (default: <repo>/docs)",
    )
    placeholders_parser.add_argument(
        "--out",
        type=Path,
        default=None,
        metavar="FILE",
        help="also write the rendered list to this file",
    )

    return parser


def _run_map(out_dir: Path) -> int:
    from tools.docs.map import write_outputs

    result = write_outputs(REPO, out_dir)
    gaps = result["gaps"]
    print(
        f"check map: {result['checks']} checks -> {out_dir}/check-map.md "
        "(+ check-map.json)"
    )
    print(
        f"gap report: i={gaps['no_spec_sentence']} "
        f"ii={gaps['unjudged_sentences']} "
        f"iii={gaps['untold_planted']} "
        f"iv={gaps['unstated_limits']} -> {out_dir}/gap-report.md "
        "(+ gap-report.json)"
    )
    return 0


def _run_placeholders(docs_dir: Path, out_file: Path | None) -> int:
    from tools.docs import placeholders

    try:
        found = placeholders.scan(docs_dir)
    except placeholders.PlaceholderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    text = placeholders.render(found)
    print(text)
    if out_file is not None:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(text, encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "map":
        return _run_map(args.out)
    return _run_placeholders(args.docs, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
