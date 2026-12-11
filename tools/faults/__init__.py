"""Fault-plant test suite: plant a known fault, grade for real, assert the line.

The suite is data-driven. A catalogue row describes one planted variation of the
golden game, the checks it is graded by, and the told line a player-true grade
must produce (or the pass it must earn). Everything here is the freeze point:
the row schema, the port allocator, and the per-phase adapter registry that
later chunks (grading, render, CLI) import.
"""

__version__ = "1.0.0"
