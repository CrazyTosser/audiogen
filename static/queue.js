import { fragments, model, api, task, status, useEvent, book, chapter, voice } from './core.js'

import { computed, nextTick, ref, onMounted, onUnmounted, watch } from './vue.js'

export async function cancelJob(id, index) {
  const batch = model.batches?.[id]
  if (!batch) return status('Задание уже завершено или нет связи с очередью', true)
  if (
    index !== undefined &&
    batch.groups?.some((g) => g.includes(index)) &&
    !confirm('Отменить общий дубль выбранных фрагментов?')
  )
    return
  if (
    index === undefined &&
    !confirm(
      'Отменить озвучку главы ' +
        batch.chapter +
        ' · ' +
        batch.book +
        ' (' +
        batch.voice +
        ')? Готовые фрагменты сохранятся.',
    )
  )
    return
  try {
    await api('cancel', { id, version: batch.version, index })
    status(
      index === undefined ? 'Запрошена отмена главы' : 'Фрагмент № ' + (index + 1) + ' снят с озвучки',
    )
  } catch (e) {
    status(e.message, true)
  }
}

export const items = computed(() => {
  const result = []
  for (const [id, batch] of Object.entries(model.batches || {})) {
    for (const [index, job] of Object.entries(batch.jobs)) {
      if (job === 'running' || job === 'queued') result.push({ id, batch, index, job })
    }
  }
  return result.sort((a, b) => Number(b.job === 'running') - Number(a.job === 'running'))
})
export const summary = computed(() => {
  if (!model.batches) return model.disconnected ? 'Восстанавливаем соединение…' : 'Подключение…'
  const running = items.value.filter((item) => item.job === 'running').length
  if (items.value.length)
    return 'Озвучивается ' + running + ' · Ожидают ' + (items.value.length - running)
  if (Object.values(model.batches).some((b) => b.cancelled)) return 'Завершение отмены…'
  return Object.keys(model.batches).length ? 'Сборка главы…' : 'Очередь пуста'
})
export const QueuePanel = {
  template: '#queue-panel',
  props: { draw: Function, save: Function },
  setup({ draw, save }) {
    const queue = ref(null),
      runtime = ref('Студия озвучки'),
      runtimeTitle = ref('')

    function displayJobs(jobs) {
      model.state.jobs = jobs
      const active = []
      let queued = 0,
        done = 0,
        failed = 0
      for (const [key, job] of Object.entries(jobs)) {
        const i = Number(key)
        if (job === 'running') active.push('№ ' + (i + 1))
        if (job === 'queued') queued++
        if (job === 'done') done++
        if (job === 'failed') failed++
        if (job === 'done') model.state.rows[i].audio = model.batches[model.state.id].audio[key]
      }
      const cancelled = Object.values(jobs).filter((x) => x === 'cancelled').length
      if (model.batches[model.state.id].cancelled) {
        status('Отмена главы · Ожидание завершения активных вызовов')
        return
      }
      const total = Object.keys(jobs).length - cancelled
      const live = active.length
        ? 'Озвучивается ' + active.join(', ')
        : queued
          ? 'Ожидание'
          : 'Сборка WAV'
      status(
        live +
          ' · В очереди ' +
          queued +
          ' · Готово ' +
          done +
          '/' +
          total +
          (failed ? ' · Ошибок ' + failed : ''),
        failed > 0,
      )
    }
    let refreshing = false,
      syncPending = false
    async function syncChapter() {
      if (refreshing) {
        syncPending = true
        return
      }
      if (!model.state || model.busy || !model.batches) return
      const batch = model.batches[model.state.id]
      if (batch && model.state.active && batch.version === model.state.version) {
        displayJobs(batch.jobs)
        return
      }
      if (!batch && !model.state.active) return
      if (model.dirty && batch) {
        status('Глава запущена в другой вкладке. Сохраните копию правок.', true)
        return
      }
      const snapshot = model.state
      refreshing = true
      try {
        const updated = await api('open', {
          book: model.selection[0],
          chapter: +model.selection[1],
          voice: model.selection[2],
        })
        if (model.state !== snapshot || model.busy) return
        if (model.dirty) {
          if (updated.version !== model.state.version || updated.active) return
          model.state.active = false
          model.state.jobs = {}
          model.state.rows.forEach((row, i) => (row.audio = updated.rows[i].audio))
          status(updated.error || 'Есть несохранённые правки', !!updated.error)
          return
        }
        draw(updated)
        if (updated.active && model.batches?.[updated.id]) displayJobs(model.batches[updated.id].jobs)
        else if (!updated.active)
          status(
            updated.error ||
              (Object.values(snapshot.jobs || {}).includes('cancelled')
                ? 'Отмена выполнена'
                : 'Озвучка завершена'),
            !!updated.error,
          )
      } catch (e) {
        status(e.message, true)
      } finally {
        refreshing = false
        if (syncPending) {
          syncPending = false
          syncChapter()
        }
      }
    }
    function jump(batch, index) {
      if (model.busy) return
      model.queueOpen = false
      task('Открытие фрагмента…', async () => {
        await save()
        const names = await api('chapters', { book: batch.book })
        const next = await api('open', { book: batch.book, chapter: batch.chapter, voice: batch.voice })
        if (!model.books.includes(batch.book)) model.books.push(batch.book)
        book.value = batch.book
        voice.value = batch.voice
        model.titles = names
        chapter.value = batch.chapter
        draw(next)
        await nextTick()
        fragments.get(+index)?.card.scrollIntoView({ block: 'center' })
      })
    }

    useEvent(document, 'click', (e) => {
      if (!queue.value.contains(e.target)) model.queueOpen = false
    })
    useEvent(document, 'keydown', (e) => {
      if (e.key === 'Escape') model.queueOpen = false
    })
    let runtimeTimer
    function updateRuntime() {
      if (runtimeTimer) return
      runtimeTimer = setTimeout(async () => {
        runtimeTimer = null
        try {
          const info = await api('runtime')
          const stats = info.workers.sort((a, b) => a.gpu - b.gpu)
          runtime.value =
            info.engine +
            (info.chapters ? ' · Глав в работе ' + info.chapters : ' · Очередь пуста') +
            (stats.length
              ? ' · Последний RTF: ' + stats.map((w) => 'GPU ' + w.gpu + ' — ' + w.rtf).join(' / ')
              : '')
          runtimeTitle.value = [
            'Старт сервера ' + new Date(info.started * 1000).toLocaleString(),
            ...stats.map(
              (w) =>
                'GPU ' +
                w.gpu +
                ' · PID ' +
                w.pid +
                ' · ' +
                w.peak +
                ' МиБ · ' +
                w.audio +
                ' с аудио за ' +
                w.elapsed +
                ' с · ' +
                new Date(w.completed * 1000).toLocaleTimeString(),
            ),
          ].join('\n')
        } catch {
          runtime.value = 'Статус недоступен'
        }
      }, 350)
    }
    let socket, retry
    function connect() {
      const ws = new WebSocket(
        (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/progress',
      )
      socket = ws
      ws.onmessage = (e) => {
        updateRuntime()
        model.batches = JSON.parse(e.data)

        syncChapter()
      }
      ws.onclose = () => {
        runtime.value = 'Нет связи с сервером'
        model.batches = null
        model.disconnected = true
        retry = setTimeout(connect, 1500)
      }
    }
    watch(
      () => model.busy,
      (busy) => {
        if (!busy) syncChapter()
      },
    )
    onMounted(connect)
    onUnmounted(() => {
      clearTimeout(runtimeTimer)
      clearTimeout(retry)
      if (socket) {
        socket.onclose = null
        socket.onmessage = null
        socket.close()
      }
    })
    return { model, queue, runtime, runtimeTitle, jump, cancelJob, summary, items }
  },
}
