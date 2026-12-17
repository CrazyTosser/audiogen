import { createApp, computed, onMounted } from './vue.js'
import { model, api, task, options, book, chapter, voice, bindSelectors } from './core.js'
import {
  initEditor,
  draw,
  save,
  openChapter,
  FragmentRow,
  locked,
  chosen,
  adjacent,
  listen,
  stopListening,
  generate,
  mergeRows,
  checkpoint,
  clearAudio,
  restore,
} from './editor.js'
import { loadBook, initLibrary } from './library.js'
import { startQueue, cancelJob, items, summary } from './queue.js'

createApp({
  components: { FragmentRow },
  setup() {
    let jump, lexicon
    const state = computed(() => model.state)
    const stopping = computed(() => model.batches?.[state.value?.id]?.cancelled)
    const ready = computed(() => state.value?.rows.filter((r) => r.audio).length || 0)
    const buildLabel = computed(() => {
      if (state.value?.active) return 'Озвучка в фоне'
      return ready.value === model.drafts.length ? 'Собрать главу' : 'Озвучить и собрать'
    })
    const allLocked = computed(() => model.drafts.every((_, i) => locked(i)))
    onMounted(() => {
      bindSelectors()
      lexicon = initEditor()
      initLibrary()
      jump = startQueue({ draw, save })
      document.getElementById('startup').remove()
      start()
    })
    return {
      model,
      state,
      stopping,
      ready,
      buildLabel,
      allLocked,
      chosen,
      adjacent,
      listen,
      stopListening,
      generate,
      mergeRows,
      checkpoint,
      clearAudio,
      restore,
      cancelJob,
      items,
      summary,
      jump: (batch, index) => jump(batch, index),
      chooseStress: (word) => lexicon.chooseStress(word),
      editWord: (entry) => lexicon.editWord(entry.word, entry.key),
      removeWord: (entry) => lexicon.removeWord(entry),
    }
  },
}).mount('#studio')

function start() {
  window.onbeforeunload = (e) => {
    if (model.dirty || model.busy) {
      e.preventDefault()
      e.returnValue = ''
    }
  }
  task('Загрузка…', async () => {
    const lib = await api('library')
    options(book, lib.books)
    model.voices = lib.voices
    options(voice, lib.voices)
    let last
    try {
      last = JSON.parse(localStorage.getItem('audiogen.selection'))
    } catch {}
    const resume = last && lib.books.includes(last[0]) && lib.voices.includes(last[2])
    if (resume) {
      book.value = last[0]
      voice.value = last[2]
    }
    await loadBook()
    if (resume && chapter.options[Number(last[1]) - 1]) chapter.value = last[1]
    await openChapter()
  })
}
