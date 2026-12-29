import { onMounted, ref } from '../vue.js'
import { model, api, task, book, voice, useEvent, updateCatalog } from '../core.js'
import { draw, save } from '../editor.js'
import { chapterList, loadBook } from '../library.js'
import ChapterEditor from './ChapterEditor.js'
import EditorControls from './EditorControls.js'
import LibraryPanel from './LibraryPanel.js'
import QueuePanel from './QueuePanel.js'
import LexiconPanel from './LexiconPanel.js'
import VoiceDesignDialog from './VoiceDesignDialog.js'

export default {
  name: 'App',
  template: /* html */ `
    <lexicon-panel ref="lexicon"></lexicon-panel>
    <queue-panel :draw="draw" :save="save">
      <details class="action-menu" id="voiceMenu">
        <summary>Голоса</summary>
        <div>
          <button v-if="model.voiceDesign.enabled" id="createVoice" @click="designer.show()" :disabled="model.busy">
            Создать голос
          </button>
          <button @click="library.focusVoice()" :disabled="!model.book || model.busy">Выбрать основной голос</button>
        </div>
      </details>
      <button id="settings" aria-controls="readingSettings" @click="editor.showSettings()" :disabled="model.busy">
        Настройки
      </button>
    </queue-panel>
    <main id="main" :inert="model.busy" :aria-busy="model.busy">
      <library-panel ref="library"></library-panel>
      <chapter-editor ref="editor" @contextmenu="lexicon.showMenu($event)"></chapter-editor>
    </main>
    <editor-controls></editor-controls>
    <voice-design-dialog v-if="model.voiceDesign.enabled" ref="designer"></voice-design-dialog>
  `,
  components: { ChapterEditor, EditorControls, LibraryPanel, QueuePanel, LexiconPanel, VoiceDesignDialog },
  setup() {
    useEvent(document, 'click', event => {
      for (const menu of document.querySelectorAll('.action-menu[open]')) {
        if (!menu.contains(event.target) || event.target.closest('button')) menu.open = false
      }
    })
    useEvent(document, 'keydown', event => {
      if (event.key !== 'Escape' || event.target.closest('dialog')) return
      const menu = document.querySelector('.action-menu[open]')
      if (!menu) return
      menu.open = false
      menu.querySelector('summary').focus()
      event.preventDefault()
    })
    useEvent(window, 'beforeunload', (event) => {
      if (model.dirty || model.busy) {
        event.preventDefault()
        event.returnValue = ''
      }
    })
    onMounted(start)
    return { model, draw, save, lexicon: ref(null), library: ref(null), editor: ref(null), designer: ref(null) }
  },
}

function start() {
  task('Загрузка…', async () => {
    const lib = await api('library')
    model.books = lib.books
    updateCatalog(lib)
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
    return loadBook(await chapterList(book.value, voice.value, resume ? Number(last[1]) : null))
  })
}
