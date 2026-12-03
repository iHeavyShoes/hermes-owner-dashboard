"""Session cards (first-line Why / What to do / duration), refs, and the "Someday" list with defer / restore."""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_backend import api, env as _base_env, P  # noqa: E402,F401


@pytest.fixture
def env(_base_env):
    """These tests edit the backlog on purpose (the defer / restore route); they assert the content themselves,
    so the base fixture's "backlog untouched" teardown check gets the expected final bytes."""
    yield _base_env
    b = _base_env["backlog"]
    b.with_suffix(".expected").write_bytes(b.read_bytes())


BACKLOG_TOOL = HERE.parent / "tools" / "backlog_tool.py"

SEC = "## Active"

MAIL = ("- **Mail triage without sending** (about 20 minutes) **Why:** the assistant sorts your mail every "
        "morning and prepares drafts, with no way to send. **What to do:** three clicks from you: a new connection. "
        "The plan is in `t_0a1b2c3d` and the research in `t_1b2c3d4e`. Before the session the assistant checks permissions.")
HACK = ("- **After the sample workshop** **Why:** the sample project could become a product. **What to do:** a voice "
        "interview. No building in this session. (about 45 minutes, by voice) — (opened 7 Nov, sample; "
        "sample note): the plan is in [the plan](../notes/sample-plan.md) and in `t_2c3d4e5f`.\n"
        "  - sub item with `t_deadbeef` and session `20260101_120000_ab12cd`")
PLAIN = "- **Item without fields** a long plain note, with no why and no what to do. (about 5 minutes)\n  - sub item"
ONLY_WHY = "- **Only why** **Why:** there is a reason but no second field. (about 5 minutes)"
REVERSED = "- **Reversed** **What to do:** first. **Why:** after that. (about 5 minutes)"
NO_DUR = "- **No duration** **Why:** a reason. **What to do:** an action."
SOLO = ("- **Hands off** **Why:** so that. **What to do:** the agents do everything. "
        "(solo, with 5 minutes of feedback) — (opened 25 Nov, sample): text.")


def doc(*items, someday=()):
    parts = ["# BACKLOG", "", "Intro.", "", SEC, ""]
    for it in items:
        parts += [it, ""]
    parts += ["## Unsorted", "- (closed 30 Oct: something.)", ""]
    parts += ["## Someday", ""]
    for it in someday:
        parts += [it, ""]
    parts += ["## Closed", "", "- **Old — closed** (closed 2026-11-01 — reason)", "", "## Notes", "End", ""]
    return "\n".join(parts)


def by_title(items, prefix):
    return next(i for i in items if i["title"].startswith(prefix))


# ── parser ─────────────────────────────────────────────────────────────────────────────────

def test_duration_before_the_fields():
    it = by_title(api.parse_backlog(doc(MAIL))["items"], "Mail")
    s = it["session"]
    assert s["duration"] == "about 20 minutes"
    assert s["why"].startswith("the assistant sorts your mail") and s["why"].endswith("send.")
    assert s["what"].startswith("three clicks from you")
    assert "**" not in s["why"] + s["what"]
    assert it["refs"]["cards"] == ["t_0a1b2c3d", "t_1b2c3d4e"]


def test_duration_after_fields_and_metadata_after_dash_is_not_in_what():
    it = by_title(api.parse_backlog(doc(HACK))["items"], "After")
    s = it["session"]
    assert s["duration"] == "about 45 minutes, by voice"
    assert s["what"] == "a voice interview. No building in this session."
    assert "opened" not in s["what"] and "(" not in s["what"]
    # refs from the first line AND the sub-lines
    assert it["refs"]["cards"] == ["t_2c3d4e5f", "t_deadbeef"]
    assert it["refs"]["sessions"] == ["20260101_120000_ab12cd"]
    assert it["refs"]["files"] == ["../notes/sample-plan.md"]


def test_solo_duration_phrase():
    s = by_title(api.parse_backlog(doc(SOLO))["items"], "Hands")["session"]
    assert s["duration"].startswith("solo") and s["what"] == "the agents do everything."


def test_no_duration_is_empty_string_not_a_guess():
    assert by_title(api.parse_backlog(doc(NO_DUR))["items"], "No")["session"]["duration"] == ""


@pytest.mark.parametrize("item,title", [(PLAIN, "Item"), (ONLY_WHY, "Only"), (REVERSED, "Reversed")])
def test_item_without_both_fields_in_order_has_no_session(item, title):
    it = by_title(api.parse_backlog(doc(item))["items"], title)
    assert "session" not in it and "refs" not in it
    assert it["summary"]                       # shown as plain text


def test_plain_item_is_unchanged():
    it = by_title(api.parse_backlog(doc(PLAIN))["items"], "Item")
    assert it["summary"].startswith("a long plain note")
    assert it["sub"] == [{"depth": 0, "text": "sub item"}]


def test_fields_only_from_the_first_line():
    sub_fields = "- **Fields on line two** note.\n  - **Why:** reason. **What to do:** action. (about 5 minutes)"
    assert "session" not in by_title(api.parse_backlog(doc(sub_fields))["items"], "Fields")


def test_ids_and_fingerprints_unchanged_by_the_session_fields():
    a = api.parse_backlog(doc(MAIL))["items"][0]
    assert a["id"] == "bl-" + api._sha(a["title"])[:12]
    assert a["fingerprint"] == api._sha(MAIL)


def test_someday_items_are_not_in_todo_and_vice_versa():
    text = doc(MAIL, someday=(HACK,))
    assert [i["title"][:4] for i in api.parse_backlog(text)["items"]] == ["Mail"]
    sd = api.parse_someday(text)
    assert sd["status"] == "ok" and [i["title"][:5] for i in sd["items"]] == ["After"]
    assert sd["items"][0]["kind"] == "someday" and "session" in sd["items"][0]


def test_someday_missing_or_empty_is_an_empty_list_not_an_error():
    assert api.parse_someday("# x\n\n## Other\n- **A** b\n")["items"] == []
    assert api.parse_someday(doc(MAIL))["status"] == "empty"


def test_someday_heading_is_configurable(monkeypatch):
    monkeypatch.setattr(api, "SOMEDAY_HEADING", "## Parked")
    text = "## Active\n- **A**\n\n## Parked\n- **B**\n"
    assert [i["title"] for i in api.parse_someday(text)["items"]] == ["B"]


# ── board + routes ─────────────────────────────────────────────────────────────────────────

def _put(env, text):
    env["backlog"].write_text(text, encoding="utf-8")
    api.reset_cache()


@pytest.fixture
def mover(monkeypatch):
    monkeypatch.setattr(api, "BACKLOG_TOOL", BACKLOG_TOOL)
    return BACKLOG_TOOL


def test_board_has_someday_and_count_ignores_it(env, mover):
    _put(env, doc(MAIL, someday=(HACK,)))
    b = env["client"].get(f"{P}/board").json()
    assert [i["kind"] for i in b["someday"]["items"]] == ["someday"]
    assert b["count"] == len(b["life"]["items"]) + len(b["needs_you"]["items"])
    assert "session" in b["todo"]["items"][0] and b["version"] == "1.0.0"


def test_defer_moves_block_and_restore_brings_it_back_byte_for_byte(env, mover):
    original = doc(MAIL, HACK, PLAIN)
    _put(env, original)
    c = env["client"]
    hack = by_title(api.parse_backlog(original)["items"], "After")
    r = c.post(f"{P}/item/todo/{hack['id']}/defer")
    assert r.status_code == 200 and r.json()["moved"] == "someday"
    text = env["backlog"].read_text(encoding="utf-8")
    assert text != original and list(env["tmp"].glob("BACKLOG.md.bak-*"))
    b = c.get(f"{P}/board").json()
    assert [i["title"][:5] for i in b["someday"]["items"]] == ["After"]
    assert "After" not in " ".join(i["title"][:5] for i in b["todo"]["items"])
    # the sub-item travelled with the block
    assert any("t_deadbeef" in s["text"] for s in b["someday"]["items"][0]["sub"])
    r = c.post(f"{P}/item/someday/{hack['id']}/restore")
    assert r.status_code == 200 and r.json()["moved"] == "todo"
    assert env["backlog"].read_text(encoding="utf-8") == original      # the heading already existed


def test_restore_after_restart_uses_state_file_and_falls_back_to_top(env, mover):
    original = doc(MAIL, HACK)
    _put(env, original)
    c = env["client"]
    hid = by_title(api.parse_backlog(original)["items"], "After")["id"]
    c.post(f"{P}/item/todo/{hid}/defer")
    # forget the saved before image (e.g. state.json lost): still restorable, to the top of the working section
    st = api._load_state(); st.pop("someday"); api._save_state(st)
    assert c.post(f"{P}/item/someday/{hid}/restore").status_code == 200
    items = api.parse_backlog(env["backlog"].read_text(encoding="utf-8"))["items"]
    assert [i["title"][:5] for i in items] == ["After", "Mail "]


def test_defer_conflicts_and_bad_ids_never_touch_the_file(env, mover):
    _put(env, doc(MAIL))
    c = env["client"]
    assert c.post(f"{P}/item/todo/bl-000000000000/defer").status_code == 404
    assert c.post(f"{P}/item/todo/nope/defer").status_code == 400
    assert c.post(f"{P}/item/someday/bl-000000000000/restore").status_code == 404
    dup = doc(MAIL, MAIL)
    _put(env, dup)
    nid = api.parse_backlog(doc(MAIL))["items"][0]["id"]
    assert c.post(f"{P}/item/todo/{nid}/defer").status_code == 409
    assert env["backlog"].read_text(encoding="utf-8") == dup


def test_someday_item_takes_no_note_or_delete(env, mover):
    _put(env, doc(MAIL, someday=(HACK,)))
    sid = api.parse_someday(env["backlog"].read_text(encoding="utf-8"))["items"][0]["id"]
    c = env["client"]
    assert c.post(f"{P}/item/someday/{sid}/note", json={"text": "x"}).status_code == 400
    assert c.post(f"{P}/item/someday/{sid}/delete", json={}).status_code == 400
    assert not env["cli"].calls


def test_defer_without_a_tool_is_a_clear_503(env, monkeypatch):
    monkeypatch.setattr(api, "BACKLOG_TOOL", Path("/nonexistent/backlog_tool.py"))
    _put(env, doc(MAIL))
    nid = api.parse_backlog(doc(MAIL))["items"][0]["id"]
    r = env["client"].post(f"{P}/item/todo/{nid}/defer")
    assert r.status_code == 503


def test_deferred_block_never_counts_as_an_open_item(env, mover):
    """The deferred block must not be seen as an open item: only the working sections are parsed."""
    text = doc(MAIL, someday=(HACK,))
    assert [i["title"][:4] for i in api.parse_backlog(text)["items"]] == ["Mail"]
