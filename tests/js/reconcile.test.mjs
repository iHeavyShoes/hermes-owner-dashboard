import { test } from 'node:test'
import assert from 'node:assert/strict'
globalThis.document = { createElement: () => ({ remove() {} }), head: { append() {} } }
const mod = await import('../../desktop/plugin.js')
function fakeStorage(initial) {
  const data = new Map(initial ? [[mod.RECENT_STORE_KEY, JSON.stringify(initial)]] : [])
  return { getItem: k => (data.has(k) ? data.get(k) : null), setItem: (k, v) => data.set(k, String(v)), data }
}

test('recent closures expose quote, session, state and one-click undo', async () => {
  const calls = []
  const api = mod.makeApi({ rest: (path, options) => { calls.push([path, options]); return Promise.resolve({ ok: true, queued: true }) } })
  const entry = { op: 'jd:abc', title: 'Sample item', quote: 'I finished the sample check', session_id: 's1', profile: 'default', status: 'applied' }
  const tree = mod.RecentClosures({ items: [entry], api, storage: fakeStorage({ pinned: true }) })
  const text = JSON.stringify(tree)
  assert.match(text, /Recently closed/)
  assert.match(text, /I finished the sample check/)
  assert.match(text, /s1/)
  function find(node) {
    if (!node || typeof node !== 'object') return null
    if (node.props?.children === 'Undo') return node
    const children = node.props?.children
    for (const child of Array.isArray(children) ? children : [children]) {
      if (Array.isArray(child)) { for (const sub of child) { const hit = find(sub); if (hit) return hit } }
      const hit = find(child); if (hit) return hit
    }
    return null
  }
  await find(tree).props.onClick()
  assert.equal(calls[0][0], '/reconcile/jd%3Aabc/undo')
  assert.equal(calls[0][1].method, 'POST')
  assert.match(JSON.stringify(mod.RecentClosures({ items: [{ ...entry, status: 'waiting' }], api, storage: fakeStorage({ pinned: true }) })), /Waiting for the owner/)
  assert.equal(mod.RecentClosures({ items: [], api }), null)
})

const E = (at, extra = {}) => ({ op: 'jd:' + 'a'.repeat(64), title: 'Item', quote: 'Done', session_id: 's1', profile: 'default', status: 'applied', at, ...extra })

test('strip collapses to one line with the count; nothing new since last view => collapsed by default', () => {
  const store = fakeStorage({ seen: 200 })
  const tree = mod.RecentClosures({ items: [E(100), E(150), E(190)], api: {}, storage: store })
  const text = JSON.stringify(tree)
  assert.match(text, /Recently closed \(3\)/)
  assert.doesNotMatch(text, /Undo/)
  assert.doesNotMatch(text, /Done/)
  assert.equal(tree.props['data-collapsed'], true)
})

test('a closure newer than the last view opens the strip and marks it seen', () => {
  const store = fakeStorage({ seen: 100 })
  const tree = mod.RecentClosures({ items: [E(100), E(300)], api: {}, storage: store })
  assert.equal(tree.props['data-collapsed'], false)
  assert.match(JSON.stringify(tree), /Undo/)
  assert.equal(JSON.parse(store.getItem(mod.RECENT_STORE_KEY)).seen, 300)
  // refresh: same items again, now nothing new => collapsed (persisted state, not component state)
  assert.equal(mod.RecentClosures({ items: [E(100), E(300)], api: {}, storage: store }).props['data-collapsed'], true)
})

test('toggle persists across refreshes: pinned open stays open, collapse sticks', () => {
  const store = fakeStorage({ seen: 500, pinned: true })
  assert.equal(mod.RecentClosures({ items: [E(100)], api: {}, storage: store }).props['data-collapsed'], false)
  // click the header: capture the real onClick; the stub's setState is a no-op, so assert what it persisted
  const header = mod.RecentClosures({ items: [E(100)], api: {}, storage: store }).props.children[0]
  header.props.onClick()
  assert.deepEqual(JSON.parse(store.getItem(mod.RECENT_STORE_KEY)), { seen: 100, pinned: false })
  assert.equal(mod.RecentClosures({ items: [E(100)], api: {}, storage: store }).props['data-collapsed'], true)
  const collapsedHeader = mod.RecentClosures({ items: [E(100)], api: {}, storage: store }).props.children[0]
  collapsedHeader.props.onClick()
  assert.equal(JSON.parse(store.getItem(mod.RECENT_STORE_KEY)).pinned, true)
})

test('storage failure or empty storage never breaks the strip; empty list renders nothing', () => {
  const broken = { getItem() { throw new Error('denied') }, setItem() { throw new Error('denied') } }
  assert.doesNotThrow(() => mod.RecentClosures({ items: [E(100)], api: {}, storage: broken }))
  assert.equal(mod.RecentClosures({ items: [], api: {}, storage: fakeStorage() }), null)
  assert.equal(mod.RecentClosures({ items: [E(100)], api: {}, storage: null }).props['data-collapsed'], false)
})

test('every basis shows its reason; manual closures show who closed; duplicate shows the keeper', () => {
  const open = fakeStorage({ pinned: true })
  const render = e => JSON.stringify(mod.RecentClosures({ items: [e], api: {}, storage: open }))
  assert.match(render(E(1, { basis: 'manual', by: 'the orchestrator', reason: 'manual cleanup' })), /Closed by hand by the orchestrator — manual cleanup/)
  assert.match(render(E(1, { basis: 'done_elsewhere', reason: 'sample analysis', evidence: { type: 'card', card_id: 't_abc1', quote: 'Completed' } })), /The work was done another way — sample analysis[\s\S]*t_abc1/)
  assert.match(render(E(1, { basis: 'duplicate', merged_title: 'Main item', reason: 'same matter' })), /Merged into: Main item/)
  assert.match(render(E(1, { basis: 'resolved_alert', reason: 'run passed', evidence: { type: 'message', profile: 'p', session_id: 's', quote: 'green' } })), /A technical alert that resolved/)
  assert.match(render(E(1)), /You said so explicitly/)
})
