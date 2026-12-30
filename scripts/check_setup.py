#!/usr/bin/env python3
"""Setups for the control plane: what is there, and the check of one (docs/setups.md).

    check_setup.py --list            every setup in setups/, as JSON
    check_setup.py --about NAME      one of them
    check_setup.py NAME              check it: steps on stderr, the result as JSON

``make check TOOLS=<name>`` is the way for people. It goes through the control plane,
which knows the models and the keys; what is wrong with those comes in as ``--wrong``.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from harness.setup import list_setups  # noqa: E402
from harness.setup_check import about, run_check  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="?")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--about", metavar="NAME")
    ap.add_argument("--wrong", action="append", default=[], metavar="LINE")
    ap.add_argument("--root", type=Path, default=REPO, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.list:
        print(json.dumps([about(args.root, name) for name in list_setups(args.root)]))
    elif args.about:
        print(json.dumps(about(args.root, args.about)))
    elif args.name:

        def step(what: str) -> None:
            print(what, file=sys.stderr, flush=True)

        result = run_check(args.root, args.name, also_wrong=args.wrong, progress=step)
        print(json.dumps(asdict(result)))
        return 0 if result.ready else 1
    else:
        ap.error("name a setup, or --list")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
