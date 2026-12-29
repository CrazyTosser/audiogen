import { fragments, titles, state, model, api, confirmedChange, task, book, chapter, voice, voiceLabel } from './core.js'
import { initPlayback } from './playback.js'
import { computed, nextTick, watch } from './vue.js'

const fold = text => text.replace(/\u0301/g, '').toLocaleLowerCase('ru')
export function visibleIndices(rows, filter, query) {
  const q = fold(query.trim())
  const number = q.match(/^№?\s*(\d+)$/)
  return rows.flatMap((row, i) => {
    if (filter === 'failed' && row.job !== 'failed') return []
    if (filter === 'missing' && row.audio) return []
    if (filter === 'takes' && !row.takes?.length) return []
    if (number ? i + 1 !== +number[1] : q && !fold(row.text).includes(q)) return []
    return [i]
  })
}
const searchable = computed(() => model.drafts.map((draft, i) => {
  const row = model.state.rows[i]
  return { text: draft.text, job: model.state.jobs?.[i], takes: row.takes,
    audio: row.audio && draft.text === row.text && draft.speaker === (row.speaker || '') }
}))
export const ready = computed(() => searchable.value.filter(row => row.audio).length)
export const filters = computed(() => Object.entries({
  all: 'Все', missing: 'Без озвучки', failed: 'Ошибки', takes: 'Дубли',
}).map(([id, label]) => ({ id, label, indices: visibleIndices(searchable.value, id, '') })))
export const visible = computed(() => visibleIndices(searchable.value, model.filter, model.query))
export function clearSelection() {
  stopListening()
  for (const row of model.drafts) row.picked = false
}
watch(() => [model.filter, model.query], clearSelection)
watch(visible, indices => {
  const shown = new Set(indices)
  model.drafts.forEach((row, i) => {
    if (!shown.has(i)) row.picked = false
  })
})
export function showAll() {
  model.filter = 'all'
  model.query = ''
}
export async function focusRow(index) {
  await nextTick()
  const target = fragments.get(index)
  if (!target) return
  model.currentRow = index
  const input = target.text.disabled ? target.card : target.text
  input.focus({ preventScroll: true })
  input.scrollIntoView({ block: 'center' })
}

export function stopListening() {
  playback.stopListening()
}
export const chosen = computed(() => model.drafts.flatMap((row, i) => (row.picked ? [i] : [])))
export const adjacent = computed(
  () => chosen.value.length >= 2 && chosen.value.at(-1) - chosen.value[0] + 1 === chosen.value.length,
)
const playback = initPlayback(chosen)
export function listen() {
  playback.listen()
}
export function listenContext(index, src) {
  playback.listen(index, src)
}
export const pauseListening = playback.pauseListening
export function locked(i) {
  return !!model.state.assembly || ['queued', 'running'].includes(model.state.jobs?.[i])
}
function draw(s) {
  stopListening()
  if (s.id !== model.state?.id) {
    showAll()
    model.currentRow = -1
  }
  model.state = s
  model.heading = titles.value[s.chapter - 1]
  model.drafts = s.rows.map((r) => ({
    text: r.text,
    gap: r.gap,
    speaker: r.speaker || '',
    picked: false,
  }))
  model.dirty = false

  model.selection = [s.book, String(s.chapter), s.voice]
  try {
    localStorage.setItem('audiogen.selection', JSON.stringify(model.selection))
  } catch {}
}
export function mergeRows() {
  task('Объединение…', async () => {
    const ids = chosen.value
    await save(ids)
    await nextTick()
    const editor = fragments.get(ids[0]).text
    editor.focus()
    editor.scrollIntoView({ block: 'center' })
  })
}
async function save(merge, checkpoint = false) {
  if (!model.dirty && !merge) {
    if (checkpoint) draw(await api('checkpoint', { id: model.state.id, version: model.state.version }))
    return
  }
  const rows = model.drafts.map(({ speaker, text, gap }) => ({ speaker, text, gap }))
  draw(await confirmedChange('save', { id: model.state.id, version: model.state.version, rows, merge, checkpoint }))
}
async function openChapter() {
  draw(await api('open', { book: book.value, chapter: +chapter.value, voice: voice.value }))
}
export function chooseTake(index, take) {
  task('Сохранение дубля…', async () => {
    stopListening()
    await save()
    draw(await api('choose-take', { id: model.state.id, version: model.state.version, index, take }))
  })
}
function generate(index, group, takes = 1) {
  task('Подготовка очереди…', async () => {
    await save()
    draw(
      await api('enqueue', {
        id: model.state.id,
        version: model.state.version,
        index,
        group, takes, mixed: takes > 1 && model.mixedTakes, engine: model.engine, profile: model.profile,
        continuous: index === undefined && model.continuous,
      }),
    )
  })
}
export function checkpoint() {
  task('Сохранение…', async () => {
    await save(undefined, true)
    return 'Копия главы сохранена на диске'
  })
}
export function clearAudio() {
  if (
    !confirm(
      'Удалить все записи фрагментов и итоговый WAV главы ' +
        chapter.value +
        ' («' +
        book.value +
        '», основной голос ' +
        voiceLabel(voice.value) +
        ')? Текст, паузы и настройки голосов сохранятся. Отменить удаление нельзя.',
    )
  )
    return
  task('Очистка кеша…', async () => {
    await save()
    stopListening()
    model.clearing = true
    try {
      await nextTick()
      for (const { player } of fragments.values()) {
        player.pause()
        player.load()
      }
      draw(await confirmedChange('clear-audio', { id: model.state.id, version: model.state.version }))
    } finally {
      model.clearing = false
    }
    return 'Кеш озвучки главы очищен'
  })
}
export function restore() {
  if (confirm('Заменить текущий текст, паузы и разбиение последней сохранённой копией главы?'))
    task('Восстановление…', async () => {
      draw(await confirmedChange('restore', { id: model.state.id, version: model.state.version }))
      return 'Глава восстановлена'
    })
}
export { draw, save, openChapter, generate }
