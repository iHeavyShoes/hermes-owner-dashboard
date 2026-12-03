// Resolve the three allowed bare specifiers to in-memory stubs (node --import ./tests/js/register.mjs).
const STUBS = {
  '@hermes/plugin-sdk': `
    export const calls = { notify: [], navigate: [], workspace: [], invalidate: [] }
    export const host = {
      notify: o => calls.notify.push(o),
      navigate: r => calls.navigate.push(r),
      openWorkspace: (id, o) => { calls.workspace.push({ id, o }); return () => {} }
    }
    export const queries = []
    export const useQuery = o => { queries.push(o); return { data: queries.nextData, isLoading: !queries.nextData, opts: o } }
    export const cache = { data: undefined, sets: [] }
    export const queryClient = {
      invalidateQueries: q => calls.invalidate.push(q),
      setQueryData: (key, upd) => {
        cache.data = typeof upd === 'function' ? upd(cache.data) : upd
        cache.sets.push(JSON.parse(JSON.stringify(cache.data ?? null)))
      }
    }
    export const STATUSBAR_AREAS = { right: 'statusBar.right', left: 'statusBar.left' }
    export const PALETTE_AREA = 'palette'
    const C = name => { const f = props => ({ type: name, props }); f.displayName = name; return f }
    export const Button = C('Button'), Textarea = C('Textarea'), ConfirmDialog = C('ConfirmDialog'), Badge = C('Badge'), Tip = C('Tip')
  `,
  'react/jsx-runtime': `
    export const jsx = (type, props) => ({ type, props })
    export const jsxs = jsx
  `,
  react: `export const useState = v => [typeof v === 'function' ? v() : v, () => {}]; export default {}`
}
export async function resolve(specifier, context, next) {
  if (specifier in STUBS) return { url: 'stub:' + specifier, shortCircuit: true }
  return next(specifier, context)
}
export async function load(url, context, next) {
  if (url.startsWith('stub:')) return { format: 'module', source: STUBS[url.slice(5)], shortCircuit: true }
  return next(url, context)
}
