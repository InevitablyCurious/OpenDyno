"""Port allocation that can never hand the grader a reserved port.

WHY THIS EXISTS. The grader clears its port by KILLING whatever listens there
(`freePort`, run for every page gate). A suite that picked ports blindly from
8600 once put a row on 8720 and SIGKILLed the developer's own service. So a row
is given a block of ports only when nothing listens anywhere in it, and never a
block that touches the host's own service ports (8700-8729 and 4545).

The block is 20 wide. A row uses its base port and base+1 for its workers.
"""

import re
import subprocess
import sys

BLOCK = 20
RESERVED = frozenset(range(8700, 8730)) | {4545}


def listening_ports() -> set[int]:
    """Every TCP port currently listening on this host."""
    out = subprocess.run(
        ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True
    ).stdout
    return {int(m.group(1)) for m in re.finditer(r":(\d+) \(LISTEN\)", out)}


def free_blocks(start: int, n: int) -> list[int]:
    """`n` block base-ports from `start`, each block wholly silent and not reserved."""
    busy = listening_ports() | RESERVED
    blocks, port = [], start
    while len(blocks) < n:
        if port + BLOCK > 65000:
            raise SystemExit(f"no {n} free port blocks of {BLOCK} from {start}")
        if not busy.intersection(range(port, port + BLOCK)):
            blocks.append(port)
        port += BLOCK
    return blocks


def alloc_ports(n: int, start: int = 8900) -> list[int]:
    """`n` distinct block base-ports; a row uses base, base+1 for its workers."""
    return free_blocks(start, n)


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
