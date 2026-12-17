import { cancelJob } from './queue.js'
import { $, model, api, task, status, book, chapter, voice } from './core.js'
import { initLexicon } from './lexicon.js'
import { initPlayback } from './playback.js'
import { computed, nextTick } from './vue.js'

let lexicon, playback
export function initEditor() {
  lexicon = initLexicon({ draw, save })
  playback = initPlayback(chosen)

  return lexicon
}
export function stopListening() {
  playback.stopListening()
}
export const chosen = computed(() => model.drafts.flatMap((row, i) => (row.picked ? [i] : [])))
export const adjacent = computed(
  () => chosen.value.length >= 2 && chosen.value.at(-1) - chosen.value[0] + 1 === chosen.value.length,
)
export function listen() {
  playback.listen()
}
export function edit(row, input) {
  stopListening()
  if (input) {
    lexicon.autoAccent(input)
    row.text = input.value
  }
  model.dirty = true
  status('Есть несохранённые правки')
}
export function accent(row, event) {
  const t = event.currentTarget.closest('article').querySelector('textarea')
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
  lexicon.closeWordMenu()
  if (model.state?.book !== s.book) {
    lexicon.editWord()
    $('lexSearch').value = ''
  }
  model.state = s
  model.heading = chapter.selectedOptions[0].text
  model.drafts = s.rows.map((r) => ({
    text: r.text,
    gap: r.gap,
    speaker: r.speaker || '',
    picked: false,
  }))
  model.dirty = false
  lexicon.renderLex()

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
    const editor = $('list').children[ids[0]].querySelector('textarea')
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
        continuous: index === undefined && $('continuous').checked,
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
    for (const player of $('list').querySelectorAll('audio')) {
      player.pause()
      player.removeAttribute('src')
      player.load()
    }
    draw(await api('clear-audio', { id: model.state.id, version: model.state.version }))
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
    return {
      model,
      state: computed(() => model.state),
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
