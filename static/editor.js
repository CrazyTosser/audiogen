import { cancelJob } from './queue.js'
import {
  fragments,
  autoAccent,
  titles,
  state,
  model,
  api,
  task,
  status,
  book,
  chapter,
  voice,
} from './core.js'
import { initPlayback } from './playback.js'
import { computed, nextTick, ref, onMounted, onUnmounted } from './vue.js'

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
export function edit(row, input) {
  stopListening()
  if (input) {
    row.text = autoAccent(input)
  }
  model.dirty = true
  status('Есть несохранённые правки')
}
export function accent(row, t) {
  const value = t.value
  let end = t.selectionEnd
  if (value[end - 1] === '\u0301') end--
  if (!/[аеёиоуыэюя]/i.test(value[end - 1] || '')) {
    t.focus()
    return status('Поставьте курсор сразу после ударной гласной', true)
  }
  const start = end - value.slice(0, end).match(/[а-яё\u0301]*$/i)[0].length
  const stop = end + value.slice(end).match(/^[а-яё\u0301]*/i)[0].length
  const left = value.slice(start, end).replace(/\u0301/g, '')
  const right = value.slice(end, stop).replace(/\u0301/g, '')
  const mark = value[end] === '\u0301' ? '' : '\u0301'
  if (value.length - stop + start + left.length + mark.length + right.length > 240)
    return status('Достигнут лимит символов', true)
  t.setRangeText(left + mark + right, start, stop)
  const pos = start + left.length + mark.length
  t.focus()
  t.setSelectionRange(pos, pos)

  edit(row, t)
}
export function hasAudio(i) {
  if (model.clearing) return false
  const original = model.state.rows[i],
    draft = model.drafts[i]
  return !!original.audio && draft.text === original.text && draft.speaker === (original.speaker || '')
}
export function locked(i) {
  return ['queued', 'running'].includes(model.state.jobs?.[i])
}
export const labels = {
  queued: 'В очереди',
  running: 'Озвучивается',
  done: 'Готово',
  failed: 'Ошибка',
  cancelled: 'Отменено',
}
function draw(s) {
  stopListening()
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
  draw(await api('save', { id: model.state.id, version: model.state.version, rows, merge, checkpoint }))
}
async function openChapter() {
  draw(await api('open', { book: book.value, chapter: +chapter.value, voice: voice.value }))
}
function generate(index, group) {
  task('Подготовка очереди…', async () => {
    await save()
    draw(
      await api('enqueue', {
        id: model.state.id,
        version: model.state.version,
        index,
        group,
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
        voice.value +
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
      draw(await api('clear-audio', { id: model.state.id, version: model.state.version }))
    } finally {
      model.clearing = false
    }
    return 'Кеш озвучки главы очищен'
  })
}
export function restore() {
  if (confirm('Заменить текущий текст, паузы и разбиение последней сохранённой копией главы?'))
    task('Восстановление…', async () => {
      draw(await api('restore', { id: model.state.id, version: model.state.version }))
      return 'Глава восстановлена'
    })
}
export { draw, save, openChapter, generate }

export const FragmentRow = {
  template: '#fragment',
  props: { row: Object, i: Number },
  setup(props) {
    const card = ref(null),
      text = ref(null),
      player = ref(null)
    let elements
    onMounted(() => {
      elements = { card: card.value, text: text.value, player: player.value }
      fragments.set(props.i, elements)
    })
    onUnmounted(() => {
      if (fragments.get(props.i) === elements) fragments.delete(props.i)
    })
    return {
      card,
      text,
      player,
      model,
      state,
      stopping: computed(() => model.batches?.[model.state.id]?.cancelled),
      edit,
      accent,
      locked,
      hasAudio,
      stopListening,
      generate,
      rowLabel: computed(() => {
        const job = model.state.jobs?.[props.i]
        const audio = hasAudio(props.i) ? 'Готово' : 'Без записи'
        return labels[job] || audio + ' · ' + props.row.text.length + '/240'
      }),
      cancelJob,
    }
  },
}

const ready = computed(() => state.value?.rows.filter((r) => r.audio).length || 0)
export const ChapterEditor = {
  template: '#chapter-editor',
  emits: ['contextmenu'],
  components: { FragmentRow },
  setup() {
    return { model, state, ready, clearAudio }
  },
}
export const EditorControls = {
  template: '#editor-controls',
  setup() {
    onUnmounted(stopListening)
    const buildLabel = computed(() =>
      state.value?.active
        ? 'Озвучка в фоне'
        : ready.value === model.drafts.length
          ? 'Собрать главу'
          : 'Озвучить и собрать',
    )
    const allLocked = computed(() => model.drafts.every((_, i) => locked(i)))
    const stopping = computed(() => model.batches?.[state.value?.id]?.cancelled)
    return {
      model,
      state,
      stopping,
      buildLabel,
      allLocked,
      chosen,
      adjacent,
      listen,
      stopListening,
      generate,
      mergeRows,
      checkpoint,
      restore,
      cancelJob,
    }
  },
}
