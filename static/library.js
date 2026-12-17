import { $, model, api, task, options, book, chapter, voice } from './core.js'
import { draw, save, openChapter } from './editor.js'

import { nextTick } from './vue.js'
export function initLibrary() {
  $('batch').onclick = async () => {
    $('batchInfo').textContent = book.value + ' · ' + voice.value
    model.titles = Array.from(chapter.options, (o) => o.text)
    model.selected = [+chapter.value]
    await nextTick()
    $('batchDialog').showModal()
    $('chapterChoices').querySelector(':checked')?.scrollIntoView({ block: 'nearest' })
  }
  $('closeBatch').onclick = () => $('batchDialog').close()
  $('dismissReport').onclick = () => ($('batchReport').hidden = true)
  function submitChapters(chapters) {
    $('batchDialog').close()
    task('Подготовка глав к озвучке…', async () => {
      await save()
      const result = await api('enqueue-book', {
        book: book.value,
        voice: voice.value,
        chapters,
        continuous: $('continuous').checked,
      })
      const failed = Object.entries(result.failed).map(([n, why]) => 'Глава ' + n + ' — ' + why)
      $('batchText').textContent = [
        book.value,
        voice.value,
        'Добавлено глав ' + result.queued.length,
        'Уже готовы ' + result.ready.length,
        'Уже в работе ' + result.active.length,
        ...failed,
      ].join(' · ')
      $('batchReport').hidden = false
      if (result.queued.includes(+chapter.value) || result.active.includes(+chapter.value))
        await openChapter()
      return failed.length ? 'Не все главы добавлены. См. отчёт.' : 'Очередь обновлена'
    })
  }
  $('selectedChapters').onclick = () => submitChapters([...model.selected].sort((a, b) => a - b))
  $('wholeBook').onclick = () => submitChapters('all')
  $('add').onclick = () => $('file').click()
  $('file').onchange = () => {
    const file = $('file').files[0]
    $('file').value = ''
    if (!file) return
    task('Добавление книги…', async () => {
      if (!/\.fb2(?:\.zip)?$/i.test(file.name) || !file.size || file.size > 64 * 1024 * 1024)
        throw Error('Выберите непустой .fb2 или .fb2.zip до 64 МБ')
      await save()
      scrollTo(0, 0)
      const bar = $('bar'),
        panel = $('import')
      panel.hidden = false
      bar.removeAttribute('value')
      $('phase').textContent = 'Загрузка · ' + file.name
      $('counts').textContent = ''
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
            $('phase').textContent = event.stage + ' · ' + file.name
            if (event.total) {
              bar.max = event.total
              bar.value = event.done
              $('counts').textContent =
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
        book.add(new Option(result.name, result.name))
        book.value = result.name
        options(chapter, result.titles, true)
        draw(next)
      } finally {
        panel.hidden = true
      }
    })
  }
  for (const el of [book, chapter])
    el.onchange = () =>
      task('Подготовка главы…', async () => {
        const old = model.selection
        try {
          await save()
          if (el === book) await loadBook()
          await openChapter()
          scrollTo(0, 0)
        } catch (e) {
          if (old) {
            book.value = old[0]
            await loadBook()
            chapter.value = old[1]
            voice.value = old[2]
            if (model.state && !model.dirty) draw(model.state)
          }
          throw e
        }
      })
  voice.onchange = () =>
    task('Смена голоса…', async () => {
      const next = voice.value
      voice.value = model.state.voice
      const target = await api('open', { book: book.value, chapter: +chapter.value, voice: next })
      const dialog = $('switchVoice')
      $('destination').textContent =
        model.state.voice +
        ' → ' +
        next +
        '. ' +
        (target.active
          ? 'Этот голос занят. Можно открыть его текущую версию.'
          : 'Перенос и сброс заменят рабочую версию главы для ' +
            next +
            '. Сохранённая копия останется доступна.')
      for (const mode of ['keep', 'reset'])
        dialog.querySelector('[value=' + mode + ']').disabled = target.active
      dialog.returnValue = 'cancel'
      const answer = new Promise((resolve) => (dialog.onclose = () => resolve(dialog.returnValue)))
      dialog.showModal()
      const mode = await answer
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
export async function loadBook() {
  const names = await api('chapters', { book: book.value })
  if (!names.length) throw Error('Книга без текста')
  options(chapter, names, true)
}
