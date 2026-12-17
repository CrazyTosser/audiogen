import { model, api, task, titles, book, chapter, voice } from './core.js'
import { draw, save, openChapter } from './editor.js'
import { nextTick, ref, reactive } from './vue.js'

export const BatchDialog = {
  template: '#batch-dialog',
  emits: ['report'],
  setup(_, { emit, expose }) {
    const dialog = ref(null),
      selected = ref([])
    async function show() {
      selected.value = [chapter.value]
      await nextTick()
      dialog.value.showModal()
      dialog.value.querySelector(':checked')?.scrollIntoView({ block: 'nearest' })
    }
    expose({ show })
    function submitChapters(chapters) {
      dialog.value.close()
      task('Подготовка глав к озвучке…', async () => {
        await save()
        const result = await api('enqueue-book', {
          book: book.value,
          voice: voice.value,
          chapters,
          continuous: model.continuous,
        })
        const failed = Object.entries(result.failed).map(([n, why]) => 'Глава ' + n + ' — ' + why)
        emit(
          'report',
          [
            book.value,
            voice.value,
            'Добавлено глав ' + result.queued.length,
            'Уже готовы ' + result.ready.length,
            'Уже в работе ' + result.active.length,
            ...failed,
          ].join(' · '),
        )
        if (result.queued.includes(+chapter.value) || result.active.includes(+chapter.value))
          await openChapter()
        return failed.length ? 'Не все главы добавлены. См. отчёт.' : 'Очередь обновлена'
      })
    }
    return { dialog, selected, titles, model, submitChapters }
  },
}
export const VoiceDialog = {
  template: '#voice-dialog',
  setup(_, { expose }) {
    const dialog = ref(null),
      destination = ref(''),
      active = ref(false)
    let resolve
    function choose(next, target) {
      active.value = target.active
      destination.value =
        model.state.voice +
        ' → ' +
        next +
        '. ' +
        (target.active
          ? 'Этот голос занят. Можно открыть его текущую версию.'
          : 'Перенос и сброс заменят рабочую версию главы для ' +
            next +
            '. Сохранённая копия останется доступна.')
      dialog.value.returnValue = 'cancel'
      dialog.value.showModal()
      return new Promise((done) => {
        resolve = done
      })
    }
    expose({ choose })
    return { dialog, destination, active, finish: () => resolve(dialog.value.returnValue) }
  },
}
export const LibraryPanel = {
  template: '#library-panel',
  components: { BatchDialog, VoiceDialog },
  setup() {
    const batch = ref(null),
      switcher = ref(null),
      picker = ref(null),
      report = ref('')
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
          const next = await api('open', { book: result.name, chapter: 1, voice: voice.value })
          model.books.push(result.name)
          book.value = result.name
          model.titles = result.titles
          chapter.value = 1
          draw(next)
        } finally {
          upload.phase = ''
        }
      })
    }
    function navigate(field) {
      const oldTitles = model.titles
      const oldBook = model.state?.book,
        oldChapter = model.state?.chapter || 1

      task('Подготовка главы…', async () => {
        try {
          await save()
          if (field === 'book') await loadBook()
          await openChapter()
          scrollTo(0, 0)
        } catch (error) {
          model.titles = oldTitles
          book.value = oldBook
          chapter.value = oldChapter
          throw error
        }
      })
    }
    function changeVoice(next) {
      if (!model.state) {
        voice.value = next
        return
      }
      task('Смена голоса…', async () => {
        await nextTick()
        voice.value = model.state.voice
        const target = await api('open', { book: book.value, chapter: +chapter.value, voice: next })
        const mode = await switcher.value.choose(next, target)
        if (!['keep', 'reset', 'existing'].includes(mode)) return 'Смена голоса отменена'
        if (mode !== 'reset') await save()
        const result =
          mode === 'existing'
            ? await api('open', { book: book.value, chapter: +chapter.value, voice: next })
            : await api('switch', {
                id: target.id,
                version: target.version,
                sourceVoice: model.state.voice,
                sourceVersion: model.state.version,
                mode,
              })
        voice.value = next
        draw(result)
        return 'Выбран голос ' + next
      })
    }
    return { model, titles, batch, switcher, picker, report, upload, importFile, navigate, changeVoice }
  },
}
export async function loadBook() {
  const names = await api('chapters', { book: book.value })
  if (!names.length) throw Error('Книга без текста')
  model.titles = names
  chapter.value = 1
}
