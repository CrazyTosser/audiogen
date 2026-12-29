import { model, voiceLabel, builtinVoices, designedVoices, api, confirmedChange, task, titles, book, chapter, voice } from '../core.js'
import { draw, save, openChapter } from '../editor.js'
import { nextTick, ref, reactive } from '../vue.js'
import { chapterList, loadBook } from '../library.js'
import RenormalizationDialog from './RenormalizationDialog.js'
import BatchDialog from './BatchDialog.js'
import ProjectDialog from './ProjectDialog.js'
import VoiceDialog from './VoiceDialog.js'

export default {
  name: 'LibraryPanel',
  template: /* html */ `
    <nav v-if="model.books.length" class="line library-nav" aria-label="Выбор проекта">
      <label>
        Книга
        <select id="book" v-model="model.book" @change="navigate('book')">
          <option v-for="(name,i) in model.books" :key="name" :value="name">{{name}}</option>
        </select>
      </label>
      <label>
        Глава
        <select id="chapter" v-model="model.chapter" @change="navigate('chapter')">
          <option v-for="(name,i) in titles" :key="i+1" :value="i+1" :disabled="model.disabledChapters.has(i+1)">{{name}}</option>
        </select>
      </label>
      <label class="voice-field">
        Голос
        <select id="voice" ref="voiceSelect" v-model="model.voice" @change="changeVoice($event.target.value)">
          <option v-for="name in builtinVoices" :key="name" :value="name">{{voiceLabel(name)}}</option>
          <optgroup v-if="designedVoices.length" label="Мои голоса">
            <option v-for="name in designedVoices" :key="name" :value="name">{{voiceLabel(name)}}</option>
          </optgroup>
        </select>
      </label>
      <details class="action-menu" id="bookMenu">
        <summary>Меню книги</summary>
        <div>
          <button id="add" @click="picker.click()">Добавить FB2 / FB2.ZIP</button>
          <button id="importProject" @click="project.show('import')">Импорт проекта</button>
          <button id="exportProject" @click="project.show('export')">Выгрузить проект</button>
          <button id="renorm" @click="renorm.show()" :disabled="!model.book">Повторная нормализация</button>
          <button id="batch" @click="batch.show()" :disabled="!model.state">Озвучить главы…</button>
          <button id="removeProject" class="cancel" @click="project.show('remove')">Удалить книгу</button>
        </div>
      </details>
    </nav>
    <section v-else-if="!model.busy" class="empty-library">
      <h1>В библиотеке пока нет книг</h1>
      <button id="add" @click="picker.click()" class="primary">Добавить FB2 / FB2.ZIP</button>
      <button id="importProject" @click="project.show('import')">Импорт проекта</button>
    </section>
    <input id="file" ref="picker" @change="importFile" type="file" accept=".fb2,.fb2.zip" hidden />
    <div id="batchReport" :hidden="!report" class="line">
      <div class="push" v-if="report">
        <span id="batchText" role="status">{{report.summary}}</span>
        <details v-if="report.failures.length" :key="report">
          <summary>Ошибки ({{report.failures.length}})</summary>
          <p v-for="[n, reason] in report.failures" :key="n">
            <button @click="openFailure(report, +n)">Глава {{n}}</button> {{reason}}
          </p>
        </details>
      </div>
      <button aria-label="Закрыть отчёт" id="dismissReport" @click="report=null">×</button>
    </div>
    <section id="import" :hidden="!upload.phase" aria-live="polite">
      <div class="line">
        <strong id="phase" class="push">{{upload.phase}}</strong>
        <span id="counts">{{upload.counts}}</span>
      </div>
      <progress
        id="bar"
        :max="upload.total"
        :value="upload.done"
        aria-label="Обработка книги"
      ></progress>
    </section>
    <renormalization-dialog ref="renorm"></renormalization-dialog>
    <batch-dialog ref="batch" @report="report=$event"></batch-dialog>
    <voice-dialog ref="switcher"></voice-dialog>
    <project-dialog ref="project" @changed="report=null"></project-dialog>
  `,
  components: { RenormalizationDialog, BatchDialog, VoiceDialog, ProjectDialog },
  setup(_, { expose }) {
    const batch = ref(null),
      project = ref(null),
      renorm = ref(null),
      switcher = ref(null),
      voiceSelect = ref(null),
      picker = ref(null),
      report = ref(null)
    expose({ focusVoice: () => voiceSelect.value?.focus() })
    function openFailure({ book, voice }, n) {
      task('Открытие главы…', async () => {
        await save()
        const selection = await chapterList(book, voice, n)
        if (selection.chapter !== n) throw Error('Эта глава больше недоступна.')
        await loadBook(selection)
        scrollTo(0, 0)
      })
    }
    const upload = reactive({ phase: '', counts: '', done: null, total: 1 })
    function importFile(event) {
      const file = event.target.files[0]
      event.target.value = ''
      if (!file) return
      task('Добавление книги…', async () => {
        if (!/\.fb2(?:\.zip)?$/i.test(file.name) || !file.size || file.size > 64 * 1024 * 1024)
          throw Error('Выберите непустой .fb2 или .fb2.zip до 64 МБ')
        await save()
        scrollTo(0, 0)
        Object.assign(upload, { phase: 'Загрузка · ' + file.name, counts: '', done: null, total: 1 })
        try {
          const res = await fetch('/upload', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/octet-stream',
              'X-Book-Name': encodeURIComponent(file.name),
            },
            body: file,
          })
          if (!res.ok) throw Error('Не удалось загрузить книгу (HTTP ' + res.status + ')')
          const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
          let buffer = '',
            result
          while (true) {
            const chunk = await reader.read()
            if (chunk.done) break
            buffer += chunk.value
            const lines = buffer.split('\n')
            buffer = lines.pop()
            for (const line of lines) {
              const event = JSON.parse(line)
              if (event.error) throw Error(event.error)
              if (event.result) {
                result = event.result
                continue
              }
              upload.phase = event.stage + ' · ' + file.name
              if (event.total) {
                upload.total = event.total
                upload.done = event.done
                upload.counts =
                  'Глава ' +
                  event.chapter +
                  ' из ' +
                  event.chapters +
                  ' · ' +
                  event.done +
                  ' / ' +
                  event.total +
                  ' · ' +
                  Math.floor((100 * event.done) / event.total) +
                  '%'
              }
            }
          }
          if (!result) throw Error('Обработка прервана. Проверьте список книг.')
          model.books.push(result.name)
          return await loadBook(await chapterList(result.name, voice.value))
        } finally {
          upload.phase = ''
        }
      })
    }
    function navigate(field) {
      const oldBook = model.state?.book,
        oldChapter = model.state?.chapter || 1

      task('Подготовка главы…', async () => {
        try {
          await save()
          const message = field === 'book'
            ? await loadBook(await chapterList(book.value, voice.value))
            : await openChapter()
          scrollTo(0, 0)
          return message
        } catch (error) {
          book.value = oldBook
          chapter.value = oldChapter
          throw error
        }
      })
    }
    function changeVoice(next) {
      if (!book.value) return
      task('Смена голоса…', async () => {
        await nextTick()
        if (model.state) voice.value = model.state.voice
        const selection = await chapterList(book.value, next, chapter.value)
        if (!model.state || selection.chapter !== chapter.value) {
          await save()
          return loadBook(selection)
        }
        const target = await api('open', { book: book.value, chapter: +chapter.value, voice: next })
        const mode = await switcher.value.choose(next, target)
        if (!['keep', 'reset', 'existing'].includes(mode)) return 'Смена голоса отменена'
        if (mode !== 'reset') await save()
        const result =
          mode === 'existing'
            ? await api('open', { book: book.value, chapter: +chapter.value, voice: next })
            : await confirmedChange('switch', {
                id: target.id,
                version: target.version,
                sourceVoice: model.state.voice,
                sourceVersion: model.state.version,
                mode,
              })
        Object.assign(model, selection)
        draw(result)
        return 'Выбран голос ' + voiceLabel(next)
      })
    }
    return { model, project, voiceLabel, builtinVoices, designedVoices, voiceSelect, titles, batch, renorm, switcher, picker, report, upload, importFile, navigate, changeVoice, openFailure }
  },
}
