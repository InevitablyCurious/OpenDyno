"""Port allocation that can never hand the grader a reserved port.

WHY THIS EXISTS. The grader clears its port by KILLING whatever listens there
(`freePort`, run for every page gate). A suite that picked ports blindly from
8600 once put a row on 8720 and SIGKILLed the developer's own service. So a row
is given a block of ports only when nothing listens anywhere in it, and never a
block that touches the host's own service ports (8700-8729 and 4545).

The block is 20 wide. A row uses its base port and base+1 for its workers.

CLAIMS ACROSS PROCESSES (12-23). "Nothing listens there" is only true at the
moment it is asked: a sweep (tools.mutants) and a row run (tools.faults) each took
blocks from 8900 that the other was between servers on, and the grader's
`freePort` killed the other's servers ("port 8920 is already in use", "fetch
failed") — both sets of grades were spoiled. So every block handed out is
recorded with the claiming process's pid in one shared claims file, under a lock
held only while choosing; a block another LIVE process claimed is never handed
out, and a dead process's claims are dropped. Two runs can share the machine.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BLOCK = 20
RESERVED = frozenset(range(8700, 8730)) | {4545}


def listening_ports() -> set[int]:
    """Every TCP port currently listening on this host."""
    out = subprocess.run(
        ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True
    ).stdout
    return {int(m.group(1)) for m in re.finditer(r":(\d+) \(LISTEN\)", out)}


CLAIMS = Path(tempfile.gettempdir()) / "opendyno-port-claims.json"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def free_blocks(start: int, n: int, taken: frozenset[int] = frozenset()) -> list[int]:
    """`n` block base-ports from `start`, each block wholly silent, unclaimed and not reserved."""
    busy = listening_ports() | RESERVED | taken
    blocks, port = [], start
    while len(blocks) < n:
        if port + BLOCK > 65000:
            raise SystemExit(f"no {n} free port blocks of {BLOCK} from {start}")
        if not busy.intersection(range(port, port + BLOCK)):
            blocks.append(port)
        port += BLOCK
    return blocks


def alloc_ports(n: int, start: int = 8900, claims: Path | None = None) -> list[int]:
    """`n` distinct block base-ports; a row uses base, base+1 for its workers.

    Claimed for this process in the shared claims file, so no other live
    process is handed any of them until this one ends."""
    path = claims or CLAIMS
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.seek(0)
            try:
                held = json.loads(fh.read() or "{}")
            except json.JSONDecodeError:
                held = {}
            held = {
                pid: bases
                for pid, bases in held.items()
                if pid.isdigit() and _alive(int(pid))
            }
            taken = frozenset(
                p for bases in held.values() for b in bases for p in range(b, b + BLOCK)
            )
            blocks = free_blocks(start, n, taken)
            mine = str(os.getpid())
            held[mine] = sorted(set(held.get(mine, [])) | set(blocks))
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(held))
            fh.flush()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    return blocks


def self_test() -> None:
    """Prove the invariant: no allocated block touches RESERVED, and none overlap."""
    blocks = free_blocks(8900, 200)
    seen: set[int] = set()
    for base in blocks:
        span = set(range(base, base + BLOCK))
        if span & RESERVED:
            raise AssertionError(
                f"block {base}-{base + BLOCK - 1} touches reserved ports "
                f"{sorted(span & RESERVED)}"
            )
        if len(span) != BLOCK:
            raise AssertionError(f"block {base} is {len(span)} wide; expected {BLOCK}")
        if seen & span:
            raise AssertionError(f"block {base} overlaps an earlier block")
        seen |= span
    sys.stdout.write(
        f"port-safety: allocated {len(blocks)} blocks, "
        f"0 touch reserved 8700-8729/4545\n"
    )
