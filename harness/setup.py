"""One setup folder, read: ``setups/<name>/`` (docs/setups.md).

    setups/<name>/
      <harness>-<version>/   the person's tools, laid out as that harness expects them
      install.sh             the programs they need
      .env                   a model for each helper; a key OpenDyno's own .env lacks;
                             the one server outside the container (UPSTREAM)

This is the only reader. The control plane asks for the same answer through
``scripts/check_setup.py --describe``, so board, command line and run never disagree
about what is in the folder. Nothing in it is ever changed.

Of ``.env`` only the model lines and the names of the keys are ever shown or stored.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.dotenv import read_dotenv
from harness.egress import (
    TOOLS_UPSTREAM_ENV,
    TOOLS_UPSTREAM_HEADER_ENV,
    TOOLS_UPSTREAM_KEY_ENV,
    public_address,
)
from harness.harness_versions import VERSIONS

SETUPS_DIR = "setups"
#: The setups that ship with OpenDyno, to copy from. Not a setup itself.
EXAMPLES_DIR = "examples"
ENV_FILE_NAME = ".env"
INSTALL_FILE_NAME = "install.sh"

#: ``opencode-2.7.0``: a harness and its version. Any other folder beside it is the
#: person's own and none of our business.
HARNESS_FOLDER = re.compile(r"([a-z]+)-(\d+(?:\.\d+)+)")

#: opencode's own agents that lead or do side jobs: a setup may configure them, and
#: none of them is a helper.
_OPENCODE_NO_HELPERS = frozenset({"build", "plan", "title", "summary", "compaction"})
#: Hermes gives all its helpers one model.
_HERMES_HELPERS = "helpers"

_KEY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:KEY|TOKEN)", re.IGNORECASE)


class SetupError(ValueError):
    """A setup that can't be used; the message says why, in words for its author."""


@dataclass(frozen=True)
class Helper:
    """A helper of the setup: what its harness calls it, and its line in ``.env``."""

    id: str
    key: str
    #: The model its own file names. It doesn't count, the line does; the check says so.
    named: str | None = None


def model_line(helper_id: str) -> str:
    """``impl/code-writer`` -> ``IMPL_CODE_WRITER_MODEL``."""
    return re.sub(r"[^A-Z0-9]", "_", helper_id.upper()) + "_MODEL"


@dataclass(frozen=True)
class SetupInfo:
    name: str
    dir: Path
    folder: Path
    harness: str
    version: str
    install_sh: Path
    #: Who gets work from the lead, each with a model line of its own.
    helpers: tuple[Helper, ...]
    #: Agents that lead, or do side jobs: they run on the lead's model.
    others: tuple[str, ...]
    env: Mapping[str, str] = field(repr=False)

    @property
    def models(self) -> dict[str, str]:
        """``{helper id: provider/model}`` for the helpers with a line in ``.env``."""
        return {h.id: self.env[h.key] for h in self.helpers if self.env.get(h.key)}

    @property
    def upstream(self) -> str | None:
        """The server outside the container the tools need, as the person wrote it."""
        return self.env.get(TOOLS_UPSTREAM_ENV) or None

    @property
    def upstream_key(self) -> str | None:
        """The key the sidecar sends with the tools' calls, kept host-side."""
        return self.env.get(TOOLS_UPSTREAM_KEY_ENV) or None

    @property
    def upstream_header(self) -> str | None:
        """The auth header form for the tools' calls (a template with ``{key}``)."""
        return self.env.get(TOOLS_UPSTREAM_HEADER_ENV) or None

    @property
    def reasoning_effort(self) -> str | None:
        """The thinking/reasoning level the setup's own files set, raw (unchecked)."""
        reader = _REASONING_EFFORT_READERS.get(self.harness)
        return reader(self.folder) if reader else None

    def describe(self) -> dict[str, Any]:
        """What may be shown and stored: no value of ``.env`` but the model lines."""
        models = self.models
        return {
            "name": self.name,
            "harness": self.harness,
            "version": self.version,
            "helpers": [
                {"id": h.id, "key": h.key, "model": models.get(h.id)}
                for h in self.helpers
            ],
            "others": list(self.others),
            "keys": sorted(
                k for k, v in self.env.items() if v and _KEY_NAME.fullmatch(k)
            ),
            "outside_server": self.upstream is not None,
        }


def read_settings(path: Path) -> dict[str, Any]:
    """A harness's JSON settings, comments and trailing commas allowed; {} if none."""
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    # Strings are matched first, so nothing inside one is taken for a comment.
    text = re.sub(
        r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/',
        lambda m: m[1] or "",
        text,
        flags=re.DOTALL,
    )
    text = re.sub(
        r'("(?:\\.|[^"\\])*")|,(\s*[}\]])',
        lambda m: m[1] or m[2],
        text,
        flags=re.DOTALL,
    )
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SetupError(f"{path.name} can't be read: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _str_or_none(value: Any) -> str | None:
    """A non-empty string, stripped; None for anything else."""
    if isinstance(value, str):
        value = value.strip()
        if value:
            return value
    return None


def _str_at(data: Any, *keys: str) -> str | None:
    """The non-empty string at the nested ``keys`` of ``data``, if any."""
    for key in keys:
        if not isinstance(data, Mapping):
            return None
        data = data.get(key)
    return _str_or_none(data)


def _opencode_reasoning_effort(data: Mapping[str, Any]) -> str | None:
    """The reasoning level in one opencode settings dict: top-level, model, or provider."""
    found = _str_or_none(data.get("reasoningEffort")) or _str_or_none(
        data.get("reasoning_effort")
    )
    if found:
        return found
    found = _str_at(data.get("model"), "settings", "reasoningEffort")
    if found:
        return found
    providers = data.get("providers")
    for provider in providers.values() if isinstance(providers, Mapping) else ():
        models = provider.get("models") if isinstance(provider, Mapping) else None
        for model in models.values() if isinstance(models, Mapping) else ():
            if not isinstance(model, Mapping):
                continue
            found = _str_at(model.get("settings"), "reasoningEffort") or _str_at(
                model.get("capabilities"), "reasoning", "default", "value"
            )
            if found:
                return found
    return None


def _hermes_reasoning_effort(path: Path) -> str | None:
    """The ``agent.reasoning_effort`` scalar of a Hermes config.yaml, raw."""
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    agent_indent: int | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        indent = len(raw) - len(raw.lstrip())
        if agent_indent is None:
            if line == "agent:":
                agent_indent = indent
            continue
        if indent <= agent_indent:
            agent_indent = None
            if line == "agent:":
                agent_indent = indent
            continue
        if line.startswith("reasoning_effort:"):
            value = line.split(":", 1)[1].strip().strip("'\"")
            return _str_or_none(value)
    return None


def _opencode_setup_reasoning_effort(folder: Path) -> str | None:
    """The reasoning level in opencode.json or opencode.jsonc, if either names one."""
    for name in ("opencode.json", "opencode.jsonc"):
        effort = _opencode_reasoning_effort(read_settings(folder / name))
        if effort:
            return effort
    return None


def _pi_setup_reasoning_effort(folder: Path) -> str | None:
    """The ``defaultThinkingLevel`` of a Pi settings.json, raw."""
    data = read_settings(folder / "settings.json")
    return _str_or_none(data.get("defaultThinkingLevel"))


def _hermes_setup_reasoning_effort(folder: Path) -> str | None:
    """The ``agent.reasoning_effort`` scalar of a Hermes config.yaml, raw."""
    return _hermes_reasoning_effort(folder / "config.yaml")


#: Each harness reads its reasoning effort from its own files.
_REASONING_EFFORT_READERS: dict[str, Callable[[Path], str | None]] = {
    "opencode": _opencode_setup_reasoning_effort,
    "pi": _pi_setup_reasoning_effort,
    "hermes": _hermes_setup_reasoning_effort,
}


def _front_matter(path: Path) -> dict[str, str]:
    """The plain ``name: value`` lines at the top of a markdown file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    head = re.match(r"\ufeff?---\s*\n(.*?)\n---", text, re.DOTALL)
    found = re.findall(r"^(\w+):[ \t]*(\S.*)$", head[1], re.M) if head else []
    return {k: v.strip().strip("'\"") for k, v in found}


def _opencode_agents(folder: Path) -> tuple[dict[str, str | None], list[str]]:
    """The setup's helpers, each with the model its own file names, and its other
    agents, by the names opencode gives them."""
    said: dict[str, Mapping[str, Any]] = {}
    for name in ("opencode.json", "opencode.jsonc"):
        settings = read_settings(folder / name)
        for key in ("agent", "agents"):
            agents = settings.get(key)
            for agent, about in (agents if isinstance(agents, dict) else {}).items():
                said[agent] = about if isinstance(about, dict) else {}
    for base in (folder / "agent", folder / "agents"):
        for path in sorted(base.rglob("*.md")) if base.is_dir() else ():
            if "node_modules" in path.parts or not path.is_file():
                continue
            agent = path.relative_to(base).with_suffix("").as_posix()
            said[agent] = {**said.get(agent, {}), **_front_matter(path)}
    helpers: dict[str, str | None] = {}
    others: list[str] = []
    for agent, about in sorted(said.items()):
        if str(about.get("disable", about.get("disabled", ""))).lower() == "true":
            continue
        if about.get("mode") == "primary" or agent in _OPENCODE_NO_HELPERS:
            others.append(agent)
        else:
            named = about.get("model")
            helpers[agent] = named if isinstance(named, str) else None
    return helpers, others


def _pi_agents(folder: Path) -> tuple[dict[str, str | None], list[str]]:
    """The setup's helpers from the Pi agents' frontmatter, and no other agents."""
    files = sorted((folder / "agents").glob("*.md"))
    return {p.stem: _front_matter(p).get("model") for p in files}, []


def _hermes_agents(folder: Path) -> tuple[dict[str, str | None], list[str]]:
    """Hermes gives all its helpers one model, from its line in ``.env``."""
    return {_HERMES_HELPERS: None}, []


#: Each harness reads its helpers and other agents from its own files.
_AGENT_READERS: dict[str, Callable[[Path], tuple[dict[str, str | None], list[str]]]] = {
    "opencode": _opencode_agents,
    "pi": _pi_agents,
    "hermes": _hermes_agents,
}


def _agents(folder: Path, harness: str) -> tuple[dict[str, str | None], list[str]]:
    reader = _AGENT_READERS.get(harness)
    return reader(folder) if reader else ({}, [])


def harness_folders(setup_dir: Path) -> list[Path]:
    """Every folder in the setup that is named after a harness and its version."""
    return sorted(
        p
        for p in setup_dir.iterdir()
        if p.is_dir() and HARNESS_FOLDER.fullmatch(p.name)
    )


def resolve_setup(repo_root: Path, name: str) -> SetupInfo:
    """``<repo_root>/setups/<name>/``, or :class:`SetupError` saying what is missing."""
    if not name or name != Path(name).name or name.startswith("."):
        raise SetupError(
            f"{name!r} is no setup: name one folder in {SETUPS_DIR}/, like my-loop"
        )
    setup_dir = Path(repo_root) / SETUPS_DIR / name
    if not setup_dir.is_dir() or name == EXAMPLES_DIR:
        raise SetupError(f"there is no setup {name}: {SETUPS_DIR}/{name} is missing")
    folders = harness_folders(setup_dir)
    if len(folders) != 1:
        raise SetupError(
            "it needs one folder named after its harness and version, like "
            f"opencode-2.7.0; there are {len(folders)}"
        )
    [folder] = folders
    harness, version = HARNESS_FOLDER.fullmatch(folder.name).groups()  # type: ignore[union-attr]
    if f"{harness} {version}" not in VERSIONS:
        validated = ", ".join(VERSIONS)
        raise SetupError(
            f"it is made for {harness} {version}, which OpenDyno hasn't validated; "
            f"validated are {validated}"
        )
    install_sh = setup_dir / INSTALL_FILE_NAME
    if not install_sh.is_file():
        raise SetupError(
            f"{INSTALL_FILE_NAME} is missing. It can be empty if the tools need no programs"
        )
    helpers, others = _agents(folder, harness)
    return SetupInfo(
        name=name,
        dir=setup_dir,
        folder=folder,
        harness=harness,
        version=version,
        install_sh=install_sh,
        helpers=tuple(Helper(h, model_line(h), named) for h, named in helpers.items()),
        others=tuple(others),
        env=read_dotenv(setup_dir / ENV_FILE_NAME, env={}),
    )


def list_setups(repo_root: Path) -> list[str]:
    """The names of the setups that are there, whether they can be used or not."""
    base = Path(repo_root) / SETUPS_DIR
    if not base.is_dir():
        return []
    return sorted(
        p.name
        for p in base.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name != EXAMPLES_DIR
    )


@dataclass(frozen=True)
class SetupInUse:
    """A setup as one run works with it."""

    name: str
    digest: str
    image: str
    #: The server outside the container its tools need, as the person wrote it.
    upstream: str | None = None
    #: The tools upstream's key and auth-header form (``{key}`` placeholder).
    #: Host/sidecar only — never in the fingerprint or the worker container.
    upstream_key: str | None = field(default=None, repr=False)
    upstream_header: str | None = field(default=None, repr=False)
    #: The thinking/reasoning level the setup's own files set, raw (unchecked).
    reasoning_effort: str | None = None

    def identity(
        self, *, agents: Mapping[str, str], cards: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """What the run's fingerprint says about it: the files, and who runs on what.

        Not its name: the same tools in a folder of another name are the same tools.
        Not the tools' key or header template either: only the server's public
        address enters, never a secret or the auth form.
        """
        return {
            "digest": self.digest,
            "server": self.upstream and public_address(self.upstream),
            "agents": dict(sorted(agents.items())),
            "cards": sorted(cards, key=lambda c: (c["model"], c["address"])),
        }


def what_changed(
    then: Mapping[str, Any] | None,
    now: Mapping[str, Any] | None,
    *,
    then_name: str | None = None,
    now_name: str | None = None,
) -> str | None:
    """Why a run can't go on from a save made with ``then``, or None if it can."""
    if then == now:
        return None
    if not then or not now:
        made = f"with the setup {then_name}" if then else "without a setup"
        return f"the save was made {made}"
    if then["digest"] != now["digest"]:
        if then_name != now_name:
            return f"the save was made with the setup {then_name}, not with {now_name}"
        return (
            f"the setup {now_name} has changed since: its folder or {INSTALL_FILE_NAME}"
        )
    if then["server"] != now["server"]:
        return f"the server of {TOOLS_UPSTREAM_ENV}= is another one since"
    other = sorted(
        agent
        for agent in {*then["agents"], *now["agents"]}
        if then["agents"].get(agent) != now["agents"].get(agent)
    )
    if other:
        return "another model since then for " + ", ".join(other)
    return "the address, size or price of a model has changed since"
