import { reactive, computed, toRefs, onMounted, onUnmounted } from './vue.js'
export function useEvent(target, type, handler) {
  onMounted(() => target.addEventListener(type, handler))
  onUnmounted(() => target.removeEventListener(type, handler))
}
export const fragments = new Map()
export const model = reactive({
  books: [],
  book: '',
  chapter: 1,
  voice: '',
  continuous: false,
  engine: 'sdpa-b2',
  profile: 'narrator',
  takeCount: 3,
  mixedTakes: false,
  clearing: false,
  playing: null,
  lexOpen: false,
  listenLabel: '',
  state: null,
  dirty: false,
  busy: false,
  selection: null,
  drafts: [],
  voices: [],
  voiceLabels: {},
  voiceKinds: {},
  voiceDesign: {},
  heading: '',
  message: '',
  error: false,
  batches: null,
  disconnected: false,
  queueOpen: false,
  paused: null,
  titles: [],
  disabledChapters: new Set(),
})
export const { book, chapter, voice, state, paused } = toRefs(model)
export const titles = computed(() => model.titles.map((title, i) => i + 1 + ' · ' + title))
export function updateCatalog(lib) {
  model.voices = lib.voices
  model.voiceLabels = lib.voiceLabels ?? {}
  model.voiceKinds = lib.voiceKinds ?? {}
  model.voiceDesign = lib.voiceDesign ?? {}
}
export const builtinVoices = computed(() => model.voices.filter(id => !designed(id)))
export const designedVoices = computed(() => model.voices.filter(designed))
export function designed(id) {
  return model.voiceKinds[id] === 'designed'
}
export function voiceLabel(name) {
  return model.voiceLabels[name] ?? name
}
export function autoAccent(input) {
  const converted = input.value.replace(/([аеёиоуыэюя])"/gi, '$1\u0301')
  if (converted !== input.value) {
    const { selectionStart, selectionEnd } = input
    input.value = converted
    input.setSelectionRange(selectionStart, selectionEnd)
  }
  return converted
}
export async function api(action, data = {}) {
  const res = await fetch('/' + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
  const json = await res.json()
  if (!res.ok) throw Object.assign(Error(json), { status: res.status })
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
        (model.state?.assembly ? 'Сборка главы…' :
          model.state?.active ? 'Озвучка в фоне · Другие фрагменты доступны' : 'Сохранено'),
      !!model.state?.error,
    )
  } catch (e) {
    status(e.message, true)
  } finally {
    model.busy = false
  }
}
