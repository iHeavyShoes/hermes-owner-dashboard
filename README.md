# Owner Dashboard (JD)

A personal, customizable dashboard that lives **inside the Hermes Desktop app**: one pane for everything
that is waiting on you.

JD is a **template, not a finished product**. It ships with a sensible default layout (a calendar, your tasks,
an insights feed, Kanban cards that need you, and a backlog), and every part of it is meant to be adapted to your
own sources, agents, labels and language.

> **Screenshot:** _placeholder, add `docs/screenshot.png` and reference it here._
>
> `![Owner Dashboard](docs/screenshot.png)`

## The idea

If you work with a team of AI agents, a lot of things end up waiting for *you*: a card an agent blocked on, a task
due today, a finding to look at, an item you parked for later. Normally they live in five tools.

JD collects them into **one internal pane inside Desktop**, in two columns:

| Column | Sections | Source |
|---|---|---|
| **Life** | Calendar, Tasks, Insights | Read-only JSON snapshots that other tools or agents write |
| **Agents** | Needs you, To do, Someday | Blocked Kanban cards you are tagged on, and a markdown backlog file |

A small status-bar chip shows how many things wait on you; click it for a compact popover, or open the full pane.

## Make it yours

Personalization is the central theme. Nothing about *who* you are, *which* agents you use or *where* your data
lives is hard-coded.

### 1. Choose which sources feed it (configuration only)

Each section reads one file or one command. Point it at yours with an environment variable
(see [`config.example.env`](config.example.env)); leave it unset and that section just shows as empty.

| Variable | Feeds | Default |
|---|---|---|
| `JD_TASKS_SNAPSHOT` | Life · Tasks | unset (section empty) |
| `JD_CALENDAR_SNAPSHOT` | Life · Calendar | unset |
| `JD_INSIGHTS_PATH` | Life · Insights | unset |
| `JD_BACKLOG_PATH` | Agents · To do / Someday | unset |
| `JD_BACKLOG_TOOL` | the park / restore action on backlog items | `tools/backlog_tool.py` |
| `JD_HERMES_HOME` | where JD keeps its own state file | the Hermes home (`~/.hermes`) |
| `JD_NEEDS_MARKER` | which blocked Kanban cards count as "needs you" | `#owner-only` |
| `JD_AUTHOR` | the author name on comments you write from the pane | `owner` |

### 2. Choose which agents receive your requests

JD never edits another agent's data. When you add a note to, or remove, a task / insight / backlog item, JD
creates a Kanban card for the agent that owns it. Set the receiving profiles:

| Variable | Receives | Default |
|---|---|---|
| `JD_ASSIGNEE_TASKS` | task changes | `tasks-agent` |
| `JD_ASSIGNEE_INSIGHTS` | insight changes | `insights-agent` |
| `JD_ASSIGNEE_ORCHESTRATOR` | backlog changes and session starts | `default` |

### 3. Choose sections, labels and language

* **Sections:** `JD_SECTIONS` is a comma-separated list; drop a name to hide that section
  (`calendar,life,insights,needs_you,todo,someday`).
* **Title:** `JD_TITLE`.
* **Backlog layout:** `JD_BACKLOG_SECTIONS` (`|`-separated headings the "To do" list reads) and
  `JD_SOMEDAY_HEADING`.
* **Labels and language:** every user-visible text on the Desktop side is in one table, `STRINGS` at the top of
  [`desktop/plugin.js`](desktop/plugin.js). Replace the values to relabel or translate the pane. The backend's
  messages are plain constants at the top of [`dashboard/plugin_api.py`](dashboard/plugin_api.py). Text direction is
  handled per item (`dir: 'auto'`), so right-to-left languages work.

### 4. Extend it in code: add a section or a source

1. **Reader (backend).** In `dashboard/plugin_api.py` write a `read_<thing>()` function that returns
   `{"status": "ok" | "empty" | "missing", "items": [...], "message": "..."}`. Look at `read_insights()` (a JSON
   snapshot) or `read_calendar()` (read-only, no actions) as a template. Use the `_read_json(path)` helper, so a
   missing or invalid file degrades to an empty section.
2. **Payload.** Add the key to `build_board()`, wrapped in a `try/except` so a broken source can never break the
   board, and add the section name to `ALL_SECTIONS`.
3. **Pane (Desktop).** In `desktop/plugin.js` add the name to `ALL_SECTIONS` and `STRINGS.kind`, then render a
   `Section` for it inside `Sections()`, guarded by `on('<name>')`. Reuse `List` / `Item` for actionable items or
   write a small read-only body like `CalendarBody`.
4. **Routing (optional).** If your items can take a note or a removal request, add the kind to `_OWNER` and
   `_ID_RE` in the backend; the request-to-card flow then works unchanged.
5. **Tests.** Add a fixture under `tests/fixtures/` and cases to `tests/test_backend.py` /
   `tests/js/plugin.test.mjs`.

## Architecture

```
Hermes Desktop --ctx.rest()--> /api/plugins/owner-board/*   (dashboard/plugin_api.py, FastAPI router)
   desktop/plugin.js                |
   (pane + status-bar chip)         +- read-only files: tasks, calendar, insights snapshots, backlog markdown
                                    +- `hermes kanban ...` (list / show / comment / archive / create), argv lists only
                                    +- <JD_HERMES_HOME>/owner-board/state.json  (pending requests + your notes)
```

### Backend routes (`dashboard/plugin_api.py`)

| Route | Purpose |
|---|---|
| `GET /board` | The whole board in one payload (`?fresh=true` bypasses the 20 s Kanban cache). Also carries `config` (title, enabled sections). |
| `GET /item/{kind}/{id}` | Expand one item. Private bodies (task notes, insight detail) are only ever returned here. |
| `POST /item/{kind}/{id}/note` | Add a note: a comment on a Kanban card, or a request card to the owning agent. |
| `POST /item/{kind}/{id}/delete` | Archive a card, or ask the owning agent to close/remove the item. Never deletes. |
| `POST /item/{kind}/{id}/retry` | Retry a failed request with the same idempotency key (never a duplicate card). |
| `POST /item/todo/{id}/defer`, `POST /item/someday/{id}/restore` | Park / restore a backlog item (local, reversible file move via the backlog tool). |
| `GET /recent`, `POST /reconcile/{op}/undo` | Recently closed items and one-click undo (a durable SQLite outbox, `dashboard/reconcile_store.py`). |

Actions never block: a POST validates against fast local reads, marks the item *sending*, and returns at once. A
single background worker runs the CLI calls in FIFO order from a bounded queue, then moves the item to *waiting* or
*failed (retry)*.

### Desktop pane (`desktop/plugin.js`)

A plain ES module (no build step) that imports only `@hermes/plugin-sdk`, `react` and `react/jsx-runtime`. It
registers a right-hand pane, a status-bar chip with a popover, and a command-palette entry. Items update
optimistically ("Sending…" then "Waiting for …" or "Failed — retry"). Styling uses theme variables only, no
hard-coded colors. Session cards on backlog items have a **Start** button that opens a new Desktop tab with a ready
brief for your orchestrator agent (as a draft: nothing is sent until you press Enter).

### Snapshot formats

All snapshots are JSON objects with an `items` array and an optional `generated_at` (ISO 8601); see
[`tests/fixtures/snapshots/`](tests/fixtures/snapshots) for complete synthetic examples.

* **tasks:** `{id, list, list_id, title, due?, notes?, updated}`; `lists[].truncated` flags a partial export.
* **calendar:** `{id, start, end, all_day, title, location?}`; an all-day `end` is exclusive.
* **insights:** `{id: "in-…", kind: tracking|update|optimization, title, summary, detail?}`.
* **backlog:** a markdown file; top-level `- ` bullets under the configured headings are the items. A bullet may
  carry a *session card*: `- **Title** **Why:** … **What to do:** … (about 20 minutes)`.

## Design notes

* **Read-only on other agents' data.** Tasks, calendar, insights and the backlog are written by someone else; JD
  only reads them. The tests assert that these files are byte-identical after every action.
* **Changes are routed as Kanban cards.** A note or removal becomes a card for the owning agent, with the exact
  requested change and an idempotency key. The item shows *waiting* until its content changes or it disappears from
  the source. Nothing is deleted anywhere: "remove" means archive or "mark completed".
* **Redaction and privacy.** Private bodies (task notes, insight details) are returned only by the expand route and
  never put in the board payload or logs. Text you type that looks like a secret (`password: …`, API-key prefixes,
  private-key blocks) is refused before it can reach another agent or an external list. Everything echoed to the UI
  passes through `clean()`: HTML stripped, bidi controls removed, token-like strings replaced with `[redacted]`.
* **Safe execution.** Every subprocess call is an argv list with `shell=False`; ids are accepted only if they are in
  the current list; there are no network calls and no credentials anywhere in the plugin.
* **Graceful degradation.** Any unset, missing or malformed source leaves its section empty with a short message;
  one broken source can never break the rest of the board.
* **Reversible by default.** Parking an item writes a `.bak-*` copy first and refuses to guess on conflict (409).

## Install

Copy (or symlink) this directory into your Hermes plugins directory as `owner-board`, add `owner-board` to
`plugins.enabled`, export the variables you need (see `config.example.env`), and restart the dashboard backend.
The Desktop half is loaded from `desktop/plugin.js`. Requires Python 3.10+ with `fastapi` on the backend side.

## Tests

```bash
pip install fastapi httpx pytest
python -m pytest tests -q

node --import ./tests/js/register.mjs --test tests/js/*.test.mjs   # Node 20+, no dependencies
```

The Python suite fakes the `hermes` CLI completely (no network, no real Kanban). The JS suite stubs the Desktop SDK
in memory (`tests/js/stub-hooks.mjs`). All fixtures are synthetic.

## Layout

```
dashboard/plugin_api.py        backend router, readers, request routing, background worker
dashboard/reconcile_*.py       durable outbox + owner-routing for "close" requests
desktop/plugin.js              the Desktop pane and chip (all texts in STRINGS)
tools/backlog_tool.py          reference implementation of the park / restore tool
tests/                         pytest + node:test suites and synthetic fixtures
config.example.env             every configuration variable, documented
```

## License

MIT, see [LICENSE](LICENSE).
