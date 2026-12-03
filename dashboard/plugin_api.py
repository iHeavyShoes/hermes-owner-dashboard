"""owner-board backend, mounted by Hermes Desktop at ``/api/plugins/owner-board/``.

"Owner Dashboard": everything that waits on one person, in two columns.

* **Life**, three sections (all read-only snapshots written by other agents):
  - ``life`` (Tasks): open tasks from every list, from ``JD_TASKS_SNAPSHOT``. Sorted by due date, dateless last.
    A task's notes can hold private detail, so ``GET /board`` never returns them; only
    ``GET /item/life/<id>`` (the expand) does.
  - ``insights`` (Insights): an insights agent's findings, from ``JD_INSIGHTS_PATH``. ``detail`` only via
    ``GET /item/insights/<id>``. The file content is never logged.
  - ``calendar``: today + 7 days, from ``JD_CALENDAR_SNAPSHOT``. No description / attendees, no actions, no
    routes: the board never talks to a calendar service and holds no credentials.
* **Agents**, three sections:
  - ``needs_you``: blocked Kanban cards whose comment or block reason STARTS with ``JD_NEEDS_MARKER``.
  - ``todo``: top-level items of the backlog file (``JD_BACKLOG_PATH``), under ``JD_BACKLOG_SECTIONS``.
  - ``someday``: parked items (``JD_SOMEDAY_HEADING``), shown collapsed, never counted.

Every source is optional. If its variable is unset (or the file is missing or invalid) the section is simply
empty with a short message; the rest of the board keeps working.

Write boundary:
* needs_you: note -> ``hermes kanban comment <id> <text> --author <JD_AUTHOR>``; delete ->
  ``hermes kanban archive <id>`` (reversible; ``--rm`` is never used).
* life / insights / todo: the sources are owned by other agents and are NEVER written here. A note or delete
  becomes a ``hermes kanban create`` card for the owning agent, with the exact requested change and an
  idempotency key. The item then shows "waiting" until its content changes or it disappears.

Actions never block: a POST validates against fast local reads, marks the item pending (``status: sending``)
in state.json and returns at once. One background worker thread runs the CLI calls FIFO from a bounded queue
and moves the pending to ``waiting`` or ``failed`` (retry via ``POST /item/<kind>/<id>/retry``).

Every subprocess call is an argv list (``shell=False``). Ids are accepted only if they are in the current
list. No network, no secrets. Local state (pending requests + note history) lives in
``<JD_HERMES_HOME>/owner-board/state.json``.

UI strings: the user-facing English texts live in the constants below and in the ``HTTPException`` messages.
Edit them to localize; ``desktop/plugin.js`` has its own ``STRINGS`` table.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from fastapi import APIRouter, Body, HTTPException

router = APIRouter()

PLUGIN_NAME = "owner-board"
VERSION = "1.0.0"

# File-relative imports work with the dashboard's dynamic plugin loader too.
import importlib.util as _import_util


def _load_sibling(name):
    spec = _import_util.spec_from_file_location("owner_board_" + name, Path(__file__).with_name(name + ".py"))
    module = _import_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RECONCILE_STORE = _load_sibling("reconcile_store")


# ── configuration (environment variables; every one is optional) ─────────────────────────────

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_path(name: str, default: Optional[Path] = None) -> Optional[Path]:
    value = _env(name)
    return Path(value).expanduser() if value else default


TITLE = _env("JD_TITLE", "Owner Dashboard")
ALL_SECTIONS = ("calendar", "life", "insights", "needs_you", "todo", "someday")
# Which sections the pane shows (comma separated). The payload carries it; the pane hides the rest.
SECTIONS = tuple(x for x in (s.strip() for s in _env("JD_SECTIONS", ",".join(ALL_SECTIONS)).split(",")) if x in ALL_SECTIONS)

# Unset path = that section is empty ("missing"), never an error. Tests swap these module attributes.
BACKLOG_PATH: Optional[Path] = _env_path("JD_BACKLOG_PATH")
INSIGHTS_PATH: Optional[Path] = _env_path("JD_INSIGHTS_PATH")
CALENDAR_PATH: Optional[Path] = _env_path("JD_CALENDAR_SNAPSHOT")
TASKS_PATH: Optional[Path] = _env_path("JD_TASKS_SNAPSHOT")
# The optional tool that moves a backlog block to / from the parked list. Defaults to the bundled reference tool.
BACKLOG_TOOL: Path = _env_path("JD_BACKLOG_TOOL", Path(__file__).resolve().parent.parent / "tools" / "backlog_tool.py")

# Kanban profiles that own each kind of change.
ASSIGNEE_TASKS = _env("JD_ASSIGNEE_TASKS", "tasks-agent")
ASSIGNEE_INSIGHTS = _env("JD_ASSIGNEE_INSIGHTS", "insights-agent")
ASSIGNEE_ORCHESTRATOR = _env("JD_ASSIGNEE_ORCHESTRATOR", "default")

# Marker a blocked card's comment (or block reason) must START with to appear under "Needs you".
MARK = _env("JD_NEEDS_MARKER", "#owner-only")
# Author name used for the owner's own comments on a card.
AUTHOR = _env("JD_AUTHOR", "owner")
BACKLOG_SECTIONS = tuple(s.strip() for s in _env("JD_BACKLOG_SECTIONS", "## Active|## Unsorted").split("|") if s.strip())
# Parked items: shown collapsed at the bottom, never counted.
SOMEDAY_HEADING = _env("JD_SOMEDAY_HEADING", "## Someday")

INSIGHT_KINDS = {"tracking": "Tracking", "update": "Update", "optimization": "Optimization idea"}
STRUCTURE_CHANGED = "No items found: the file structure changed."
INSIGHTS_MISSING = "The insights agent has not written insights yet."
INSIGHTS_EMPTY = "No insights right now."
CALENDAR_MISSING = "The calendar snapshot has not been written yet."
CALENDAR_EMPTY = "No events in the calendar this week."
TASKS_MISSING = "The tasks snapshot has not been written yet."
TASKS_EMPTY = "No open tasks right now."
BACKLOG_UNSET = "No backlog file configured (set JD_BACKLOG_PATH)."
BACKLOG_UNREADABLE = "Cannot read the backlog file."
SOMEDAY_EMPTY = "No parked items."
BACKLOG_EMPTY = "No items right now."
SENT_TO_TASKS = "Sent to tasks agent"
LABEL_SENDING = "Sending…"
LABEL_FAILED = "Failed — retry"
UNTITLED = "(untitled)"
REDACTED = "[redacted]"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

CALENDAR_DAYS = 7  # today + 7 days
SNAPSHOT_STALE_S = 26 * 3600  # calendar and tasks: "not updated for over a day"
CALENDAR_STALE_S = SNAPSHOT_STALE_S
TASKS_MAX = 300
CALENDAR_MAX = 200
NOTE_MAX = 2000
SUMMARY_MAX = 140
DETAIL_MAX = 4000
CACHE_TTL_S = 20.0
CMD_TIMEOUT_S = 60
QUEUE_MAX = 32

# Owner text goes into a card for another agent and may end up in an external task list: refuse secret-like text.
# The vendor prefixes are listed as data so the pattern reads as a generic "prefix + separator + long token".
_TOKEN_PREFIXES = "sk|ghp|gho|ghu|ghs"
_SECRET = (
    re.compile(r"(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"\b(?:" + _TOKEN_PREFIXES + r")[-_][A-Za-z0-9_-]{8,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)

_ID_RE = {
    "needs_you": re.compile(r"^t_[0-9a-f]{4,32}$"),
    "life": re.compile(r"^[A-Za-z0-9_=-]{1,200}$"),  # task ids (URL-safe base64-ish)
    "todo": re.compile(r"^bl-[0-9a-f]{12}$"),
    "someday": re.compile(r"^bl-[0-9a-f]{12}$"),
    "insights": re.compile(r"^in-[A-Za-z0-9_-]{1,100}$"),
}
_BIDI = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_REDACT = re.compile(r"((?:" + _TOKEN_PREFIXES + r")[-_][A-Za-z0-9_-]{10,}|\d{6,}:[A-Za-z0-9_-]{20,})")


def reconcile_path() -> Path:
    return state_path().with_name("reconcile.sqlite3")


@router.get("/recent")
def get_recent():
    return {"items": _RECONCILE_STORE.Journal(reconcile_path(), read_only=True).recent(now=now())}


@router.post("/reconcile/{op}/undo")
def post_undo(op: str):
    if not re.fullmatch(r"jd:[0-9a-f]{64}", op):
        raise HTTPException(400, "Invalid operation id")
    try:
        with _RECONCILE_STORE.process_lock(reconcile_path().with_suffix(".lock")):
            undo = _RECONCILE_STORE.Journal(reconcile_path()).undo(op, now=now())
    except KeyError:
        raise HTTPException(404, "Operation not found")
    except ValueError:
        raise HTTPException(409, "The undo window has closed")
    except OSError:
        raise HTTPException(409, "A sync is in progress; try again in a moment")
    # The durable outbox survives a backend restart; try an immediate FIFO dispatch,
    # with the next scheduled tick as the recovery path if busy or the queue is full.
    try:
        WORKER.submit({"reconcile": True})
    except queue.Full:
        pass
    return {"ok": True, "queued": True, "op": undo}


# ── seams (tests replace these) ──────────────────────────────────────────────────────────────

def _hermes_argv() -> List[str]:
    exe = shutil.which("hermes")
    return [exe] if exe else [sys.executable, "-m", "hermes_cli.main"]


def run_cmd(argv: Sequence[str]) -> subprocess.CompletedProcess:
    """Run one CLI command. argv is a list, never a shell string."""
    if isinstance(argv, (str, bytes)):
        raise TypeError("argv must be a list")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.pop("HERMES_KANBAN_TASK", None)  # never attribute a board write to some worker's card
    # A time-boxed dashboard poll must never start an owed lazy install it cannot finish.
    env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
    kwargs: Dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=CMD_TIMEOUT_S, shell=False, env=env, **kwargs)


def hermes(*args: str) -> List[str]:
    return [*_hermes_argv(), *args]


def _default_state_path() -> Path:
    root = _env_path("JD_HERMES_HOME")
    if root is None:
        try:
            from hermes_constants import get_default_hermes_root
            root = Path(get_default_hermes_root())
        except Exception:  # noqa: BLE001 - outside Hermes (tests, doctor)
            root = Path.home() / ".hermes"
    return root / PLUGIN_NAME / "state.json"


state_path: Callable[[], Path] = _default_state_path
now: Callable[[], float] = time.time
LOCAL_TZ = None  # None = the gateway machine's local zone; tests pin it


# ── helpers ──────────────────────────────────────────────────────────────────────────────────

def clean(s: Any) -> str:
    s = _BIDI.sub("", str(s or ""))
    s = re.sub(r"<[^>]+>", "", s)
    s = _REDACT.sub(REDACTED, s)
    return re.sub(r"\s+", " ", s).strip()


def clean_multiline(s: Any, n: int) -> str:
    s = _BIDI.sub("", str(s or "")).replace("\r\n", "\n")
    s = re.sub(r"<[^>]+>", "", s)
    s = _REDACT.sub(REDACTED, s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def short(s: str, n: int = SUMMARY_MAX) -> str:
    s = clean(s)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json_out(proc: subprocess.CompletedProcess) -> Any:
    if proc.returncode != 0:
        raise RuntimeError(clean(proc.stderr or proc.stdout) or f"exit {proc.returncode}")
    return json.loads(proc.stdout)


def _read_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    """A snapshot object with an ``items`` list, or None if unset / missing / invalid. Never logs content."""
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    return data


def _iso_to_ts(s: Any) -> Optional[float]:
    try:
        d = datetime.fromisoformat(str(s or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _date_label(d) -> str:
    return f"{MONTHS[d.month - 1]} {d.day}"


# ── state (pending requests and note history) ───────────────────────────────────────────────

_state_lock = threading.RLock()


def _load_state() -> Dict[str, Any]:
    p = state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(data: Dict[str, Any]) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _key(kind: str, item_id: str) -> str:
    return f"{kind}:{item_id}"


# ── source 1: Kanban ("Needs you") ──────────────────────────────────────────────────────────

def card_action(detail: Dict[str, Any]) -> Optional[str]:
    """Latest text after MARK in comments or block reasons (the marker must lead)."""
    texts = [(c.get("created_at") or 0, c.get("body") or "") for c in detail.get("comments") or []]
    texts += [(e.get("created_at") or 0, (e.get("payload") or {}).get("reason") or "")
              for e in detail.get("events") or [] if e.get("kind") == "blocked"]
    hits = [t.strip() for _, t in sorted(texts, key=lambda x: x[0]) if str(t).strip().startswith(MARK)]
    return hits[-1][len(MARK):].strip() if hits else None


def _card_fingerprint(detail: Dict[str, Any], action: str) -> str:
    """Changes when someone other than the owner replies or re-marks the card (the owner's own comment doesn't)."""
    others = [[c.get("author"), c.get("body"), c.get("created_at")]
              for c in detail.get("comments") or [] if c.get("author") != AUTHOR]
    return _sha(json.dumps([action, others], ensure_ascii=False, sort_keys=True))


def read_needs_you() -> List[Dict[str, Any]]:
    data = _json_out(run_cmd(hermes("kanban", "list", "--status", "blocked", "--json")))
    if isinstance(data, dict):
        data = data.get("tasks") or data.get("cards") or data.get("items") or []
    cards = [c for c in data
             if str(c.get("status", "blocked")).lower() == "blocked"
             and _ID_RE["needs_you"].match(str(c.get("id") or "").strip())]

    # Each `kanban show` can take seconds; serially a handful of cards would exceed the host's request
    # timeout. Fetch the details in parallel (order preserved).
    def _show(card):
        try:
            return _json_out(run_cmd(hermes("kanban", "show", str(card.get("id")).strip(), "--json")))
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
            return None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(cards)))) as pool:
        details = list(pool.map(_show, cards))

    items = []
    for card, detail in zip(cards, details):
        cid = str(card.get("id") or "").strip()
        if detail is None:
            continue
        action = card_action(detail)
        if not action:
            continue
        task = detail.get("task") or card
        comments = detail.get("comments") or []
        stamps = [c.get("created_at") or 0 for c in comments] + \
                 [e.get("created_at") or 0 for e in detail.get("events") or []]
        notes = [{"at": c.get("created_at"), "text": clean(c.get("body"))}
                 for c in comments if c.get("author") == AUTHOR]
        items.append({
            "id": cid, "kind": "needs_you", "title": short(task.get("title") or card.get("title"), 160),
            "summary": short(action), "created_at": task.get("created_at") or card.get("created_at"),
            "updated_at": max(stamps) if stamps else task.get("created_at"),
            "notes": notes, "pending": None, "source": {"type": "card", "id": cid},
            "fingerprint": _card_fingerprint(detail, action),
        })
    return items


def card_still_marked(cid: str) -> bool:
    """Fresh check right before a background write: still blocked and still marked for the owner."""
    try:
        detail = _json_out(run_cmd(hermes("kanban", "show", cid, "--json")))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return False
    task = detail.get("task") or {}
    if str(task.get("status", "blocked")).lower() != "blocked":
        return False
    return bool(card_action(detail))


# ── source 2: the tasks snapshot (Life · Tasks) ─────────────────────────────────────────────
# A tasks agent writes the open tasks of every list (id, list, list_id, title, due?, notes?, updated).
# The board only reads it; notes come only with the expand (GET /item/life/<id>).

def _load_tasks_snapshot() -> Optional[Dict[str, Any]]:
    return _read_json(TASKS_PATH)


def _due(s: Any):
    try:
        return datetime.strptime(str(s or "")[:10], "%Y-%m-%d").date() if s else None
    except ValueError:
        return None


def _due_label(d, today) -> str:
    if d < today:
        return f"Overdue · {_date_label(d)}"
    if d == today:
        return "Today"
    if (d - today).days == 1:
        return "Tomorrow"
    return f"{WEEKDAYS[d.weekday()]} {_date_label(d)}"


def _valid_tasks(data: Dict[str, Any]) -> List[tuple]:
    seen, out = set(), []
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        tid = str(raw.get("id") or "")
        if not _ID_RE["life"].match(tid) or tid in seen:
            continue
        seen.add(tid)
        out.append((tid, raw))
    return out


def _empty_life(status: str, message: str) -> Dict[str, Any]:
    return {"status": status, "message": message, "items": [], "generated_at": None, "stale": False,
            "truncated": False}


def read_life() -> Dict[str, Any]:
    """Open tasks from the snapshot, by due date (dateless last). No notes here: expand only."""
    data = _load_tasks_snapshot()
    if data is None:
        return _empty_life("missing", TASKS_MISSING)
    today = datetime.fromtimestamp(now(), timezone.utc).astimezone(LOCAL_TZ).date()
    gen = short(data.get("generated_at"), 40) or None
    gen_ts = _iso_to_ts(gen) if gen else None
    items = []
    for tid, raw in _valid_tasks(data):
        d = _due(raw.get("due"))
        lst = short(raw.get("list"), 80)
        label = _due_label(d, today) if d else ""
        items.append({
            "id": tid, "kind": "life", "title": short(raw.get("title"), 160) or UNTITLED,
            "summary": " · ".join(x for x in (label, lst) if x),
            "due": d.isoformat() if d else None, "due_label": label, "overdue": bool(d and d < today),
            "list": lst, "list_id": short(raw.get("list_id"), 200),
            "has_detail": bool(str(raw.get("notes") or "").strip()),
            "created_at": None, "updated_at": _iso_to_ts(raw.get("updated")),
            "notes": [], "notes_count": 0,
            "fingerprint": _sha(json.dumps(raw, ensure_ascii=False, sort_keys=True)),
            "source": {"type": "file", "path": str(TASKS_PATH)},
            "_sort": (d is None, d.isoformat() if d else "", lst, short(raw.get("title"), 160), tid),
        })
    items.sort(key=lambda i: i["_sort"])
    items = items[:TASKS_MAX]
    for it in items:
        it.pop("_sort")
    lists = data.get("lists") if isinstance(data.get("lists"), list) else []
    return {"status": "ok" if items else "empty", "message": "" if items else TASKS_EMPTY, "items": items,
            "generated_at": gen, "stale": gen_ts is None or now() - gen_ts > SNAPSHOT_STALE_S,
            "truncated": any(isinstance(tl, dict) and tl.get("truncated") is True for tl in lists)}


def life_details(item_id: str) -> Dict[str, Any]:
    data = _load_tasks_snapshot()
    for tid, raw in (_valid_tasks(data) if data else []):
        if tid == item_id:
            return {"id": tid, "body": clean_multiline(raw.get("notes"), DETAIL_MAX)}
    raise KeyError(item_id)


# ── source 3: the insights snapshot (Life · Insights) ───────────────────────────────────────

def _load_insights() -> Optional[Dict[str, Any]]:
    return _read_json(INSIGHTS_PATH)


def _valid_insights(data: Dict[str, Any]) -> List[tuple]:
    seen, out = set(), []
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        iid, ik = str(raw.get("id") or ""), str(raw.get("kind") or "")
        if not _ID_RE["insights"].match(iid) or ik not in INSIGHT_KINDS or iid in seen:
            continue
        title = short(raw.get("title"), 160)
        if not title:
            continue
        seen.add(iid)
        out.append((iid, ik, title, raw))
    return out


def read_insights() -> Dict[str, Any]:
    data = _load_insights()
    if data is None:
        return {"status": "missing", "items": [], "message": INSIGHTS_MISSING,
                "generated_at": None, "data_freshness": ""}
    try:
        mtime = Path(INSIGHTS_PATH).stat().st_mtime
    except OSError:
        mtime = None
    items = []
    for iid, ik, title, raw in _valid_insights(data):
        items.append({
            "id": iid, "kind": "insights", "insight_kind": ik, "insight_label": INSIGHT_KINDS[ik],
            "title": title, "summary": short(raw.get("summary")),
            "has_detail": bool(clean(raw.get("detail"))),  # the detail itself only on expand
            "created_at": None, "updated_at": mtime,
            "fingerprint": _sha(json.dumps(raw, ensure_ascii=False, sort_keys=True)),
            "source": {"type": "file", "path": str(INSIGHTS_PATH)},
        })
    return {
        "status": "ok" if items else "empty", "items": items, "message": "" if items else INSIGHTS_EMPTY,
        "generated_at": short(data.get("generated_at"), 40) or None,
        "data_freshness": short(data.get("data_freshness"), 240),
    }


def insights_details(item_id: str) -> Dict[str, Any]:
    data = _load_insights()
    for iid, _ik, _t, raw in (_valid_insights(data) if data else []):
        if iid == item_id:
            return {"id": iid, "detail": clean_multiline(raw.get("detail"), DETAIL_MAX)}
    raise KeyError(item_id)


# ── source 4: the calendar snapshot (Life · Calendar) ───────────────────────────────────────

def _parse_when(s: Any) -> Optional[tuple]:
    """'YYYY-MM-DD' -> (date, None); an ISO dateTime -> (local date, local datetime)."""
    s = str(s or "").strip()
    try:
        if "T" not in s:
            return datetime.strptime(s, "%Y-%m-%d").date(), None
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(LOCAL_TZ)
        return dt.date(), dt
    except ValueError:
        return None


def _day_label(d, today) -> str:
    rel = "Today" if d == today else "Tomorrow" if (d - today).days == 1 else ""
    return f"{rel + ' · ' if rel else ''}{WEEKDAYS[d.weekday()]} {_date_label(d)}"


def _empty_calendar(status: str, message: str) -> Dict[str, Any]:
    return {"status": status, "message": message, "items": [], "days": [], "generated_at": None,
            "stale": False, "today_count": 0}


def read_calendar() -> Dict[str, Any]:
    """Today + CALENDAR_DAYS from the snapshot, grouped by local day. Never logs the content."""
    data = _read_json(CALENDAR_PATH)
    if data is None:
        return _empty_calendar("missing", CALENDAR_MISSING)
    now_dt = datetime.fromtimestamp(now(), timezone.utc).astimezone(LOCAL_TZ)
    today = now_dt.date()
    last = today + timedelta(days=CALENDAR_DAYS)
    gen = short(data.get("generated_at"), 40) or None
    gen_ts = _iso_to_ts(gen) if gen else None
    items, seen = [], set()
    for raw in data["items"]:
        if not isinstance(raw, dict):
            continue
        eid = clean(raw.get("id"))[:200]
        st, en = _parse_when(raw.get("start")), _parse_when(raw.get("end") or raw.get("start"))
        if not eid or eid in seen or not st or not en:
            continue
        all_day = st[1] is None
        # An all-day end date is exclusive.
        end_day = en[0] - timedelta(days=1) if all_day and en[0] > st[0] else en[0]
        if end_day < today or st[0] > last:
            continue  # outside today..+7
        if not all_day and en[1] and en[1] <= now_dt and st[0] < today:
            continue
        seen.add(eid)
        day = max(st[0], today)  # started earlier and still on: shown under today
        if all_day:
            when = f"Until {_date_label(end_day)}" if end_day > day else "All day"
            past = False
        else:
            if st[0] < day:
                when = f"Until {en[1].strftime('%H:%M')}" if en[0] == day else "Ongoing"
            else:
                when = st[1].strftime("%H:%M") + (f"–{en[1].strftime('%H:%M')}" if en[1] and en[1] > st[1] else "")
            past = bool(en[1] and en[1] <= now_dt)
        items.append({
            "id": eid, "kind": "calendar", "title": short(raw.get("title"), 160) or UNTITLED,
            "when": when, "location": short(raw.get("location"), 160), "all_day": all_day, "past": past,
            "day": day.isoformat(), "today": day == today,
            "_sort": (day.toordinal(), 0 if all_day else 1, st[1].timestamp() if st[1] else 0, eid),
        })
    items.sort(key=lambda i: i["_sort"])
    items = items[:CALENDAR_MAX]
    days: List[Dict[str, Any]] = []
    for it in items:
        it.pop("_sort")
        if not days or days[-1]["date"] != it["day"]:
            d = datetime.strptime(it["day"], "%Y-%m-%d").date()
            days.append({"date": it["day"], "label": _day_label(d, today), "today": d == today, "items": []})
        days[-1]["items"].append(it)
    return {"status": "ok" if items else "empty", "message": "" if items else CALENDAR_EMPTY,
            "items": items, "days": days, "generated_at": gen,
            "stale": gen_ts is None or now() - gen_ts > CALENDAR_STALE_S,
            "today_count": sum(1 for i in items if i["today"])}


# ── source 5: the backlog file (To do / Someday) ────────────────────────────────────────────
# Markdown: top-level "- " bullets under the configured "## " headings. A bullet may carry a "session card":
#   - **Title** (about 20 minutes) **Why:** ... **What to do:** ... (about 20 minutes) — (opened 3 Jan): notes
# Items without both fields, in that order, are shown as plain text.

_BULLET = re.compile(r"^- (.*)$")
_BOLD_HEAD = re.compile(r"^\*\*(.+?)\*\*\s*(.*)$")
_OTHER_LIST = re.compile(r"^(\d+[.)]|[*+])\s+\S")


def _rest(text: str) -> str:
    return re.sub(r"^[\s—–:\-]+", "", text).strip()


_WHY = re.compile(r"\*\*\s*Why\s*:\s*\*\*", re.IGNORECASE)
_WHAT = re.compile(r"\*\*\s*What to do\s*:\s*\*\*", re.IGNORECASE)
_PAREN = re.compile(r"\(([^()]*)\)")
_DURATION = re.compile(r"\b(?:minutes?|mins?|hours?|hrs?)\b|\bsolo\b", re.IGNORECASE)
_META_SPLIT = re.compile(r"\s[—–]\s(?=\()")          # "... (about 20 minutes) — (opened 3 Jan): ..."
_CLOSED_TITLE = re.compile(r"[—-]\s*closed\s*$", re.IGNORECASE)
_CLOSED_REST = re.compile(r"^\(?\s*(closed|done|moved)\b", re.IGNORECASE)
_CARD_REF = re.compile(r"\bt_[0-9a-f]{8}\b")
_SESSION_REF = re.compile(r"\b\d{8}_\d{6}_[0-9a-f]{4,}\b")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_MD_LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)\)")
_FILE_LIKE = re.compile(r"^[\w.\-/\\: ]*[/\\][\w.\-/\\: ]+$|^[\w.\-]+\.(?:md|py|json|js|ts|mjs|yaml|yml|txt|ps1|html|css)$")
REF_MAX = 8


def _plain(text: str) -> str:
    return clean(text.replace("**", ""))


def session_fields(rest_raw: str) -> Optional[Dict[str, str]]:
    """First line only: ``**Why:** … **What to do:** … (duration)``. The duration in parentheses sits either
    before the fields or at the end of the "What to do" text; metadata follows after `` — (``. Returns None
    unless both fields are there, in that order: such an item is shown as plain text."""
    why_m, what_m = _WHY.search(rest_raw), _WHAT.search(rest_raw)
    if not why_m or not what_m or why_m.end() > what_m.start():
        return None
    pre = rest_raw[:why_m.start()]
    why = rest_raw[why_m.end():what_m.start()]
    what = rest_raw[what_m.end():]
    meta = _META_SPLIT.search(what)
    if meta:
        what = what[:meta.start()]
    duration = ""
    for src in (what, pre):          # the end of "What to do" first, then the form that precedes the fields
        hits = [m for m in _PAREN.finditer(src) if _DURATION.search(m.group(1))]
        if hits:
            m = hits[-1]
            duration = _plain(m.group(1))
            if src is what:
                what = what[:m.start()] + what[m.end():]
            break
    why, what = _plain(why), _plain(what)
    if not why or not what:
        return None
    return {"why": short(why, 320), "what": short(what, 420), "duration": short(duration, 80) if duration else ""}


def _norm_ref(ref: str) -> str:
    return ref.strip().rstrip(".,;:)").replace("\\", "/")


def item_refs(raw_lines: List[str]) -> Dict[str, List[str]]:
    """Kanban cards, session ids and files named anywhere in the item (first line and sub-lines)."""
    text = "\n".join(raw_lines)
    cards = list(dict.fromkeys(_CARD_REF.findall(text)))[:REF_MAX]
    sessions = list(dict.fromkeys(_SESSION_REF.findall(text)))[:REF_MAX]
    files: List[str] = []
    for ref in [m.group(1) for m in _CODE_SPAN.finditer(text)] + [m.group(1) for m in _MD_LINK.finditer(text)]:
        ref = _norm_ref(ref)
        if re.match(r"^[a-z][a-z0-9+.-]*://", ref, re.I) or not _FILE_LIKE.match(ref) or ref in files:
            continue
        if _CARD_REF.fullmatch(ref) or _SESSION_REF.fullmatch(ref):
            continue
        files.append(ref)
    return {"cards": cards, "sessions": sessions, "files": files[:REF_MAX]}


def _parse_items(text: str, sections: Sequence[str]):
    """Top-level bullets under `sections`. Returns (items, found_section, unparsed_lists)."""
    lines = text.splitlines()
    in_section, found_section, unparsed_lists = False, False, 0
    items: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None

    def close():
        nonlocal cur
        if cur:
            items.append(cur)
        cur = None

    for raw in lines:
        line = raw.rstrip()
        if line.startswith("## ") or line.startswith("# "):
            close()
            in_section = any(line.startswith(h) for h in sections)
            found_section = found_section or in_section
            continue
        if not in_section:
            continue
        if _OTHER_LIST.match(line):
            unparsed_lists += 1  # numbered / '*' lists: the format moved away from '- '
        m = _BULLET.match(line)
        if m:
            close()
            body = m.group(1).strip()
            b = _BOLD_HEAD.match(body)
            rest_raw = ""
            if b:
                title, rest_raw = b.group(1).strip(), b.group(2)
                rest = _rest(rest_raw)
                # An item marked closed ("— closed" / "(closed …") leaves the board; it stays in the file as history.
                if _CLOSED_TITLE.search(title.replace("**", "").strip()) or _CLOSED_REST.match(rest.strip()):
                    continue
            else:
                if body.startswith("(") and "closed" in body[:12].lower() or body.startswith("~~"):
                    continue  # a closed note, not an item
                title, rest = body, ""
            title = clean(title.replace("**", ""))
            if not title:
                continue
            cur = {"title": title, "rest": clean(rest.replace("**", "")), "rest_raw": rest_raw,
                   "sub": [], "raw": [line]}
            continue
        if cur is not None and line.strip() and (raw.startswith(" ") or raw.startswith("\t")):
            depth = (len(raw) - len(raw.lstrip(" "))) // 2
            cur["sub"].append({"depth": max(0, depth - 1), "text": clean(line.strip().lstrip("-* ").replace("**", ""))})
            cur["raw"].append(line)
        elif cur is not None and line.strip():
            close()  # a paragraph ends the item
    close()

    out = []
    for it in items:
        title = it["title"]
        item = {
            "id": "bl-" + _sha(title)[:12], "kind": "todo", "title": short(title, 160),
            "summary": short(it["rest"]) if it["rest"] else "", "sub": it["sub"],
            "fingerprint": _sha("\n".join(it["raw"])),
        }
        session = session_fields(it["rest_raw"]) if it["rest_raw"] else None
        if session:
            item["session"] = session
            item["refs"] = item_refs(it["raw"])
        out.append(item)
    return out, found_section, unparsed_lists


def parse_backlog(text: str) -> Dict[str, Any]:
    """Items = top-level bullets under the working sections. Returns {status, items, message}."""
    out, found_section, unparsed_lists = _parse_items(text, BACKLOG_SECTIONS)
    if out:
        return {"status": "ok", "items": out, "message": ""}
    if found_section and not unparsed_lists:
        # The sections are there and hold no list at all: a genuinely empty backlog.
        return {"status": "empty", "items": [], "message": BACKLOG_EMPTY}
    return {"status": "structure_changed", "items": [], "message": STRUCTURE_CHANGED}


def parse_someday(text: str) -> Dict[str, Any]:
    """The parked list. A missing heading or an empty list is simply an empty list."""
    out, _, _ = _parse_items(text, (SOMEDAY_HEADING,))
    for it in out:
        it["kind"] = "someday"
    return {"status": "ok" if out else "empty", "items": out, "message": "" if out else SOMEDAY_EMPTY}


def _read_backlog(parse: Callable[[str], Dict[str, Any]]) -> Dict[str, Any]:
    if BACKLOG_PATH is None:
        return {"status": "missing", "items": [], "message": BACKLOG_UNSET}
    try:
        text = Path(BACKLOG_PATH).read_text(encoding="utf-8")
        mtime = Path(BACKLOG_PATH).stat().st_mtime
    except OSError:
        return {"status": "error", "items": [], "message": BACKLOG_UNREADABLE}
    parsed = parse(text)
    for it in parsed["items"]:
        it["updated_at"] = mtime
        it["created_at"] = None
        it["source"] = {"type": "file", "path": str(BACKLOG_PATH)}
    return parsed


def read_todo() -> Dict[str, Any]:
    return _read_backlog(parse_backlog)


def read_someday() -> Dict[str, Any]:
    return _read_backlog(parse_someday)


# ── board assembly ───────────────────────────────────────────────────────────────────────────
# Only the Kanban read is expensive (one CLI call per card), so only it is cached. Files and the
# pending overlay are read on every request: a background action's status shows up on the next poll.

_cache: Dict[str, Any] = {"at": 0.0, "needs": None, "error": None}
_cache_lock = threading.Lock()      # guards the dict only; held for microseconds
_refresh_lock = threading.Lock()    # serializes the slow Kanban read; POSTs never take it

# Each `hermes kanban` CLI call can cost many seconds, so list + parallel shows may exceed the host's request
# timeout. The read runs in a background thread; a request waits at most NEEDS_WAIT_S for it and otherwise
# answers with the last list (stale-while-revalidate).
NEEDS_WAIT_S = 20.0
_refresh_done = threading.Event()
_refresh_done.set()


def _refresh_needs() -> None:
    try:
        with _refresh_lock:
            try:
                needs, err = read_needs_you(), None
            except Exception as exc:  # noqa: BLE001
                needs, err = [], clean(exc)
            with _cache_lock:
                _cache.update(at=now(), needs=needs, error=err)
    finally:
        _refresh_done.set()


def _needs_raw(fresh: bool = False, wait_s: Optional[float] = None) -> Dict[str, Any]:
    with _cache_lock:
        stale = fresh or _cache["needs"] is None or now() - _cache["at"] >= CACHE_TTL_S
    if stale:
        with _cache_lock:
            start = _refresh_done.is_set()
            if start:
                _refresh_done.clear()
        if start:
            threading.Thread(target=_refresh_needs, name=PLUGIN_NAME + "-needs", daemon=True).start()
        _refresh_done.wait(NEEDS_WAIT_S if wait_s is None else wait_s)
    with _cache_lock:
        return {"items": copy.deepcopy(_cache["needs"] or []), "error": _cache["error"]}


def _last_needs() -> List[Dict[str, Any]]:
    """The card list the UI was last shown (any age); built once if there is none yet."""
    with _cache_lock:
        known = _cache["needs"]
    if known is None:
        return _needs_raw()["items"]
    return copy.deepcopy(known)


def forget_cache() -> None:
    with _cache_lock:
        _cache.update(at=0.0)  # keep the last list for id validation; just force a re-read


def reset_cache() -> None:
    """Drop everything, including the last card list (tests; a fresh process starts this way)."""
    with _cache_lock:
        _cache.update(at=0.0, needs=None, error=None)


def _public_pending(p: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not p:
        return None
    return {k: v for k, v in p.items() if k not in ("fingerprint", "item_title")}


def _overlay(items: List[Dict[str, Any]], kind: str, state: Dict[str, Any], local_notes: bool = True) -> bool:
    """Attach note history + pending; drop a waiting pending once the item's content changed or the item
    is gone from its source (the owner agent applied it). Returns dirty."""
    dirty = False
    pend = state.setdefault("pending", {})
    notes = state.get("notes", {})
    for it in items:
        k = _key(kind, it["id"])
        if local_notes:
            it["notes"] = list(notes.get(k, []))
        p = pend.get(k)
        if p and p.get("status", "waiting") in ("waiting", "done") and p.get("fingerprint") != it.get("fingerprint"):
            pend.pop(k, None)
            dirty, p = True, None
        it["pending"] = _public_pending(p)
        if p:
            it["updated_at"] = max(filter(None, [it.get("updated_at"), p.get("at")]), default=None)
        it.pop("fingerprint", None)
    live = {_key(kind, it["id"]) for it in items}
    for k in [k for k in pend if k.startswith(kind + ":") and k not in live]:
        if pend[k].get("status") == "sending":
            continue  # the worker still owns it (e.g. an archive in flight)
        pend.pop(k)
        dirty = True
    return dirty


def build_board(fresh: bool = False) -> Dict[str, Any]:
    try:
        life = read_life()
        life["error"] = None
    except Exception:  # noqa: BLE001 - a broken snapshot never breaks the board, never echoes content
        life = {**_empty_life("missing", TASKS_MISSING), "error": None}
    needs_raw = _needs_raw(fresh)
    needs = needs_raw["items"]
    todo = read_todo()
    someday = read_someday()
    try:
        insights = read_insights()
    except Exception:  # noqa: BLE001 - never echo the insights content
        insights = {"status": "missing", "items": [], "message": INSIGHTS_MISSING, "generated_at": None,
                    "data_freshness": ""}
    try:
        calendar = read_calendar()
    except Exception:  # noqa: BLE001 - a broken snapshot never breaks the board, never echoes content
        calendar = _empty_calendar("missing", CALENDAR_MISSING)
    with _state_lock:
        state = _load_state()
        # Life: the owner's own notes (kept here, like the insights' notes) come only with the expand.
        dirty = _overlay(life["items"], "life", state, local_notes=False)
        for it in life["items"]:
            it["notes_count"] = len(state.get("notes", {}).get(_key("life", it["id"]), []))
        dirty = _overlay(insights["items"], "insights", state) or dirty
        dirty = _overlay(needs, "needs_you", state, local_notes=False) or dirty
        dirty = _overlay(todo["items"], "todo", state) or dirty
        dirty = _overlay(someday["items"], "someday", state) or dirty
        if dirty:
            _save_state(state)
    return {
        "version": VERSION, "generated_at": now(),
        "config": {"title": TITLE, "sections": list(SECTIONS)},
        "recent": get_recent()["items"],
        "life": life,
        "insights": insights,
        # Read-only: no pending overlay, no actions, never in the statusbar count.
        "calendar": calendar,
        "needs_you": {"items": needs, "error": needs_raw["error"]},
        "todo": {"items": todo["items"], "status": todo["status"], "message": todo["message"]},
        # Parked items, collapsed at the bottom; never part of "count".
        "someday": {"items": someday["items"], "status": someday["status"], "message": someday["message"]},
        # The statusbar count: open tasks + "Needs you". Never the insights, never the backlog.
        "count": len(life["items"]) + len(needs),
    }


def board(fresh: bool = False) -> Dict[str, Any]:
    return build_board(fresh)


def _raw_items(kind: str) -> List[Dict[str, Any]]:
    if kind == "life":
        return read_life()["items"]
    if kind == "todo":
        return read_todo()["items"]
    if kind == "someday":
        return read_someday()["items"]
    if kind == "insights":
        return read_insights()["items"]
    return _last_needs()


def _current(kind: str, item_id: str) -> Dict[str, Any]:
    """The item (with fingerprint), only if it is in the current list. Fast: no CLI for files;
    needs_you is checked against the last list shown, and re-checked by the worker before writing."""
    if kind not in _ID_RE:
        raise HTTPException(404, "Unknown item kind")
    if not isinstance(item_id, str) or not _ID_RE[kind].match(item_id):
        raise HTTPException(400, "Invalid id")
    for it in _raw_items(kind):
        if it["id"] == item_id:
            return it
    raise HTTPException(404, "Item not found in the current list")


def _text(body: Dict[str, Any]) -> str:
    text = str((body or {}).get("text") or "").replace("\r\n", "\n").strip()
    text = _BIDI.sub("", text)
    if not text:
        raise HTTPException(400, "Text is required")
    if len(text) > NOTE_MAX:
        raise HTTPException(400, f"Text is longer than {NOTE_MAX} characters")
    return text


# ── routing a change to the owning agent (life -> tasks, insights -> insights, todo -> orchestrator) ──

# kind -> (kanban assignee, display name of the owner)
_OWNER = {"life": (ASSIGNEE_TASKS, "tasks agent"), "insights": (ASSIGNEE_INSIGHTS, "insights agent"),
          "todo": (ASSIGNEE_ORCHESTRATOR, "orchestrator"), "needs_you": ("kanban", "orchestrator")}
_KIND_NOUN = {"life": "task", "insights": "insight", "todo": "backlog item"}


def owner_assignee(kind: str) -> str:
    """Kanban assignee for a closure request on this kind of item (life -> tasks agent, else orchestrator)."""
    return ASSIGNEE_TASKS if kind == "life" else ASSIGNEE_ORCHESTRATOR


def _request_body(kind: str, item_id: str, title: str, action: str, text: str,
                  meta: Optional[Dict[str, Any]] = None) -> str:
    meta = meta or {}
    if kind == "life":
        where = (f"Task `{item_id}` in list \"{meta.get('list') or '?'}\" "
                 f"(list id `{meta.get('list_id') or '?'}`" + (f", due {meta['due']}" if meta.get("due") else "") + ")")
        how = ("Apply it with your own tasks tooling (update / complete). Afterwards refresh your snapshot so the "
               "board updates immediately (otherwise on your next scheduled run).")
        drop = ("The owner asked to remove the task from the list: mark it completed (reversible), "
                "do not delete it, unless their reason says otherwise.")
        until = "the task changes or disappears from the snapshot"
    elif kind == "insights":
        where = f"Insight `{item_id}` in your insights snapshot"
        how = "Update the snapshot on your next write, without raw source data."
        drop = "Remove the insight from the snapshot on your next write (or update it to show it was handled)."
        until = "the insight changes or disappears from the snapshot"
    else:
        where = f"Backlog item \"{title}\" in the backlog file"
        how = "Update the backlog file through your usual change process, with tests."
        drop = "Move the item to the closed section; do not delete it from the file."
        until = "its content in the file changes"
    lines = [f"Request from the owner via {TITLE} ({PLUGIN_NAME} plugin), {datetime.now().strftime('%Y-%m-%d %H:%M')}.", "",
             f"Item: {where}", f"Title: {title}", ""]
    if action == "note" and kind == "life":
        lines += ["Requested change: the owner wrote a note / update on the task. If it is an update (for example "
                  "a new date, or that it is done), apply it; otherwise append the text to the end of the task's "
                  "notes without deleting what is there:", "", text]
    elif action == "note":
        lines += ["Requested change: add this note / status update, worded exactly like this:", "", text]
    else:
        lines += [f"Requested change: {drop}"] + (["", "Reason given by the owner:", text] if text else [])
    status = SENT_TO_TASKS if kind == "life" else "Waiting for update"
    lines += ["", f"How: {how}", f"The item shows as \"{status}\" on the board until {until}."]
    return "\n".join(lines)


def idempotency_key(kind: str, item_id: str, action: str, text: str) -> str:
    return PLUGIN_NAME + ":" + _sha(f"{kind}|{item_id}|{action}|{text}")[:32]


def _create_argv(kind: str, item_id: str, title: str, action: str, text: str,
                 meta: Optional[Dict[str, Any]] = None) -> List[str]:
    assignee, _ = _OWNER[kind]
    verb = "Note on" if action == "note" else "Removal of"
    card_title = f"{TITLE}: {verb} {_KIND_NOUN[kind]} — {short(title, 70)}"
    return hermes("kanban", "create", card_title, "--body", _request_body(kind, item_id, title, action, text, meta),
                  "--assignee", assignee, "--idempotency-key", idempotency_key(kind, item_id, action, text),
                  "--created-by", PLUGIN_NAME, "--json")


# ── the background worker: one thread, FIFO, bounded ─────────────────────────────────────────

class _ActionWorker:
    def __init__(self, maxsize: int):
        self.q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=maxsize)
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()

    def _ensure(self) -> None:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name=PLUGIN_NAME + "-actions", daemon=True)
                self._thread.start()

    def submit(self, job: Dict[str, Any]) -> None:
        self._ensure()
        self.q.put_nowait(job)  # raises queue.Full when the bounded queue is full

    def _loop(self) -> None:
        while True:
            job = self.q.get()
            try:
                _execute(job)
            except Exception as exc:  # noqa: BLE001 - a crash must become a visible "failed", never kill the loop
                _finish(job, ok=False, error=clean(exc) or "Unexpected error")
            finally:
                self.q.task_done()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Tests/doctor: block until the queue is drained."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.q.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return False


WORKER = _ActionWorker(QUEUE_MAX)


def wait_idle(timeout: float = 10.0) -> bool:
    return WORKER.wait_idle(timeout)


def _execute(job: Dict[str, Any]) -> None:
    if job.get("reconcile"):
        try:
            with _RECONCILE_STORE.process_lock(reconcile_path().with_suffix(".lock")):
                routes = _load_sibling("reconcile_routes")
                _RECONCILE_STORE.Journal(reconcile_path()).flush(
                    lambda op, key, parents: routes.send_owner(op, key, parents, run_cmd, hermes, owner_assignee),
                    now=now())
        except Exception:
            # The outbox remains durable and queued; a scheduled tick retries with the same key.
            # Never pass this job to the legacy _finish (it has no item/note fields).
            return
        return
    kind, item_id, action, text = job["kind"], job["item_id"], job["action"], job["text"]
    if kind == "needs_you":
        if not card_still_marked(item_id):
            _finish(job, ok=False, error="The card is no longer waiting on you")
            return
        argv = hermes("kanban", "comment", item_id, text, "--author", AUTHOR) if action == "note" \
            else hermes("kanban", "archive", item_id)  # reversible; never --rm
        proc = run_cmd(argv)
        if proc.returncode != 0:
            _finish(job, ok=False, error=short(proc.stderr or proc.stdout or f"exit {proc.returncode}", 200))
            return
        _finish(job, ok=True, card_id=item_id)
        return
    proc = run_cmd(_create_argv(kind, item_id, job["item_title"], action, text, job.get("item_meta")))
    if proc.returncode != 0:
        _finish(job, ok=False, error=short(proc.stderr or proc.stdout or f"exit {proc.returncode}", 200))
        return
    try:
        card_id = str(json.loads(proc.stdout).get("id") or "")
    except (ValueError, AttributeError):
        card_id = ""
    _finish(job, ok=True, card_id=card_id)


def _finish(job: Dict[str, Any], ok: bool, card_id: str = "", error: str = "") -> None:
    k = _key(job["kind"], job["item_id"])
    with _state_lock:
        state = _load_state()
        p = state.get("pending", {}).get(k)
        if p and p.get("op") == job["op"]:
            if ok:
                label = SENT_TO_TASKS if job["kind"] == "life" else f"Waiting for {p.get('owner')}"
                p.update(status="waiting", label=label, card_id=card_id, error="")
            else:
                p.update(status="failed", label=LABEL_FAILED, error=error)
        for n in state.get("notes", {}).get(k, []):
            if n.get("op") == job.get("note_op"):
                n["card_id"] = card_id if ok else ""
        _save_state(state)
    if ok:
        forget_cache()


def enqueue(kind: str, item: Dict[str, Any], action: str, text: str, retry_of: Optional[Dict[str, Any]] = None
            ) -> Dict[str, Any]:
    """Mark pending (sending) right away and hand the CLI call to the worker. Returns immediately.
    ``retry_of`` is the failed pending being retried: it keeps its note-history entry."""
    k = _key(kind, item["id"])
    _, owner_label = _OWNER[kind]
    op = uuid.uuid4().hex[:12]
    note_op = (retry_of or {}).get("note_op") or op
    job = {"op": op, "note_op": note_op, "kind": kind, "item_id": item["id"], "action": action, "text": text,
           "item_title": item.get("title") or "",
           "item_meta": {k: item.get(k) for k in ("list", "list_id", "due") if item.get(k)}}
    with _state_lock:
        state = _load_state()
        pend = state.setdefault("pending", {})
        prev = pend.get(k)
        if prev and prev.get("status") == "sending":
            raise HTTPException(409, "The previous action on this item is still being sent")
        pending = {"op": op, "note_op": note_op, "action": action, "text": text, "status": "sending",
                   "label": LABEL_SENDING, "owner": owner_label, "card_id": "", "error": "", "at": now(),
                   "fingerprint": item.get("fingerprint"), "item_title": job["item_title"]}
        pend[k] = pending
        note = None
        # needs_you notes are the card's own comments; the others are kept here (the owner's own text).
        if retry_of is None and kind != "needs_you":
            note = {"at": now(), "op": note_op, "card_id": "",
                    "text": text if action == "note" else ("Removal request" + (f": {text}" if text else ""))}
            state.setdefault("notes", {}).setdefault(k, []).append(note)
        _save_state(state)
        try:
            WORKER.submit(job)
        except queue.Full:
            if prev is None:
                pend.pop(k, None)
            else:
                pend[k] = prev
            if note is not None:
                state["notes"][k].remove(note)
            _save_state(state)
            raise HTTPException(503, "Too many actions are queued; try again in a moment")
    return {"ok": True, "queued": True, "routed_to": _OWNER[kind][0], "pending": _public_pending(pending)}


# ── routes ───────────────────────────────────────────────────────────────────────────────────

@router.get("/board")
def get_board(fresh: bool = False) -> Dict[str, Any]:
    return board(fresh=fresh)


@router.get("/item/{kind}/{item_id}")
def get_item(kind: str, item_id: str) -> Dict[str, Any]:
    item = dict(_current(kind, item_id))
    item.pop("fingerprint", None)
    try:
        if kind == "life":
            with _state_lock:
                mine = list(_load_state().get("notes", {}).get(_key("life", item_id), []))
            return {**item, **life_details(item_id), "notes": mine, "notes_count": len(mine)}
        if kind == "insights":
            return {**item, **insights_details(item_id)}
    except KeyError:
        raise HTTPException(404, "Item not found")
    return item


def _refuse_secret(kind: str, text: str) -> None:
    """Life text goes to another agent and may land in an external task list: refuse secret-like text now."""
    if kind == "life" and any(p.search(text) for p in _SECRET):
        raise HTTPException(400, "The text looks like a secret (password / key / token) and was not saved")


@router.post("/item/{kind}/{item_id}/note")
def post_note(kind: str, item_id: str, body: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    _not_someday(kind)
    text = _text(body)
    item = _current(kind, item_id)
    _refuse_secret(kind, text)
    return enqueue(kind, item, "note", text)


@router.post("/item/{kind}/{item_id}/delete")
def post_delete(kind: str, item_id: str, body: Dict[str, Any] = Body(default={})) -> Dict[str, Any]:
    _not_someday(kind)
    reason = _BIDI.sub("", str((body or {}).get("text") or "")).strip()[:NOTE_MAX]
    item = _current(kind, item_id)
    _refuse_secret(kind, reason)
    return enqueue(kind, item, "delete", reason)


@router.post("/item/{kind}/{item_id}/retry")
def post_retry(kind: str, item_id: str) -> Dict[str, Any]:
    _not_someday(kind)
    item = _current(kind, item_id)
    with _state_lock:
        p = _load_state().get("pending", {}).get(_key(kind, item_id))
    if not p or p.get("status") != "failed":
        raise HTTPException(409, "There is no failed action to retry")
    # Same action + text -> same idempotency key, so a retry can never create a duplicate card.
    return enqueue(kind, item, p.get("action") or "note", p.get("text") or "", retry_of=p)


# ── "Defer to someday" / "Restore" ───────────────────────────────────────────────────────────
# A local, reversible file move done right here (no card to an agent), by the optional backlog tool
# (JD_BACKLOG_TOOL; a reference implementation ships in tools/backlog_tool.py). The tool moves the whole block
# byte for byte, writes a ``<file>.bak-*`` backup first, and refuses to guess (conflict -> 409). The "before
# image" of a deferred block is kept in state.json so that "Restore" puts it back where it was.

_backlog_lock = threading.Lock()


def _not_someday(kind: str) -> None:
    if kind == "someday":
        raise HTTPException(400, "Parked items take no notes or removal; they can only be restored")


def _mover():
    tool = Path(BACKLOG_TOOL) if BACKLOG_TOOL else None
    if tool is None or not tool.is_file():
        raise HTTPException(503, "The backlog move tool was not found (set JD_BACKLOG_TOOL)")
    spec = _import_util.spec_from_file_location("owner_board_backlog_tool", tool)
    if spec is None or spec.loader is None:
        raise HTTPException(503, "The backlog move tool could not be loaded")
    module = _import_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "defer_block"):
        raise HTTPException(503, "The backlog move tool does not support parking items")
    return module


def _bullets_in(text: str, sections: Sequence[str]):
    """(heading line, bullet line) for every top-level bullet under `sections`, in file order."""
    section = None
    for raw in text.split("\n"):
        line = raw.rstrip()
        if line.startswith("# ") or line.startswith("## "):
            section = line if any(line.startswith(h) for h in sections) else None
        elif section and line.startswith("- "):
            yield section, line


def _title_of_bullet(line: str) -> str:
    body = line[2:].strip()
    b = _BOLD_HEAD.match(body)
    return clean((b.group(1) if b else body).replace("**", ""))


def _locate(text: str, sections: Sequence[str], item_id: str):
    hits = [(sec, line) for sec, line in _bullets_in(text, sections)
            if "bl-" + _sha(_title_of_bullet(line))[:12] == item_id]
    if not hits:
        raise HTTPException(404, "Item not found in the current list")
    if len(hits) > 1:
        raise HTTPException(409, "Several items share this title; refusing to move by guesswork")
    return hits[0]


def _move(kind_from: str, item_id: str, action: str) -> Dict[str, Any]:
    if BACKLOG_PATH is None:
        raise HTTPException(503, BACKLOG_UNSET)
    if not _ID_RE["todo"].match(item_id or ""):
        raise HTTPException(400, "Invalid id")
    mover = _mover()
    sections = BACKLOG_SECTIONS if kind_from == "todo" else (SOMEDAY_HEADING,)
    with _backlog_lock:
        try:
            text = Path(BACKLOG_PATH).read_text(encoding="utf-8")
        except OSError:
            raise HTTPException(503, BACKLOG_UNREADABLE)
        section, first = _locate(text, sections, item_id)
        try:
            if action == "defer":
                before = mover.before_image(text, section, first)
                mover.apply_file(BACKLOG_PATH, "defer", before)
                with _state_lock:
                    state = _load_state()
                    state.setdefault("someday", {})[item_id] = {"before": before, "at": now()}
                    _save_state(state)
            else:
                with _state_lock:
                    saved = (_load_state().get("someday") or {}).get(item_id, {}).get("before")
                done = False
                if isinstance(saved, dict):
                    try:
                        mover.apply_file(BACKLOG_PATH, "undefer", saved)
                        done = True
                    except mover.BacklogConflict:
                        done = False        # the block or its old neighbour changed: fall back to the top
                if not done:
                    home = next((l.rstrip() for l in text.split("\n")
                                 if any(l.startswith(h) for h in BACKLOG_SECTIONS[:1])), BACKLOG_SECTIONS[0])
                    derived = mover.before_image(text, section, first)
                    derived.update(section=home, anchor_prev=None, offset=None, gap_after=1)
                    mover.apply_file(BACKLOG_PATH, "undefer", derived)
                with _state_lock:
                    state = _load_state()
                    if (state.get("someday") or {}).pop(item_id, None) is not None:
                        _save_state(state)
        except mover.BacklogConflict as exc:
            raise HTTPException(409, f"The backlog changed since it was loaded ({exc}); refresh and try again")
    forget_cache()
    return {"ok": True, "moved": "someday" if action == "defer" else "todo", "id": item_id}


@router.post("/item/todo/{item_id}/defer")
def post_defer(item_id: str) -> Dict[str, Any]:
    return _move("todo", item_id, "defer")


@router.post("/item/someday/{item_id}/restore")
def post_restore(item_id: str) -> Dict[str, Any]:
    return _move("someday", item_id, "undefer")
