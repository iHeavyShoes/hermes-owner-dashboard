"""Offline tests for dashboard/plugin_api.py: synthetic fixtures only, subprocess fully faked (no hermes, no network)."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime as _dt, timedelta as _td, timezone as _tz
from pathlib import Path

import pytest

_TZ = _tz.utc
_LIFE_NOW = _dt(2026, 11, 8, 17, 0, tzinfo=_TZ).timestamp()

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PLUGIN_DIR = Path(__file__).resolve().parents[1]
FX = Path(__file__).resolve().parent / "fixtures"
KANBAN = json.loads((FX / "kanban.json").read_text(encoding="utf-8"))
P = "/api/plugins/owner-board"

LIFE_A = "tk-notes"      # due Nov 9, has notes
LIFE_B = "tk-nodue"      # no due date
LIFE_CLOSED = "tk-gone"  # not in the snapshot (completed tasks never are)
LIFE_IDS = ["tk-overdue", "tk-today", "tk-notes", "tk-milk", "tk-later", "tk-nodue"]
INS = "in-sample-subscription"


def _load_api():
    name = "_owner_board_api_under_test"
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


api = _load_api()


class FakeCLI:
    """Records every argv; answers kanban list/show/comment/archive/create from the fixture."""

    def __init__(self):
        self.calls = []
        self.fail = set()
        self.slow = {}  # verb -> seconds (simulates a slow `hermes kanban create`)

    def __call__(self, argv):
        assert isinstance(argv, list), "argv must be a list (no shell strings)"
        assert all(isinstance(a, str) for a in argv)
        self.calls.append(argv)

        def done(out="", rc=0, err=""):
            return subprocess.CompletedProcess(argv, rc, out, err)

        sub = argv[1:]
        assert argv[0] == "hermes"
        verb = sub[1]

        if verb in self.slow:
            time.sleep(self.slow[verb])
        if verb in self.fail:
            return done("", 1, "boom")
        if sub[:2] == ["kanban", "list"]:
            return done(json.dumps(KANBAN["list"], ensure_ascii=False))
        if sub[:2] == ["kanban", "show"]:
            return done(json.dumps(KANBAN["show"][sub[2]], ensure_ascii=False))
        if sub[:2] == ["kanban", "comment"]:
            return done(f"Comment added to {sub[2]}")
        if sub[:2] == ["kanban", "archive"]:
            return done(f"Archived {sub[2]}")
        if sub[:2] == ["kanban", "create"]:
            return done(json.dumps({"id": "t_eeee5555", "status": "ready"}))
        raise AssertionError(f"unexpected command {argv}")

    def writes(self):
        return [c for c in self.calls if c[2] in ("comment", "archive", "create", "complete")]


class DrainingClient(TestClient):
    """POSTs return at once (the CLI runs in the background); by default wait for the worker so
    assertions see the result. ``drain=False`` asserts the non-blocking path itself."""

    def post(self, *a, drain=True, **kw):
        r = super().post(*a, **kw)
        if drain:
            assert api.wait_idle(15)
        return r


@pytest.fixture
def env(tmp_path, monkeypatch):
    tasks = tmp_path / "snapshots" / "tasks.json"
    tasks.parent.mkdir()
    shutil.copyfile(FX / "snapshots" / "tasks.json", tasks)
    backlog = tmp_path / "BACKLOG.md"
    shutil.copyfile(FX / "BACKLOG.md", backlog)
    insights = tmp_path / "snapshots" / "insights.json"
    shutil.copyfile(FX / "snapshots" / "insights.json", insights)
    calendar = tmp_path / "snapshots" / "calendar.json"
    shutil.copyfile(FX / "snapshots" / "calendar.json", calendar)
    cli = FakeCLI()
    assert api.wait_idle(10), "worker left busy by a previous test"
    monkeypatch.setattr(api, "TASKS_PATH", tasks)
    # A running clock anchored at Nov 8 17:00 (UTC), so "today" / overdue / stale are deterministic.
    t0 = time.time()
    monkeypatch.setattr(api, "LOCAL_TZ", _TZ)
    monkeypatch.setattr(api, "now", lambda: _LIFE_NOW + (time.time() - t0))
    monkeypatch.setattr(api, "BACKLOG_PATH", backlog)
    monkeypatch.setattr(api, "INSIGHTS_PATH", insights)
    monkeypatch.setattr(api, "CALENDAR_PATH", calendar)
    monkeypatch.setattr(api, "run_cmd", cli)
    monkeypatch.setattr(api, "_hermes_argv", lambda: ["hermes"])
    monkeypatch.setattr(api, "state_path", lambda: tmp_path / "state" / "state.json")
    api.reset_cache()
    app = FastAPI()
    app.include_router(api.router, prefix=P)
    client = DrainingClient(app)
    tasks_before = tasks.read_bytes()
    insights_before = insights.read_bytes()
    e = dict(client=client, cli=cli, tasks=tasks, backlog=backlog, tmp=tmp_path, insights=insights,
             backlog_before=backlog.read_bytes())
    yield e
    assert api.wait_idle(15), "worker did not drain"
    # The hard boundary: the plugin never writes another agent's snapshot.
    if tasks.exists() and not tasks.with_suffix(".edited").exists():
        assert tasks.read_bytes() == tasks_before
    if insights.exists() and not insights.with_suffix(".edited").exists():
        assert insights.read_bytes() == insights_before
    assert backlog.read_bytes() == env_backlog_after(backlog)


def env_backlog_after(p):  # tests that edit the backlog themselves do it through this marker file
    marker = p.with_suffix(".expected")
    return marker.read_bytes() if marker.exists() else (FX / "BACKLOG.md").read_bytes()


def B(env, fresh=True):
    r = env["client"].get(f"{P}/board", params={"fresh": fresh})
    assert r.status_code == 200, r.text
    return r.json()


# ── reads ─────────────────────────────────────────────────────────────────────────────────────

def test_needs_you_only_cards_whose_marker_leads(env):
    items = {i["id"]: i for i in B(env)["needs_you"]["items"]}
    assert set(items) == {"t_aaaa1111", "t_cccc3333"}
    assert items["t_aaaa1111"]["summary"] == "approve the sample text for publishing (about 5 minutes)"  # latest wins
    assert items["t_cccc3333"]["summary"] == "sign in to the sample service on the phone"                 # block reason
    assert items["t_aaaa1111"]["notes"] == [{"at": 1794000030, "text": "I will check this evening"}]
    assert items["t_aaaa1111"]["updated_at"] == 1794000030
    assert items["t_aaaa1111"]["source"] == {"type": "card", "id": "t_aaaa1111"}


def test_reads_use_argv_lists(env):
    B(env)
    assert ["hermes", "kanban", "list", "--status", "blocked", "--json"] in env["cli"].calls
    assert ["hermes", "kanban", "show", "t_aaaa1111", "--json"] in env["cli"].calls
    assert env["cli"].writes() == []


def test_custom_marker_and_author(env, monkeypatch):
    monkeypatch.setattr(api, "MARK", "#mine")
    assert B(env)["needs_you"]["items"] == []


def test_life_reads_tasks_snapshot_by_due(env):
    b = B(env)
    life = b["life"]
    assert life["status"] == "ok" and life["generated_at"] == "2026-11-08T17:00:00+00:00"
    assert life["stale"] is False and life["truncated"] is False and life["error"] is None
    # by due (overdue first), same day by list then title, dateless last; duplicate / bad id / non-object gone
    assert [i["id"] for i in life["items"]] == LIFE_IDS
    by = {i["id"]: i for i in life["items"]}
    a = by[LIFE_A]
    assert a["title"] == "Sample: sign the sample form" and a["due"] == "2026-11-09" and a["list"] == "Sample main list"
    assert a["due_label"] == "Tomorrow" and a["summary"] == "Tomorrow · Sample main list" and a["has_detail"] is True
    assert by["tk-overdue"]["due_label"] == "Overdue · Nov 5" and by["tk-overdue"]["overdue"] is True
    assert by["tk-today"]["due_label"] == "Today"
    assert by["tk-later"]["due_label"] == "Saturday Nov 14"
    assert by[LIFE_B]["due"] is None and by[LIFE_B]["summary"] == "Sample main list" and by[LIFE_B]["has_detail"] is False
    assert a["updated_at"] == _dt(2026, 11, 8, 10, tzinfo=_tz.utc).timestamp() and a["created_at"] is None
    assert a["source"] == {"type": "file", "path": str(env["tasks"])} and a["pending"] is None
    raw = json.dumps(b, ensure_ascii=False)
    assert "Sample private notes" not in raw   # privacy: task notes never in the board
    assert a["list_id"] == "list-main" and a["notes"] == [] and a["notes_count"] == 0


def test_life_notes_only_on_expand(env):
    r = env["client"].get(f"{P}/item/life/{LIFE_A}")
    assert r.status_code == 200
    assert r.json()["body"] == "Sample private notes\nSecond line"
    assert r.json()["notes"] == []
    assert env["client"].get(f"{P}/item/life/{LIFE_B}").json()["body"] == ""


@pytest.mark.parametrize("content,status,message", [
    (None, "missing", "The tasks snapshot has not been written yet."),
    ("{broken", "missing", "The tasks snapshot has not been written yet."),
    ('{"items": 3}', "missing", "The tasks snapshot has not been written yet."),
    ('{"generated_at": "2026-11-08T17:00:00+00:00", "items": []}', "empty", "No open tasks right now."),
])
def test_life_snapshot_missing_invalid_or_empty(env, content, status, message):
    env["tasks"].with_suffix(".edited").write_text("1")
    if content is None:
        env["tasks"].unlink()
    else:
        env["tasks"].write_text(content, encoding="utf-8")
    b = B(env)
    assert b["life"]["status"] == status and b["life"]["message"] == message and b["life"]["items"] == []
    assert b["count"] == len(b["needs_you"]["items"])
    assert b["insights"]["status"] == "ok" and b["todo"]["items"]  # the rest is unaffected


def test_life_stale_after_26_hours(env, monkeypatch):
    monkeypatch.setattr(api, "now", lambda: _LIFE_NOW + 25 * 3600)
    assert B(env)["life"]["stale"] is False
    monkeypatch.setattr(api, "now", lambda: _LIFE_NOW + 27 * 3600)
    assert B(env)["life"]["stale"] is True


def test_life_truncated_list_is_flagged(env):
    env["tasks"].with_suffix(".edited").write_text("1")
    data = json.loads(env["tasks"].read_text(encoding="utf-8"))
    data["lists"][0]["truncated"] = True
    env["tasks"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert B(env)["life"]["truncated"] is True


def test_life_broken_reader_never_breaks_board(env, monkeypatch):
    def boom():
        raise RuntimeError("SECRET-TITLE-A")
    monkeypatch.setattr(api, "read_life", boom)
    b = B(env)
    assert b["life"]["status"] == "missing" and "SECRET" not in json.dumps(b, ensure_ascii=False)
    assert b["todo"]["items"]


def test_no_host_specific_paths_in_the_backend():
    """Everything environment-specific is configuration; the code carries no absolute host path."""
    for name in ("plugin_api.py", "reconcile_routes.py", "reconcile_store.py"):
        code = (PLUGIN_DIR / "dashboard" / name).read_text(encoding="utf-8")
        for bad in ("C:" + "/Users", "C:" + "\\Users", "/home/", "AppData"):
            assert bad not in code, (name, bad)


def test_count_is_life_plus_needs_you_only(env):
    b = B(env)
    assert len(b["todo"]["items"]) > 0
    assert b["count"] == len(LIFE_IDS) + 2


def test_backlog_items_from_sample(env):
    todo = B(env)["todo"]
    assert todo["status"] == "ok"
    titles = [i["title"] for i in todo["items"]]
    assert titles == [
        "Connect the sample mobile app to the sample service",
        "Review options for outbound data",
        "After the sample workshop",
        "Move the sample subscription to the finance agent",
        "Does the sample policy actually change behaviour in a real task.",
    ]
    by = {i["title"]: i for i in todo["items"]}
    first = by["Connect the sample mobile app to the sample service"]
    assert first["summary"].startswith("the sample reviewer was accepted")
    assert len(first["summary"]) <= api.SUMMARY_MAX
    assert by["Review options for outbound data"]["summary"].startswith("(opened 1 Nov")
    assert len(by["Review options for outbound data"]["sub"]) >= 10
    assert by["Move the sample subscription to the finance agent"]["sub"] == []
    assert not any("Foundations" in t or "Division of work" in t or "closed 30 Oct" in t for t in titles)


def test_backlog_parse_cases():
    ok = api.parse_backlog("# x\n## Active\n- **A** — B\n  - sub\n")
    assert ok["status"] == "ok" and ok["items"][0]["title"] == "A" and ok["items"][0]["summary"] == "B"
    assert ok["items"][0]["sub"] == [{"depth": 0, "text": "sub"}]
    empty = api.parse_backlog("# x\n## Active\n\n## Unsorted\n\n## Notes\n- not an item\n")
    assert empty == {"status": "empty", "items": [], "message": api.BACKLOG_EMPTY}
    for changed in ("", "# Backlog\n1. **Something**\n", "## New tasks\n- **A** — B\n",
                    "## Active\n1. **A** — B\n"):
        r = api.parse_backlog(changed)
        assert r["status"] == "structure_changed", changed
        assert r["message"] == api.STRUCTURE_CHANGED


def test_backlog_sections_are_configurable(monkeypatch):
    monkeypatch.setattr(api, "BACKLOG_SECTIONS", ("## Now",))
    r = api.parse_backlog("## Now\n- **A**\n## Active\n- **B**\n")
    assert [i["title"] for i in r["items"]] == ["A"]


def test_backlog_ids_stable_by_title():
    a = api.parse_backlog("## Unsorted\n- **A** — B\n")["items"][0]["id"]
    b = api.parse_backlog("## Unsorted\n- **A** — changed\n- **C**\n")["items"][0]["id"]
    assert a == b and a.startswith("bl-")


def test_structure_changed_file_does_not_crash(env):
    env["backlog"].write_text("# Backlog\n\nProse only\n", encoding="utf-8")
    env["backlog"].with_suffix(".expected").write_bytes(env["backlog"].read_bytes())
    todo = B(env)["todo"]
    assert todo == {"items": [], "status": "structure_changed", "message": api.STRUCTURE_CHANGED}


def test_missing_sources_degrade(env, monkeypatch):
    monkeypatch.setattr(api, "TASKS_PATH", env["tmp"] / "nope.json")
    monkeypatch.setattr(api, "BACKLOG_PATH", env["tmp"] / "nope.md")
    env["cli"].fail.add("list")
    b = B(env)
    assert b["life"]["items"] == [] and b["life"]["status"] == "missing" and b["needs_you"]["error"]
    assert b["todo"]["status"] == "error"


def test_every_source_unset_degrades_to_empty_sections(env, monkeypatch):
    """Nothing configured (the fresh-install state): the board answers, every file section is just empty."""
    for name in ("TASKS_PATH", "INSIGHTS_PATH", "CALENDAR_PATH", "BACKLOG_PATH"):
        monkeypatch.setattr(api, name, None)
    env["cli"].fail.add("list")
    b = B(env)
    assert b["life"]["status"] == "missing" and b["insights"]["status"] == "missing"
    assert b["calendar"]["status"] == "missing"
    assert b["todo"]["status"] == "missing" and b["todo"]["message"] == api.BACKLOG_UNSET
    assert b["someday"]["status"] == "missing"
    assert b["count"] == 0 and b["needs_you"]["items"] == []
    r = env["client"].post(f"{P}/item/todo/bl-000000000000/defer")
    assert r.status_code == 503


def test_board_carries_display_config(env, monkeypatch):
    b = B(env)
    assert b["config"]["title"] == "Owner Dashboard" and b["config"]["sections"] == list(api.ALL_SECTIONS)
    monkeypatch.setattr(api, "SECTIONS", ("life", "todo"))
    monkeypatch.setattr(api, "TITLE", "My Board")
    b = B(env)
    assert b["config"] == {"title": "My Board", "sections": ["life", "todo"]}


def test_configuration_comes_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("JD_BACKLOG_PATH", str(tmp_path / "b.md"))
    monkeypatch.setenv("JD_TASKS_SNAPSHOT", str(tmp_path / "t.json"))
    monkeypatch.setenv("JD_NEEDS_MARKER", "#mine")
    monkeypatch.setenv("JD_BACKLOG_SECTIONS", "## A|## B")
    monkeypatch.setenv("JD_SECTIONS", "life,todo,bogus")
    monkeypatch.setenv("JD_HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("JD_INSIGHTS_PATH", raising=False)
    fresh = _load_api()
    assert fresh.BACKLOG_PATH == tmp_path / "b.md" and fresh.TASKS_PATH == tmp_path / "t.json"
    assert fresh.INSIGHTS_PATH is None and fresh.MARK == "#mine"
    assert fresh.BACKLOG_SECTIONS == ("## A", "## B") and fresh.SECTIONS == ("life", "todo")
    assert fresh.state_path() == tmp_path / "home" / "owner-board" / "state.json"


# ── writes: Kanban cards ─────────────────────────────────────────────────────────────────────

def test_needs_you_note_is_kanban_comment(env):
    r = env["client"].post(f"{P}/item/needs_you/t_aaaa1111/note", json={"text": "done; see \"x\" && rm -rf"})
    assert r.status_code == 200, r.text
    assert env["cli"].writes() == [["hermes", "kanban", "comment", "t_aaaa1111", "done; see \"x\" && rm -rf",
                                    "--author", "owner"]]


def test_needs_you_delete_is_archive_never_rm(env):
    r = env["client"].post(f"{P}/item/needs_you/t_cccc3333/delete", json={})
    assert r.status_code == 200
    assert env["cli"].writes() == [["hermes", "kanban", "archive", "t_cccc3333"]]
    assert not any("--rm" in c for c in env["cli"].calls)


# ── writes: life -> tasks agent, insights -> insights agent, todo -> orchestrator ────────────

def _create(env):
    (c,) = env["cli"].writes()
    assert c[:4] == ["hermes", "kanban", "create", c[3]] and c[2] == "create"
    opts = dict(zip(c[4::2], c[5::2]))
    return c, opts


def _state(env):
    return json.loads((env["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))


INJ = 'moved to Nov 12; && touch /tmp/pwned $(id)'


def test_life_note_becomes_a_card_for_the_tasks_agent(env):
    r = env["client"].post(f"{P}/item/life/{LIFE_A}/note", json={"text": INJ})
    assert r.status_code == 200, r.text
    assert r.json()["routed_to"] == "tasks-agent"
    c, opts = _create(env)
    assert opts["--assignee"] == "tasks-agent" and opts["--created-by"] == "owner-board"
    assert opts["--idempotency-key"] == api.idempotency_key("life", LIFE_A, "note", INJ)
    assert c[3].startswith("Owner Dashboard: Note on task — Sample: sign the sample form")
    body = opts["--body"]
    for part in (LIFE_A, "Sample main list", "list-main", "due 2026-11-09", INJ, "Sent to tasks agent"):
        assert part in body, part
    assert "Sample private notes" not in body  # the task's own notes are not copied into the card
    b = B(env)
    it = next(i for i in b["life"]["items"] if i["id"] == LIFE_A)
    assert it["pending"]["status"] == "waiting" and it["pending"]["label"] == "Sent to tasks agent"
    assert it["pending"]["card_id"] == "t_eeee5555"
    # The owner's note is kept locally and comes only with the expand (a count on the item).
    assert it["notes"] == [] and it["notes_count"] == 1
    d = env["client"].get(f"{P}/item/life/{LIFE_A}").json()
    assert [n["text"] for n in d["notes"]] == [INJ] and d["notes"][0]["card_id"] == "t_eeee5555"
    assert d["body"].startswith("Sample private notes")


def test_life_delete_asks_the_tasks_agent_to_complete_not_delete(env):
    r = env["client"].post(f"{P}/item/life/{LIFE_B}/delete", json={"text": "already handled"})
    assert r.status_code == 200, r.text
    c, opts = _create(env)
    assert opts["--assignee"] == "tasks-agent" and c[3].startswith("Owner Dashboard: Removal of task — ")
    assert "mark it completed (reversible)" in opts["--body"] and "already handled" in opts["--body"]
    assert "due " not in opts["--body"]  # this task has no due date
    it = next(i for i in B(env)["life"]["items"] if i["id"] == LIFE_B)
    assert it["pending"]["label"] == "Sent to tasks agent" and it["pending"]["action"] == "delete"


def test_life_pending_clears_when_the_snapshot_changes_or_drops_the_item(env):
    env["client"].post(f"{P}/item/life/{LIFE_A}/note", json={"text": "x"})
    env["client"].post(f"{P}/item/life/{LIFE_B}/delete", json={})
    B(env)
    env["tasks"].with_suffix(".edited").write_text("1")
    data = json.loads(env["tasks"].read_text(encoding="utf-8"))
    for it in data["items"]:
        if isinstance(it, dict) and it.get("id") == LIFE_A:
            it["due"] = "2026-11-12"  # the tasks agent applied the note
    data["items"] = [i for i in data["items"] if not (isinstance(i, dict) and i.get("id") == LIFE_B)]
    env["tasks"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    b = B(env)
    it = next(i for i in b["life"]["items"] if i["id"] == LIFE_A)
    assert it["pending"] is None and it["notes_count"] == 1  # the note history stays
    assert LIFE_B not in {i["id"] for i in b["life"]["items"]}
    assert f"life:{LIFE_B}" not in _state(env)["pending"] and f"life:{LIFE_A}" not in _state(env)["pending"]


def test_life_unchanged_snapshot_keeps_the_sent_label(env):
    env["client"].post(f"{P}/item/life/{LIFE_A}/note", json={"text": "x"})
    for _ in range(3):
        it = next(i for i in B(env)["life"]["items"] if i["id"] == LIFE_A)
        assert it["pending"]["label"] == "Sent to tasks agent"


def test_life_card_failure_then_retry_reuses_key(env):
    env["cli"].fail.add("create")
    env["client"].post(f"{P}/item/life/{LIFE_A}/delete", json={})
    p = _life(env, LIFE_A)["pending"]
    assert p["status"] == "failed" and p["label"] == "Failed — retry"
    env["cli"].fail.clear()
    assert env["client"].post(f"{P}/item/life/{LIFE_A}/retry").status_code == 200
    assert _life(env, LIFE_A)["pending"]["label"] == "Sent to tasks agent"
    keys = [dict(zip(c[4::2], c[5::2]))["--idempotency-key"] for c in env["cli"].writes()]
    assert len(keys) == 2 and keys[0] == keys[1]


def test_life_secret_text_refused_before_anything(env):
    for action in ("note", "delete"):
        r = env["client"].post(f"{P}/item/life/{LIFE_A}/{action}", json={"text": "password: hunter2"})
        assert r.status_code == 400
    # Token-shaped strings are assembled from parts so this file never contains a real-looking key.
    for text in ("key " + "sk" + "-" + "a1b2c3d4e5f6", "gh" + "p_" + "a1b2c3d4e5f6g7h8"):
        assert env["client"].post(f"{P}/item/life/{LIFE_A}/note", json={"text": text}).status_code == 400
    assert env["cli"].writes() == []


def test_life_never_runs_anything_but_kanban(env):
    env["client"].post(f"{P}/item/life/{LIFE_A}/note", json={"text": "x"})
    env["client"].post(f"{P}/item/life/{LIFE_B}/delete", json={})
    assert env["cli"].calls and all(c[:2] == ["hermes", "kanban"] and c[2] in ("list", "show", "create")
                                    for c in env["cli"].calls)
    assert [c[2] for c in env["cli"].writes()] == ["create", "create"]


def test_todo_note_and_delete_route_to_the_orchestrator(env):
    todo = B(env)["todo"]["items"]
    tid = todo[3]["id"]
    r = env["client"].post(f"{P}/item/todo/{tid}/note", json={"text": "postpone to December"})
    assert r.status_code == 200, r.text
    _, opts = _create(env)
    assert opts["--assignee"] == "default"
    assert "Move the sample subscription to the finance agent" in opts["--body"] and "postpone to December" in opts["--body"]
    item = next(i for i in B(env)["todo"]["items"] if i["id"] == tid)
    assert item["pending"]["label"] == "Waiting for orchestrator"
    env["cli"].calls.clear()
    env["client"].post(f"{P}/item/todo/{tid}/delete", json={})
    _, opts = _create(env)
    assert "Move the item to the closed section" in opts["--body"]


def test_assignees_are_configurable(env, monkeypatch):
    monkeypatch.setattr(api, "_OWNER", {**api._OWNER, "life": ("my-tasks-profile", "tasks agent")})
    env["client"].post(f"{P}/item/life/{LIFE_A}/note", json={"text": "x"})
    _, opts = _create(env)
    assert opts["--assignee"] == "my-tasks-profile"


def test_todo_pending_clears_when_backlog_item_changes(env):
    tid = B(env)["todo"]["items"][3]["id"]
    env["client"].post(f"{P}/item/todo/{tid}/note", json={"text": "x"})
    text = env["backlog"].read_text(encoding="utf-8").replace(
        "decide what is worth using.", "decide what is worth using. (updated: x)")
    env["backlog"].write_text(text, encoding="utf-8")
    env["backlog"].with_suffix(".expected").write_bytes(env["backlog"].read_bytes())
    item = next(i for i in B(env)["todo"]["items"] if i["id"] == tid)
    assert item["pending"] is None
    assert item["notes"][-1]["text"] == "x"  # history stays


def test_idempotency_key_is_stable_per_request(env):
    u = f"{P}/item/insights/{INS}/note"
    env["client"].post(u, json={"text": "a"})
    env["client"].post(u, json={"text": "a"})
    env["client"].post(u, json={"text": "b"})
    keys = [dict(zip(c[4::2], c[5::2]))["--idempotency-key"] for c in env["cli"].writes()]
    assert keys[0] == keys[1] != keys[2]


# ── refusals ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,item_id,code", [
    ("needs_you", "t_bbbb2222", 404),      # blocked but not marked for the owner
    ("needs_you", "t_ffff9999", 404),      # not on the board
    ("needs_you", "t_aaaa1111;rm", 400),
    ("needs_you", "--rm", 400),
    ("life", LIFE_CLOSED, 404),            # completed / not in the snapshot
    ("life", "tk-../../x", 400),
    ("life", "tk notes", 400),
    ("life", "..%2F..%2Fsecret", 400),
    ("todo", "bl-000000000000", 404),
    ("todo", "bl-zz", 400),
    ("other", "t_aaaa1111", 404),
])
def test_refuses_ids_not_in_current_list(env, kind, item_id, code):
    for action in ("note", "delete"):
        r = env["client"].post(f"{P}/item/{kind}/{item_id}/{action}", json={"text": "x"})
        # A malformed id may never reach the router as one path segment (404) — either way refused.
        assert r.status_code in ((400, 404) if code == 400 else (404,)), (action, r.status_code, r.text)
    assert env["cli"].writes() == []


def test_refuses_empty_or_huge_note(env):
    for text in ("", "   ", "x" * (api.NOTE_MAX + 1)):
        r = env["client"].post(f"{P}/item/needs_you/t_aaaa1111/note", json={"text": text})
        assert r.status_code == 400
    assert env["cli"].writes() == []


def _life(env, iid=LIFE_A):
    return next(i for i in B(env, fresh=False)["life"]["items"] if i["id"] == iid)


def _ins(env, iid=INS):
    return next(i for i in B(env, fresh=False)["insights"]["items"] if i["id"] == iid)


def test_cli_failure_becomes_retry_state_then_retry_succeeds(env):
    env["cli"].fail.add("create")
    r = env["client"].post(f"{P}/item/insights/{INS}/note", json={"text": "x"})
    assert r.status_code == 200 and r.json()["pending"]["status"] == "sending"
    p = _ins(env)["pending"]
    assert p["status"] == "failed" and p["label"] == "Failed — retry" and "boom" in p["error"]
    keys = [dict(zip(c[4::2], c[5::2]))["--idempotency-key"] for c in env["cli"].writes()]
    env["cli"].fail.clear()
    r = env["client"].post(f"{P}/item/insights/{INS}/retry")
    assert r.status_code == 200, r.text
    p = _ins(env)["pending"]
    assert p["status"] == "waiting" and p["label"] == "Waiting for insights agent" and p["card_id"] == "t_eeee5555"
    keys2 = [dict(zip(c[4::2], c[5::2]))["--idempotency-key"] for c in env["cli"].writes()]
    assert keys2 == keys * 2  # the retry reuses the key -> never a duplicate card
    notes = _ins(env)["notes"]
    assert [n["text"] for n in notes] == ["x"] and notes[0]["card_id"] == "t_eeee5555"  # retry adds no note


def test_retry_without_failure_is_refused(env):
    r = env["client"].post(f"{P}/item/life/{LIFE_A}/retry")
    assert r.status_code == 409
    assert env["cli"].writes() == []


# ── non-blocking: the POST returns before a slow CLI finishes ──────────────────────────────

@pytest.mark.parametrize("kind,item_id,action,verb,owner", [
    ("life", LIFE_A, "note", "create", "tasks agent"),
    ("life", LIFE_B, "delete", "create", "tasks agent"),
    ("insights", INS, "note", "create", "insights agent"),
    ("needs_you", "t_aaaa1111", "note", "comment", "orchestrator"),
    ("needs_you", "t_cccc3333", "delete", "archive", "orchestrator"),
])
def test_post_returns_before_slow_subprocess(env, kind, item_id, action, verb, owner):
    B(env)  # the board the UI shows (warms the card list like a real poll)
    env["cli"].slow[verb] = 5.0
    t0 = time.monotonic()
    r = env["client"].post(f"{P}/item/{kind}/{item_id}/{action}", json={"text": "check"}, drain=False)
    elapsed = time.monotonic() - t0
    assert r.status_code == 200, r.text
    assert elapsed < 0.3, f"POST took {elapsed:.3f}s"
    assert r.json()["pending"]["status"] == "sending" and r.json()["pending"]["label"] == "Sending…"
    # Marked pending in state.json right away, while the CLI is still running.
    assert _state(env)["pending"][f"{kind}:{item_id}"]["status"] == "sending"
    # The board itself stays readable during the slow call (no frozen pane).
    t0 = time.monotonic()
    b = B(env, fresh=False)
    assert time.monotonic() - t0 < 0.3
    it = next(i for i in b[kind]["items"] if i["id"] == item_id)
    assert it["pending"]["status"] == "sending"
    assert api.wait_idle(10)
    p = _state(env)["pending"].get(f"{kind}:{item_id}")
    if kind == "life":
        assert p and p["status"] == "waiting" and p["label"] == "Sent to tasks agent"
    else:
        assert p and p["status"] == "waiting" and p["label"] == f"Waiting for {owner}"


def test_second_action_on_same_item_while_sending_is_refused(env):
    env["cli"].slow["create"] = 1.0
    url = f"{P}/item/life/{LIFE_A}/note"
    assert env["client"].post(url, json={"text": "a"}, drain=False).status_code == 200
    assert env["client"].post(url, json={"text": "b"}, drain=False).status_code == 409


def test_actions_run_fifo_one_at_a_time(env, monkeypatch):
    B(env)
    active, peak, order = [0], [0], []
    lock = threading.Lock()
    inner = env["cli"]

    def tracking(argv):
        if argv[2] in ("create", "comment", "archive"):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            try:
                return inner(argv)
            finally:
                with lock:
                    active[0] -= 1
                    order.append((argv[2], "\n".join(argv[3:])))
        return inner(argv)

    monkeypatch.setattr(api, "run_cmd", tracking)
    todo = B(env)["todo"]["items"]
    posts = [
        (f"life/{LIFE_A}/note", "txt-one"),
        ("needs_you/t_aaaa1111/note", "txt-two"),
        (f"todo/{todo[0]['id']}/note", "txt-three"),
        ("insights/in-sample-update/delete", "txt-four"),
        (f"life/{LIFE_B}/note", "txt-five"),
    ]
    for path, text in posts:
        assert env["client"].post(f"{P}/item/{path}", json={"text": text}, drain=False).status_code == 200
    assert api.wait_idle(10)
    assert peak[0] == 1
    seen = [next(t for _, t in posts if t in body) for _, body in order if any(t in body for _, t in posts)]
    assert seen == [t for _, t in posts]


def test_queue_is_bounded(env, monkeypatch):
    monkeypatch.setattr(api, "WORKER", api._ActionWorker(1))
    env["cli"].slow["create"] = 0.5
    c = env["client"]
    assert c.post(f"{P}/item/life/{LIFE_A}/note", json={"text": "1"}, drain=False).status_code == 200
    time.sleep(0.1)  # the worker took job 1; the queue (size 1) is empty again
    assert c.post(f"{P}/item/insights/{INS}/note", json={"text": "2"}, drain=False).status_code == 200
    r = c.post(f"{P}/item/insights/in-sample-update/note", json={"text": "3"}, drain=False)
    assert r.status_code == 503
    assert "insights:in-sample-update" not in _state(env)["pending"]  # a refused job leaves no stale pending
    assert api.WORKER.wait_idle(10)


def test_needs_you_card_no_longer_marked_fails_without_writing(env):
    B(env)
    detail = KANBAN["show"]["t_aaaa1111"]
    orig = json.loads(json.dumps(detail))
    detail["task"]["status"] = "done"  # resolved between the poll and the worker run
    try:
        env["client"].post(f"{P}/item/needs_you/t_aaaa1111/note", json={"text": "x"})
    finally:
        KANBAN["show"]["t_aaaa1111"] = orig
    assert env["cli"].writes() == []
    assert _state(env)["pending"]["needs_you:t_aaaa1111"]["status"] == "failed"


def test_needs_you_pending_clears_on_reply(env):
    env["client"].post(f"{P}/item/needs_you/t_aaaa1111/note", json={"text": "x"})
    it = next(i for i in B(env)["needs_you"]["items"] if i["id"] == "t_aaaa1111")
    assert it["pending"]["status"] == "waiting"
    # The owner's own comment doesn't change the fingerprint (FakeCLI doesn't append it anyway); an agent replies:
    orig = json.loads(json.dumps(KANBAN["show"]["t_aaaa1111"]))
    KANBAN["show"]["t_aaaa1111"]["comments"].append({"author": "default", "body": "received", "created_at": 1794000040})
    try:
        it = next(i for i in B(env)["needs_you"]["items"] if i["id"] == "t_aaaa1111")
        assert it["pending"] is None
    finally:
        KANBAN["show"]["t_aaaa1111"] = orig


# ── insights ─────────────────────────────────────────────────────────────────────────────────

def test_insights_section_reads_valid_items_only(env):
    r = B(env)["insights"]
    assert r["status"] == "ok"
    assert r["generated_at"] == "2026-11-08T10:00:00+00:00"
    assert r["data_freshness"].startswith("Sample: data up to Nov 7")
    assert [(i["id"], i["insight_kind"], i["insight_label"]) for i in r["items"]] == [
        ("in-sample-subscription", "tracking", "Tracking"),
        ("in-sample-update", "update", "Update"),
        ("in-sample-optimize", "optimization", "Optimization idea"),
    ]
    sub = r["items"][0]
    assert sub["summary"] == "A recurring charge that started this month" and sub["has_detail"] is True
    assert r["items"][2]["has_detail"] is False
    assert "Sample detail" not in json.dumps(r, ensure_ascii=False)  # detail never in the board, only on expand


def test_insights_detail_on_expand(env):
    r = env["client"].get(f"{P}/item/insights/{INS}")
    assert r.status_code == 200 and r.json()["detail"] == "Sample detail that appears only on expand."


@pytest.mark.parametrize("content,status,message", [
    (None, "missing", "The insights agent has not written insights yet."),
    ("{not json", "missing", "The insights agent has not written insights yet."),
    ("[1, 2]", "missing", "The insights agent has not written insights yet."),
    ('{"generated_at": "x"}', "missing", "The insights agent has not written insights yet."),
    ('{"generated_at": "2026-11-08T10:00:00+00:00", "data_freshness": "ok", "items": []}', "empty",
     "No insights right now."),
])
def test_insights_missing_invalid_or_empty(env, content, status, message):
    env["insights"].with_suffix(".edited").write_text("1")
    if content is None:
        env["insights"].unlink()
    else:
        env["insights"].write_text(content, encoding="utf-8")
    b = B(env)
    assert b["insights"]["status"] == status and b["insights"]["message"] == message
    assert b["insights"]["items"] == []
    assert b["life"]["items"]  # the rest of the board is unaffected


def test_insights_note_routes_to_the_insights_agent(env):
    r = env["client"].post(f"{P}/item/insights/in-sample-optimize/note", json={"text": "already cancelled"})
    assert r.status_code == 200, r.text
    _, opts = _create(env)
    assert opts["--assignee"] == "insights-agent"
    assert opts["--idempotency-key"] == api.idempotency_key("insights", "in-sample-optimize", "note", "already cancelled")
    assert "in-sample-optimize" in opts["--body"] and "already cancelled" in opts["--body"]
    assert "Owner Dashboard" in opts["--body"]
    it = next(i for i in B(env)["insights"]["items"] if i["id"] == "in-sample-optimize")
    assert it["pending"]["label"] == "Waiting for insights agent"


def test_insights_delete_and_pending_clears_when_insight_disappears(env):
    env["client"].post(f"{P}/item/insights/in-sample-update/delete", json={})
    _, opts = _create(env)
    assert opts["--assignee"] == "insights-agent" and "Remove the insight from the snapshot" in opts["--body"]
    # The insights agent's next write drops the insight.
    env["insights"].with_suffix(".edited").write_text("1")
    data = json.loads(env["insights"].read_text(encoding="utf-8"))
    data["items"] = [i for i in data["items"] if i["id"] != "in-sample-update"]
    env["insights"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    B(env)
    assert "insights:in-sample-update" not in _state(env)["pending"]


def test_count_excludes_insights(env):
    b = B(env)
    assert len(b["insights"]["items"]) == 3
    assert b["count"] == len(b["life"]["items"]) + len(b["needs_you"]["items"]) == len(LIFE_IDS) + 2


def test_insights_content_never_logged(env, caplog, capsys):
    import logging
    caplog.set_level(logging.DEBUG)
    B(env)
    env["client"].get(f"{P}/item/insights/{INS}")
    out = capsys.readouterr()
    for text in ("A recurring charge", "Sample detail", "new monthly subscription"):
        assert text not in caplog.text and text not in out.out and text not in out.err


def test_insights_unknown_id_refused(env):
    for action in ("note", "delete"):
        r = env["client"].post(f"{P}/item/insights/in-unknown-kind/{action}", json={"text": "x"})
        assert r.status_code == 404
    assert env["cli"].writes() == []


def test_run_cmd_refuses_shell_strings():
    with pytest.raises(TypeError):
        api.run_cmd("hermes kanban list")


def test_run_cmd_uses_shell_false(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(api.subprocess, "run", fake_run)
    api.run_cmd(["hermes", "kanban", "list"])
    assert seen["shell"] is False and seen["argv"] == ["hermes", "kanban", "list"]
    assert "HERMES_KANBAN_TASK" not in seen["env"]


def test_run_cmd_disables_lazy_installs(monkeypatch):
    """The panel poller must never start a source-update tail it cannot finish."""
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(api.subprocess, "run", fake_run)
    monkeypatch.setenv("HERMES_DISABLE_LAZY_INSTALLS", "0")  # must be overridden for the child
    api.run_cmd(["hermes", "kanban", "list"])
    assert seen["env"]["HERMES_DISABLE_LAZY_INSTALLS"] == "1"
    assert os.environ["HERMES_DISABLE_LAZY_INSTALLS"] == "0"  # parent process untouched


def test_no_network_imports():
    src = (PLUGIN_DIR / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    for bad in ("import socket", "import requests", "import httpx", "urllib.request", "shell=True"):
        assert bad not in src


# ── the calendar snapshot, read-only ─────────────────────────────────────────────────────────

_CAL_NOW = _dt(2026, 11, 8, 15, 30, tzinfo=_TZ).timestamp()


@pytest.fixture
def cal_env(env, monkeypatch):
    monkeypatch.setattr(api, "LOCAL_TZ", _TZ)
    monkeypatch.setattr(api, "now", lambda: _CAL_NOW)
    return env


def test_calendar_today_and_week_grouped(cal_env):
    c = B(cal_env)["calendar"]
    assert c["status"] == "ok" and c["stale"] is False and c["generated_at"] == "2026-11-08T07:00:00+00:00"
    ids = [i["id"] for i in c["items"]]
    # yesterday, beyond +7 days, the duplicate and the invalid ones are gone; all-day first on its day
    assert ids == ["ev-holiday", "ev-morning", "ev-meet", "ev-utc", "ev-trip", "ev-week"]
    assert c["today_count"] == 3
    days = [(d["date"], d["label"], len(d["items"])) for d in c["days"]]
    assert days == [("2026-11-08", "Today · Sunday Nov 8", 3), ("2026-11-09", "Tomorrow · Monday Nov 9", 1),
                    ("2026-11-10", "Tuesday Nov 10", 1), ("2026-11-15", "Sunday Nov 15", 1)]
    by = {i["id"]: i for i in c["items"]}
    assert by["ev-holiday"]["when"] == "All day" and by["ev-holiday"]["all_day"] is True
    assert by["ev-meet"]["when"] == "18:00–19:00" and by["ev-meet"]["location"] == "Sample Town"
    assert by["ev-morning"]["past"] is True and by["ev-meet"]["past"] is False
    assert by["ev-utc"]["when"] == "07:00–07:30"  # shown in the configured local zone
    assert by["ev-trip"]["when"] == "Until Nov 12"  # an all-day end date is exclusive
    for it in c["items"]:
        assert set(it) == {"id", "kind", "title", "when", "location", "all_day", "past", "day", "today"}


def test_calendar_multi_day_event_still_on_shows_under_today(cal_env):
    p = api.CALENDAR_PATH
    p.write_text(json.dumps({"generated_at": "2026-11-08T07:00:00+00:00", "items": [
        {"id": "ev-cont", "start": "2026-11-06", "end": "2026-11-10", "all_day": True, "title": "Conference"},
        {"id": "ev-night", "start": "2026-11-07T23:00:00+00:00", "end": "2026-11-08T17:00:00+00:00", "title": "Shift"}]},
        ensure_ascii=False), encoding="utf-8")
    c = B(cal_env)["calendar"]
    by = {i["id"]: i for i in c["items"]}
    assert by["ev-cont"]["day"] == "2026-11-08" and by["ev-cont"]["when"] == "Until Nov 9"
    assert by["ev-night"]["day"] == "2026-11-08" and by["ev-night"]["when"] == "Until 17:00"


@pytest.mark.parametrize("content,status", [(None, "missing"), ("{broken", "missing"), ('{"items": 3}', "missing"),
                                            ('{"generated_at": "2026-11-08T07:00:00+00:00", "items": []}', "empty")])
def test_calendar_missing_invalid_or_empty(cal_env, content, status):
    p = api.CALENDAR_PATH
    if content is None:
        p.unlink()
    else:
        p.write_text(content, encoding="utf-8")
    b = B(cal_env)
    assert b["calendar"]["status"] == status and b["calendar"]["items"] == []
    assert b["calendar"]["message"] == (api.CALENDAR_MISSING if status == "missing" else api.CALENDAR_EMPTY)
    assert b["life"]["error"] is None and b["insights"]["status"] == "ok"  # the rest of the board is unaffected


def test_calendar_stale_snapshot_flagged(cal_env, monkeypatch):
    monkeypatch.setattr(api, "now", lambda: _CAL_NOW + 2 * 86400)
    assert B(cal_env)["calendar"]["stale"] is True


def test_calendar_is_read_only_and_not_counted(cal_env):
    before = api.CALENDAR_PATH.read_bytes()
    b = B(cal_env)
    assert b["count"] == len(b["life"]["items"]) + len(b["needs_you"]["items"])
    for action in ("note", "delete", "retry"):
        r = cal_env["client"].post(f"{P}/item/calendar/ev-meet/{action}", json={"text": "x"})
        assert r.status_code in (404, 405)
    assert cal_env["client"].get(f"{P}/item/calendar/ev-meet").status_code == 404
    assert api.CALENDAR_PATH.read_bytes() == before
    assert cal_env["cli"].writes() == []


def test_calendar_broken_reader_never_breaks_board(cal_env, monkeypatch):
    def boom():
        raise RuntimeError("SECRET-TITLE-B")
    monkeypatch.setattr(api, "read_calendar", boom)
    b = B(cal_env)
    assert b["calendar"]["status"] == "missing" and "SECRET" not in json.dumps(b, ensure_ascii=False)


def test_other_sections_do_not_depend_on_the_calendar(cal_env):
    """The tasks / insights / Kanban payloads are the same with and without a calendar file."""
    with_cal = B(cal_env)
    api.CALENDAR_PATH.unlink()
    without = B(cal_env)
    for k in ("life", "insights", "needs_you", "todo", "count"):
        assert with_cal[k] == without[k]
    assert with_cal["version"] == "1.0.0"
