// node --import ./tests/js/register.mjs --test tests/js/plugin.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import * as sdk from '@hermes/plugin-sdk'

globalThis.document = { createElement: () => ({ remove() {} }), head: { append() {} } }
const SRC_PATH = fileURLToPath(new URL('../../desktop/plugin.js', import.meta.url))
const SRC = readFileSync(SRC_PATH, 'utf8')
const mod = await import('../../desktop/plugin.js')
const plugin = mod.default

function fakeCtx() {
  const regs = []
  const rests = []
  return {
    regs, rests,
    register: c => regs.push(c),
    onDispose() {},
    rest: (path, opts) => { rests.push({ path, opts }); return Promise.resolve({ ok: true }) },
    storage: { get: (k, d) => d, set() {} },
    os: { writeClipboard: () => Promise.resolve(true), revealPath: () => Promise.resolve(true) }
  }
}

test('imports only the three allowed specifiers', () => {
  const specs = [...SRC.matchAll(/^\s*import[^'"]*['"]([^'"]+)['"]/gm)].map(m => m[1])
  assert.deepEqual([...new Set(specs)].sort(), ['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])
})

test('no hardcoded colors', () => {
  assert.doesNotMatch(SRC, /:\s*#[0-9a-fA-F]{3,8}\b/)
  assert.doesNotMatch(SRC, /rgba?\(|hsl\(|:\s*(black|white)\b/)
})

test('the source carries no host paths and no non-English text', () => {
  assert.doesNotMatch(SRC, /C:[\\/]Users|AppData|\/home\//)
  assert.doesNotMatch(SRC, /[\u0590-\u05FF]/, 'every user-visible text lives in STRINGS, in English')
})

test('registers a right pane, a left chip at order 3, and a palette command', () => {
  const ctx = fakeCtx()
  plugin.register(ctx)
  assert.equal(plugin.id, 'owner-board')
  const pane = ctx.regs.find(r => r.area === 'panes')
  assert.equal(pane.title, 'Owner Dashboard')
  assert.equal(plugin.name, 'Owner Dashboard')
  assert.equal(pane.data.placement, 'right')
  const chip = ctx.regs.find(r => r.id === 'chip')
  assert.equal(chip.area, 'statusBar.left')
  assert.equal(chip.order, 3)
  assert.ok(ctx.regs.find(r => r.area === 'palette'))
})

test('board query polls every ~60s, fast only while something is sending', () => {
  assert.equal(mod.POLL_MS, 60000)
  const ctx = fakeCtx()
  const tree = mod.Board({ ctx, api: mod.makeApi(ctx) })
  assert.ok(tree)
  const idle = { life: { items: [{ id: 'a', pending: { status: 'waiting' } }] } }
  const busy = { life: { items: [] }, insights: { items: [{ id: 'r', pending: { status: 'sending' } }] } }
  assert.equal(mod.pollInterval(idle), 60000)
  assert.equal(mod.pollInterval(busy), 2000)
  assert.equal(mod.pollInterval(undefined), 60000)
})

test('the name is "Owner Dashboard" and the ids agree across the plugin files', () => {
  assert.equal(mod.TITLE, 'Owner Dashboard')
  assert.equal(mod.chipTip(null), 'Owner Dashboard: loading')
  const yaml = readFileSync(new URL('../../plugin.yaml', import.meta.url), 'utf8')
  const manifest = JSON.parse(readFileSync(new URL('../../dashboard/manifest.json', import.meta.url), 'utf8'))
  assert.equal(manifest.label, 'Owner Dashboard')
  assert.equal(manifest.name, 'owner-board')
  assert.equal(manifest.name, mod.ID)
  assert.match(yaml, /^name: owner-board$/m)
  assert.match(yaml, /^description: "Owner Dashboard: /m)
  assert.match(yaml, /^author: "JD contributors"$/m)
  assert.equal(manifest.version, '1.0.0')
  assert.match(yaml, /^version: "1\.0\.0"$/m)
})

test('the palette command has search aliases', () => {
  const ctx = fakeCtx()
  plugin.register(ctx)
  const palette = ctx.regs.find(r => r.area === 'palette')
  assert.ok(palette)
  for (const kw of ['board', 'owner board', 'dashboard', 'jd']) assert.ok(palette.data.keywords.includes(kw), kw)
  assert.match(palette.data.label, /^Owner Dashboard:/)
})

test('columns: Life (calendar, tasks, insights) and Agents; the count stays tasks + insights', () => {
  assert.equal(mod.LIFE_TITLE, 'Life')
  const b = { life: { items: [{ id: 'tk-a', kind: 'life' }] }, insights: { status: 'ok', items: [{ id: 'in-x', kind: 'insights', insight_kind: 'update' }] },
    calendar: { status: 'ok', items: [{ id: 'e1' }], days: [] }, needs_you: { items: [] }, todo: { items: [] } }
  const secs = mod.Sections({ b, ctx: fakeCtx(), api: {}, nowMs: 0 })
  const [lifeCol, agentCol] = secs.props.children
  const [h3, calSec, tasksSec, insightsSec] = lifeCol.props.children
  assert.equal(tasksSec.props.children[1].type, mod.TasksBody)
  assert.equal(h3.props.children[0], 'Life')
  assert.equal(h3.props.children[1].props.n, 2, 'Life count stays tasks + insights; events are not counted')
  assert.equal(calSec.props.title, 'Calendar')
  assert.equal(calSec.props.count, 1)
  assert.equal(calSec.props.children.type, mod.CalendarBody)
  assert.equal(tasksSec.props.title, 'Tasks')
  assert.equal(insightsSec.props.title, 'Insights')
  assert.equal(agentCol.props.children[0].props.children[0], 'Agents')
  assert.equal(mod.chipCount({ life: { items: [1] }, needs_you: { items: [] }, calendar: { items: [1, 2, 3] } }), 1)
})

test('configuration: the backend decides the title and which sections show', () => {
  assert.equal(mod.boardTitle(undefined), 'Owner Dashboard')
  assert.equal(mod.boardTitle({ config: { title: 'My Board' } }), 'My Board')
  assert.deepEqual([...mod.enabledSections(undefined)], mod.ALL_SECTIONS)
  assert.deepEqual([...mod.enabledSections({ config: { sections: ['life', 'todo'] } })], ['life', 'todo'])
  const ctx = fakeCtx()
  const b = { config: { sections: ['life', 'todo'] }, life: { items: [{ id: 't', kind: 'life' }] }, insights: { items: [{ id: 'i' }] },
    calendar: { items: [] }, needs_you: { items: [{ id: 'k' }] }, todo: { items: [] }, someday: { items: [] } }
  const [lifeCol, agentCol] = mod.Sections({ b, ctx, api: {}, nowMs: 0 }).props.children
  const lifeTitles = lifeCol.props.children.filter(n => n.props.title).map(n => n.props.title)
  const agentTitles = agentCol.props.children.filter(n => n.props.title).map(n => n.props.title)
  assert.deepEqual(lifeTitles, ['Tasks'])
  assert.deepEqual(agentTitles, ['To do'])
  assert.equal(lifeCol.props.children[0].props.children[1].props.n, 1, 'hidden sections are not counted')
})

test('calendar: grouped by day, read-only, missing / empty / stale', () => {
  const cal = { status: 'ok', generated_at: '2026-11-08T07:00:00+00:00', stale: false, days: [
    { date: '2026-11-08', label: 'Today · Sunday Nov 8', today: true, items: [
      { id: 'e1', title: 'Sample all-day event', when: 'All day', location: '', past: false },
      { id: 'e2', title: 'Sample meeting', when: '18:00–19:00', location: 'Sample Town', past: false }] },
    { date: '2026-11-09', label: 'Tomorrow · Monday Nov 9', today: false, items: [
      { id: 'e3', title: 'Sample appointment', when: '09:00–09:30', location: '', past: false }] }] }
  const out = mod.CalendarBody({ cal })
  assert.equal(out.length, 5)
  assert.equal(out[0].props.children, 'Today · Sunday Nov 8')
  assert.equal(out[0].props['data-today'], true)
  assert.equal(out[2].props.children[1].props.children, '18:00–19:00 · Sample Town')
  assert.equal(out[3].props.children, 'Tomorrow · Monday Nov 9')
  assert.doesNotMatch(JSON.stringify(out), /Remove|Note|Source|Expand/, 'events have no actions')
  assert.equal(mod.CalendarBody({ cal: undefined }).props.children, 'The calendar snapshot has not been written yet.')
  assert.equal(mod.CalendarBody({ cal: { status: 'empty', days: [], message: 'No events this week.' } }).props.children, 'No events this week.')
  const now = Date.parse('2026-11-08T09:00:00+00:00')
  assert.equal(mod.calendarSub(cal, now), 'Written 2 hours ago')
  assert.equal(mod.calendarSub({ ...cal, stale: true }, now), 'Written 2 hours ago · Not updated for over a day')
  assert.equal(mod.calendarSub({ status: 'missing' }, now), '')
})

test('life: sent to the tasks agent as a card; notes only from the expand', () => {
  assert.deepEqual(mod.pendingView({ status: 'waiting', label: 'Sent to tasks agent', owner: 'tasks agent' }, 'life'),
    { text: 'Sent to tasks agent', state: 'waiting', retry: false })
  assert.equal(mod.pendingView({ status: 'waiting', card_id: 't_1' }, 'life').text, 'Sent to tasks agent · t_1')
  assert.equal(mod.pendingView({ status: 'sending' }, 'life').text, 'Sending…')
  assert.equal(mod.pendingView({ status: 'failed', error: 'x' }, 'life').retry, true)
  const life = { id: 'tk-a', kind: 'life', notes: [], notes_count: 2 }
  assert.deepEqual(mod.itemNotes(life, undefined), [])
  assert.equal(mod.noteCount(life, undefined), 2)
  const det = { notes: [{ at: 1, text: 'a' }, { at: 2, text: 'b' }, { at: 3, text: 'c' }] }
  assert.equal(mod.itemNotes(life, det).length, 3)
  assert.equal(mod.noteCount(life, det), 3)
  const todo = { id: 'bl-1', kind: 'todo', notes: [{ text: 'x' }] }
  assert.deepEqual(mod.itemNotes(todo, { notes: [] }), [{ text: 'x' }]) // others unchanged
  // The life confirm asks the tasks agent (complete, reversible); it never promises a direct write.
  assert.match(SRC, /Ask the tasks agent to remove the task\?/)
  // The chip trigger stays a raw <button>, never a function component (Radix Slot needs a ref).
  assert.doesNotMatch(SRC, /jsx\(PT, \{ asChild: true, children: jsx\(ChipButton/)
  assert.match(SRC, /jsx\(PT, \{ asChild: true, children: jsxs\('button'/)
})

test('pending view: sending -> waiting for the owner, failed -> retry', () => {
  assert.equal(mod.pendingView(null, 'life'), null)
  assert.deepEqual(mod.pendingView({ status: 'sending' }, 'life'), { text: 'Sending…', state: 'sending', retry: false })
  assert.equal(mod.pendingView({ status: 'waiting', owner: 'insights agent' }, 'insights').text, 'Waiting for insights agent')
  assert.equal(mod.pendingView({ status: 'waiting', card_id: 't_aaaa1111' }, 'needs_you').text, 'Waiting for orchestrator')
  assert.equal(mod.pendingView({ label: 'Waiting', owner: 'orchestrator' }, 'todo').state, 'waiting') // an old state.json
  const f = mod.pendingView({ status: 'failed', error: 'boom' }, 'todo')
  assert.deepEqual(f, { text: 'Failed — retry', state: 'failed', retry: true, error: 'boom' })
})

function boardWith() {
  return { life: { items: [{ id: 'tk-a', kind: 'life', pending: null }, { id: 'tk-b', kind: 'life', pending: null }] },
    insights: { items: [{ id: 'in-x', kind: 'insights', pending: null }] }, needs_you: { items: [] }, todo: { items: [] } }
}

test('fireAction marks "Sending…" synchronously, before the POST resolves', async () => {
  sdk.cache.data = boardWith()
  sdk.cache.sets.length = 0
  let release
  const slow = new Promise(r => { release = r })
  const done = mod.fireAction(() => slow, 'life', 'tk-a', 'note', 'hello')
  // Synchronously, with the request still in flight:
  assert.equal(sdk.cache.data.life.items[0].pending.status, 'sending')
  assert.equal(sdk.cache.data.life.items[0].pending.label, 'Sending…')
  assert.equal(sdk.cache.data.life.items[1].pending, null) // other items untouched
  release({ ok: true, pending: { status: 'sending', label: 'Sending…', owner: 'tasks agent', op: 'x' } })
  assert.equal(await done, true)
  assert.equal(sdk.cache.data.life.items[0].pending.op, 'x')
})

test('fireAction: a failed POST shows the retry state on that item only', async () => {
  sdk.cache.data = boardWith()
  const ok = await mod.fireAction(() => Promise.reject(new Error('network down')), 'insights', 'in-x', 'delete', '')
  assert.equal(ok, false)
  const p = sdk.cache.data.insights.items[0].pending
  assert.equal(p.status, 'failed')
  assert.equal(p.local, true)
  assert.equal(mod.pendingView(p, 'insights').text, 'Failed — retry')
  assert.equal(sdk.cache.data.life.items[0].pending, null)
})

test('withPending is pure', () => {
  const b = boardWith()
  const b2 = mod.withPending(b, 'life', 'tk-b', { status: 'sending' })
  assert.equal(b.life.items[1].pending, null)
  assert.equal(b2.life.items[1].pending.status, 'sending')
  assert.equal(mod.withPending(undefined, 'life', 'x', {}), undefined)
})

test('item actions never disable or block the pane; undo has a local request guard', () => {
  const itemSource = SRC.slice(SRC.indexOf('export function Item('), SRC.indexOf('function List('))
  assert.doesNotMatch(itemSource, /setBusy|await run\(|await fireAction/)
  assert.doesNotMatch(SRC, /disabled: busy/)
})

test('insights: grouped by kind in a fixed order; missing / empty messages', () => {
  const items = [
    { id: 'in-3', insight_kind: 'optimization' }, { id: 'in-1', insight_kind: 'tracking' },
    { id: 'in-2', insight_kind: 'update' }, { id: 'in-4', insight_kind: 'tracking' }, { id: 'in-5', insight_kind: 'x' }
  ]
  const g = mod.groupInsights(items)
  assert.deepEqual(g.map(x => [x.label, x.items.map(i => i.id)]),
    [['Tracking', ['in-1', 'in-4']], ['Update', ['in-2']], ['Optimization idea', ['in-3']]])
  const ctx = fakeCtx()
  const api = mod.makeApi(ctx)
  assert.equal(mod.InsightsBody({ insights: { status: 'missing', items: [], message: 'Nothing written yet' }, api, ctx }).props.children,
    'Nothing written yet')
  assert.equal(mod.InsightsBody({ insights: undefined, api, ctx }).props.children, 'The insights agent has not written insights yet.')
  assert.equal(mod.InsightsBody({ insights: { status: 'empty', items: [], message: 'No insights right now.' }, api, ctx }).props.children,
    'No insights right now.')
  const tree = mod.InsightsBody({ insights: { status: 'ok', items }, api, ctx })
  assert.equal(tree.length, 3 + 4) // 3 group headers + 4 known items
})

test('insights header shows generated_at and data_freshness', () => {
  const now = Date.parse('2026-11-08T12:00:00+00:00')
  assert.equal(mod.freshnessLine({ status: 'ok', generated_at: '2026-11-08T10:00:00+00:00', data_freshness: 'Sample data to Nov 7' }, now),
    'Written 2 hours ago · Sample data to Nov 7')
  assert.equal(mod.freshnessLine({ status: 'empty', generated_at: 'not a date', data_freshness: '' }, now), 'Written not a date')
  assert.equal(mod.freshnessLine({ status: 'missing' }, now), '')
})

test('chip counts life + needs_you only (never insights, never the backlog)', () => {
  assert.equal(mod.chipCount(null), null)
  assert.equal(mod.chipCount({ count: 5, todo: { items: [1, 2, 3] } }), 5)
  assert.equal(mod.chipCount({ life: { items: [1] }, needs_you: { items: [1, 2] }, todo: { items: [1, 2, 3, 4] },
    insights: { items: [1, 2, 3, 4, 5] } }), 3)
})

test('api paths and bodies', async () => {
  const ctx = fakeCtx()
  const api = mod.makeApi(ctx)
  await api.board(true)
  await api.note('needs_you', 't_aaaa1111', 'hello')
  await api.remove('todo', 'bl-0123456789ab')
  await api.item('life', 'tk-x')
  await api.retry('insights', 'in-a')
  assert.deepEqual(ctx.rests.map(r => r.path), ['/board?fresh=true', '/item/needs_you/t_aaaa1111/note',
    '/item/todo/bl-0123456789ab/delete', '/item/life/tk-x', '/item/insights/in-a/retry'])
  assert.equal(ctx.rests[4].opts.method, 'POST')
  assert.deepEqual(ctx.rests[1].opts, { method: 'POST', body: { text: 'hello' } })
})

test('chip click opens the board as a workspace tab', () => {
  const ctx = fakeCtx()
  assert.equal(mod.openBoard(ctx, mod.makeApi(ctx)), 'workspace')
  assert.equal(sdk.calls.workspace.at(-1).id, 'owner-board')
  assert.equal(sdk.calls.workspace.at(-1).o.title, 'Owner Dashboard')
})

const P = { Popover: props => ({ type: 'Popover', props }), PopoverContent: props => ({ type: 'PopoverContent', props }),
  PopoverTrigger: props => ({ type: 'PopoverTrigger', props }) }

test('chip renders a popover trigger when the SDK has Popover', () => {
  const ctx = fakeCtx()
  const api = mod.makeApi(ctx)
  sdk.queries.length = 0
  sdk.queries.nextData = { count: 4, life: { items: [] }, insights: { items: [] }, needs_you: { items: [] }, todo: { items: [] } }
  const tree = mod.Chip({ ctx, api, parts: P })
  sdk.queries.nextData = undefined
  assert.equal(tree.type, P.Popover)
  assert.equal(tree.props.open, false)
  assert.equal(typeof tree.props.onOpenChange, 'function') // Esc / outside click -> onOpenChange(false)
  const [trigger, content] = tree.props.children
  assert.equal(trigger.type, P.PopoverTrigger)
  assert.equal(trigger.props.asChild, true)
  // asChild must get a HOST element so Radix Slot can attach ref + onClick (a component drops the ref).
  const btn = trigger.props.children
  assert.equal(btn.type, 'button')
  assert.equal(btn.props.onClick, undefined, 'the trigger itself toggles; no direct pane open')
  assert.equal(content.type, P.PopoverContent)
  assert.equal(content.props.side, 'top')
  assert.match(content.props.style.width, /400px/)
  assert.equal(content.props.children, null) // closed: nothing rendered, no space taken
  // One board query only (the popover reuses the chip's data).
  assert.equal(sdk.queries.filter(o => JSON.stringify(o.queryKey) === JSON.stringify(mod.QUERY_KEY)).length, 1)
})

test('chip falls back to opening the pane when Popover is missing', () => {
  const ctx = fakeCtx()
  const tree = mod.Chip({ ctx, api: mod.makeApi(ctx), parts: null })
  assert.equal(tree.type.displayName, 'Tip')
  const inner = tree.props.children
  const btn = inner.type(inner.props)
  assert.equal(btn.type, 'button')
  const before = sdk.calls.workspace.length
  btn.props.onClick()
  assert.equal(sdk.calls.workspace.length, before + 1)
  assert.equal(sdk.calls.workspace.at(-1).id, 'owner-board')
  // This test SDK has no Popover, so the default is the fallback.
  assert.equal(mod.POPOVER, null)
})

test('popover content: compact sections + "Open as pane" opens the pane', () => {
  const ctx = fakeCtx()
  const api = mod.makeApi(ctx)
  const b = { generated_at: 1, life: { items: [] }, insights: { status: 'empty', items: [] }, needs_you: { items: [] }, todo: { items: [] } }
  let opened = 0
  const qb = mod.QuickBoard({ b, q: { data: b }, ctx, api, onOpenPane: () => { opened++ } })
  const [head, body] = qb.props.children
  const openBtn = head.props.children[2]
  assert.equal(openBtn.props.children, 'Open as pane')
  openBtn.props.onClick()
  assert.equal(opened, 1)
  assert.equal(body.props.className, 'jd-pop-body')
  assert.equal(body.props.children.type, mod.Sections)
  assert.equal(body.props.children.props.compact, true)
  const secs = mod.Sections(body.props.children.props)
  assert.match(secs.props.className, /jd-compact/)
  assert.match(SRC, /\.jd-pop-body\{max-height:[^}]*overflow-y:auto/)
  assert.equal(mod.insideDialog({ closest: () => ({}) }), true)
  assert.equal(mod.insideDialog(null), false)
})

test('relative times', () => {
  const now = 1_800_000_000_000
  const s = now / 1000
  assert.equal(mod.ago(s - 10, now), 'now')
  assert.equal(mod.ago(s - 3 * 60, now), '3 minutes ago')
  assert.equal(mod.ago(s - 2 * 3600, now), '2 hours ago')
  assert.equal(mod.ago(s - 86400, now), 'yesterday')
  assert.equal(mod.ago(s - 5 * 86400, now), '5 days ago')
  assert.equal(mod.ago(s - 21 * 86400, now), '3 weeks ago')
  assert.match(mod.metaLine({ created_at: s - 5 * 86400, updated_at: s - 3600 }, now), /^Opened 5 days ago · Updated 1 hour ago$/)
})

test('tasks section: snapshot freshness / stale / truncated, missing / empty', () => {
  const now = Date.parse('2026-11-08T19:00:00+00:00')
  const life = { status: 'ok', generated_at: '2026-11-08T17:00:00+00:00', stale: false, truncated: false,
    items: [{ id: 'tk-notes', kind: 'life', title: 'Sample: sign the sample form', summary: 'Tomorrow · Sample main list', pending: null }] }
  assert.equal(mod.tasksSub(life, now), 'Written 2 hours ago')
  assert.equal(mod.tasksSub({ ...life, stale: true }, now), 'Written 2 hours ago · Not updated for over a day')
  assert.equal(mod.tasksSub({ ...life, truncated: true }, now), 'Written 2 hours ago · There may be more tasks')
  assert.equal(mod.tasksSub({ status: 'missing' }, now), '')
  assert.equal(mod.tasksSub(undefined, now), '')
  const ctx = fakeCtx()
  const api = mod.makeApi(ctx)
  const list = mod.TasksBody({ life, api, ctx, nowMs: now })
  assert.equal(list.props.items.length, 1)
  assert.equal(mod.TasksBody({ life: { status: 'missing', items: [], message: 'No snapshot yet' }, api, ctx }).props.children, 'No snapshot yet')
  assert.equal(mod.TasksBody({ life: undefined, api, ctx }).props.children, 'The tasks snapshot has not been written yet.')
  assert.equal(mod.TasksBody({ life: { status: 'empty', items: [], message: 'No open tasks right now.' }, api, ctx }).props.empty,
    'No open tasks right now.')
  // The section header shows the freshness line; the count is the tasks.
  const b = { life, insights: { status: 'empty', items: [] }, calendar: { status: 'missing' }, needs_you: { items: [] }, todo: { items: [] } }
  const [lifeCol] = mod.Sections({ b, ctx, api, nowMs: now }).props.children
  const tasksSec = lifeCol.props.children[2]
  assert.equal(tasksSec.props.title, 'Tasks')
  assert.equal(tasksSec.props.count, 1)
  assert.equal(tasksSec.props.sub, 'Written 2 hours ago')
  // An old board payload (no status, items only) still renders.
  assert.ok(mod.Sections({ b: { life: { items: [] } }, ctx, api, nowMs: now }))
})

test('every user-visible text is in the STRINGS table', () => {
  assert.equal(typeof mod.STRINGS.kind.todo, 'string')
  for (const k of ['calendar', 'life', 'insights', 'needs_you', 'todo', 'someday']) assert.ok(mod.STRINGS.kind[k], k)
  assert.equal(mod.KIND_LABEL, mod.STRINGS.kind)
})
