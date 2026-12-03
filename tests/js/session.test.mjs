// node --import ./tests/js/register.mjs --test tests/js/session.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'

globalThis.document = { createElement: () => ({ remove() {} }), head: { append() {} } }
const mod = await import('../../desktop/plugin.js')

const MAIL = {
  id: 'bl-aaaaaaaaaaaa', kind: 'todo', title: 'Mail triage without sending',
  session: { why: 'The assistant sorts your mail every morning.', what: 'Three clicks from you: a new connection.', duration: 'about 20 minutes' },
  refs: { cards: ['t_0a1b2c3d', 't_1b2c3d4e'], sessions: [], files: ['notes/DECISIONS.md'] }, sub: [],
  source: { type: 'file', path: 'BACKLOG.md' }
}

const NEW_TAB = 'tab-new-0001'

/** A Desktop with a main chat + one tab, each holding its own draft; `openSessionTab` adds a tab. */
function fakeHost({ takeAfter = 0, submitOk = true, tabId = NEW_TAB, noVerb = false } = {}) {
  const log = { opened: [], drafts: [], focus: [], submit: [], notify: [], newChat: [] }
  const composers = { 'main-chat': 'draft in main', 'tab-a': 'draft in tab A' }
  let calls = 0
  const h = {
    notify: o => log.notify.push(o),
    newChat: (p, o) => log.newChat.push({ p, o }),
    composer: {
      setDraft: async (id, text) => {
        log.drafts.push({ id, text }); calls += 1
        if (calls <= takeAfter || !(id in composers)) return false   // an unmounted/unknown address fails closed
        composers[id] = text; return true
      },
      focus: id => log.focus.push(id),
      submit: (id, text) => { log.submit.push({ id, text }); return submitOk }
    }
  }
  if (!noVerb) {
    h.openSessionTab = async o => { log.opened.push(o); if (tabId) composers[tabId] = ''; return tabId }
  }
  return { log, host: h, composers }
}
const noWait = () => Promise.resolve()

test('sessionPrompt: a brief from the owner to the orchestrator (full shape)', () => {
  const p = mod.sessionPrompt(MAIL)
  const expected = [
    'Orchestrator, I\'m opening the session "Mail triage without sending" from the dashboard now, and you run it with me.',
    '',
    'About the session (as written on the dashboard card):',
    '- Why: The assistant sorts your mail every morning.',
    '- What needs to happen: Three clicks from you: a new connection.',
    '- Estimated duration: about 20 minutes',
    '',
    'References:',
    '- Kanban cards: t_0a1b2c3d, t_1b2c3d4e',
    '- Files: notes/DECISIONS.md',
    '- The full item: BACKLOG.md, "Mail triage without sending"',
    '',
    'What I ask of you:',
    '1. Read the references and check the current state: what is already done, what is still open, and what changed since the card was written.',
    '2. Explain briefly what we are doing in this session and the plan.',
    '3. Propose the first step. Do not take any action that needs my approval before I say yes.',
    '4. At the end of the session, if the item is complete, close it in the backlog and on the dashboard.'
  ].join('\n')
  assert.equal(p, expected)
  assert.doesNotMatch(p, /Earlier sessions/)                              // empty ref groups are omitted
  assert.doesNotMatch(p, /[\u200e\u200f\u202a-\u202e\u2066-\u2069]/)    // no bidi control characters
})

test('sessionPrompt: previous sessions are listed when present; an item with no card text keeps only refs', () => {
  const p = mod.sessionPrompt({ id: 'bl-x', title: 'Empty', session: {}, refs: { cards: [], sessions: ['s_1', 's_2'], files: [] } })
  assert.match(p, /\n- Earlier sessions: s_1, s_2\n/)
  assert.doesNotMatch(p, /About the session|- Why:|What needs to happen|Estimated duration|Kanban cards|Files:/)
  assert.match(p, /^Orchestrator, I'm opening the session "Empty" from the dashboard now, and you run it with me\.\n\nReferences:\n/)
  assert.doesNotMatch(p, /\n\n\n/, 'no stray blank lines')
  assert.doesNotThrow(() => mod.sessionPrompt({ id: 'bl-y', title: 'No fields' }))
})

test('startSession: new tab for the orchestrator (default), seeds ONLY that tab, focus it, NO submit, other chats untouched', async () => {
  const { host, log, composers } = fakeHost()
  assert.equal(mod.START_SUBMIT, false)
  const r = await mod.startSession(MAIL, { h: host, wait: noWait })
  assert.equal(r, 'draft')
  assert.deepEqual(log.opened, [{ profile: 'default' }])
  assert.equal(log.newChat.length, 0, 'never host.newChat: that turns the MAIN surface into a fresh draft')
  assert.deepEqual(log.drafts.map(d => d.id), [NEW_TAB], 'the draft goes to the new tab id, never "new" / null / another session')
  assert.equal(log.drafts[0].text, mod.sessionPrompt(MAIL))
  assert.deepEqual(log.focus, [NEW_TAB])
  assert.equal(log.submit.length, 0, 'nothing is sent to the model by the button')
  assert.equal(composers['main-chat'], 'draft in main')
  assert.equal(composers['tab-a'], 'draft in tab A')
  assert.equal(composers[NEW_TAB], mod.sessionPrompt(MAIL))
})

test('startSession: retries the new tab composer until it mounts, one tab only', async () => {
  const { host, log } = fakeHost({ takeAfter: 3 })
  assert.equal(await mod.startSession(MAIL, { h: host, wait: noWait }), 'draft')
  assert.equal(log.drafts.length, 4)
  assert.ok(log.drafts.every(d => d.id === NEW_TAB))
  assert.equal(log.opened.length, 1, 'one tab only, however many draft attempts')
})

test('startSession: submit is opt-in and addresses the new tab only', async () => {
  const { host, log } = fakeHost()
  assert.equal(await mod.startSession(MAIL, { h: host, wait: noWait, submit: true }), 'sent')
  assert.deepEqual(log.submit.map(s => s.id), [NEW_TAB])
})

test('startSession: composer never takes the draft -> text copied, user told, no throw, no other session written', async () => {
  const { host, log, composers } = fakeHost({ takeAfter: 10 ** 6 })
  const copied = []
  const r = await mod.startSession(MAIL, { h: host, wait: noWait, os: { writeClipboard: async t => { copied.push(t); return true } } })
  assert.equal(r, 'copied')
  assert.equal(copied[0], mod.sessionPrompt(MAIL))
  assert.equal(log.drafts.length, mod.START_RETRIES)
  assert.ok(log.drafts.every(d => d.id === NEW_TAB))
  assert.equal(log.notify.length, 1)
  assert.match(log.notify[0].message, /copied/)
  assert.equal(composers['main-chat'], 'draft in main')
  assert.equal(composers['tab-a'], 'draft in tab A')
})

test('startSession: tab opened but its id is unknown (null) -> NO setDraft anywhere, clipboard fallback', async () => {
  const { host, log, composers } = fakeHost({ tabId: null })
  const copied = []
  const r = await mod.startSession(MAIL, { h: host, wait: noWait, os: { writeClipboard: async t => { copied.push(t); return true } } })
  assert.equal(r, 'copied')
  assert.equal(log.drafts.length, 0, 'an unidentified target is never guessed: no draft write at all')
  assert.equal(log.focus.length, 0)
  assert.equal(copied[0], mod.sessionPrompt(MAIL))
  assert.match(log.notify[0].message, /copied/)
  assert.equal(composers['main-chat'], 'draft in main')
  assert.equal(composers['tab-a'], 'draft in tab A')
})

test('startSession: openSessionTab rejects -> fails soft with the clipboard fallback', async () => {
  const { host, log } = fakeHost()
  host.openSessionTab = async () => { throw new Error('boom') }
  const r = await mod.startSession(MAIL, { h: host, wait: noWait, os: { writeClipboard: async () => true } })
  assert.equal(r, 'copied')
  assert.equal(log.drafts.length, 0)
  assert.equal(log.newChat.length, 0)
})

test('startSession: a Desktop without host.openSessionTab never falls back to newChat -> clipboard + notify', async () => {
  const { host, log } = fakeHost({ noVerb: true })
  const copied = []
  const r = await mod.startSession(MAIL, { h: host, wait: noWait, os: { writeClipboard: async t => { copied.push(t); return true } } })
  assert.equal(r, 'copied')
  assert.equal(log.newChat.length, 0)
  assert.equal(log.drafts.length, 0)
  assert.equal(copied.length, 1)
  assert.equal(log.notify.length, 1)
})

test('startSession: no clipboard either -> failed, user told, no throw', async () => {
  const { host, log } = fakeHost({ noVerb: true })
  assert.equal(await mod.startSession(MAIL, { h: host, wait: noWait }), 'failed')
  assert.equal(log.notify.length, 1)
})

test('startSession: an old SDK without the composer api fails soft', async () => {
  const log = []
  const r = await mod.startSession(MAIL, { h: { notify: o => log.push(o), newChat() {} }, wait: noWait })
  assert.equal(r, 'failed')
  assert.equal(log.length, 1)
})

test('api: defer / restore paths', async () => {
  const rests = []
  const api = mod.makeApi({ rest: (path, opts) => { rests.push({ path, opts }); return Promise.resolve({ ok: true }) } })
  await api.defer('bl-aaaaaaaaaaaa')
  await api.restore('bl-aaaaaaaaaaaa')
  assert.deepEqual(rests.map(r => r.path), ['/item/todo/bl-aaaaaaaaaaaa/defer', '/item/someday/bl-aaaaaaaaaaaa/restore'])
  assert.ok(rests.every(r => r.opts.method === 'POST'))
})

function find(node, pred, out = []) {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) { node.forEach(n => find(n, pred, out)); return out }
  if (pred(node)) out.push(node)
  if (node.props) find(node.props.children, pred, out)
  return out
}
const text = node => JSON.stringify(node)

test('Sections: someday is last in the Agents column, collapsed by default, not in any count', () => {
  const ctx = { storage: { get: (k, d) => d, set() {} }, os: {} }
  const b = {
    life: { items: [] }, insights: { items: [] }, calendar: { items: [] }, needs_you: { items: [{ id: 'k', kind: 'needs_you', title: 'x' }] },
    todo: { items: [MAIL] }, someday: { items: [{ ...MAIL, id: 'bl-bbbbbbbbbbbb', kind: 'someday', title: 'Waiting' }] }
  }
  const tree = mod.Sections({ b, ctx, api: mod.makeApi({ rest: () => Promise.resolve({}) }), nowMs: Date.now() })
  const cols = find(tree, n => n.props && n.props.className === 'jd-col')
  const agents = cols[1].props.children
  const sections = find(agents, n => n.props && n.props.storageKey)
  assert.deepEqual(sections.map(s => s.props.title), ['Needs you', 'To do', 'Someday'])
  const sd = sections[sections.length - 1]
  assert.equal(sd.props.defaultCollapsed, true)
  assert.equal(sd.props.count, 1)
  const h3 = find(agents, n => n.type === 'h3')[0]
  assert.equal(h3.props.children[1].props.n, 2)  // 1 needs_you + 1 todo; the parked one is not counted
  assert.equal(mod.chipCount({ life: { items: [] }, needs_you: { items: [{}] }, todo: { items: [MAIL] }, someday: { items: [MAIL, MAIL] } }), 1)
})

test('Item: a session card shows Why / What to do / Duration and Start; a plain item keeps its summary and has no Start', () => {
  const ctx = { storage: { get: (k, d) => d, set() {} }, os: {} }
  const api = mod.makeApi({ rest: () => Promise.resolve({}) })
  const render = item => text(mod.Item({ item, api, ctx, nowMs: Date.now() }))
  const card = render(MAIL)
  assert.match(card, /Why: /); assert.match(card, /What to do: /); assert.match(card, /Duration: about 20 minutes/)
  assert.match(card, /"children":"Start"/)
  assert.match(card, /Defer to someday/)
  assert.doesNotMatch(card, /jd-line/, 'the free summary is replaced by the card')
  const plain = render({ id: 'bl-cccccccccccc', kind: 'todo', title: 'Plain', summary: 'A long plain note', sub: [] })
  assert.match(plain, /A long plain note/)
  assert.doesNotMatch(plain, /"children":"Start"/)
  assert.doesNotMatch(plain, /jd-why/)
  assert.match(plain, /Defer to someday/)          // every working item can be parked
})

test('Item: a parked item offers Restore only (no note, no remove, no Start)', () => {
  const ctx = { storage: { get: (k, d) => d, set() {} }, os: {} }
  const api = mod.makeApi({ rest: () => Promise.resolve({}) })
  const s = text(mod.Item({ item: { ...MAIL, id: 'bl-bbbbbbbbbbbb', kind: 'someday' }, api, ctx, nowMs: Date.now() }))
  assert.match(s, /Restore/)
  assert.doesNotMatch(s, /Defer to someday/); assert.doesNotMatch(s, /"children":"Start"/)
  assert.doesNotMatch(s, /"Remove"|Note \/ status/)
})
