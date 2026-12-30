"""Harness-neutral conformance suite runner.

Holds the result/recorder types, runs the selected rows against a driver, and
prints one PASS/FAIL/CANT table. ``main()`` is shared by every harness runner:
each runner only builds its driver and points it at a temp root.

Statuses:
- ``PASS`` — every requirement of the row held.
- ``FAIL`` — a requirement broke, or the row raised: a real gap.
- ``CANT`` — the harness cannot perform this row (it says so through its
  statement or driver flags); it never fails the run.
"""

from __future__ import annotations

import argparse
import contextlib
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from tests.conformance.shared.driver import Driver
from tests.conformance.shared.rows import ROWS


@dataclass
class RowResult:
    number: int
    description: str
    status: str  # PASS | FAIL | CANT
    evidence: str
    error: str = ""


class RowCant(Exception):
    """The harness cannot do this row; it is reported CANT, never FAIL."""


@dataclass
class RowRecorder:
    number: int
    description: str
    notes: list[str] = field(default_factory=list)

    def note(self, text: str) -> None:
        self.notes.append(text)

    def require(self, condition: bool, message: str) -> None:
        if not condition:
            raise AssertionError(message)

    def cant(self, reason: str) -> None:
        self.note(f"cannot run: {reason}")
        raise RowCant(reason)


def parse_row_selection(spec: str | None) -> list[int] | None:
    if spec is None:
        return None
    selected: set[int] = set()
    available = {number for number, _, _ in ROWS}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = int(start_text), int(end_text)
            if start > end:
                raise SystemExit(f"bad --rows range {part!r}: start > end")
            selected.update(range(start, end + 1))
        else:
            selected.add(int(part))
    unknown = sorted(selected - available)
    if unknown:
        raise SystemExit(f"--rows names unknown row(s): {unknown}")
    return [number for number, _, _ in ROWS if number in selected]


def run_rows(driver: Driver, selected: list[int] | None = None) -> list[RowResult]:
    results: list[RowResult] = []
    for number, description, func in ROWS:
        if selected is not None and number not in selected:
            continue
        driver.prepare_row(number)
        driver.settle()
        recorder = RowRecorder(number=number, description=description)
        print(f"[row {number}] running: {description}", flush=True)
        row_t0 = time.monotonic()
        try:
            func(driver, recorder)
            status = "PASS"
            error = ""
        except RowCant as exc:
            status = "CANT"
            error = str(exc)
        except AssertionError as exc:
            status = "FAIL"
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - a crashing row is a FAIL with its error
            status = "FAIL"
            error = f"{type(exc).__name__}: {exc}"
        finally:
            driver.settle()
        row_elapsed = time.monotonic() - row_t0
        results.append(
            RowResult(
                number=number,
                description=description,
                status=status,
                evidence="; ".join(recorder.notes),
                error=error,
            )
        )
        print(
            f"[row {number}] {status} ({row_elapsed:.1f}s)"
            + (f": {error}" if error else ""),
            flush=True,
        )
    return results


def _print_results(results: list[RowResult], title: str) -> None:
    print()
    print("=" * 100)
    print(f"CONFORMANCE TABLE ({title})")
    print("=" * 100)
    print(f"{'#':>2} | {'RESULT':6} | ROW")
    print("-" * 100)
    for result in results:
        print(f"{result.number:>2} | {result.status:6} | {result.description}")
        print(f"   evidence: {result.evidence}")
        if result.error:
            print(f"   error: {result.error}")
    print("-" * 100)
    passed = sum(1 for r in results if r.status == "PASS")
    failed = [r.number for r in results if r.status == "FAIL"]
    cant = [r.number for r in results if r.status == "CANT"]
    print(
        f"SUMMARY: {passed}/{len(results)} PASS; FAIL rows: {failed or 'none'}; "
        f"CANT rows: {cant or 'none'}"
    )
    print("=" * 100)


def _title(driver: Driver) -> str:
    name = getattr(driver, "harness_name", "") or "harness"
    version = getattr(driver, "expected_version", "") or ""
    label = f"{name} {version}".strip()
    return f"{label} vs scripted pretend model"


def main(
    argv: list[str] | None,
    driver_factory: Callable[[Path], Driver],
    *,
    prefix: str = "conformance-",
    description: str = "Run the conformance suite against a pretend model.",
) -> int:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the temp root (harness config, DB, log) after the run",
    )
    parser.add_argument(
        "--rows",
        metavar="SPEC",
        help="run only these rows: e.g. 1-11, 13, or 12,13,20 (default: all rows)",
    )
    args = parser.parse_args(argv)
    selected = parse_row_selection(args.rows)

    root = Path(tempfile.mkdtemp(prefix=prefix))
    driver = driver_factory(root)
    results: list[RowResult] = []
    try:
        driver.start()
        results = run_rows(driver, selected)
    finally:
        with contextlib.suppress(Exception):
            driver.stop()
        if args.keep:
            print(f"kept temp root: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    _print_results(results, _title(driver))
    with contextlib.suppress(Exception):
        driver.print_extra(results)
    return 0 if all(r.status != "FAIL" for r in results) else 1


__all__ = [
    "RowCant",
    "RowRecorder",
    "RowResult",
    "main",
    "parse_row_selection",
    "run_rows",
]
