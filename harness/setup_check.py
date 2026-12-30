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
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness.egress import (
    EGRESS_MODEL_PORT,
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
        *("config.yaml", "SOUL.md"),
        *("skills", "plugins", "memories", "hooks", "skins"),
    },
}
#: Nobody expects these to do anything.
_BESIDE_THE_POINT = re.compile(
    r"\..*|(README|LICEN[CS]E|CHANGELOG)\b.*|.*(\.lock|\.lockb|-lock\.yaml)", re.I
)

_KEY = re.compile(
    r"\b(?:sk|pk|ghp|gho|xox[bp]|AIza|tvly|hf)[-_][A-Za-z0-9_\-]{16,}"
    r"|(?:api_?key|token|secret|password)[\"']?\s*[:=]\s*[\"']"
    r"(?!\{env:|\$)[A-Za-z0-9_\-]{20,}[\"']",
    re.IGNORECASE,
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
    for rel, path in setup_files(setup.folder):
        if path.stat().st_size < 400_000 and not rel.endswith("package-lock.json"):
            yield rel, path.read_text(encoding="utf-8", errors="replace")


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
            if _KEY.search(line):
                lines.append(
                    f"there is a key in {where}; it belongs in {ENV_FILE_NAME}"
                )
            if own := _OWN_PATH.search(line):
                lines.append(f"{where} points at your own computer: {own[0][:80]}")

    reads = _READS[setup.harness]
    top = {rel.split("/", 1)[0] for rel, _ in setup_files(setup.folder)}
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
        if key in of_helpers or key == TOOLS_UPSTREAM_ENV:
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
    return lines, notes


# ── trying every part ────────────────────────────────────────────────────────


def _rule(setup: SetupInfo) -> str:
    """The longest line of ``AGENTS.md``: if that one reaches the model, all do."""
    path = setup.folder / "AGENTS.md"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    return max((line.strip() for line in text.splitlines()), key=len, default="")


def _skills(setup: SetupInfo) -> set[str]:
    """The setup's skills, by the names they give themselves: a folder with a SKILL.md,
    or a file of its own."""
    names = set()
    for rel, path in setup_files(setup.folder):
        parts = rel.split("/")
        if parts[0] not in ("skill", "skills") or path.suffix != ".md":
            continue
        if parts[-1] == "SKILL.md" and len(parts) > 2:
            text = path.read_text(encoding="utf-8", errors="replace")
            said = re.search(r"^name:\s*(\S+)\s*$", text, re.M)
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


def _hint(setup: SetupInfo, line: str) -> str:
    """A tool that is fetched from the internet when it starts can't start in a run."""
    settings: dict[str, Any] = {}
    for name in ("opencode.json", "opencode.jsonc"):
        settings.update(read_settings(setup.folder / name))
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
        serve_host_port = allocate_free_host_port()
        serve_container_port = 4096
        _helpers = 1 if setup.helpers else None
        _setup = SetupInUse(setup.name, setup_digest(setup), image, setup.upstream)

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
            arrived += [f"plugin `{name}`" for name in _plugins_loaded(log())]
            lines += _parts_not_loaded(log())
            lines += _nobody_there(setup, box)
    return lines, arrived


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
        if not lines and setup.harness == "opencode":
            progress("building its container")
            image = ensure_setup_image(setup)
            progress("trying every part")
            lines, arrived = try_every_part(setup, image)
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
        when=datetime.now(timezone.utc).isoformat(timespec="seconds"),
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
    "run_check",
    "state_of",
    "try_every_part",
]
