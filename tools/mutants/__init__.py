"""Mutation sweep runner: plant each mutant, grade via the real grader, classify.

Reuses `tools.faults` for planting, grading, rendering, ports and the roster;
nothing here reimplements the grader. Run with `python3 -m tools.mutants`.
"""
