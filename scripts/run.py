#!/usr/bin/env python3
"""OpenDyno from the command line: the same starts, checks and refusals as the board.

    make run MODEL=openrouter/anthropic/claude-sonnet-5.6
    make run URL=http://localhost:11434/v1 MODEL=qwen3.6:35b CONTEXT=131072
    make runs                          every run and its result
    make run-stop RUN=<name>           stop one, with the name make runs shows
    make check TOOLS=my-loop           does everything in setups/my-loop arrive?
    make providers                     the Provider List, and which keys are set
    make models PROVIDER=openrouter FIND=claude

Everything in words: docs/run.md. Everything goes through the control plane, so
``make start`` has to have run. JSON=1 after any of them gives data instead of words.

Standard library only: it runs on the Python that comes with the machine.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]

CONTROL = f"http://127.0.0.1:{os.environ.get('BENCH_CONTROL_PORT') or 8718}"
BOARD = f"http://localhost:{os.environ.get('BENCH_DASH_PORT') or 8717}"
#: Checks and a start take a while: containers are looked at, the new run is watched.
TIMEOUT_S = 180

PRICES = {
    "PRICE_IN": "in",
    "PRICE_OUT": "out",
    "PRICE_CACHE_READ": "cache_read",
    "PRICE_CACHE_WRITE": "cache_write",
}
SETTINGS = {
    "run": {
        *("MODEL", "URL", "KEY", "CONTEXT", "OUTPUT", *PRICES),
        *("HARNESS", "HELPERS", "TOOLS", "LIMIT", "CHALLENGE", "PREVIEW"),
    },
    "runs": set(),
    "run-stop": {"RUN"},
    "check": {"TOOLS"},
    "providers": set(),
    "models": {"PROVIDER", "FIND"},
}


class Refused(Exception):
    """The answer is no; the message says why, in words for whoever asked."""


def ask(path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(
        CONTROL + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as exc:
        try:
            refusal = json.load(exc)
        except ValueError:
            raise Refused(f"{path}: HTTP {exc.code}") from exc
        words = refusal.get("reason") or f"{path}: HTTP {exc.code}"
        tail = refusal.get("log_tail")
        raise Refused(f"{words}\n\n{tail}" if tail else words) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise Refused(
            f"OpenDyno doesn't answer at {CONTROL}. Run make start first."
        ) from exc


def at_home() -> None:
    """The OpenDyno that answers has to be this one: another looks in its own folder."""
    root = Path(ask("/api/capabilities")["bench_root"]).resolve()
    if root != REPO:
        raise Refused(
            f"The OpenDyno that runs here works in {root}, and this is {REPO}.\n"
            "Use make over there. To have both, see what make start says here."
        )


def number(settings: dict[str, str], name: str) -> float | int | None:
    raw = settings.get(name, "")
    if raw == "":
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise Refused(f"{name}={raw} is not a number")
    return int(value) if value.is_integer() else value


def wanted(settings: dict[str, str]) -> dict[str, Any]:
    """The start request: the same one the board's START sends."""
    name = settings.get("MODEL", "")
    if not name:
        raise Refused("MODEL is missing. make models PROVIDER=openrouter lists some.")
    if url := settings.get("URL"):
        model: dict[str, Any] = {
            "base_url": url,
            "id": name,
            "key": settings.get("KEY") or None,
            "context": number(settings, "CONTEXT"),
            "output": number(settings, "OUTPUT"),
            "price": {field: number(settings, k) for k, field in PRICES.items()},
        }
    else:
        if extra := sorted({"KEY", "CONTEXT", "OUTPUT", *PRICES} & set(settings)):
            raise Refused(
                f"{', '.join(extra)} only go with URL. A listed model brings its own."
            )
        provider, _, model_id = name.partition("/")
        if not model_id:
            raise Refused(
                f"MODEL={name}: put the provider in front, like openrouter/{name}, "
                "or give the address with URL="
            )
        model = {"provider": provider, "id": model_id}
    return {
        "model": model,
        "harness": settings.get("HARNESS") or "opencode",
        "helpers": settings.get("HELPERS") or None,
        "tools": settings.get("TOOLS") or None,
        "spend_limit": number(settings, "LIMIT"),
        **({"challenge": settings["CHALLENGE"]} if settings.get("CHALLENGE") else {}),
    }


def _setups() -> dict[str, dict[str, Any]]:
    return {s["name"]: s for s in ask("/api/setups")["setups"]}


def _said(setup: dict[str, Any]) -> str:
    """How a setup's last check came out, in words."""
    check = setup["check"]
    if not check or not check["holds"]:
        return setup["problem"] or "not checked as it is now"
    if check["ready"]:
        return "READY: " + (", ".join(check["arrived"]) or "nothing in it")
    return "NOT READY\n" + "\n".join(f"  {line}" for line in check["lines"])


def checked(name: str) -> dict[str, Any]:
    """Check a setup, say on the way what is going on, and return it with its result."""
    ask("/api/setups/check", {"name": name})
    step = None
    while (going := _setups()[name]["checking"]) is not None:
        if going["step"] != step:
            step = going["step"]
            print(f"{name}: {step} …", file=sys.stderr, flush=True)
        time.sleep(1)
    return _setups()[name]


def check(settings: dict[str, str]) -> tuple[Any, str]:
    name = settings.get("TOOLS")
    if not name:
        setups = _setups()
        lines = [f"{n}: {_said(s)}" for n, s in setups.items()]
        return list(setups.values()), "\n".join(lines) or (
            "No setups yet. docs/setups.md says how to make one."
        )
    setup = checked(name)
    notes = "".join(f"\nnote: {note}" for note in setup["check"]["notes"])
    if not setup["check"]["ready"]:
        raise Refused(_said(setup) + notes)
    return setup, _said(setup) + notes


def run(settings: dict[str, str]) -> tuple[Any, str]:
    request = wanted(settings)
    seen = ask("/api/run/preview", request)
    if settings.get("PREVIEW"):
        return seen, seen["restatement"]
    setup = seen.get("setup")
    last = setup and setup["check"] or {}
    # Only a READY is remembered: what was wrong may be put right outside the folder.
    if setup and not (last.get("holds") and last["ready"]):
        setup = checked(setup["name"])
    if setup and not setup["check"]["ready"]:
        raise Refused(
            f"{setup['name']} is " + "\n".join(["NOT READY", *setup["check"]["lines"]])
        )
    ready = ask("/api/preflight", {"model": request["model"]})
    if ready.get("verdict") != "go":
        failed = [c for c in ready.get("checks", []) if c.get("status") == "fail"]
        raise Refused(
            "Not ready for a run:\n"
            + "\n".join(f"  {c['name']}: {c['detail']}" for c in failed)
        )
    went = ask("/api/run/start", {**request, "confirm": seen["token"]})
    return went, (
        f"{seen['restatement']}\n\nStarted: {went['run']}\n"
        f"Watch it at {BOARD}, or with make runs.\n"
        f"Stop it: make run-stop RUN={went['run']}\nIts log: {went['log_path']}"
    )


def _outcome(r: dict[str, Any]) -> str:
    of = f" of {r['steps']}" if r["steps"] else ""
    step = "" if r["step"] is None else f"step {r['step']}{of} passed"
    if r["running"]:
        return f"running {step}".strip()
    if r["why_not"]:
        return ", ".join(filter(None, [r["why_not"], step]))
    if r["passed"]:
        return "finished"
    return ", ".join(filter(None, [step or "no step passed", r["ending"]]))


def runs(_settings: dict[str, str]) -> tuple[Any, str]:
    results = ask("/api/results")["results"]
    lines = []
    for r in results:
        if r["cost_usd"] is not None:
            cost = f"${r['cost_usd']:.2f}"
        else:
            # A run's bill is added up when it is over.
            cost = "" if r["running"] else "cost not known"
        tokens = "" if r["tokens"] is None else f"{r['tokens']:,} tokens"
        turns = "" if r["turns"] is None else f"{r['turns']:,} turns"
        minutes = "" if r["seconds"] is None else f"{round(r['seconds'] / 60)} min"
        numbers = ", ".join(filter(None, [cost, tokens, turns, minutes]))
        lines.append(
            f"{r['run']}\n  {r['model']} on {r['harness'] or '?'}"
            f"{' with ' + r['setup'] if r['setup'] else ''}: {_outcome(r)}\n"
            f"  {numbers}\n  fingerprint {r['fingerprint'] or 'not recorded'}"
        )
    return results, "\n\n".join(lines) or "No runs yet."


def run_stop(settings: dict[str, str]) -> tuple[Any, str]:
    cell = settings.get("RUN")
    if not cell:
        raise Refused("RUN is missing: the name make runs shows, like .../run-1::0")
    seen = ask("/api/run/stop/preview", {"cell": cell})
    done = ask("/api/run/stop", {"cell": cell, "confirm": seen["token"]})
    return done, done["note"]


def providers(_settings: dict[str, str]) -> tuple[Any, str]:
    found = ask("/api/providers")["providers"]

    def key(p: dict[str, Any]) -> str:
        if not p["key"]:
            return "no key needed"
        return f"{p['key']} is {'set' if p['key_source'] else 'NOT set (put it into .env)'}"

    return found, "\n".join(f"{p['id']}: {p['base_url']}, {key(p)}" for p in found)


def models(settings: dict[str, str]) -> tuple[Any, str]:
    provider = settings.get("PROVIDER")
    if not provider:
        raise Refused("PROVIDER is missing. make providers lists them.")
    answer = ask(f"/api/models?provider={quote(provider)}")
    words = settings.get("FIND", "").lower().split()
    found = [m for m in answer["models"] if all(w in m["id"].lower() for w in words)]
    if not found and answer["error"]:
        raise Refused(answer["error"])

    def line(m: dict[str, Any]) -> str:
        price = m["price"]
        size = f"{m['context']:,} tokens" if m["context"] else "size not known"
        cost = (
            "price not known"
            if price["in"] is None or price["out"] is None
            else f"${price['in']:g} in, ${price['out']:g} out per million"
        )
        return f"{provider}/{m['id']}: {size}, {cost}"

    return found, "\n".join(map(line, found)) or "No model with that name."


COMMANDS = {
    "run": run,
    "runs": runs,
    "run-stop": run_stop,
    "check": check,
    "providers": providers,
    "models": models,
}


def main(argv: list[str]) -> int:
    name, *pairs = argv or [""]
    if name not in COMMANDS:
        print(__doc__)
        return 2
    settings = dict(p.partition("=")[::2] for p in pairs)
    as_json = bool(settings.pop("JSON", ""))
    if unknown := sorted(set(settings) - SETTINGS[name]):
        known = ", ".join(sorted(SETTINGS[name])) or "nothing"
        print(
            f"make {name} doesn't know {', '.join(unknown)}. It knows {known}.",
            file=sys.stderr,
        )
        return 2
    try:
        at_home()
        data, words = COMMANDS[name](settings)
    except Refused as no:
        if as_json:
            print(json.dumps({"ok": False, "reason": str(no)}))
        else:
            print(no, file=sys.stderr)
        return 1
    print(json.dumps(data, indent=2) if as_json else words)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
