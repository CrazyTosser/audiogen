import { createApp, onMounted, ref } from './vue.js'
import { model, api, task, book, chapter, voice, useEvent } from './core.js'
import { draw, save, openChapter, ChapterEditor, EditorControls } from './editor.js'
import { loadBook, LibraryPanel } from './library.js'
import { QueuePanel } from './queue.js'
import { LexiconPanel } from './lexicon.js'

createApp({
  components: { ChapterEditor, EditorControls, LibraryPanel, QueuePanel, LexiconPanel },
  setup() {
    useEvent(window, 'beforeunload', (event) => {
      if (model.dirty || model.busy) {
        event.preventDefault()
        event.returnValue = ''
      }
    })
    onMounted(start)
    return { model, draw, save, lexicon: ref(null) }
  },
}).mount('#studio')

function start() {
  task('Загрузка…', async () => {
    const lib = await api('library')
    model.books = lib.books
    model.voices = lib.voices
    book.value = lib.books[0] || ''
    voice.value = lib.voices[0]
    let last
    try {
      last = JSON.parse(localStorage.getItem('audiogen.selection'))
    } catch {}
    const resume = last && lib.books.includes(last[0]) && lib.voices.includes(last[2])
    if (resume) {
      book.value = last[0]
      voice.value = last[2]
    }
    if (!book.value) return 'Добавьте книгу FB2 или ZIP'
    await loadBook()
    if (resume && Number(last[1]) >= 1 && Number(last[1]) <= model.titles.length)
      chapter.value = Number(last[1])
    await openChapter()
  })
}
