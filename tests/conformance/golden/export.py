"""Export recorded pretend-model requests to a golden JSON file.

Every request carries:

* ``seq`` -- the pretend model's global request sequence number.
* ``t_ms`` -- milliseconds since the first recorded chat request.
* ``moment`` -- the semantic label of the harness prompt that preceded it
  (``phase-1-build``, ``phase-1-feedback-attempt-1``, ...), from the rig's
  prompt markers.
* ``seq_within_moment`` -- 1-based counter within one moment (a tool-call
  follow-up shares its moment with the tool-call request).
* ``model``, ``messages``, ``tools`` -- the model-facing request surface.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def recorded_requests(
    pretend_model: Any,
    *,
    prompt_markers: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The recorded chat requests, each as the model-facing surface.

    GET ``/models`` entries (the model catalog probe) and requests whose body is
    not a JSON object are skipped.
    """
    markers = list(prompt_markers or [])
    entries: list[dict[str, Any]] = []
    for entry in pretend_model.requests():
        method = str(entry.get("method") or "").upper()
        path = str(entry.get("path") or "")
        body = entry.get("body")
        if method == "GET" and path.rstrip("/").endswith("/models"):
            continue
        if not isinstance(body, dict):
            continue
        entries.append(
            {
                "seq": entry.get("seq"),
                "method": method,
                "path": path,
                "model": body.get("model"),
                "messages": body.get("messages"),
                "tools": body.get("tools"),
                "time": entry.get("time"),
            }
        )

    first_time = entries[0]["time"] if entries else None
    exported: list[dict[str, Any]] = []
    last_marker_index: int | None = None
    within = 0
    for item in entries:
        seq = item.get("seq")
        marker_index: int | None = None
        if isinstance(seq, int):
            for idx, marker in enumerate(markers):
                after_seq = marker.get("after_seq")
                if isinstance(after_seq, int) and after_seq < seq:
                    marker_index = idx
        if marker_index is None:
            moment = "unlabeled"
        else:
            moment = str(markers[marker_index].get("label") or "unlabeled")
        if marker_index == last_marker_index and exported:
            within += 1
        else:
            within = 1
        last_marker_index = marker_index
        time_value = item.get("time")
        t_ms = (
            round((float(time_value) - float(first_time)) * 1000)
            if isinstance(time_value, (int, float))
            and isinstance(first_time, (int, float))
            else 0
        )
        exported.append(
            {
                "seq": seq,
                "t_ms": t_ms,
                "moment": moment,
                "seq_within_moment": within,
                "method": item["method"],
                "path": item["path"],
                "model": item["model"],
                "messages": item["messages"],
                "tools": item["tools"],
                "time": item["time"],
            }
        )
    return exported


def export_golden(
    pretend_model: Any,
    path: Path | str,
    scenario_name: str,
    *,
    prompt_markers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write the recorded requests for ``scenario_name`` to ``path`` (pretty JSON)."""
    payload = {
        "scenario": scenario_name,
        "requests": recorded_requests(pretend_model, prompt_markers=prompt_markers),
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload
