import { onMounted, ref } from '../vue.js'
import { model, api, task, book, chapter, voice, useEvent } from '../core.js'
import { draw, save, openChapter } from '../editor.js'
import { loadBook } from '../library.js'
import ChapterEditor from './ChapterEditor.js'
import EditorControls from './EditorControls.js'
import LibraryPanel from './LibraryPanel.js'
import QueuePanel from './QueuePanel.js'
import LexiconPanel from './LexiconPanel.js'

export default {
  name: 'App',
  template: /* html */ `
    <lexicon-panel ref="lexicon"></lexicon-panel>
    <queue-panel :draw="draw" :save="save"></queue-panel>
    <main id="main" :inert="model.busy" :aria-busy="model.busy">
      <library-panel></library-panel>
      <chapter-editor @contextmenu="lexicon.showMenu($event)"></chapter-editor>
    </main>
    <editor-controls></editor-controls>
  `,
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
}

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
