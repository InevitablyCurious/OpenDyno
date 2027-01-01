"""The check of a setup before a run: does every part of it arrive? (docs/setups.md)

An agent whose tools are missing goes on as if it never had any, and its harness says
nothing. Such a run costs hours and measures something else. So the check first looks at
the files (:func:`look`), then starts the very container a run starts, with a model that
costs nothing, and tries every part (:func:`try_every_part`). A part has arrived when the
model is asked with it, or the harness itself lists it.

It ends READY, or with a line for each thing that is wrong, in words for whoever made the
setup. Whatever keeps it from trying is wrong too: READY means it was tried.

A result holds for one state of the setup (:func:`state_of`) and is kept in
``data/setup-checks/``. No value of ``.env`` but the model lines is ever in it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.egress import (
    EGRESS_MODEL_PORT,
    TOOLS_UPSTREAM_HEADER_ENV,
    TOOLS_UPSTREAM_KEY_ENV,
    ModelRoute,
    egress_container_name,
    model_upstream,
    worker_model_base_url,
)
from harness.free_port import allocate_free_host_port
from harness.model_card import ModelCard, Price, use_cards
from harness.pretend_model import PretendModel
from harness.serve_client import ServeClient, ServeClientError
from harness.setup import (
    ENV_FILE_NAME,
    INSTALL_FILE_NAME,
    TOOLS_UPSTREAM_ENV,
    SetupError,
    SetupInfo,
    SetupInUse,
    model_line,
    read_settings,
    resolve_setup,
)
from harness.setup_image import (
    ensure_setup_image,
    setup_digest,
    setup_files,
    setup_image_name,
)

RESULTS_DIR = Path("data") / "setup-checks"

#: What each harness reads at the top of its folder. Anything else is only there if
#: another file points to it.
_READS = {
    "opencode": {
        *("opencode.json", "opencode.jsonc", "tui.json", "tui.jsonc", "AGENTS.md"),
        *("agent", "agents", "command", "commands", "mode", "modes", "skill", "skills"),
        *("plugin", "plugins", "tool", "tools", "theme", "themes"),
        *("package.json", "package-lock.json", "tsconfig.json"),
    },
    "pi": {
        *("settings.json", "models.json", "mcp.json", "keybindings.json"),
        *("AGENTS.md", "CLAUDE.md", "SYSTEM.md", "APPEND_SYSTEM.md"),
        *("agents", "skills", "extensions", "prompts", "themes"),
        *("package.json", "package-lock.json"),
    },
    "hermes": {
        *("config.yaml", "SOUL.md", "mem0.json", "honcho.json"),
        *("skills", "plugins", "memories", "hooks", "skins"),
    },
}
#: Nobody expects these to do anything.
_BESIDE_THE_POINT = re.compile(
    r"\..*|(README|LICEN[CS]E|CHANGELOG)\b.*|.*(\.lock|\.lockb|-lock\.yaml)",
    re.IGNORECASE,
)

#: A long key with a known prefix, wherever it stands in a line.
_KEY = re.compile(r"\b(?:sk|pk|ghp|gho|xox[bp]|AIza|tvly|hf)[-_][A-Za-z0-9_\-]{16,}")
#: A key's own field, with its value after ``:`` or ``=`` on the same line.
_KEY_FIELD = re.compile(
    r"""(?<![\w])["']?(?P<field>api[_-]?key|token|secret|password)["']?\s*[:=]"""
    r"""(?P<value>.*)$""",
    re.IGNORECASE,
)
#: Values that are placeholders, never a real key.
_KEY_PLACEHOLDERS = frozenset(
    ("none", "null", "not-in-this-container", "bench-placeholder")
)
_OWN_PATH = re.compile(
    r"/Users/[^\s\"'`)]+|/home/(?!worker\b)[a-z][^\s\"'`)]+|/opt/homebrew/[^\s\"'`)]+"
)
_LOCAL_ADDRESS = re.compile(
    r"https?://(127\.0\.0\.1|localhost|0\.0\.0\.0|host\.docker\.internal)(?::(\d+))?"
)
_INSTALLS = re.compile(
    r"\s*(?:npm (?:i|install|add)|bun (?:add|install)|pnpm add"
    r"|(?:python3? -m )?pip3? install|pipx install|uv (?:tool|pip) install)\s+(.*)"
)
_FIXED = re.compile(r".@\d+\.\d+\.\d+|==\d|@[0-9a-f]{7,40}$")
#: Programs that fetch what they are asked to run from the internet.
_FETCHERS = {"npx", "uvx", "bunx", "pnpx"}

#: How long the parts of a setup may take to show up.
_PARTS_S = 45.0

#: The thinking levels each harness can pass on to its model.
_THINKING_LEVELS = {
    "opencode": {"none", "minimal", "low", "medium", "high", "xhigh", "max"},
    "pi": {"off", "minimal", "low", "medium", "high", "xhigh", "max"},
    "hermes": {
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "ultra",
        "persistent",
    },
}


@dataclass(frozen=True)
class CheckResult:
    name: str
    #: What was checked (:func:`state_of`), None if it can't even be read.
    state: str | None
    ready: bool
    when: str
    #: What is wrong, a line for each.
    lines: list[str]
    #: Worth knowing, and no reason to stop.
    notes: list[str]
    #: What was seen to arrive.
    arrived: list[str]


def state_of(setup: SetupInfo) -> str:
    """What a check result stands for: the container and everything in ``.env``."""
    env = json.dumps(sorted(setup.env.items()))
    return hashlib.sha256(f"{setup_image_name(setup)}\0{env}".encode()).hexdigest()


# ── looking at the files ─────────────────────────────────────────────────────


def _texts(setup: SetupInfo) -> Iterable[tuple[str, str]]:
    """Every file of the folder a person writes: ``(path, text)``."""
    for rel, path in setup_files(setup.folder, harness=setup.harness):
        if path.stat().st_size < 400_000 and not rel.endswith("package-lock.json"):
            yield rel, path.read_text(encoding="utf-8", errors="replace")


def _field_value(rest: str) -> str:
    """A key field's value: quoted, or bare up to a comment or line end."""
    rest = rest.strip()
    if rest[:1] in ("'", '"'):
        end = rest.find(rest[0], 1)
        return rest[1:end] if end != -1 else rest[1:]
    return re.split(r"\s+#|^#", rest, maxsplit=1)[0].strip()


def _is_placeholder(value: str) -> bool:
    """Whether a key field's value is a placeholder or an interpolation."""
    said = value.strip()
    return (
        not said
        or said.lower() in _KEY_PLACEHOLDERS
        or said.lower().startswith("{env:")
        or said.startswith("$")
    )


def _key_field(line: str) -> str | None:
    """The field name when a key-like field on the line holds a real key."""
    said = _KEY_FIELD.search(line)
    if said is None or _is_placeholder(_field_value(said["value"])):
        return None
    return said["field"]


def _local_addresses(setup: SetupInfo) -> dict[str, str]:
    """``{address: where it stands}`` for every address of the person's own computer."""
    found: dict[str, str] = {}
    for rel, text in _texts(setup):
        for number, line in enumerate(text.splitlines(), 1):
            for match in _LOCAL_ADDRESS.finditer(line):
                found.setdefault(match[0], f"{setup.folder.name}/{rel} line {number}")
    return found


def look(setup: SetupInfo) -> tuple[list[str], list[str]]:
    """What the files alone give away: what is wrong, and what is worth knowing."""
    lines: list[str] = []
    notes: list[str] = []
    folder = setup.folder.name

    install = setup.install_sh.read_text(encoding="utf-8", errors="replace")
    for command in re.split(r"\n|&&|;|\|", install):
        said = _INSTALLS.match(command)
        for word in said[1].split() if said else ():
            if word.startswith(("-", ".", "/", "$", '"$')) or "://" in word:
                continue
            if not _FIXED.search(word):
                lines.append(
                    f"{INSTALL_FILE_NAME}: `{word}` has no fixed version, so two "
                    "containers could get two different programs"
                )

    texts = dict(_texts(setup))
    for rel, text in texts.items():
        for number, line in enumerate(text.splitlines(), 1):
            where = f"{folder}/{rel} line {number}"
            field = _key_field(line)
            if field:
                lines.append(
                    f"there is a key in {where} ({field}); it belongs in "
                    f"{ENV_FILE_NAME} as {TOOLS_UPSTREAM_KEY_ENV}"
                )
            elif _KEY.search(line):
                lines.append(
                    f"there is a key in {where}; it belongs in {ENV_FILE_NAME} as "
                    f"{TOOLS_UPSTREAM_KEY_ENV}"
                )
            if own := _OWN_PATH.search(line):
                lines.append(f"{where} points at your own computer: {own[0][:80]}")

    reads = _READS[setup.harness]
    top = {
        rel.split("/", 1)[0]
        for rel, _ in setup_files(setup.folder, harness=setup.harness)
    }
    for name in sorted(top - reads):
        others = [t for rel, t in texts.items() if rel.split("/", 1)[0] != name]
        if _BESIDE_THE_POINT.fullmatch(name) or any(
            name in t for t in [install, *others]
        ):
            continue
        lines.append(
            f"{folder}/{name} is never read: {setup.harness} doesn't know it, and "
            "nothing in the folder points to it"
        )

    of_helpers = {h.key: h.id for h in setup.helpers}
    of_others = {model_line(agent): agent for agent in setup.others}
    for helper in setup.helpers:
        if not setup.env.get(helper.key):
            own = f" and not on {helper.named}, which its own file names"
            notes.append(
                f"`{helper.id}` has no line {helper.key}= in {ENV_FILE_NAME}, so it "
                f"runs on the lead's model{own if helper.named else ''}"
            )
    for key in setup.env:
        if key in of_helpers or key in (
            TOOLS_UPSTREAM_ENV,
            TOOLS_UPSTREAM_KEY_ENV,
            TOOLS_UPSTREAM_HEADER_ENV,
        ):
            continue
        if key in of_others:
            lines.append(
                f"{key} is in {ENV_FILE_NAME}, but `{of_others[key]}` leads: it runs on "
                "the model you choose at the start"
            )
        elif key.endswith("_MODEL"):
            lines.append(f"{key} is in {ENV_FILE_NAME}, but there is no such helper")
        elif not key.upper().endswith(("KEY", "TOKEN")):
            notes.append(f"{key} is in {ENV_FILE_NAME}, and nothing uses it")
    if "package.json" in texts and "package-lock.json" not in top:
        notes.append(
            f"{folder}/package.json has no package-lock.json beside it, so another "
            "computer could get other versions of its packages"
        )
    notes_reader = _NOTES_READERS.get(setup.harness)
    if notes_reader is not None:
        notes += notes_reader(setup)
    fault_reader = _LINES_READERS.get(setup.harness)
    if fault_reader is not None:
        lines += fault_reader(setup)
    effort = setup.reasoning_effort
    levels = _THINKING_LEVELS.get(setup.harness)
    if effort and levels and effort not in levels:
        notes.append(
            f"the setup sets a thinking level `{effort}`, which {setup.harness} "
            "can't pass on to the model"
        )
    opendyno_run_used = any("OPENDYNO_RUN" in text for _rel, text in _texts(setup))
    proven_identifier = _PROVEN_IDENTIFIER_READERS.get(setup.harness)
    if (
        setup.upstream
        and not opendyno_run_used
        and not (proven_identifier is not None and proven_identifier(setup))
    ):
        notes.append(
            f"{TOOLS_UPSTREAM_ENV}= names a server outside, and nothing here "
            "uses OPENDYNO_RUN: runs could share what they know"
        )
    return lines, notes


def _hermes_proven_identifier_impl(setup: SetupInfo) -> bool:
    """Whether a Hermes setup names a provider whose identifier writes are proven."""
    from harness.adapters.hermes_harness import (
        PROVEN_IDENTIFIER_PROVIDERS,
        person_memory_provider,
    )

    try:
        text = (setup.folder / "config.yaml").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return False
    return person_memory_provider(text) in PROVEN_IDENTIFIER_PROVIDERS


#: Each harness that can prove its provider writes the run's identifier.
_PROVEN_IDENTIFIER_READERS: dict[str, Callable[[SetupInfo], bool]] = {
    "hermes": _hermes_proven_identifier_impl,
}


def _hermes_proven_identifier(setup: SetupInfo) -> bool:
    """Whether a setup names a provider whose identifier writes are proven."""
    reader = _PROVEN_IDENTIFIER_READERS.get(getattr(setup, "harness", None))
    return False if reader is None else reader(setup)


def _hermes_learned_skills(setup: SetupInfo) -> set[str]:
    """The skill folders Hermes's ``skills/.usage.json`` marks as learned."""
    path = setup.folder / "skills" / ".usage.json"
    if not path.is_file():
        return set()
    from harness.adapters.hermes_harness import learned_skills_from_usage

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return learned_skills_from_usage(text)


def _skill_folders(setup: SetupInfo) -> set[str]:
    """The setup's top-level skill folders (``skills/<name>/...``)."""
    return {
        rel.split("/")[1]
        for rel, _path in setup_files(setup.folder)
        if rel.split("/")[0] == "skills" and len(rel.split("/")) >= 3
    }


def _hermes_notes(setup: SetupInfo) -> list[str]:
    """What the run overrules and which learned skills stay home."""
    from harness.adapters.hermes_harness import HERMES_OVERRIDES

    notes = [
        f"the run overrules `{setting}`: {decision} (Hermes's default is {default})"
        for setting, decision, default in HERMES_OVERRIDES
    ]
    learned = _hermes_learned_skills(setup) & _skill_folders(setup)
    for name in sorted(learned):
        notes.append(f"the learned skill `skills/{name}` is left out and stays home")
    return notes


#: Each harness with notes of its own about a setup.
_NOTES_READERS: dict[str, Callable[[SetupInfo], list[str]]] = {
    "hermes": _hermes_notes,
}


def _hermes_plugin_names_present(setup: SetupInfo) -> set[str]:
    """The setup's Hermes plugin folder names and their manifest ``name:`` values."""
    root = setup.folder / "plugins"
    if not root.is_dir():
        return set()
    present: set[str] = set()
    for plugin_dir in root.iterdir():
        if not plugin_dir.is_dir():
            continue
        present.add(plugin_dir.name)
        for manifest in ("plugin.yaml", "plugin.yml"):
            path = plugin_dir / manifest
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            said = re.search(r"^name:\s*([^\s#]+)", text, re.MULTILINE)
            if said:
                present.add(said[1].strip("'\""))
            break
    return present


def _hermes_missing_plugin_lines(setup: SetupInfo) -> list[str]:
    """Every ``plugins.enabled`` entry in config.yaml with no plugin folder."""
    from harness.adapters.hermes_harness import enabled_plugin_toolsets

    try:
        text = (setup.folder / "config.yaml").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return []
    present = _hermes_plugin_names_present(setup)
    return [
        f"the plugin `{name}` in config.yaml plugins.enabled has no "
        f"plugins/{name} folder"
        for name in enabled_plugin_toolsets(text)
        if name not in present
    ]


#: Each harness with faults of its own that the files alone show.
_LINES_READERS: dict[str, Callable[[SetupInfo], list[str]]] = {
    "hermes": _hermes_missing_plugin_lines,
}


# ── trying every part ────────────────────────────────────────────────────────


def _rule(setup: SetupInfo) -> str:
    """The longest line of ``AGENTS.md``: if that one reaches the model, all do."""
    path = setup.folder / "AGENTS.md"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    return max((line.strip() for line in text.splitlines()), key=len, default="")


def _soul_rule(setup: SetupInfo) -> str:
    """The longest line of ``SOUL.md``: Hermes's identity block the lead must get."""
    path = setup.folder / "SOUL.md"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    return max((line.strip() for line in text.splitlines()), key=len, default="")


def _hermes_tool_names(text: str) -> set[str]:
    """Every tool name declared in Hermes's model request ``tools`` arrays."""
    names: set[str] = set()
    for request in _json_objects(text):
        tools = request.get("tools")
        if not isinstance(tools, list):
            continue
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            function = tool.get("function")
            name = (
                function.get("name") if isinstance(function, dict) else tool.get("name")
            )
            if isinstance(name, str) and name:
                names.add(name)
    return names


def _plugin_manifest_tools(text: str) -> list[str]:
    """The ``provides_tools:`` names of one Hermes ``plugin.yaml``."""
    names: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        said = re.match(r"^\s*provides_tools\s*:\s*(.*)$", line)
        if not said:
            continue
        rest = said[1].strip()
        if rest.startswith("[") and rest.endswith("]"):
            names += [
                part.strip().strip("'\"")
                for part in rest[1:-1].split(",")
                if part.strip()
            ]
        elif rest:
            names.append(rest.strip("'\""))
        else:
            for later in lines[index + 1 :]:
                stripped = later.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith("- "):
                    names.append(stripped[2:].strip().strip("'\""))
                else:
                    break
    return names


def _hermes_plugins(setup: SetupInfo) -> dict[str, list[str]]:
    """The setup's Hermes plugins: display name -> tools they register."""
    found: dict[str, list[str]] = {}
    root = setup.folder / "plugins"
    if not root.is_dir():
        return found
    for plugin_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        tools: list[str] = []
        name = plugin_dir.name
        for manifest in ("plugin.yaml", "plugin.yml"):
            path = plugin_dir / manifest
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            tools += _plugin_manifest_tools(text)
            said = re.search(r"^name:\s*([^\s#]+)", text, re.MULTILINE)
            if said:
                name = said[1].strip("'\"")
            break
        for path in sorted(plugin_dir.rglob("*.py")):
            text = path.read_text(encoding="utf-8", errors="replace")
            tools += re.findall(
                r"register_tool\s*\([^)]*?\bname\s*=\s*[\"']([^\"']+)[\"']",
                text,
                re.DOTALL,
            )
        found[name] = sorted(set(tools))
    return found


def _skills(setup: SetupInfo, *, skip: Iterable[str] = ()) -> set[str]:
    """The setup's skills, by the names they give themselves: a folder with a SKILL.md,
    or a file of its own. ``skip`` names skill folders to leave out (learned ones)."""
    left_out = set(skip)
    names = set()
    for rel, path in setup_files(setup.folder):
        parts = rel.split("/")
        if parts[0] not in ("skill", "skills") or path.suffix != ".md":
            continue
        if parts[0] == "skills" and len(parts) >= 2 and parts[1] in left_out:
            continue
        if parts[-1] == "SKILL.md" and len(parts) > 2:
            text = path.read_text(encoding="utf-8", errors="replace")
            said = re.search(r"^name:\s*(\S+)\s*$", text, re.MULTILINE)
            names.add(said[1].strip("'\"") if said else parts[-2])
        elif len(parts) == 2 and not _BESIDE_THE_POINT.fullmatch(parts[-1]):
            names.add(path.stem)
    return names


def _plugins_loaded(log: str) -> list[str]:
    """opencode's log names a plugin before it loads it, and once more if it can't."""
    begun = re.findall(r'"loading plugin" id=(\S+)', log)
    failed = re.findall(r'"failed to load plugin".*?target=(\S+)', log)
    names = [[path.rsplit("/", 1)[-1] for path in paths] for paths in (begun, failed)]
    return sorted(set(names[0]) - set(names[1]))


def _parts_not_loaded(log: str) -> list[str]:
    """Plugins and tools that opencode skipped, and why. Only its log says it."""
    lines = []
    for line in log.splitlines():
        said = re.search(
            r'failed to load ([\w ]+?)".*?target=\S*?/([^/\s]+)(?:\s|$)', line
        )
        if not said or "models" in said[1]:
            continue
        why = re.search(r"(?:Error|Message|Fail|Die)\w*: ([^\n(]{0,160})", line)
        reason = re.sub(r" imported from.*", "", why[1]).strip() if why else "no reason"
        lines.append(
            f"its {said[1]} `{said[2]}` doesn't load, and opencode goes on without it: "
            f"{reason}"
        )
    return list(dict.fromkeys(lines))


def _failed_part_names(log: str) -> set[str]:
    """The plugin/tool basenames opencode's log says it skipped."""
    names: set[str] = set()
    for line in log.splitlines():
        said = re.search(
            r'failed to load ([\w ]+?)".*?target=\S*?/([^/\s]+)(?:\s|$)', line
        )
        if said and "models" not in said[1]:
            names.add(said[2])
    return names


def _part_names(part: str) -> set[str]:
    """The names one declared plugin or tool may appear under once loaded."""
    base = part.rstrip("/").rsplit("/", 1)[-1]
    suffix = base.rsplit(".", 1)[-1] if "." in base else ""
    stem = (
        base[: -(len(suffix) + 1)]
        if suffix in {"js", "ts", "mjs", "cjs", "jsx", "tsx"}
        else base
    )
    return {
        part,
        base,
        base.split("@", 1)[0],
        stem,
        stem.replace("-", "_"),
        stem.replace("_", "-"),
    }


def _opencode_declared_parts(setup: SetupInfo) -> list[str]:
    """What the setup declares opencode should load: its plugin array and
    ``plugin/``/``plugins/``/``tool/``/``tools/`` folder entries."""
    names: list[str] = []
    for setting in ("opencode.json", "opencode.jsonc"):
        data = read_settings(setup.folder / setting)
        plugins = data.get("plugin")
        if not isinstance(plugins, list):
            continue
        for entry in plugins:
            if isinstance(entry, str) and entry.strip():
                base = entry.strip().rstrip("/").rsplit("/", 1)[-1]
                if base and base not in names:
                    names.append(base)
    for rel, _path in setup_files(setup.folder):
        parts = rel.split("/")
        if len(parts) < 2 or parts[0] not in ("plugin", "plugins", "tool", "tools"):
            continue
        base = parts[-1]
        if _BESIDE_THE_POINT.fullmatch(base) or base in names:
            continue
        names.append(base)
    return names


def _hint(setup: SetupInfo, line: str) -> str:
    """A tool that is fetched from the internet when it starts can't start in a run."""
    settings: dict[str, Any] = {}
    for name in ("opencode.json", "opencode.jsonc", "mcp.json"):
        settings.update(read_settings(setup.folder / name))
    # opencode's servers are under ``mcp`` (or ``mcp.servers``); Pi's are under
    # ``mcpServers`` (docs/mcp.md).
    direct = settings.get("mcpServers")
    if isinstance(direct, dict):
        servers = direct
    else:
        servers = settings.get("mcp") or {}
        servers = servers.get("servers", servers) if isinstance(servers, dict) else {}
    for name, about in servers.items():
        command = about.get("command") if isinstance(about, dict) else None
        first = command[0] if isinstance(command, list) and command else command
        if f"`{name}` doesn't start" in line and str(first).split(" ")[0] in _FETCHERS:
            return (
                f"{line}. `{str(first).split(' ')[0]}` fetches it from the internet, and "
                f"a run has none: install it in {INSTALL_FILE_NAME} and start it by name"
            )
    return line


def try_every_part(setup: SetupInfo, image: str) -> tuple[list[str], list[str]]:
    """Start the container of a run and use the setup. What is wrong, and what arrived.

    The container, its settings, its network and the start are the run's own code, so
    what works here works there.
    """
    from harness.adapters.challenge.bootstrap import BootstrapMixin
    from harness.adapters.challenge.serve import CONTAINER_WORKTREE, _serve_log_reader
    from harness.adapters.docker_worker import DockerCell

    identity = uuid.uuid4().hex[:12]
    names = {helper.id: f"helper-{n}" for n, helper in enumerate(setup.helpers)}
    lines: list[str] = []
    arrived: list[str] = []

    class Cell(BootstrapMixin):
        """What the run's own code asks its runner when it builds a cell."""

        variant = "a"
        model = "check/lead"
        reasoning_effort = session_id = max_output_tokens = model_base_url = None
        setup_reasoning_effort = setup.reasoning_effort
        serve_host_port = allocate_free_host_port()
        serve_container_port = 4096
        _helpers = 1 if setup.helpers else None
        _setup = SetupInUse(
            setup.name,
            setup_digest(setup),
            image,
            setup.upstream,
            reasoning_effort=setup.reasoning_effort,
        )

        def _progress(self, _message: str) -> None:
            pass

    with PretendModel() as model, tempfile.TemporaryDirectory() as folder:

        def card(name: str) -> ModelCard:
            return ModelCard(
                provider="check",
                provider_name="The check",
                base_url=model.base_url,
                key=None,
                model=name,
                context=200_000,
                output=8_000,
                price=Price(),
            )

        agents = {agent: "check/lead" for agent in setup.others}
        agents |= {agent: f"check/{name}" for agent, name in names.items()}
        use_cards(card("lead"), [card(n) for n in names.values()], agents)
        cell = Cell()
        cell.task_dir = Path(folder)
        cell._base_urls = {"check": worker_model_base_url(identity, model.base_url)}
        cell._routes = (ModelRoute(EGRESS_MODEL_PORT, model_upstream(model.base_url)),)
        worktree = Path(folder) / "cell" / "worktree"
        worktree.mkdir(parents=True)
        (worktree / "package.json").write_text('{"name":"game","type":"module"}\n')
        cell._init_worktree_git(worktree=worktree)
        config = cell._build_cell_config(
            worktree=worktree,
            container_name=f"bench-check-{identity}",
            egress_host=egress_container_name(identity),
            opendyno_run=identity,
        )
        cell._write_worker_permission_config(worktree=worktree)

        with DockerCell(config) as box:
            box.start_serve()
            client = ServeClient(
                f"http://127.0.0.1:{cell.serve_host_port}",
                password=box.serve_password(),
            )
            log = _serve_log_reader(box)
            offered, wrong = client.tool_servers(
                location_directory=CONTAINER_WORKTREE, log_reader=log
            )
            lines += [_hint(setup, line) for line in wrong]
            arrived += [f"`{t}` with {n} tools" for t, n in offered.items() if n]

            # Everybody once: the lead as a run asks it, every helper under its name.
            client.send_prompt(client.create_session(title="check"), "Say ready.")
            for helper in names:
                try:
                    session = client.create_session(title=helper, agent=helper)
                    client.send_prompt(session, "Say ready.")
                except ServeClientError:
                    pass  # it never reaches its model, and that is said below
            wanted = {"lead", *names.values()}
            until = time.monotonic() + _PARTS_S
            while time.monotonic() < until and not wanted <= {
                m for m, _ in model.asked
            }:
                time.sleep(0.2)
            time.sleep(0.5)

            asked: dict[str, str] = {}
            for name, request in model.asked:
                asked[name] = asked.get(name, "") + request
            if "lead" not in asked:
                lines.append("the lead never reached its model")
            for helper, name in names.items():
                if name in asked:
                    arrived.append(f"helper `{helper}`")
                else:
                    lines.append(f"helper `{helper}` never reached its model")
            for name in sorted(set(asked) - wanted):
                lines.append(f"something else calls a model: `{name}`")

            lead = asked.get("lead", "")
            rule = _rule(setup)
            if rule and json.dumps(rule, ensure_ascii=False)[1:-1] not in lead:
                lines.append("the rule in AGENTS.md never reaches the model")
            elif rule:
                arrived.append("the rules in AGENTS.md")
            where = f"location%5Bdirectory%5D={CONTAINER_WORKTREE.replace('/', '%2F')}"
            listed = client.get_json(f"/api/skill?{where}")
            known = {str(s.get("name")) for s in (listed or {}).get("data") or []}
            for skill in sorted(_skills(setup)):
                if skill in known:
                    arrived.append(f"skill `{skill}`")
                else:
                    lines.append(
                        f"the skill `{skill}` never reaches the model: opencode can't "
                        "read its file"
                    )
            log_text = log()
            loaded = _plugins_loaded(log_text)
            loaded_set = set(loaded)
            arrived += [f"plugin `{name}`" for name in loaded]
            lines += _parts_not_loaded(log_text)
            declared = _opencode_declared_parts(setup)
            if declared:
                failed = _failed_part_names(log_text)
                listed_plugins = client.get_json(f"/api/plugin?{where}")
                if isinstance(listed_plugins, dict):
                    listed_plugins = listed_plugins.get("data") or []
                known_parts: set[str] = set()
                for entry in listed_plugins or []:
                    if not isinstance(entry, dict):
                        continue
                    for key in ("id", "name"):
                        if isinstance(entry.get(key), str):
                            known_parts.add(entry[key])
                for name in declared:
                    candidates = _part_names(name)
                    if candidates & loaded_set or candidates & failed:
                        continue
                    if candidates & known_parts or any(
                        len(candidate) > 1
                        and re.search(
                            rf"(?<![\w-]){re.escape(candidate)}(?![\w-])", lead
                        )
                        for candidate in candidates
                    ):
                        arrived.append(f"plugin `{name}`")
                        continue
                    lines.append(
                        f"the plugin `{name}` is declared in the setup and "
                        "opencode never loads it"
                    )
            lines += _nobody_there(setup, box)
    return lines, arrived


def pi_models_config(providers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Pi ``models.json``: one provider entry per model-card provider.

    ``providers`` maps a provider id to ``{"base_url": <sidecar base url>,
    "models": [(model_id, context_window, output_limit, reasoning), ...]}``.
    The ``apiKey`` is a PLACEHOLDER (the egress sidecar injects the real
    Authorization per route); no real key ever enters this file or the
    container.
    """
    out: dict[str, Any] = {"providers": {}}
    for provider, about in providers.items():
        models = [
            {
                "id": model_id,
                "contextWindow": context,
                "maxTokens": output,
                "reasoning": reasoning,
            }
            for (model_id, context, output, reasoning) in about["models"]
        ]
        base = str(about["base_url"]).rstrip("/")
        # PretendModel's own base_url already ends in /v1, as does the worker
        # address built from it; Pi needs exactly one /v1 suffix.
        if not base.endswith("/v1"):
            base += "/v1"
        out["providers"][provider] = {
            "baseUrl": base,
            "api": "openai-completions",
            "apiKey": "bench-placeholder",
            "compat": {
                "sendSessionAffinityHeaders": True,
                "sessionAffinityFormat": "openrouter",
            },
            "models": models,
        }
    return out


def _pi_agent_bootstrap(
    box: Any, *, agent_dir: str, names: dict[str, str], models_json: str
) -> list[str]:
    """Stage the setup into the container's Pi agent dir and return extension paths."""
    script = (
        f'mkdir -p "{agent_dir}/agents" && '
        # The makers' subagent extension's bundled agents first, so the subagent
        # tool has its defaults beside the setup's own gather/implement; a setup
        # agent of the same name copied after still wins.
        f'cp /opt/bench/pi-subagent-extension/agents/*.md "{agent_dir}/agents/" '
        "2>/dev/null || true; "
        f'cp -R /opt/bench/setup/. "{agent_dir}/" 1>&2 || exit 97;'
    )
    done = subprocess.run(
        box.exec_argv(["sh", "-c", script]),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise SetupError(
            "the setup could not be placed in the Pi agent dir: "
            f"{done.stderr or done.stdout}"
        )
    # models.json (placeholder key; the sidecar injects the real Authorization)
    wrote = subprocess.run(
        box.exec_argv(["sh", "-c", f'cat > "{agent_dir}/models.json"']),
        input=models_json,
        capture_output=True,
        text=True,
        check=False,
    )
    if wrote.returncode != 0:
        raise SetupError(
            "models.json could not be placed in the Pi agent dir: "
            f"{wrote.stderr or wrote.stdout}"
        )
    # Each helper agent file names its own model (provider/model Pi understands)
    # in the leading frontmatter block (Pi parses only that block), so a helper
    # answers under its own name/model through the sidecar. The resolved helper
    # model overwrites any model: line the setup's file carried.
    from harness.adapters.docker_worker import pi_model_line_patch

    for agent, model in names.items():
        patch = pi_model_line_patch(f"{agent_dir}/agents/{agent}.md", model)
        subprocess.run(
            box.exec_argv(["sh", "-c", patch]),
            capture_output=True,
            text=True,
            check=False,
        )
    # Load the makers' subagent extension first, then every setup extension.
    extensions = ["/opt/bench/pi-subagent-extension/index.ts"]
    listed = subprocess.run(
        box.exec_argv(
            ["sh", "-c", f'ls "{agent_dir}/extensions"/*.ts 2>/dev/null || true']
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    for path in [p for p in (listed.stdout or "").split() if p.strip()]:
        extensions.append(path.strip())
    return extensions


def _pi_extension_package_entries(folder: Path) -> list[Path] | None:
    """Pi's ``resolveExtensionEntries``: package.json ``pi.extensions``, else an index."""
    manifest = folder / "package.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8", errors="replace"))
        except ValueError:
            data = None
        pi = data.get("pi") if isinstance(data, dict) else None
        declared = pi.get("extensions") if isinstance(pi, dict) else None
        if isinstance(declared, list) and all(isinstance(p, str) for p in declared):
            entries: list[Path] = []
            for entry in declared:
                raw = folder / entry
                try:
                    inside = raw.resolve().is_relative_to(folder.resolve())
                except OSError:
                    inside = False
                if inside and raw.is_file():
                    entries.append(raw)
            if entries:
                return entries
    for index in ("index.ts", "index.js"):
        candidate = folder / index
        if candidate.is_file():
            return [candidate]
    return None


def _pi_extension_files(setup: SetupInfo) -> list[tuple[str, Path]]:
    """The extension entry points Pi discovers: (display name, source path).

    Mirrors Pi 1.12.0's discovery: direct ``*.ts``/``*.js`` files (never
    ``.mjs``), and one level of subdirectory with ``package.json``
    ``pi.extensions`` or an ``index.ts``/``index.js``; no deeper recursion.
    """
    base = setup.folder / "extensions"
    if not base.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for path in sorted(base.iterdir()):
        if path.is_file() and path.suffix in (".ts", ".js"):
            found.append((path.stem, path))
            continue
        if not path.is_dir():
            continue
        for entry in _pi_extension_package_entries(path) or []:
            name = path.name if entry.stem == "index" else f"{path.name}/{entry.stem}"
            found.append((name, entry))
    return found


def _pi_extension_tools(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return re.findall(
        r"registerTool\s*\(\s*\{[^}]*?\bname\s*:\s*[\"']([^\"']+)[\"']",
        text,
        re.DOTALL,
    )


def _pi_extensions(setup: SetupInfo) -> dict[str, list[str]]:
    """The setup's Pi extensions: display name -> tool names their source registers."""
    return {
        name: _pi_extension_tools(path) for name, path in _pi_extension_files(setup)
    }


def _pi_extension_load_errors(stderr: str) -> dict[str, str]:
    """Pi's startup ``Failed to load extension "<path>": <reason>`` lines."""
    errors: dict[str, str] = {}
    for line in stderr.splitlines():
        said = re.search(r'Failed to load extension "([^"]+)":\s*(.*)$', line)
        if said:
            errors[said[1]] = said[2].strip() or "Pi couldn't load it"
    return errors


def _pi_mcp_servers(setup: SetupInfo) -> dict[str, dict[str, Any]]:
    """Pi's ``mcp.json`` servers: ``{"mcpServers": {name: about}}``."""
    settings = read_settings(setup.folder / "mcp.json")
    servers = settings.get("mcpServers")
    if not isinstance(servers, dict):
        return {}
    return {
        str(name): about if isinstance(about, dict) else {}
        for name, about in servers.items()
    }


def _mcp_namespace(server: str) -> str:
    """Pi's namespace for an MCP server: ``mcp__<server>``, other chars to ``_``."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_]", "_", server)


def _json_objects(text: str) -> list[dict[str, Any]]:
    """Every JSON object in a run of concatenated request records, in order."""
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    at = 0
    while at < len(text):
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            break
        try:
            value, at = decoder.raw_decode(text, at)
        except ValueError:
            break
        if isinstance(value, dict):
            objects.append(value)
    return objects


def _message_text(content: Any) -> list[str]:
    """The text pieces of a message's content: a string, or text parts."""
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [
            item["text"]
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return [content["text"]]
    return []


def _request_text(request: dict[str, Any]) -> str:
    """All text of one model request, newline-joined.

    The system prompt may arrive as the top-level ``system`` field or as a
    ``role: "system"`` message; both are read so the codemode scan sees it.
    """
    parts: list[str] = []
    if request.get("system") is not None:
        parts.extend(_message_text(request.get("system")))
    for message in request.get("messages") or []:
        if isinstance(message, dict):
            parts.extend(_message_text(message.get("content")))
    return "\n".join(parts)


def _mcp_tool_names(lead: str, about: dict[str, Any]) -> list[str]:
    """The MCP server's tool names declared in Pi's model requests.

    ``about`` is the server's ``mcp.json`` entry with its ``server`` name added.
    Pi 1.12 names every MCP tool ``mcp__<server>__<tool>`` (every character other
    than a letter, digit or ``_`` becomes ``_``; a name over 64 chars gets a hash
    suffix). Only a server with ``exposure: "direct"`` declares those names in
    the request's ``tools`` array; the default ``codemode`` (and ``deferred``)
    exposure keeps them out of ``tools`` and lists just the namespace in the
    system prompt.
    """
    server = str(about.get("server", ""))
    if not server:
        return []
    prefix = f"{_mcp_namespace(server)}__"
    names: set[str] = set()
    for request in _json_objects(lead):
        tools = request.get("tools")
        if not isinstance(tools, list):
            continue
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            function = tool.get("function")
            name = (
                function.get("name") if isinstance(function, dict) else tool.get("name")
            )
            if isinstance(name, str) and name.startswith(prefix):
                names.add(name)
    return sorted(names)


def _mcp_namespace_connected(lead: str, server: str) -> bool:
    """Whether Pi listed the server as connected in the request's system prompt.

    With the default ``codemode`` exposure no MCP tool name reaches ``tools``:
    a connected server is listed as ``- mcp__<namespace>[: summary]`` inside the
    system prompt's ``<codemode>`` section, a still-connecting one as
    ``- mcp__<namespace> (connecting: its tools are not listed yet...)``, and a
    failed one only in ``<mcp_servers>``. Only a codemode-section line without
    the connecting note counts as connected; the request does not name its tools.
    """
    namespace = _mcp_namespace(server)
    line = re.compile(rf"^\s*-\s*{re.escape(namespace)}(?:\s*:.*)?\s*$")
    for request in _json_objects(lead):
        text = _request_text(request)
        for block in re.findall(r"<codemode>(.*?)</codemode>", text, re.DOTALL):
            for entry in block.splitlines():
                if line.match(entry) and "(connecting:" not in entry:
                    return True
    return False


def _mcp_arrival(
    lead: str, server: str, about: dict[str, Any]
) -> tuple[str | None, str | None]:
    """What one MCP server gives the model, or the line saying it never arrives.

    Only a server with ``exposure: "direct"`` puts its tool names
    (``mcp__<server>__<tool>``) in the request's ``tools``, so only then does the
    check claim a tool count. Under the default ``codemode`` (and ``deferred``)
    exposure the request lists just the namespace in the system prompt: a
    connected server is named but the request carries no count. A server whose
    namespace is not listed as connected never arrives. The check's own
    ``pi mcp list --json`` probe (``PiClient.wait_for_mcp``) is what tells a
    connected-but-zero-tool server apart from one that has tools, so a 0-tool
    server is a fault line there rather than an arrival here.
    """
    tools = _mcp_tool_names(lead, {"server": server, **about})
    if tools:
        return f"`{server}` with {len(tools)} tools", None
    if _mcp_namespace_connected(lead, server):
        return (
            f"`{server}` (its namespace is connected, reachable through codemode)",
            None,
        )
    return None, f"the MCP server `{server}` never arrives"


def _subagent_answer(
    model: str, agents: list[str], *, streamed: bool
) -> tuple[bytes, str]:
    """A pretend answer that has the lead hand off to every helper once."""
    usage = {"prompt_tokens": 1000, "completion_tokens": 5, "total_tokens": 1005}
    whole = {"id": "chatcmpl-pretend", "created": 1, "model": model}
    call = {
        "id": "call_subagent",
        "type": "function",
        "function": {
            "name": "subagent",
            "arguments": json.dumps(
                {"tasks": [{"agent": agent, "task": "Say ready."} for agent in agents]}
            ),
        },
    }
    if not streamed:
        body = {
            **whole,
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Ready.",
                        "tool_calls": [call],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": usage,
        }
        return json.dumps(body).encode(), "application/json"
    pieces = [
        {
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": "Ready."}}
            ]
        },
        {"choices": [{"index": 0, "delta": {"tool_calls": [{**call, "index": 0}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": usage},
    ]
    lines = [
        "data: "
        + json.dumps({**whole, "object": "chat.completion.chunk", **piece})
        + "\n\n"
        for piece in pieces
    ]
    return "".join([*lines, "data: [DONE]\n\n"]).encode(), "text/event-stream"


def _delegate_answer(model: str, helpers: int, *, streamed: bool) -> tuple[bytes, str]:
    """A pretend answer that has the lead hand off to Hermes helpers once."""
    usage = {"prompt_tokens": 1000, "completion_tokens": 5, "total_tokens": 1005}
    whole = {"id": "chatcmpl-pretend", "created": 1, "model": model}
    tasks = [
        {"goal": "Say ready.", "context": "You are a helper. Say ready."}
        for _ in range(max(1, helpers))
    ]
    call = {
        "id": "call_delegate",
        "type": "function",
        "function": {
            "name": "delegate_task",
            "arguments": json.dumps({"tasks": tasks}),
        },
    }
    if not streamed:
        body = {
            **whole,
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Ready.",
                        "tool_calls": [call],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": usage,
        }
        return json.dumps(body).encode(), "application/json"
    pieces = [
        {
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": "Ready."}}
            ]
        },
        {"choices": [{"index": 0, "delta": {"tool_calls": [{**call, "index": 0}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": usage},
    ]
    lines = [
        "data: "
        + json.dumps({**whole, "object": "chat.completion.chunk", **piece})
        + "\n\n"
        for piece in pieces
    ]
    return "".join([*lines, "data: [DONE]\n\n"]).encode(), "text/event-stream"


def _lead_text(model: PretendModel, name: str = "lead") -> str:
    """Every lead request so far, concatenated in arrival order."""
    asked: dict[str, str] = {}
    for who, request in model.asked:
        asked[who] = asked.get(who, "") + request
    return asked.get(name, "")


def _lead_request_count(model: PretendModel, name: str = "lead") -> int:
    return sum(1 for who, _ in model.asked if who == name)


def _wait_for_new_lead(
    model: PretendModel, before: int, deadline: float, name: str = "lead"
) -> None:
    while time.monotonic() < deadline and _lead_request_count(model, name) <= before:
        time.sleep(0.2)


def _wait_for_pi_idle(harness: Any, session: str, deadline: float) -> None:
    while time.monotonic() < deadline:
        if harness.state(session) == "idle":
            return
        time.sleep(0.2)


def try_every_part_pi(setup: SetupInfo, image: str) -> tuple[list[str], list[str]]:
    """Start the container of a run and use a Pi setup. What is wrong, and what arrived.

    Pi has no serve API to ask, so the lead runs over Pi's RPC protocol and every
    part is proved from the pretend model's requests. Helpers are reached the way
    a run reaches them: the makers' subagent extension spawns one Pi process per
    helper, under the helper model its agent file names.
    """
    from harness import pretend_model as pretend_model_module
    from harness.adapters.challenge.bootstrap import BootstrapMixin
    from harness.adapters.challenge.serve import CONTAINER_WORKTREE
    from harness.adapters.docker_worker import DockerCell
    from harness.adapters.pi_client import PiClient
    from harness.adapters.pi_harness import (
        DockerPiTransport,
        PiHarness,
        PiRpcClient,
    )

    identity = uuid.uuid4().hex[:12]
    names = {helper.id: f"helper-{n}" for n, helper in enumerate(setup.helpers)}
    lines: list[str] = []
    arrived: list[str] = []

    class Cell(BootstrapMixin):
        variant = "a"
        model = "check/lead"
        reasoning_effort = session_id = max_output_tokens = model_base_url = None
        setup_reasoning_effort = setup.reasoning_effort
        serve_host_port = allocate_free_host_port()
        serve_container_port = 4096
        _helpers = 1 if setup.helpers else None
        _setup = SetupInUse(
            setup.name,
            setup_digest(setup),
            image,
            setup.upstream,
            reasoning_effort=setup.reasoning_effort,
        )

        def _progress(self, _message: str) -> None:
            pass

    with PretendModel() as model, tempfile.TemporaryDirectory() as folder:

        def card(name: str) -> ModelCard:
            return ModelCard(
                provider="check",
                provider_name="The check",
                base_url=model.base_url,
                key=None,
                model=name,
                context=200_000,
                output=8_000,
                price=Price(),
            )

        agents = {agent: "check/lead" for agent in setup.others}
        agents |= {agent: f"check/{name}" for agent, name in names.items()}
        use_cards(card("lead"), [card(n) for n in names.values()], agents)
        cell = Cell()
        cell.task_dir = Path(folder)
        cell._base_urls = {"check": worker_model_base_url(identity, model.base_url)}
        cell._routes = (ModelRoute(EGRESS_MODEL_PORT, model_upstream(model.base_url)),)
        worktree = Path(folder) / "cell" / "worktree"
        worktree.mkdir(parents=True)
        (worktree / "package.json").write_text('{"name":"game","type":"module"}\n')
        cell._init_worktree_git(worktree=worktree)
        config = cell._build_cell_config(
            worktree=worktree,
            container_name=f"bench-check-{identity}",
            egress_host=egress_container_name(identity),
            opendyno_run=identity,
        )
        # Pi models.json: one "check" provider, cards lead + each helper.
        provider_models = [("lead", 200_000, 8_000, True)] + [
            (name, 200_000, 8_000, True) for name in names.values()
        ]
        models_config = pi_models_config(
            {
                "check": {
                    "base_url": worker_model_base_url(identity, model.base_url),
                    "models": provider_models,
                }
            }
        )
        original_answer = pretend_model_module._answer
        armed = {"handoff": False}

        def answer(name: str, *, streamed: bool):
            # PretendModel always says "Ready."; Pi only spawns a helper after a
            # model tool call, so the one hand-off answer calls the subagent tool.
            if armed["handoff"] and name == "lead":
                armed["handoff"] = False
                return _subagent_answer(name, list(names), streamed=streamed)
            return original_answer(name, streamed=streamed)

        pretend_model_module._answer = answer
        try:
            with DockerCell(config) as box:
                agent_dir = "/home/worker/.pi/agent"
                extensions = _pi_agent_bootstrap(
                    box,
                    agent_dir=agent_dir,
                    names=names,
                    models_json=json.dumps(models_config, indent=2) + "\n",
                )
                transport = DockerPiTransport(
                    box.exec_argv,
                    extension_paths=extensions,
                    model="check/lead",
                )
                client = PiRpcClient(transport, window=200_000)
                harness = PiHarness(client, version="1.12.0")
                try:
                    client.start()
                    session = harness.open("check")
                    # The model request cannot see a codemode server's tool
                    # count; Pi's own `pi mcp list --json` in the cell can, and
                    # the shared fault text names a connected server that
                    # offers nothing.
                    servers = _pi_mcp_servers(setup)
                    mcp_wrong: list[str] = []
                    if servers:
                        try:
                            PiClient(client).wait_for_mcp(
                                location_directory=CONTAINER_WORKTREE,
                                timeout_s=_PARTS_S,
                            )
                        except ServeClientError as exc:
                            mcp_wrong.append(str(exc))
                            lines.append(str(exc))
                    harness.send(session, "Say ready.")
                    until = time.monotonic() + _PARTS_S
                    while time.monotonic() < until and "lead" not in {
                        m for m, _ in model.asked
                    }:
                        time.sleep(0.2)
                    time.sleep(0.5)
                    # ── prove each part from the pretend model's requests ──
                    lead = _lead_text(model)
                    if "lead" not in {m for m, _ in model.asked}:
                        lines.append("the lead never reached its model")
                    rule = _rule(setup)
                    if rule:
                        if json.dumps(rule, ensure_ascii=False)[1:-1] in lead:
                            arrived.append("the rules in AGENTS.md")
                        else:
                            lines.append(
                                "the rule in AGENTS.md never reaches the model"
                            )
                    for skill in sorted(_skills(setup)):
                        if skill in lead:
                            arrived.append(f"skill `{skill}`")
                        else:
                            lines.append(f"the skill `{skill}` never reaches the model")
                    extension_errors = _pi_extension_load_errors(transport.stderr_text)
                    extension_container_paths = {
                        name: f"{agent_dir}/{path.relative_to(setup.folder).as_posix()}"
                        for name, path in _pi_extension_files(setup)
                    }
                    for ext_name, ext_tools in _pi_extensions(setup).items():
                        if ext_tools:
                            if any(tool in lead for tool in ext_tools):
                                arrived.append(f"extension `{ext_name}`")
                            else:
                                lines.append(
                                    f"the extension `{ext_name}` never reaches the model"
                                )
                            continue
                        container_path = extension_container_paths.get(ext_name, "")
                        relative = container_path.removeprefix(f"{agent_dir}/")
                        failure = next(
                            (
                                reason
                                for failed_path, reason in extension_errors.items()
                                if failed_path == container_path
                                or failed_path == relative
                                or (relative and failed_path.endswith("/" + relative))
                            ),
                            None,
                        )
                        if failure is not None:
                            lines.append(
                                f"the extension `{ext_name}` doesn't load: {failure}"
                            )
                        elif extension_errors:
                            lines.append(
                                f"the extension `{ext_name}` didn't load: Pi "
                                "failed to start with another extension"
                            )
                        else:
                            arrived.append(f"extension `{ext_name}`")
                    # Helpers: prompt the lead to hand off to each, then look
                    # for each helper's own model request under its own name.
                    if names and "lead" in {m for m, _ in model.asked}:
                        armed["handoff"] = True
                        harness.send(
                            session,
                            "Hand off a short note to the agents named "
                            + ", ".join(names)
                            + " and then stop.",
                        )
                        until = time.monotonic() + _PARTS_S
                        while time.monotonic() < until and not set(names.values()) <= {
                            m for m, _ in model.asked
                        }:
                            time.sleep(0.2)
                        time.sleep(0.5)
                    for helper, name in names.items():
                        if name in {m for m, _ in model.asked}:
                            arrived.append(f"helper `{helper}`")
                        else:
                            lines.append(f"helper `{helper}` never reached its model")
                    # MCP servers: the model request either declares the
                    # server's tools (direct exposure) or lists its namespace
                    # as connected in the codemode section. A server the
                    # `pi mcp list --json` probe already faulted is skipped:
                    # its fault line stands instead of a count-less arrival.
                    mcp_faulted = set(
                        re.findall(r"its tool `([^`]+)`", " ".join(mcp_wrong))
                    )
                    pending_servers = {
                        server: about
                        for server, about in servers.items()
                        if server not in mcp_faulted
                    }
                    if pending_servers:
                        deadline = time.monotonic() + _PARTS_S
                        while time.monotonic() < deadline:
                            lead = _lead_text(model)
                            if all(
                                _mcp_arrival(lead, server, about)[0] is not None
                                for server, about in pending_servers.items()
                            ):
                                break
                            # Pi refreshes the system prompt at each prompt
                            # start, so ask again until the server connects.
                            _wait_for_pi_idle(harness, session, deadline)
                            before = _lead_request_count(model)
                            harness.send(session, "Say ready.")
                            _wait_for_new_lead(model, before, deadline)
                            time.sleep(0.3)
                        lead = _lead_text(model)
                        for server, about in pending_servers.items():
                            arrival, wrong = _mcp_arrival(lead, server, about)
                            if arrival is not None:
                                arrived.append(arrival)
                            elif wrong is not None:
                                lines.append(wrong)
                finally:
                    harness.close()
        finally:
            pretend_model_module._answer = original_answer
    return lines, arrived


def _hermes_mcp_arrivals(info: Any) -> list[str]:
    """What Hermes's ``session.info.mcp_servers`` says arrived (connected, with tools)."""
    if not isinstance(info, dict):
        return []
    servers = info.get("mcp_servers")
    if not isinstance(servers, list):
        return []
    arrived: list[str] = []
    for entry in servers:
        if not isinstance(entry, dict) or entry.get("disabled") is True:
            continue
        name = entry.get("name") or entry.get("id")
        if not isinstance(name, str) or not name:
            continue
        status = entry.get("status")
        if not isinstance(status, str) or not status:
            status = "connected" if entry.get("connected") is True else "failed"
        if status == "disabled":
            continue
        tools = entry.get("tools")
        if isinstance(tools, (list, dict)):
            offered = len(tools)
        else:
            offered = 0
            for key in ("tools", "tools_count", "tool_count"):
                value = entry.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    offered = value
                    break
        if status == "connected" and offered > 0:
            arrived.append(f"`{name}` with {offered} tools")
    return arrived


def try_every_part_hermes(setup: SetupInfo, image: str) -> tuple[list[str], list[str]]:
    """Start the container of a run and use a Hermes setup. What is wrong, and what arrived.

    Hermes has no HTTP serve: the cell stages its isolated ``HERMES_HOME`` from the
    setup image, then the lead runs over the gateway's stdio driver and every part
    is proved from the pretend model's requests and ``session.info.mcp_servers``.
    Helpers are reached the way a run reaches them: all delegation helpers run on
    ``HELPERS_MODEL``, handed to the cell config through the environment.
    """
    from harness import pretend_model as pretend_model_module
    from harness.adapters.challenge.bootstrap import BootstrapMixin
    from harness.adapters.docker_worker import DockerCell
    from harness.adapters.hermes_client import (
        DEFAULT_TOOLSETS,
        DockerHermesTransport,
        HermesRpcClient,
    )
    from harness.adapters.hermes_harness import (
        HermesHarness,
        enabled_plugin_toolsets,
        merge_hermes_config,
    )

    identity = uuid.uuid4().hex[:12]
    names = {helper.id: f"helper-{n}" for n, helper in enumerate(setup.helpers)}
    helper_models = {helper: name for helper, name in names.items()}
    lead_model = "lead"
    lines: list[str] = []
    arrived: list[str] = []

    class Cell(BootstrapMixin):
        variant = "a"
        # The runner names a model by its card key (``<provider>/<model>``);
        # the wire name is the card's bare ``model`` id (``lead``).
        model = f"check/{lead_model}"
        reasoning_effort = session_id = max_output_tokens = model_base_url = None
        setup_reasoning_effort = setup.reasoning_effort
        serve_host_port = allocate_free_host_port()
        serve_container_port = 4096
        _harness_name = "hermes"
        _helpers = 1 if setup.helpers else None
        _setup = SetupInUse(
            setup.name,
            setup_digest(setup),
            image,
            setup.upstream,
            reasoning_effort=setup.reasoning_effort,
        )

        def _progress(self, _message: str) -> None:
            pass

    with PretendModel() as model, tempfile.TemporaryDirectory() as folder:

        def card(name: str) -> ModelCard:
            return ModelCard(
                provider="check",
                provider_name="The check",
                base_url=model.base_url,
                key=None,
                model=name,
                context=200_000,
                output=8_000,
                price=Price(),
            )

        # ``use_cards`` names each agent's model by its card key
        # (``provider/model``); the cards' bare ``model`` ids are what Hermes
        # sends on the wire.
        agents = {agent: f"check/{lead_model}" for agent in setup.others}
        agents |= {agent: f"check/{name}" for agent, name in names.items()}
        use_cards(card("lead"), [card(n) for n in names.values()], agents)
        cell = Cell()
        cell.task_dir = Path(folder)
        cell._base_urls = {"check": worker_model_base_url(identity, model.base_url)}
        cell._routes = (ModelRoute(EGRESS_MODEL_PORT, model_upstream(model.base_url)),)
        worktree = Path(folder) / "cell" / "worktree"
        worktree.mkdir(parents=True)
        (worktree / "package.json").write_text('{"name":"game","type":"module"}\n')
        cell._init_worktree_git(worktree=worktree)

        helper_model = next(iter(helper_models.values()), lead_model)
        previous_helpers = os.environ.get("HELPERS_MODEL")
        os.environ["HELPERS_MODEL"] = helper_model
        try:
            config = cell._build_cell_config(
                worktree=worktree,
                container_name=f"bench-check-{identity}",
                egress_host=egress_container_name(identity),
                opendyno_run=identity,
            )
            with DockerCell(config) as box:
                box.start_serve()
                transport = DockerHermesTransport(box.exec_argv)
                try:
                    person_config = (setup.folder / "config.yaml").read_text(
                        encoding="utf-8", errors="replace"
                    )
                except OSError:
                    person_config = ""
                plugin_toolsets = enabled_plugin_toolsets(
                    merge_hermes_config(person_config, config.hermes_config_yaml)
                )
                rpc = HermesRpcClient(
                    transport,
                    window=200_000,
                    # Hermes strips every plugin toolset not named in this
                    # explicit allowlist; the setup's enabled plugins ride on
                    # the proven default set.
                    toolsets=DEFAULT_TOOLSETS + plugin_toolsets,
                )
                harness = HermesHarness(
                    rpc,
                    version=setup.version,
                    model=lead_model,
                    helpers_model=helper_model,
                    context_length=200_000,
                )
                original_answer = pretend_model_module._answer
                armed = {"handoff": False}

                def answer(name: str, *, streamed: bool):
                    # Hermes's delegate_task is the one hand-off: a tool call makes
                    # the lead spawn a helper on HELPERS_MODEL.
                    if armed["handoff"] and name == lead_model:
                        armed["handoff"] = False
                        return _delegate_answer(
                            name, max(1, len(helper_models)), streamed=streamed
                        )
                    return original_answer(name, streamed=streamed)

                pretend_model_module._answer = answer
                try:
                    session = harness.open("check")
                    client = harness.client()
                    try:
                        client.wait_for_mcp(
                            location_directory="/work", timeout_s=_PARTS_S
                        )
                    except ServeClientError as exc:
                        lines.append(str(exc))
                    try:
                        info = rpc.request("session.info", session_id=session)
                    except Exception:  # noqa: BLE001 - arrivals are best-effort detail
                        info = {}
                    arrived += _hermes_mcp_arrivals(info)

                    harness.send(session, "Say ready.")
                    until = time.monotonic() + _PARTS_S
                    while time.monotonic() < until and lead_model not in {
                        m for m, _ in model.asked
                    }:
                        time.sleep(0.2)
                    time.sleep(0.5)

                    lead = _lead_text(model, lead_model)
                    if lead_model not in {m for m, _ in model.asked}:
                        lines.append("the lead never reached its model")
                    rule = _soul_rule(setup)
                    if rule:
                        if json.dumps(rule, ensure_ascii=False)[1:-1] in lead:
                            arrived.append("the rules in SOUL.md")
                        else:
                            lines.append("the rule in SOUL.md never reaches the model")
                    learned = _hermes_learned_skills(setup)
                    for skill in sorted(_skills(setup, skip=learned)):
                        if skill in lead:
                            arrived.append(f"skill `{skill}`")
                        else:
                            lines.append(f"the skill `{skill}` never reaches the model")
                    tool_names = _hermes_tool_names(lead)
                    for plugin, expected in _hermes_plugins(setup).items():
                        if (
                            tool_names.intersection(expected)
                            or plugin in tool_names
                            or plugin in lead
                            or any(tool in lead for tool in expected)
                        ):
                            arrived.append(f"plugin `{plugin}`")
                        else:
                            lines.append(
                                f"the plugin `{plugin}` never reaches the model"
                            )
                    # Helpers: prompt the lead to hand off once through Hermes's
                    # delegate_task, then look for a request under HELPERS_MODEL.
                    if helper_models and lead_model in {m for m, _ in model.asked}:
                        armed["handoff"] = True
                        harness.send(
                            session,
                            "Hand off a short note to a helper with delegate_task "
                            "and then stop.",
                        )
                        until = time.monotonic() + _PARTS_S
                        wanted_helpers = set(helper_models.values())
                        while time.monotonic() < until and not wanted_helpers <= {
                            m for m, _ in model.asked
                        }:
                            time.sleep(0.2)
                        time.sleep(0.5)
                    asked_models = {m for m, _ in model.asked}
                    for helper, model_name in helper_models.items():
                        if model_name in asked_models:
                            arrived.append(f"helper `{helper}`")
                        else:
                            lines.append(f"helper `{helper}` never reached its model")
                finally:
                    pretend_model_module._answer = original_answer
                    try:
                        harness.close()
                    except Exception:  # noqa: BLE001, S110 - closing must not hide the result
                        pass
        finally:
            if previous_helpers is None:
                os.environ.pop("HELPERS_MODEL", None)
            else:
                os.environ["HELPERS_MODEL"] = previous_helpers
    return lines, arrived


#: Each harness that can try every part of a setup in its container.
_PART_RUNNERS: dict[str, Callable[[SetupInfo, str], tuple[list[str], list[str]]]] = {
    "opencode": try_every_part,
    "pi": try_every_part_pi,
    "hermes": try_every_part_hermes,
}


def _nobody_there(setup: SetupInfo, box: Any) -> list[str]:
    """Addresses of the person's own computer that nothing in the container answers at.

    A setup may start a server of its own in there. Then the address is right.
    """
    lines = []
    for address, where in _local_addresses(setup).items():
        host, port = _LOCAL_ADDRESS.fullmatch(address).groups()  # type: ignore[union-attr]
        port = port or ("443" if address.startswith("https") else "80")
        knock = (
            f'require("net").connect({port},"127.0.0.1")'
            '.on("connect",()=>process.exit(0)).on("error",()=>process.exit(1))'
        )
        answers = host != "host.docker.internal" and (
            subprocess.run(
                box.exec_argv(["node", "-e", knock]), capture_output=True, check=False
            ).returncode
            == 0
        )
        if not answers:
            lines.append(
                f"{where} needs a program on your own computer: {address}. Name it in "
                f"{ENV_FILE_NAME} as {TOOLS_UPSTREAM_ENV}= and use the variable "
                f"{TOOLS_UPSTREAM_ENV} here"
            )
    return lines


# ── the check, and what is kept of it ────────────────────────────────────────


def run_check(
    repo_root: Path,
    name: str,
    *,
    also_wrong: Iterable[str] = (),
    progress: Callable[[str], None] = lambda _step: None,
) -> CheckResult:
    """Check a setup and keep the result.

    ``also_wrong`` is what the control plane already knows: a model nobody offers, a key
    that isn't set. Nothing is started while the files alone show something wrong.
    """
    state: str | None = None
    lines: list[str] = []
    notes: list[str] = []
    arrived: list[str] = []
    try:
        setup = resolve_setup(repo_root, name)
        progress("looking at the files")
        state = state_of(setup)
        lines, notes = look(setup)
        lines += also_wrong
        runner = _PART_RUNNERS.get(setup.harness)
        if not lines and runner is not None:
            progress("building its container")
            image = ensure_setup_image(setup)
            progress("trying every part")
            lines, arrived = runner(setup, image)
        elif not lines:
            lines = [f"a run can't use {setup.harness} yet"]
    except SetupError as exc:
        lines.append(str(exc))
    except Exception as exc:  # noqa: BLE001 - not tried is not ready
        lines.append(f"the check itself stopped: {type(exc).__name__}: {exc}")
    result = CheckResult(
        name=name,
        state=state,
        ready=not lines,
        when=datetime.now(UTC).isoformat(timespec="seconds"),
        lines=lines,
        notes=notes,
        arrived=arrived,
    )
    path = Path(repo_root) / RESULTS_DIR / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(result), indent=2) + "\n", encoding="utf-8")
    return result


def last_check(repo_root: Path, name: str) -> dict[str, Any] | None:
    try:
        path = Path(repo_root) / RESULTS_DIR / f"{name}.json"
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def about(repo_root: Path, name: str) -> dict[str, Any]:
    """A setup as board and start need it: what is in it, or why it can't be read; the
    last check, and whether that one still holds."""
    said: dict[str, Any] = {"name": name, "problem": None}
    state = None
    try:
        setup = resolve_setup(repo_root, name)
        said |= setup.describe()
        state = state_of(setup)
    except (SetupError, OSError) as exc:
        said["problem"] = str(exc)
    check = last_check(repo_root, name)
    if check is not None:
        check["holds"] = state is not None and check.get("state") == state
    return {**said, "state": state, "check": check}


__all__ = [
    "CheckResult",
    "about",
    "last_check",
    "look",
    "pi_models_config",
    "run_check",
    "state_of",
    "try_every_part",
    "try_every_part_hermes",
    "try_every_part_pi",
]
