"""Install the host-side opencode mirror client the board's terminal mirror uses.

The mirror runs ``opencode --server <URL> --session <ID>`` with ``@opencode/cli``
at the version images/worker/Dockerfile pins, linked as the mirror binary, so the
mirror's client and the cell's serve are always the same opencode. Run again
after the pin changes; preflight warns while the installed client and the pin
disagree.

    .venv/bin/python scripts/install_attach_client.py [--target-dir PATH]

``--target-dir`` installs into that directory instead of the repo-local
``.attach-client`` (which may be a symlink), linking ``<target-dir>/opencode``
to the native platform binary.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.worker_image import (
    ATTACH_CLIENT_DIR,
    pinned_opencode_version,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target-dir",
        type=Path,
        default=None,
        help="install here instead of the repo-local .attach-client",
    )
    args = parser.parse_args(argv)
    target_dir = args.target_dir if args.target_dir is not None else ATTACH_CLIENT_DIR
    client_bin = target_dir / "opencode"
    version = pinned_opencode_version(REPO / "images" / "worker")
    target_dir.mkdir(parents=True, exist_ok=True)
    # --ignore-scripts, stated rather than inherited: the package's postinstall
    # only links its platform package's binary, which is done below instead.
    subprocess.run(
        [
            "npm",
            "install",
            "--ignore-scripts",
            "--prefix",
            str(target_dir),
            f"@opencode/cli@{version}",
        ],
        check=True,
    )
    # npm installs only the optional platform package that matches this host:
    # node_modules/@opencode/cli-<platform>-<arch>/bin/opencode. The
    # @opencode/cli package's own bin is a stub — never link that one.
    natives = sorted(
        (target_dir / "node_modules" / "@opencode").glob("cli-*/bin/opencode")
    )
    if len(natives) != 1:
        print(
            f"expected one platform binary, found {[str(p) for p in natives]}",
            file=sys.stderr,
        )
        return 1
    client_bin.unlink(missing_ok=True)
    client_bin.symlink_to(natives[0].relative_to(target_dir))
    got = subprocess.run(
        [str(client_bin), "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if got != version:
        print(
            f"installed opencode {got}, but the worker pins {version}", file=sys.stderr
        )
        return 1
    print(f"attach client: opencode {got} at {client_bin}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
