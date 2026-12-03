/**
 * owner-board — the Hermes DESKTOP half: the "Owner Dashboard" pane.
 *
 * Two columns (each section can be switched off with JD_SECTIONS on the backend):
 *   Life   — "Calendar" (a read-only snapshot, today + 7 days), "Tasks" (open tasks from a snapshot, by due
 *            date; notes only on expand) and "Insights" (an insights agent's findings; detail only on expand).
 *   Agents — "Needs you" (blocked Kanban cards marked for the owner) and "To do" (backlog items), plus a
 *            collapsed "Someday" list of parked items.
 * Each item: note / remove (confirm; always reversible) / open source. Everything goes through this package's
 * backend (dashboard/plugin_api.py) via ctx.rest('/…') -> /api/plugins/owner-board/*.
 * Nothing is written here. Tasks, insights and backlog items: the backend routes the change to the owning
 * agent as a Kanban card and the item shows "Sent to …" / "Waiting for …".
 *
 * Statusbar chip: a popover with the same content, compact ("Open as pane" opens the full pane); the pane
 * also stays in the palette. Old SDKs without Popover: the chip opens the pane.
 *
 * Actions never block the pane: the backend returns at once and runs the CLI in the background. The item
 * updates optimistically ("Sending…" -> "Waiting for …", or "Failed — retry" + retry).
 *
 * Make it yours: every user-visible text is in STRINGS below; the sections are rendered in Sections() below.
 *
 * Plain ESM, no build step. Imports only @hermes/plugin-sdk and react / react/jsx-runtime.
 */

import * as sdk from '@hermes/plugin-sdk'
import { useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const {
  host, useQuery, queryClient, STATUSBAR_AREAS, PALETTE_AREA,
  Button, Textarea, ConfirmDialog, Badge, Tip, Popover, PopoverContent, PopoverTrigger
} = sdk

// The chip opens a popover when the SDK has one; otherwise the pane.
export const POPOVER = Popover && PopoverContent && PopoverTrigger ? { Popover, PopoverContent, PopoverTrigger } : null

export const ID = 'owner-board'
export const DEFAULT_TITLE = 'Owner Dashboard'
export const TITLE = DEFAULT_TITLE // the backend may override it (JD_TITLE) through board.config.title
export const POLL_MS = 60 * 1000
export const FAST_POLL_MS = 2 * 1000 // while an action is still being sent
export const QUERY_KEY = [ID, 'board']
export const CHIP_ORDER = 3

// ── texts (edit these to relabel or translate the pane) ──────────────────────────────────────

export const STRINGS = {
  kind: { calendar: 'Calendar', life: 'Tasks', insights: 'Insights', needs_you: 'Needs you', todo: 'To do', someday: 'Someday' },
  lifeColumn: 'Life',
  agentsColumn: 'Agents',
  owner: { life: 'tasks agent', insights: 'insights agent', todo: 'orchestrator', needs_you: 'orchestrator' },
  insightKinds: [['tracking', 'Tracking'], ['update', 'Update'], ['optimization', 'Optimization idea']],
  sending: 'Sending…',
  failed: 'Failed — retry',
  done: 'Done',
  sentToTasks: 'Sent to tasks agent',
  waitingFor: owner => `Waiting for ${owner}`,
  refresh: 'Refresh',
  refreshing: 'Refreshing…',
  refreshTitle: 'Refresh now',
  refreshFailed: msg => `Refresh failed: ${msg}`,
  checked: when => `Checked ${when}`,
  loading: 'Loading…',
  noBackend: msg => `No connection to the plugin backend (${msg}). owner-board must be in plugins.enabled and the gateway restarted.`,
  noBackendShort: msg => `No connection to the plugin backend (${msg}).`,
  openAsPane: 'Open as pane',
  openAsPaneTitle: 'Open the full board',
  chipTipLoading: title => `${title}: loading`,
  chipTip: n => `${n} items waiting on you (tasks + needs you)`,
  openCommand: title => `${title}: open the board`,
  unknownError: 'Unknown error',
  failedGeneric: 'Failed',
  closedTitle: 'Recently closed',
  closedHead: (n, collapsed) => (collapsed ? `Recently closed (${n})` : `Recently closed · 48 hours (${n})`),
  closedDone: 'Closed',
  closedWaiting: 'Waiting for the owner — not closed yet',
  undo: 'Undo',
  undoFailed: msg => `Undo was not sent: ${msg}`,
  basis: {
    explicit: 'You said so explicitly', done_elsewhere: 'The work was done another way',
    condition_gone: 'The condition the item waited for no longer exists', duplicate: 'Duplicate — merged into another item',
    resolved_alert: 'A technical alert that resolved', manual: 'Closed by hand'
  },
  closedBy: who => ` by ${who}`,
  mergedInto: title => `Merged into: ${title}`,
  evidenceCard: id => `Evidence: card ${id}`,
  evidenceSession: (profile, session) => `Evidence: session ${profile} / ${session}`,
  cardRef: id => `Card: ${id}`,
  sessionRef: (profile, session) => `Session: ${profile} / ${session}`,
  ago: {
    now: 'now', minute: '1 minute ago', minutes: n => `${n} minutes ago`, hour: '1 hour ago', hours: n => `${n} hours ago`,
    yesterday: 'yesterday', days: n => `${n} days ago`, weeks: n => `${n} weeks ago`, months: n => `${n} months ago`
  },
  opened: when => `Opened ${when}`,
  openedNow: 'Opened now',
  updated: when => `Updated ${when}`,
  written: when => `Written ${when}`,
  notUpdatedForDay: 'Not updated for over a day',
  maybeMoreTasks: 'There may be more tasks',
  tasksMissing: 'The tasks snapshot has not been written yet.',
  tasksEmpty: 'No open tasks right now.',
  calendarMissing: 'The calendar snapshot has not been written yet.',
  calendarEmpty: 'No events in the calendar this week.',
  insightsMissing: 'The insights agent has not written insights yet.',
  insightsEmpty: 'No insights right now.',
  needsEmpty: 'Nothing is waiting only on you.',
  todoEmpty: 'No items right now.',
  structureChanged: 'No items found: the file structure changed.',
  somedayEmpty: 'No parked items.',
  tasksError: msg => `Error reading tasks: ${msg}`,
  kanbanError: msg => `Error reading Kanban: ${msg}`,
  loadingDetail: 'Loading…',
  detailFailed: 'Could not load the detail.',
  noDetail: 'No detail.',
  ownerNotes: 'Your notes:',
  noOwnerNotes: 'No notes from you yet.',
  expand: n => `Expand${n ? ` (${n})` : ''}`,
  collapse: 'Close',
  note: 'Note',
  noteStatus: 'Note / status',
  remove: 'Remove',
  archive: 'Archive',
  defer: 'Defer to someday',
  deferTitle: 'Moves the item to the "Someday" list (you can restore it)',
  restore: 'Restore',
  restoreTitle: 'Puts the item back in its place in the "To do" list',
  source: 'Source',
  sourceCardTitle: 'Opens the Kanban board and copies the card id',
  sourceFileTitle: 'Shows the source file in the file manager',
  save: 'Save',
  cancel: 'Cancel',
  sendingBusy: 'The previous action is still being sent',
  retry: 'Retry',
  retryTitle: 'Send again',
  moveDone: { defer: 'The item moved to Someday', restore: 'The item moved back to To do' },
  moveFailed: msg => `The move failed: ${msg}`,
  cardIdCopied: id => `Card id ${id} copied; the board is open`,
  sourceFile: path => `Source file: ${path}`,
  confirmYes: 'Yes, remove',
  confirm: {
    needs_you: ['Move the card to the archive?', 'The card moves to the Kanban archive. You can restore it from there; nothing is deleted.'],
    life: ['Ask the tasks agent to remove the task?', 'The tasks agent receives a card and marks the task completed (reversible). The board never writes to the task service. Until the task disappears from the list it shows "Sent to tasks agent".'],
    insights: ['Ask the insights agent to remove the insight?', 'The insights agent receives a card and removes the insight on its next write. Until then it shows "Waiting for insights agent".'],
    todo: ['Ask the orchestrator to close the item?', 'The orchestrator receives a card and moves the item to the closed section of the backlog file. Nothing is deleted, and until the update the item shows "Waiting for orchestrator".'],
    someday: ['', '']
  },
  placeholder: {
    needs_you: 'Note on the card…', life: 'Update or note (sent to the tasks agent)…',
    insights: 'Note for the insights agent (for example: already handled)…', todo: 'Update or note (passed to the orchestrator)…'
  },
  session: { why: 'Why: ', what: 'What to do: ', duration: d => `Duration: ${d}`, start: 'Start', startTitle: 'Opens a new chat with the orchestrator, with the session context' },
  startFallbackCopied: 'Could not open a chat; the session text was copied, paste it into a new chat with the orchestrator',
  startFallbackFailed: 'Could not open a chat with the orchestrator',
  prompt: {
    opening: title => `Orchestrator, I'm opening the session "${title}" from the dashboard now, and you run it with me.`,
    about: 'About the session (as written on the dashboard card):',
    why: why => `- Why: ${why}`, what: what => `- What needs to happen: ${what}`, duration: d => `- Estimated duration: ${d}`,
    refs: 'References:', cards: list => `- Kanban cards: ${list}`, sessions: list => `- Earlier sessions: ${list}`, files: list => `- Files: ${list}`,
    full: (file, title) => `- The full item: ${file}, "${title}"`,
    ask: 'What I ask of you:',
    steps: [
      '1. Read the references and check the current state: what is already done, what is still open, and what changed since the card was written.',
      '2. Explain briefly what we are doing in this session and the plan.',
      '3. Propose the first step. Do not take any action that needs my approval before I say yes.',
      '4. At the end of the session, if the item is complete, close it in the backlog and on the dashboard.'
    ]
  },
  backlogFileFallback: 'the backlog file',
  nothing: 'Nothing'
}

const S = STRINGS
export const KIND_LABEL = S.kind
export const LIFE_TITLE = S.lifeColumn
export const AGENTS_TITLE = S.agentsColumn
export const OWNER = S.owner
export const INSIGHT_KINDS = S.insightKinds
export const SENDING = S.sending
export const FAILED = S.failed
export const DONE = S.done
export const SENT_TO_TASKS = S.sentToTasks

/** Life notes (the owner's own, like the task's notes) arrive only with the expand; others ride on the item. */
export function itemNotes(item, details) {
  if (item.kind === 'life') return (details && Array.isArray(details.notes)) ? details.notes : []
  return item.notes || []
}

/** How many notes the "Expand (n)" link shows, before the expand has loaded. */
export function noteCount(item, details) {
  if (item.kind === 'life') return details && Array.isArray(details.notes) ? details.notes.length : (item.notes_count || 0)
  return (item.notes || []).length
}
const SECTIONS = ['life', 'insights', 'needs_you', 'todo']
export const ALL_SECTIONS = ['calendar', 'life', 'insights', 'needs_you', 'todo', 'someday']

/** Which sections the backend says to show (default: all). */
export function enabledSections(board) {
  const list = board && board.config && Array.isArray(board.config.sections) ? board.config.sections : ALL_SECTIONS
  return new Set(list)
}

// ── session cards ─────────────────────────────────────────────────────────────────────────────
// "Start" opens a NEW Desktop TAB with the orchestrator profile (other chats untouched) and puts the session
// brief in its composer as a DRAFT. Nothing is sent: no model turn happens until you press Enter
// (flip START_SUBMIT to send it for you). Needs a Desktop that exposes host.openSessionTab; without it the
// text is copied to the clipboard instead.
export const START_PROFILE = 'default'
export const START_SUBMIT = false
export const START_RETRIES = 12
export const START_WAIT_MS = 150

/**
 * The opening message of a session chat: a brief FROM you TO the orchestrator. The why/what/duration are the
 * backlog item's text as written. Empty groups and empty lines are omitted.
 */
export function sessionPrompt(item) {
  const s = item.session || {}
  const refs = item.refs || {}
  const P = S.prompt
  const file = (item.source && item.source.path) || S.backlogFileFallback
  const lines = [P.opening(item.title)]
  const about = []
  if (s.why) about.push(P.why(s.why))
  if (s.what) about.push(P.what(s.what))
  if (s.duration) about.push(P.duration(s.duration))
  if (about.length) lines.push('', P.about, ...about)
  const refLines = []
  if ((refs.cards || []).length) refLines.push(P.cards(refs.cards.join(', ')))
  if ((refs.sessions || []).length) refLines.push(P.sessions(refs.sessions.join(', ')))
  if ((refs.files || []).length) refLines.push(P.files(refs.files.join(', ')))
  refLines.push(P.full(file, item.title))
  lines.push('', P.refs, ...refLines)
  lines.push('', P.ask, ...P.steps)
  return lines.join('\n')
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

/**
 * Open a NEW TAB with the orchestrator and seed its composer. Returns 'draft' | 'sent' | 'copied' | 'failed'.
 * Like the tab-strip "+": the main chat and every other tab stay exactly as they were. `host.openSessionTab`
 * opens the tab for the profile and returns ITS session id, so the draft is written to that tab only, never to
 * 'new' or the active composer (which could be another session's). No id / no such verb -> clipboard + notify;
 * no other session is touched. The draft is retried briefly: the new tab's composer mounts a moment later.
 * Never throws.
 */
export async function startSession(item, { h = host, os = null, wait = sleep, submit = START_SUBMIT } = {}) {
  const text = sessionPrompt(item)
  const notify = message => { try { h && h.notify && h.notify({ kind: 'info', message }) } catch { /* best effort */ } }
  try {
    if (!h || typeof h.openSessionTab !== 'function' || !h.composer || !h.composer.setDraft) throw new Error('no session-tab api')
    const id = await h.openSessionTab({ profile: START_PROFILE })
    if (typeof id !== 'string' || !id.trim()) throw new Error('new tab not identified')
    let ok = false
    for (let i = 0; i < START_RETRIES && !ok; i += 1) {
      await wait(START_WAIT_MS)
      ok = (await h.composer.setDraft(id, text)) === true
    }
    if (!ok) throw new Error('composer did not take the draft')
    if (h.composer.focus) h.composer.focus(id)
    if (submit && h.composer.submit && h.composer.submit(id, text)) return 'sent'
    return 'draft'
  } catch (err) {
    let copied = false
    try { copied = !!(os && os.writeClipboard && await os.writeClipboard(text)) } catch { /* ignore */ }
    notify(copied ? S.startFallbackCopied : S.startFallbackFailed)
    return copied ? 'copied' : 'failed'
  }
}

// ── pure helpers (exported for tests) ─────────────────────────────────────────────────────────

export function ago(ts, nowMs = Date.now()) {
  if (!ts) return ''
  const A = S.ago
  const s = Math.max(0, Math.round(nowMs / 1000 - Number(ts)))
  if (s < 60) return A.now
  const m = Math.floor(s / 60)
  if (m < 60) return m === 1 ? A.minute : A.minutes(m)
  const h = Math.floor(m / 60)
  if (h < 24) return h === 1 ? A.hour : A.hours(h)
  const d = Math.floor(h / 24)
  if (d < 14) return d === 1 ? A.yesterday : A.days(d)
  const w = Math.floor(d / 7)
  if (d < 60) return A.weeks(w)
  return A.months(Math.floor(d / 30))
}

export function metaLine(item, nowMs = Date.now()) {
  const parts = []
  if (item.created_at) {
    const when = ago(item.created_at, nowMs)
    parts.push(when === S.ago.now ? S.openedNow : S.opened(when))
  }
  if (item.updated_at) parts.push(S.updated(ago(item.updated_at, nowMs)))
  return parts.join(' · ')
}

/** Statusbar count: open tasks + "Needs you". Never the insights, never the backlog. */
export function chipCount(board) {
  if (!board) return null
  if (typeof board.count === 'number') return board.count
  return ((board.life && board.life.items) || []).length + ((board.needs_you && board.needs_you.items) || []).length
}

/** What the item shows for its pending action: {text, state, retry}. */
export function pendingView(p, kind) {
  if (!p) return null
  const status = p.status || 'waiting'
  if (status === 'sending') return { text: SENDING, state: 'sending', retry: false }
  if (status === 'failed') return { text: FAILED, state: 'failed', retry: true, error: p.error || '' }
  if (status === 'done') return { text: DONE, state: 'done', retry: false }
  const card = p.card_id && kind !== 'needs_you' ? ` · ${p.card_id}` : ''
  if (kind === 'life') return { text: `${SENT_TO_TASKS}${card}`, state: 'waiting', retry: false }
  const owner = p.owner || OWNER[kind] || ''
  return { text: `${S.waitingFor(owner)}${card}`, state: 'waiting', retry: false }
}

/** A copy of the board with one item's pending replaced (optimistic update). */
export function withPending(board, kind, id, pending) {
  if (!board || !board[kind] || !Array.isArray(board[kind].items)) return board
  return {
    ...board,
    [kind]: { ...board[kind], items: board[kind].items.map(it => (it.id === id ? { ...it, pending } : it)) }
  }
}

export function anySending(board) {
  if (!board) return false
  return SECTIONS.some(k => ((board[k] && board[k].items) || []).some(it => it.pending && it.pending.status === 'sending'))
}

export function pollInterval(board) {
  return anySending(board) ? FAST_POLL_MS : POLL_MS
}

/** The insights grouped by kind, in a fixed order; unknown kinds are dropped. */
export function groupInsights(items) {
  return INSIGHT_KINDS
    .map(([k, label]) => ({ kind: k, label, items: (items || []).filter(it => it.insight_kind === k) }))
    .filter(g => g.items.length)
}

export function freshnessLine(insights, nowMs = Date.now()) {
  if (!insights || insights.status === 'missing') return ''
  const parts = []
  if (insights.generated_at) {
    const t = Date.parse(insights.generated_at)
    parts.push(S.written(Number.isFinite(t) ? ago(t / 1000, nowMs) : insights.generated_at))
  }
  if (insights.data_freshness) parts.push(insights.data_freshness)
  return parts.join(' · ')
}

function errText(err) {
  if (!err) return S.unknownError
  const detail = err.body && err.body.detail
  return String(detail || err.message || err)
}

// ── data ─────────────────────────────────────────────────────────────────────────────────────

export function makeApi(ctx) {
  const rest = (path, opts) => ctx.rest(path, opts)
  return {
    recent: () => rest('/recent'),
    undo: op => rest(`/reconcile/${encodeURIComponent(op)}/undo`, { method: 'POST', body: {} }),
    board: fresh => rest(`/board${fresh ? '?fresh=true' : ''}`),
    item: (kind, id) => rest(`/item/${kind}/${encodeURIComponent(id)}`),
    note: (kind, id, text) => rest(`/item/${kind}/${encodeURIComponent(id)}/note`, { method: 'POST', body: { text } }),
    remove: (kind, id, text) => rest(`/item/${kind}/${encodeURIComponent(id)}/delete`, { method: 'POST', body: { text: text || '' } }),
    retry: (kind, id) => rest(`/item/${kind}/${encodeURIComponent(id)}/retry`, { method: 'POST', body: {} }),
    defer: id => rest(`/item/todo/${encodeURIComponent(id)}/defer`, { method: 'POST', body: {} }),
    restore: id => rest(`/item/someday/${encodeURIComponent(id)}/restore`, { method: 'POST', body: {} })
  }
}

function invalidate() {
  if (queryClient && queryClient.invalidateQueries) queryClient.invalidateQueries({ queryKey: QUERY_KEY })
}

function setPending(kind, id, pending) {
  if (queryClient && queryClient.setQueryData) {
    queryClient.setQueryData(QUERY_KEY, b => withPending(b, kind, id, pending))
  }
}

/**
 * Fire an action without blocking anything: mark the item "Sending…" at once, send the POST,
 * then take the server's pending (or show "Failed — retry" if the request itself failed).
 * Returns the promise only for tests; the UI never awaits it.
 */
export function fireAction(send, kind, id, action, text) {
  setPending(kind, id, { status: 'sending', label: SENDING, action, text: text || '', owner: OWNER[kind] })
  return Promise.resolve()
    .then(send)
    .then(res => {
      if (res && res.ok === false) throw new Error(res.error || S.failedGeneric)
      if (res && res.pending) setPending(kind, id, res.pending)
      invalidate()
      return true
    })
    .catch(err => {
      setPending(kind, id, { status: 'failed', label: FAILED, error: errText(err), action, text: text || '',
        owner: OWNER[kind], local: true })
      return false
    })
}

function useBoard(api) {
  return useQuery({
    queryKey: QUERY_KEY,
    queryFn: () => api.board(false),
    // Poll fast only while something is still being sent, so "Sending…" turns into its result quickly.
    refetchInterval: q => pollInterval(q && q.state ? q.state.data : q),
    refetchOnWindowFocus: true,
    staleTime: 1000
  })
}

/** The title to show: the backend's (JD_TITLE) if present, else the default. */
export function boardTitle(board) {
  return (board && board.config && board.config.title) || TITLE
}

// ── styling (theme vars only) ────────────────────────────────────────────────────────────────

const CSS = `
.jd-root,.jd-root *{box-sizing:border-box}
.jd-root{display:flex;flex-direction:column;height:100%;min-width:0;font-size:12px;color:var(--ui-text-secondary)}
.jd-head{display:flex;align-items:center;gap:8px;padding:8px 10px;border-bottom:1px solid var(--ui-stroke-secondary)}
.jd-head h2{margin:0;font-size:13px;font-weight:600;color:var(--ui-text-primary);flex:1}
.jd-sub{font-size:10px;color:var(--ui-text-quaternary)}
.jd-cols{flex:1;min-height:0;overflow:auto;display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px;padding:10px;align-content:start}
.jd-col{min-width:0;display:flex;flex-direction:column;gap:6px}
.jd-col>h3{margin:0 0 2px;font-size:12px;font-weight:600;color:var(--ui-text-primary);display:flex;gap:6px;align-items:center}
.jd-sec{border:1px solid var(--ui-stroke-secondary);border-radius:6px;padding:4px}
.jd-sec>button.jd-sechead{all:unset;cursor:pointer;display:flex;gap:6px;align-items:center;width:100%;padding:3px 4px;font-size:11px;font-weight:600;color:var(--ui-text-secondary)}
.jd-secsub{font-size:10px;color:var(--ui-text-quaternary);padding:0 4px 2px;overflow-wrap:anywhere}
.jd-sec-body{display:flex;flex-direction:column;gap:6px;padding-top:4px}
.jd-group{font-size:10px;font-weight:600;color:var(--ui-text-tertiary);padding:2px 4px 0}
.jd-group[data-today=true]{color:var(--ui-text-primary)}
.jd-event{padding:4px 8px;gap:1px}
.jd-event[data-past=true]{opacity:.55}
.jd-item{border:1px solid var(--ui-stroke-secondary);border-radius:6px;padding:6px 8px;display:flex;flex-direction:column;gap:3px;min-width:0}
.jd-item[data-pending=true]{border-style:dashed}
.jd-title{font-weight:600;color:var(--ui-text-primary);overflow-wrap:anywhere}
.jd-tag{font-size:10px;font-weight:400;color:var(--ui-text-tertiary);border:1px solid var(--ui-stroke-secondary);border-radius:4px;padding:0 4px;margin-inline-start:6px}
.jd-line{color:var(--ui-text-secondary);overflow-wrap:anywhere}
.jd-meta{font-size:10px;color:var(--ui-text-quaternary)}
.jd-pending{font-size:10px;color:var(--ui-accent);display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.jd-pending[data-state=failed]{color:var(--ui-text-primary)}
.jd-actions{display:flex;flex-wrap:wrap;gap:4px;margin-top:2px}
.jd-link{all:unset;cursor:pointer;font-size:10px;color:var(--ui-text-tertiary);padding:1px 4px;border-radius:4px}
.jd-link:hover{color:var(--ui-text-primary);background:var(--chrome-action-hover)}
.jd-link:focus-visible{outline:1px solid var(--ui-accent)}
.jd-pending .jd-link{color:var(--ui-accent);text-decoration:underline}
.jd-expand{border-top:1px solid var(--ui-stroke-secondary);margin-top:4px;padding-top:4px;display:flex;flex-direction:column;gap:3px}
.jd-body{white-space:pre-wrap;overflow-wrap:anywhere;color:var(--ui-text-secondary)}
.jd-note{font-size:11px}
.jd-note .jd-meta{margin-inline-start:4px}
.jd-empty{font-size:11px;color:var(--ui-text-quaternary);padding:4px}
.jd-err{font-size:11px;color:var(--ui-text-secondary);padding:4px;border:1px dashed var(--ui-stroke-secondary);border-radius:4px}
.jd-editor{display:flex;flex-direction:column;gap:4px;margin-top:4px}
.jd-editor textarea{width:100%;min-height:54px;resize:vertical}
.jd-row{display:flex;gap:4px;justify-content:flex-start}
.jd-chip{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:4px;height:100%;padding:0 6px;font-size:0.6875rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.jd-chip:hover{color:var(--ui-text-primary);background:var(--chrome-action-hover)}
.jd-chip[data-hot=true] b{color:var(--ui-accent)}
.jd-pop{height:auto}
.jd-pop-body{max-height:min(520px,70vh);overflow-y:auto;min-height:0}
.jd-compact{display:flex;flex-direction:column;overflow:visible;padding:8px}
.jd-why,.jd-what{color:var(--ui-text-secondary);overflow-wrap:anywhere}
.jd-why b,.jd-what b{color:var(--ui-text-primary);font-weight:600}
.jd-dur{font-size:10px;color:var(--ui-text-tertiary)}
.jd-start{display:flex;gap:6px;align-items:center;margin-top:2px}
.jd-item[data-kind=someday]{opacity:.85}
`

// ── small UI pieces (SDK components with plain fallbacks) ────────────────────────────────────

function Btn({ children, onClick, disabled, variant, title }) {
  if (Button) return jsx(Button, { size: 'sm', variant: variant || 'ghost', onClick, disabled, title, children })
  return jsx('button', { type: 'button', onClick, disabled, title, children })
}

function Link({ children, onClick, title }) {
  return jsx('button', { type: 'button', className: 'jd-link', onClick, title, children })
}

function Count({ n }) {
  return Badge ? jsx(Badge, { variant: 'muted', children: String(n) }) : jsx('span', { className: 'jd-sub', children: `(${n})` })
}

function Confirm({ open, title, description, onConfirm, onCancel }) {
  if (!open) return null
  if (ConfirmDialog) {
    return jsx(ConfirmDialog, { open, title, description, confirmLabel: S.confirmYes, cancelLabel: S.cancel,
      onConfirm, onCancel })
  }
  // Fallback (older hosts): the native confirm, still an explicit second step.
  setTimeout(() => { if (window.confirm(`${title}\n\n${description}`)) onConfirm(); else onCancel() }, 0)
  return null
}

// ── item ─────────────────────────────────────────────────────────────────────────────────────

export const DELETE_TEXT = S.confirm
const PLACEHOLDER = S.placeholder

export function Item({ item, api, ctx, nowMs }) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [moving, setMoving] = useState(false)
  const [starting, setStarting] = useState(false)
  const kind = item.kind
  const parked = kind === 'someday'
  const hasExpandBody = kind === 'life' || (kind === 'insights' && item.has_detail) // life: notes + your notes

  const details = useQuery({
    // The pending status is in the key so a life note that was just sent refetches its notes.
    queryKey: [ID, 'item', kind, item.id, (item.pending && item.pending.status) || ''],
    queryFn: () => api.item(kind, item.id),
    enabled: open && hasExpandBody, // private bodies / insight details are fetched only on expand
    staleTime: 30 * 1000
  })

  const p = item.pending
  const view = pendingView(p, kind)
  const sending = view && view.state === 'sending'

  // None of these await: the editor closes at once and the pane stays usable for the next item.
  const saveNote = () => {
    const t = text.trim()
    if (!t || sending) return
    setText('')
    setEditing(false)
    fireAction(() => api.note(kind, item.id, t), kind, item.id, 'note', t)
  }
  const doDelete = () => {
    setConfirm(false)
    if (sending) return
    fireAction(() => api.remove(kind, item.id, ''), kind, item.id, 'delete', '')
  }
  const retry = () => {
    if (p && p.local) {
      // The POST itself never reached the server: resend it.
      const send = p.action === 'delete' ? () => api.remove(kind, item.id, p.text) : () => api.note(kind, item.id, p.text)
      fireAction(send, kind, item.id, p.action, p.text)
    } else {
      fireAction(() => api.retry(kind, item.id), kind, item.id, (p && p.action) || 'note', (p && p.text) || '')
    }
  }

  // "Defer to someday" / "Restore": a local file move done by the backend; undo is the opposite button.
  const move = (send, doneText) => {
    if (moving) return
    setMoving(true)
    Promise.resolve().then(send).then(() => {
      invalidate()
      host.notify && host.notify({ kind: 'info', message: doneText })
    }).catch(err => {
      host.notify && host.notify({ kind: 'error', message: S.moveFailed(errText(err)) })
    }).finally(() => setMoving(false))
  }
  const start = () => {
    if (starting) return
    setStarting(true)
    startSession(item, { os: ctx.os }).finally(() => setStarting(false))
  }

  const openSource = () => {
    const src = item.source || {}
    if (src.type === 'card') {
      if (ctx.os && ctx.os.writeClipboard) ctx.os.writeClipboard(src.id)
      if (host.navigate) host.navigate('/kanban')
      host.notify && host.notify({ kind: 'info', message: S.cardIdCopied(src.id) })
    } else if (src.type === 'file' && ctx.os && ctx.os.revealPath) {
      ctx.os.revealPath(src.path).then(ok => {
        if (!ok && host.notify) host.notify({ kind: 'info', message: S.sourceFile(src.path) })
      })
    }
  }

  const notes = itemNotes(item, details.data)
  const nNotes = noteCount(item, details.data)
  const sub = item.sub || []
  let expandBody = null
  if (hasExpandBody) {
    const field = kind === 'life' ? 'body' : 'detail'
    expandBody = details.isLoading ? jsx('div', { className: 'jd-meta', children: S.loadingDetail })
      : details.data ? jsx('div', { className: 'jd-body', dir: 'auto', children: details.data[field] || S.noDetail })
        : jsx('div', { className: 'jd-meta', children: S.detailFailed })
  }

  return jsxs('div', { className: 'jd-item', 'data-pending': !!p, 'data-kind': kind, children: [
    jsxs('div', { className: 'jd-title', dir: 'auto', children: [
      item.title,
      kind === 'insights' && item.insight_label ? jsx('span', { className: 'jd-tag', children: item.insight_label }) : null
    ] }),
    item.session ? jsxs('div', { className: 'jd-session', children: [
      jsxs('div', { className: 'jd-why', dir: 'auto', children: [jsx('b', { children: S.session.why }), item.session.why] }),
      jsxs('div', { className: 'jd-what', dir: 'auto', children: [jsx('b', { children: S.session.what }), item.session.what] }),
      item.session.duration ? jsx('div', { className: 'jd-dur', dir: 'auto', children: S.session.duration(item.session.duration) }) : null,
      kind === 'todo' ? jsx('div', { className: 'jd-start', children: jsx(Btn, { variant: 'default', onClick: start, disabled: starting,
        title: S.session.startTitle, children: S.session.start }) }) : null
    ] }) : item.summary ? jsx('div', { className: 'jd-line', dir: 'auto', children: item.summary }) : null,
    view ? jsxs('div', { className: 'jd-pending', 'data-state': view.state, title: view.error || undefined, children: [
      jsx('span', { children: view.text }),
      view.retry ? jsx(Link, { onClick: retry, title: view.error || S.retryTitle, children: S.retry }) : null
    ] }) : null,
    jsx('div', { className: 'jd-meta', children: metaLine(item, nowMs) }),
    jsxs('div', { className: 'jd-actions', children: [
      jsx(Link, { onClick: () => setOpen(!open), children: open ? S.collapse : S.expand(nNotes) }),
      parked ? null : jsx(Link, { onClick: () => setEditing(!editing), children: kind === 'needs_you' || kind === 'insights' ? S.note : S.noteStatus }),
      parked ? null : jsx(Link, { onClick: () => setConfirm(true), children: kind === 'needs_you' ? S.archive : S.remove }),
      kind === 'todo' ? jsx(Link, { onClick: () => move(() => api.defer(item.id), S.moveDone.defer), title: S.deferTitle, children: S.defer }) : null,
      parked ? jsx(Link, { onClick: () => move(() => api.restore(item.id), S.moveDone.restore), title: S.restoreTitle, children: S.restore }) : null,
      jsx(Link, { onClick: openSource, title: kind === 'needs_you' ? S.sourceCardTitle : S.sourceFileTitle, children: S.source })
    ] }),
    editing ? jsxs('div', { className: 'jd-editor', children: [
      Textarea
        ? jsx(Textarea, { value: text, dir: 'auto', placeholder: PLACEHOLDER[kind], onChange: e => setText(e.target.value) })
        : jsx('textarea', { value: text, dir: 'auto', placeholder: PLACEHOLDER[kind], onChange: e => setText(e.target.value) }),
      jsxs('div', { className: 'jd-row', children: [
        jsx(Btn, { variant: 'default', onClick: saveNote, disabled: !text.trim() || sending,
          title: sending ? S.sendingBusy : undefined, children: S.save }),
        jsx(Btn, { onClick: () => { setEditing(false); setText('') }, children: S.cancel })
      ] })
    ] }) : null,
    open ? jsxs('div', { className: 'jd-expand', children: [
      expandBody,
      sub.length ? sub.map((s, i) => jsx('div', { className: 'jd-body', dir: 'auto', style: { paddingInlineStart: 8 * (s.depth || 0) }, children: `• ${s.text}` }, i)) : null,
      jsx('div', { className: 'jd-meta', children: notes.length ? S.ownerNotes : S.noOwnerNotes }),
      ...notes.slice().reverse().map((n, i) => jsxs('div', { className: 'jd-note', dir: 'auto', children: [
        n.text, jsx('span', { className: 'jd-meta', children: ` · ${ago(n.at, nowMs)}` })
      ] }, `n${i}`))
    ] }) : null,
    jsx(Confirm, { open: confirm, title: DELETE_TEXT[kind][0], description: DELETE_TEXT[kind][1],
      onConfirm: doDelete, onCancel: () => setConfirm(false) })
  ] })
}

// ── columns ──────────────────────────────────────────────────────────────────────────────────

function List({ items, api, ctx, nowMs, empty }) {
  if (!items.length) return jsx('div', { className: 'jd-empty', children: empty })
  return items.map(it => jsx(Item, { item: it, api, ctx, nowMs }, `${it.kind}:${it.id}`))
}

function Section({ storageKey, ctx, title, count, sub, children, defaultCollapsed = false }) {
  const initial = !!(ctx.storage && ctx.storage.get && ctx.storage.get(storageKey, defaultCollapsed))
  const [collapsed, setCollapsed] = useState(initial)
  const toggle = () => {
    const v = !collapsed
    setCollapsed(v)
    try { ctx.storage && ctx.storage.set && ctx.storage.set(storageKey, v) } catch { /* best effort */ }
  }
  return jsxs('div', { className: 'jd-sec', children: [
    jsxs('button', { type: 'button', className: 'jd-sechead', 'aria-expanded': !collapsed, onClick: toggle, children: [
      jsx('span', { children: collapsed ? '▸' : '▾' }), jsx('span', { style: { flex: 1 }, children: title }), jsx(Count, { n: count })
    ] }),
    sub ? jsx('div', { className: 'jd-secsub', dir: 'auto', children: sub }) : null,
    collapsed ? null : jsx('div', { className: 'jd-sec-body', children })
  ] })
}

/** Snapshot freshness: when the snapshot was written, plus a warning when it is over a day old. */
export function calendarSub(cal, nowMs = Date.now()) {
  if (!cal || cal.status === 'missing') return ''
  const parts = []
  if (cal.generated_at) {
    const t = Date.parse(cal.generated_at)
    parts.push(S.written(Number.isFinite(t) ? ago(t / 1000, nowMs) : cal.generated_at))
  }
  if (cal.stale) parts.push(S.notUpdatedForDay)
  return parts.join(' · ')
}

/** One event line: "18:00–19:00 · location". */
export function eventLine(ev) {
  return [ev.when, ev.location].filter(Boolean).join(' · ')
}

/** Read-only: the calendar snapshot grouped by day; no note / delete / source on events. */
export function CalendarBody({ cal }) {
  const c = cal || { status: 'missing', days: [] }
  if (c.status === 'missing' || !Array.isArray(c.days)) {
    return jsx('div', { className: 'jd-empty', children: c.message || S.calendarMissing })
  }
  if (!c.days.length) return jsx('div', { className: 'jd-empty', children: c.message || S.calendarEmpty })
  return c.days.flatMap(d => [
    jsx('div', { className: 'jd-group', 'data-today': !!d.today, children: d.label }, `d:${d.date}`),
    ...(d.items || []).map(ev => jsxs('div', { className: 'jd-item jd-event', 'data-kind': 'calendar', 'data-past': !!ev.past, children: [
      jsx('div', { className: 'jd-title', dir: 'auto', children: ev.title }),
      jsx('div', { className: 'jd-line', dir: 'auto', children: eventLine(ev) })
    ] }, `calendar:${d.date}:${ev.id}`))
  ])
}

export function InsightsBody({ insights, api, ctx, nowMs }) {
  const r = insights || { status: 'missing', items: [] }
  if (r.status === 'missing' || !Array.isArray(r.items)) {
    return jsx('div', { className: 'jd-empty', children: r.message || S.insightsMissing })
  }
  if (!r.items.length) return jsx('div', { className: 'jd-empty', children: r.message || S.insightsEmpty })
  return groupInsights(r.items).flatMap(g => [
    jsx('div', { className: 'jd-group', children: g.label }, `g:${g.kind}`),
    ...g.items.map(it => jsx(Item, { item: it, api, ctx, nowMs }, `insights:${it.id}`))
  ])
}

// ── "Recently closed" strip (collapsible; shows every closure, not only the reconciler's) ──

export const RECENT_STORE_KEY = 'owner-board:recent-strip'

function defaultStorage() {
  try { return typeof localStorage !== 'undefined' ? localStorage : null } catch { return null }
}
function readPref(storage) {
  try { return JSON.parse((storage && storage.getItem(RECENT_STORE_KEY)) || 'null') || {} } catch { return {} }
}
function writePref(storage, pref) {
  try { storage && storage.setItem(RECENT_STORE_KEY, JSON.stringify(pref)) } catch { /* best effort */ }
}
export const newestClosure = items => items.reduce((m, e) => Math.max(m, Number(e.at) || 0), 0)

/**
 * Default: collapsed when nothing is new since you last looked. "New" = a closure newer than the
 * last expanded view (`seen`). An explicit "open" by you (`pinned`) survives a refresh.
 */
export function initialCollapsed(items, storage) {
  const pref = readPref(storage)
  if (newestClosure(items) > (Number(pref.seen) || 0)) return false
  return !pref.pinned
}

export function closureWhy(entry) {
  const basis = entry.basis || 'explicit'
  const head = S.basis[basis] || basis
  if (basis === 'manual') return `${head}${entry.by ? S.closedBy(entry.by) : ''} — ${entry.reason || ''}`
  if (basis === 'explicit') return head
  return `${head}${entry.reason ? ` — ${entry.reason}` : ''}`
}

function closureSource(entry) {
  const basis = entry.basis || 'explicit'
  if (basis === 'manual') return entry.session_id && entry.session_id !== 'manual' ? S.cardRef(entry.session_id) : ''
  if (basis === 'duplicate') return entry.merged_title ? S.mergedInto(entry.merged_title) : ''
  if (basis !== 'explicit' && entry.evidence) {
    const ev = entry.evidence
    return ev.type === 'card' ? S.evidenceCard(ev.card_id) : S.evidenceSession(ev.profile, ev.session_id)
  }
  return S.sessionRef(entry.profile, entry.session_id)
}

export function RecentClosures({ items = [], api, storage }) {
  const store = storage === undefined ? defaultStorage() : storage
  const [collapsed, setCollapsed] = useState(() => initialCollapsed(items, store))
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState('')
  if (!items.length) return null
  const newest = newestClosure(items)
  const toggle = () => {
    const next = !collapsed
    setCollapsed(next)
    writePref(store, { seen: newest, pinned: !next })
  }
  // Expanded and visible = seen. Written during render on purpose: idempotent and no effect hook needed.
  if (!collapsed) { const pref = readPref(store); if ((Number(pref.seen) || 0) < newest) writePref(store, { ...pref, seen: newest }) }
  const undo = async op => {
    if (busy) return
    setBusy(op); setError('')
    try {
      await api.undo(op)
      invalidate()
    } catch (err) {
      setError(S.undoFailed(errText(err)))
    } finally { setBusy(null) }
  }
  const head = jsxs('button', { type: 'button', className: 'jd-sechead', 'aria-expanded': !collapsed, onClick: toggle, children: [
    jsx('span', { children: collapsed ? '▸' : '▾' }),
    jsx('span', { style: { flex: 1 }, children: S.closedHead(items.length, collapsed) })
  ] })
  if (collapsed) return jsxs('section', { className: 'jd-sec', 'aria-label': S.closedTitle, 'data-collapsed': true, children: [head] })
  return jsxs('section', { className: 'jd-sec', 'aria-label': S.closedTitle, 'data-collapsed': false, children: [
    head,
    error ? jsx('div', { className: 'jd-err', role: 'alert', children: error }) : null,
    items.map(entry => {
      const basis = entry.basis || 'explicit'
      const evidenceQuote = basis === 'explicit' ? entry.quote : (entry.evidence && entry.evidence.quote) || null
      const source = closureSource(entry)
      return jsxs('div', { className: 'jd-item', 'data-basis': basis, children: [
        jsx('strong', { children: entry.title }),
        jsx('span', { className: 'jd-sub', children: entry.status === 'applied' ? S.closedDone : S.closedWaiting }),
        jsx('div', { className: 'jd-line', dir: 'auto', children: closureWhy(entry) }),
        evidenceQuote ? jsx('blockquote', { style: { whiteSpace: 'pre-wrap', maxHeight: 100, overflow: 'auto' }, children: evidenceQuote }) : null,
        source ? jsx('small', { children: source }) : null,
        jsx(Btn, { disabled: !!busy, onClick: () => undo(entry.op), children: S.undo })
      ] }, entry.op)
    })
  ] })
}

export function Board({ ctx, api }) {
  const q = useBoard(api)
  const [refreshing, setRefreshing] = useState(false)
  const nowMs = Date.now()
  const b = q.data
  const title = boardTitle(b)

  const refresh = async () => {
    setRefreshing(true)
    try {
      const fresh = await api.board(true)
      if (queryClient && queryClient.setQueryData) queryClient.setQueryData(QUERY_KEY, fresh)
      else invalidate()
    } catch (err) {
      host.notify && host.notify({ kind: 'error', message: S.refreshFailed(errText(err)) })
    } finally {
      setRefreshing(false)
    }
  }

  const head = jsxs('div', { className: 'jd-head', children: [
    jsx('h2', { children: title }),
    b ? jsx('span', { className: 'jd-sub', children: S.checked(ago(b.generated_at, nowMs)) }) : null,
    jsx(Btn, { onClick: refresh, disabled: refreshing, title: S.refreshTitle, children: refreshing ? S.refreshing : S.refresh })
  ] })

  if (q.isLoading && !b) return jsxs('div', { className: 'jd-root', children: [head, jsx('div', { className: 'jd-empty', children: S.loading })] })
  if (!b) {
    return jsxs('div', { className: 'jd-root', children: [head, jsx('div', { className: 'jd-err', style: { margin: 10 }, children:
      S.noBackend(errText(q.error)) })] })
  }

  return jsxs('div', { className: 'jd-root', children: [head, jsx(RecentClosures, { items: b.recent || [], api }), jsx(Sections, { b, ctx, api, nowMs })] })
}

/** Tasks freshness, like the calendar's: when the snapshot was written, stale after a day, a full page. */
export function tasksSub(life, nowMs = Date.now()) {
  if (!life || life.status === 'missing' || !life.status) return ''
  const parts = [calendarSub(life, nowMs)].filter(Boolean)
  if (life.truncated) parts.push(S.maybeMoreTasks)
  return parts.join(' · ')
}

/** Read-only states of the tasks section: missing / empty message, else the items. */
export function TasksBody({ life, api, ctx, nowMs }) {
  const l = life || { status: 'missing', items: [] }
  if (l.status === 'missing') return jsx('div', { className: 'jd-empty', children: l.message || S.tasksMissing })
  return jsx(List, { items: l.items || [], api, ctx, nowMs, empty: l.message || S.tasksEmpty })
}

/**
 * The sections. ``compact`` (the popover) stacks them in one column with its own collapse state.
 *
 * Adding a section: add its payload key in the backend's ``build_board``, add it to ``ALL_SECTIONS`` here and in
 * the backend, then render a ``Section`` for it below, guarded by ``on('<key>')``.
 */
export function Sections({ b, ctx, api, nowMs, compact = false }) {
  const life = b.life || { status: 'missing', items: [] }
  if (!Array.isArray(life.items)) life.items = []
  const insights = b.insights || { status: 'missing', items: [], message: S.insightsMissing }
  const cal = b.calendar || { status: 'missing', days: [], items: [], message: S.calendarMissing }
  const calItems = Array.isArray(cal.items) ? cal.items : []
  const needs = b.needs_you || { items: [] }
  const todo = b.todo || { items: [] }
  const someday = b.someday || { items: [] }
  const insightItems = Array.isArray(insights.items) ? insights.items : []
  const enabled = enabledSections(b)
  const on = k => enabled.has(k)
  const key = k => `${compact ? 'pop.' : ''}collapsed.${k}`
  const lifeCol = [
    // The count stays tasks + insights; calendar events are not things waiting on you.
    jsxs('h3', { children: [LIFE_TITLE, jsx(Count, { n: (on('life') ? life.items.length : 0) + (on('insights') ? insightItems.length : 0) })] }),
    on('calendar') ? jsx(Section, { storageKey: key('calendar'), ctx, title: KIND_LABEL.calendar, count: calItems.length,
      sub: calendarSub(cal, nowMs), children: jsx(CalendarBody, { cal }) }) : null,
    on('life') ? jsxs(Section, { storageKey: key('life'), ctx, title: KIND_LABEL.life, count: life.items.length,
      sub: tasksSub(life, nowMs), children: [
        life.error ? jsx('div', { className: 'jd-err', children: S.tasksError(life.error) }) : null,
        jsx(TasksBody, { life, api, ctx, nowMs })
      ] }) : null,
    on('insights') ? jsx(Section, { storageKey: key('insights'), ctx, title: KIND_LABEL.insights, count: insightItems.length,
      sub: freshnessLine(insights, nowMs), children: jsx(InsightsBody, { insights, api, ctx, nowMs }) }) : null
  ].filter(Boolean)
  const agentCol = [
    jsxs('h3', { children: [AGENTS_TITLE, jsx(Count, { n: (on('needs_you') ? needs.items.length : 0) + (on('todo') ? todo.items.length : 0) })] }),
    on('needs_you') ? jsxs(Section, { storageKey: key('needs_you'), ctx, title: KIND_LABEL.needs_you, count: needs.items.length, children: [
      needs.error ? jsx('div', { className: 'jd-err', children: S.kanbanError(needs.error) }) : null,
      jsx(List, { items: needs.items, api, ctx, nowMs, empty: S.needsEmpty })
    ] }) : null,
    on('todo') ? jsxs(Section, { storageKey: key('todo'), ctx, title: KIND_LABEL.todo, count: todo.items.length, children: [
      todo.status && todo.status !== 'ok' && todo.status !== 'empty'
        ? jsx('div', { className: 'jd-err', children: todo.message || S.structureChanged })
        : jsx(List, { items: todo.items, api, ctx, nowMs, empty: todo.message || S.todoEmpty })
    ] }) : null,
    // Parked items: collapsed by default, last in the column, never in the header or statusbar count.
    on('someday') ? jsx(Section, { storageKey: key('someday'), ctx, title: KIND_LABEL.someday, count: (someday.items || []).length, defaultCollapsed: true,
      children: jsx(List, { items: someday.items || [], api, ctx, nowMs, empty: someday.message || S.somedayEmpty }) }) : null
  ].filter(Boolean)
  return jsxs('div', { className: compact ? 'jd-cols jd-compact' : 'jd-cols', children: [
    jsxs('div', { className: 'jd-col', children: lifeCol }),
    jsxs('div', { className: 'jd-col', children: agentCol })
  ] })
}

// ── status bar chip ──────────────────────────────────────────────────────────────────────────

export function openBoard(ctx, api, title = TITLE) {
  // A contributed pane cannot be revealed by id (no SDK action for it). openWorkspace docks the same
  // board as a main-zone tab and fronts it; re-calling it re-fronts instead of duplicating.
  if (typeof host.openWorkspace === 'function') {
    host.openWorkspace(ID, { title, minWidth: 320, render: () => jsx(Board, { ctx, api }) })
    return 'workspace'
  }
  const r = ctx.runAction ? ctx.runAction('view.toggleRightSidebar') : null
  return r && r.ok ? 'sidebar' : 'none'
}

export function chipTip(n, title = TITLE) {
  return n === null ? S.chipTipLoading(title) : S.chipTip(n)
}

/** Keep the popover open while a confirm dialog (rendered in a portal) is in use. */
export function insideDialog(target) {
  return !!(target && target.closest && target.closest('[role="dialog"],[role="alertdialog"]'))
}

function ChipButton({ n, tip, onClick, extra, title }) {
  return jsxs('button', { type: 'button', className: 'jd-chip', 'data-hot': !!n, 'aria-label': tip, title: tip, onClick,
    ...(extra || {}), children: [jsx('span', { children: title }), n === null ? null : jsx('b', { children: n })] })
}

/** Popover body: the same sections, compact. It reads the chip's query result, so there is no second useQuery. */
export function QuickBoard({ b, q, ctx, api, onOpenPane }) {
  const nowMs = Date.now()
  return jsxs('div', { className: 'jd-root jd-pop', children: [
    jsxs('div', { className: 'jd-head', children: [
      jsx('h2', { children: boardTitle(b) }),
      b ? jsx('span', { className: 'jd-sub', children: S.checked(ago(b.generated_at, nowMs)) }) : null,
      jsx(Btn, { onClick: onOpenPane, title: S.openAsPaneTitle, children: S.openAsPane })
    ] }),
    jsx('div', { className: 'jd-pop-body', children: b
      ? jsx(Sections, { b, ctx, api, nowMs, compact: true })
      : jsx('div', { className: q && q.isLoading ? 'jd-empty' : 'jd-err', style: { margin: 10 },
        children: q && q.isLoading ? S.loading : S.noBackendShort(errText(q && q.error)) }) })
  ] })
}

export function Chip({ ctx, api, parts = POPOVER }) {
  const q = useBoard(api) // the single board query; the popover reuses its data
  const [open, setOpen] = useState(false)
  const n = chipCount(q.data)
  const title = boardTitle(q.data)
  const tip = n === null ? chipTip(null, title) : chipTip(n, title)
  if (!parts) {
    // Old SDK without Popover: the chip opens the pane.
    const btn = jsx(ChipButton, { n, tip, title, onClick: () => openBoard(ctx, api, title) })
    return Tip ? jsx(Tip, { label: tip, children: btn }) : btn
  }
  const { Popover: P, PopoverContent: PC, PopoverTrigger: PT } = parts
  const openPane = () => { setOpen(false); openBoard(ctx, api, title) }
  // Radix-style Popover: Esc and an outside click close it (onOpenChange(false)); no permanent space.
  return jsxs(P, { open, onOpenChange: v => setOpen(!!v), children: [
    // asChild needs a host element (Slot forwards ref + onClick); a function component drops the ref,
    // so the popover would never anchor or open.
    jsx(PT, { asChild: true, children: jsxs('button', { type: 'button', className: 'jd-chip', 'data-hot': !!n,
      'aria-label': tip, title: tip, 'data-jd-trigger': true,
      children: [jsx('span', { children: title }), n === null ? null : jsx('b', { children: n })] }) }),
    jsx(PC, {
      side: 'top', align: 'start', sideOffset: 8, 'aria-label': title, 'data-jd-popover': true,
      style: { width: 'min(400px, calc(100vw - 24px))', padding: 0 },
      onInteractOutside: e => { if (insideDialog(e && e.target)) e.preventDefault() },
      children: open ? jsx(QuickBoard, { b: q.data, q, ctx, api, onOpenPane: openPane }) : null
    })
  ] })
}

// ── plugin ───────────────────────────────────────────────────────────────────────────────────

export default {
  id: ID,
  name: TITLE,
  description: 'Everything that waits on you in one pane: a calendar, tasks and insights from snapshots, plus Kanban cards and backlog items from your agents.',
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    if (ctx.onDispose) ctx.onDispose(() => style.remove())

    const api = makeApi(ctx)
    ctx.register({
      id: 'pane', area: 'panes', title: TITLE,
      data: { placement: 'right', width: '420px' },
      render: () => jsx(Board, { ctx, api })
    })
    ctx.register({
      id: 'chip', title: TITLE, area: (STATUSBAR_AREAS && STATUSBAR_AREAS.left) || 'statusBar.left', order: CHIP_ORDER,
      render: () => jsx(Chip, { ctx, api })
    })
    if (PALETTE_AREA) {
      ctx.register({ id: 'open', area: PALETTE_AREA, data: { id: `${ID}.open`, label: S.openCommand(TITLE),
        keywords: ['owner', 'board', 'owner board', 'dashboard', 'jd'], run: () => openBoard(ctx, api) } })
    }
  }
}
