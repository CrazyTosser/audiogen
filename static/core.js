import { reactive } from './vue.js'
export const $ = (id) => document.getElementById(id)
export let book, chapter, voice
export function bindSelectors() {
  book = $('book')
  chapter = $('chapter')
  voice = $('voice')
}
export const model = reactive({
  listenLabel: '',
  state: null,
  dirty: false,
  busy: false,
  selection: null,
  drafts: [],
  voices: [],
  heading: '',
  message: '',
  error: false,
  batches: null,
  disconnected: false,
  queueOpen: false,
  selected: [],
  titles: [],
  entries: [],
  stressChoices: [],
  lexWord: '',
  searching: false,
})
export async function api(action, data = {}) {
  const res = await fetch('/' + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
  const json = await res.json()
  if (!res.ok) throw Error(json)
  return json
}
export function status(text, error = false) {
  model.message = text
  model.error = error
}
export async function task(text, fn) {
  if (model.busy) return
  model.busy = true
  status(text)
  try {
    const message = await fn()
    status(
      message ||
        model.state?.error ||
        (model.state?.active ? 'Озвучка в фоне · Другие фрагменты доступны' : 'Сохранено'),
      !!model.state?.error,
    )
  } catch (e) {
    status(e.message, true)
  } finally {
    model.busy = false
    document.dispatchEvent(new Event('studio:idle'))
  }
}
export function options(el, arr, numeric = false) {
  el.replaceChildren(
    ...arr.map((t, i) => new Option(numeric ? i + 1 + ' · ' + t : t, numeric ? i + 1 : t)),
  )
}
