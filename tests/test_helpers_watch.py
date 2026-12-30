"""The helper watch (harness/helpers_watch.py): every helper of a turn is known while the
turn goes on, to the wait and to the run's live stream."""

from __future__ import annotations

import functools
import json
import time
from pathlib import Path
from typing import Any

import harness.adapters.challenge.serve as serve_mod
from harness.helpers_watch import HelperWatch
from harness.live_stream import LiveStream
from harness.serve_client import ServeClient
from tests._serve_drive_fakes import _FakeCell, _FakeServeClient, _make_runner, _metrics
from tests.test_family_wait import _FakeDeltas, _FamilyClient, _until

LEAD = "ses_lead"


class _Crew:
    """Who works, set by the test; and what the watch told, one entry a time."""

    def __init__(self) -> None:
        self.at_work: list[str] = []
        self.lead_waits = False
        self.told: list[tuple[str, ...]] = []
        self.broken = False

    def look(self) -> tuple[list[str], bool]:
        if self.broken:
            raise OSError("not now")
        return list(self.at_work), self.lead_waits

    def tell(self, _over) -> None:
        self.told.append(tuple(self.at_work))

    def watch(self, **over: Any) -> HelperWatch:
        settings = {"look_s": 0.005, "tell_s": 60.0, **over}
        return HelperWatch(self.look, self.tell, **settings).start()


def test_it_tells_when_one_starts_and_when_one_ends_and_is_quiet_between() -> None:
    crew = _Crew()
    watch = crew.watch()
    try:
        time.sleep(0.05)
        assert crew.told == [], "nobody helps: nothing to tell"
        crew.at_work = ["a"]
        assert _until(lambda: watch.working() == ("a",))
        crew.at_work = ["b", "a"]
        assert _until(lambda: watch.working() == ("a", "b"))
        time.sleep(0.05)
        crew.at_work = []
        assert _until(lambda: len(crew.told) == 3)
        time.sleep(0.05)
        assert crew.told == [("a",), ("b", "a"), ()]
    finally:
        watch.stop()


def test_it_tells_when_the_lead_begins_to_wait_for_them() -> None:
    crew = _Crew()
    crew.at_work = ["a"]
    watch = crew.watch()
    try:
        assert _until(lambda: len(crew.told) == 1)
        crew.lead_waits = True
        assert _until(lambda: len(crew.told) == 2)
        time.sleep(0.05)
        assert len(crew.told) == 2
    finally:
        watch.stop()


def test_while_one_works_it_tells_again_every_so_often() -> None:
    crew = _Crew()
    crew.at_work = ["a"]
    watch = crew.watch(tell_s=0.02)
    try:
        assert _until(lambda: len(crew.told) >= 4)
    finally:
        watch.stop()


def test_a_failed_look_is_taken_again_and_a_failed_line_ends_nothing() -> None:
    crew = _Crew()
    crew.at_work, crew.broken = ["a"], True

    def tell(_over) -> None:
        crew.told.append(tuple(crew.at_work))
        raise OSError("the disk is full")

    watch = HelperWatch(crew.look, tell, look_s=0.005, tell_s=60).start()
    try:
        time.sleep(0.04)
        assert crew.told == []
        crew.broken = False
        assert _until(lambda: crew.told == [("a",)])
        crew.at_work = []
        assert _until(lambda: crew.told == [("a",), ()])
    finally:
        watch.stop()


def test_nothing_is_said_after_the_end() -> None:
    """The turn's own last lines are the truth; one from the watch behind them would
    bring a helper back to work that has ended."""
    said: list[str] = []
    crew = _Crew()
    crew.at_work = ["a"]

    def tell(over) -> None:
        said.append("reading")
        time.sleep(0.1)
        if not over():
            said.append("a late line")

    watch = HelperWatch(crew.look, tell, look_s=0.005, tell_s=0.0).start()
    assert _until(lambda: said == ["reading"])
    watch.stop()
    at_the_end = list(said)
    time.sleep(0.05)
    assert at_the_end == said == ["reading"]


# ── the wait ─────────────────────────────────────────────────────────────────


class _Following(_FakeDeltas):
    def __init__(self) -> None:
        super().__init__()
        self.followed: list[str] = []

    def follow(self, session_id: str) -> None:
        self.followed.append(session_id)


def test_a_helper_that_starts_in_the_middle_of_a_wait_keeps_the_family_alive() -> None:
    """Everybody else is quiet, and only the one that came later gets on: before, ten
    minutes of that ended the turn as a hang."""

    def wait(find_helpers) -> tuple[tuple[bool, str], _FamilyClient]:
        client = _FamilyClient(helper_advances=True)
        client._deltas = _Following()
        client.session_busy = lambda _sid: True  # nobody known yet: the lead alone
        got = client.wait_idle_detailed(
            LEAD,
            timeout_s=0.25,
            stall_timeout_s=0.02,
            progress_interval_s=0.0,
            find_helpers=find_helpers,
        )
        return got, client

    assert wait(None)[0] == (False, "stalled")
    looks = iter([[], [], ["ses_h1"]])
    now: list[str] = []

    def find() -> list[str]:
        now[:] = next(looks, now)
        return now

    got, client = wait(find)
    assert got == (False, "timeout"), "it works, so the turn goes on"
    assert client.family_helper_ids == ["ses_h1"]
    assert client._deltas.followed == ["ses_h1"], "once, and its events count from then"


def test_one_that_has_ended_stays_in_the_family_and_is_not_read_again() -> None:
    client = _FamilyClient(helper_advances=False)
    read: list[str] = []
    client.session_progress_token = lambda sid: read.append(sid) or (1, 1)
    assert client.wait_idle_detailed(
        LEAD,
        helper_ids=["ses_old"],
        timeout_s=0.05,
        stall_timeout_s=60,
        progress_interval_s=0.0,
        find_helpers=lambda: ["ses_h1"],
    ) == (False, "timeout")
    assert set(read) == {LEAD, "ses_h1"}
    assert "ses_old" in client.family_helper_ids


# ── one moment, each transcript once ─────────────────────────────────────────


def test_questions_about_one_moment_read_each_transcript_once(monkeypatch) -> None:
    client = ServeClient("http://127.0.0.1:4096")
    read: list[str] = []

    def get_messages(session_id: str) -> list:
        read.append(session_id)
        return [{"type": "assistant", "finish": "stop", "content": []}]

    monkeypatch.setattr(client, "get_messages", get_messages)
    monkeypatch.setattr(ServeClient, "_jobs", lambda *_a, **_k: [])
    once = client.at_this_moment({"ses_done": [{"type": "user"}]})
    for sid in (LEAD, "ses_h1", LEAD, "ses_done"):
        once.metrics(sid)
        once.descendants(sid)
        once.get_messages(sid)
    assert read == [LEAD, "ses_h1"]
    client.at_this_moment().get_messages(LEAD)
    assert read == [LEAD, "ses_h1", LEAD], "the next moment looks again"


def test_who_works_now_comes_from_the_job_list(monkeypatch) -> None:
    jobs = [
        {"kind": "subagent", "status": "running", "childSessionID": "ses_h1"},
        {"kind": "subagent", "status": "completed", "childSessionID": "ses_h2"},
        {"kind": "shell", "status": "running", "id": "sh_1"},
        {"kind": "subagent", "status": "running"},
        "not a job",
    ]
    asked: list[bool] = []
    monkeypatch.setattr(
        ServeClient,
        "_jobs",
        lambda _self, _sid, *, descendants: asked.append(descendants) or jobs,
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.running_helpers(LEAD) == ["ses_h1"]
    assert asked == [True], "helpers of helpers too"


# ── the drive ────────────────────────────────────────────────────────────────


def _lines(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [row for row in rows if row["kind"] == "helper"]


def _child(finish: str | None, used: int) -> list[dict[str, Any]]:
    return [
        {
            "type": "assistant",
            "finish": finish,
            "content": [],
            "tokens": {"input": used, "output": 0},
        }
    ]


def test_the_live_stream_hears_of_a_helper_while_the_turn_goes_on(
    monkeypatch, tmp_path: Path
) -> None:
    quick = functools.partial(HelperWatch, look_s=0.005, tell_s=60.0)
    monkeypatch.setattr(serve_mod, "HelperWatch", quick)
    path = tmp_path / "live.jsonl"
    told_in_the_turn: list[list[str]] = []

    class Client(_FakeServeClient):
        def _jobs(self, _session_id: str, *, descendants: bool = False) -> list:
            return []

        def wait_idle_detailed(self, session_id: str, **kwargs: Any):
            assert kwargs["helper_ids"] == [], "nobody helps yet"
            self.messages_by_session["ses_h1"] = _child(None, 1_000)
            self.children_ids, self.busy_sessions = ["ses_h1"], {"ses_h1"}
            assert _until(lambda: path.exists() and len(_lines(path)) == 1)
            assert list(kwargs["find_helpers"]()) == ["ses_h1"]
            self.messages_by_session["ses_h1"] = _child("stop", 2_000)
            self.busy_sessions = set()
            assert _until(lambda: len(_lines(path)) == 2)
            told_in_the_turn.append([row["state"] for row in _lines(path)])
            return super().wait_idle_detailed(session_id, **kwargs)

    runner = _make_runner(tmp_path)
    runner._helpers = 3
    runner._live = LiveStream(path, run_id="run")
    client = Client()
    client.metrics_result = _metrics(1, 10, 5)
    client.permission_requests = list
    stats = runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id=LEAD,
        prompt="build it",
        run_label="cell",
        phase="initial-chunk-1",
    )
    assert stats.exit_code == 0
    assert told_in_the_turn == [["working", "finished"]]
    rows = _lines(path)
    assert [row["state"] for row in rows] == ["working", "finished", "finished"]
    assert [row["used"] for row in rows] == [1_000, 2_000, 2_000]


def test_with_helpers_off_nobody_is_looked_for(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(serve_mod, "HelperWatch", None)  # calling it would fail
    runner = _make_runner(tmp_path)
    runner._helpers = None
    assert serve_mod._watch_helpers(runner, _FakeServeClient(), LEAD) is None
