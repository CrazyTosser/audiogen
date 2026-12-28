import { fragments, model, voiceLabel, paused, api, task, status, useEvent } from '../core.js'
import { chapterList, loadBook } from '../library.js'

import { computed, nextTick, ref, onMounted, onUnmounted, watch } from '../vue.js'
import { cancelJob, items, summary } from '../queue.js'

export default {
  name: 'QueuePanel',
  template: /* html */ `
    <header class="line queue-header">
      <button
        id="lexToggle"
        aria-controls="lex"
        :aria-expanded="model.lexOpen"
        @click="model.lexOpen=!model.lexOpen"
      >
        ☰ Словарь
      </button>
      <b>AudioGen</b>
      <span id="runtime" :title="runtimeTitle">{{runtime}}</span>
      <button id="pauseQueue" :class="{paused}" :disabled="paused===null || changing || model.disconnected"
              title="Пауза озвучки сохраняется после перезапуска. Сборка глав продолжается."
              @click="togglePause">
        {{paused ? '▶ Возобновить очередь' : 'Ⅱ Пауза очереди'}}
      </button>
      <details
        id="queue"
        ref="queue"
        :open="model.queueOpen"
        @toggle="model.queueOpen=$event.target.open"
      >
        <summary>
          Очередь
          <span id="count">{{model.batches?items.length:"…"}}</span>
        </summary>
        <div id="panel">
          <div id="summary" role="status">{{summary}}</div>
          <div v-if="paused" class="forecast" role="status">
            Озвучка на паузе. Текущие фрагменты будут озвучены. Сборка глав продолжается.
          </div>
          <div v-for="item in forecasts" :key="item.book" class="forecast">
            {{item.book}} · {{item.finish}}
          </div>
          <div id="jobs">
            <template v-if="model.queueOpen">
              <div class="jobrow" v-for="{id,batch,index,job,kind} in items"
                   :key="id+'-'+kind+'-'+index" :data-kind="kind">
                <button :data-job="job" @click="jump(batch,index)">
                  <template v-if="kind==='assembly'">
                    <strong>Сборка · {{job==='running'?'Собирается':'В очереди'}}</strong>
                    <small>{{batch.book}} · Глава {{batch.chapter}} · {{voiceLabel(batch.voice)}}</small>
                  </template>
                  <template v-else>
                    <strong>Озвучка · № {{index+1}} · {{job==='running'?'Озвучивается':'В очереди'}}</strong>
                    <small>{{batch.book}} · Глава {{batch.chapter}} · {{voiceLabel(batch.speakers[index])}}</small>
                    <span>{{batch.texts[index]}}</span>
                  </template>
                </button>
                <button class="cancel remove" @click="cancelJob(id,index)">
                  {{job==='running'?'Отменить':'Снять'}}
                </button>
              </div>
              <template v-for="(batch,id) in model.batches" :key="id">
                <button v-if="!batch.cancelled && !batch.assembly" class="cancel stop" @click="cancelJob(id)">
                  Отменить главу {{batch.chapter}} · {{batch.book}} · {{voiceLabel(batch.voice)}}
                </button>
              </template>
            </template>
          </div>
        </div>
      </details>
    </header>
  `,
  props: { draw: Function, save: Function },
  setup({ draw, save }) {
    const queue = ref(null),
      runtime = ref('Студия озвучки'),
      forecasts = ref([]),
      runtimeTitle = ref('')

    function displayJobs(batch) {
      const { jobs, assembly, cancelled: stopping } = batch
      model.state.jobs = jobs
      model.state.assembly = assembly
      model.state.cancelled = stopping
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
        if (job === 'done') {
          model.state.rows[i].audio = batch.audio[key]
          model.state.rows[i].takeInfo = batch.takeInfo?.[key] || {}
          model.state.rows[i].takes = batch.takes?.[key] || []
        }
      }
      const cancelled = Object.values(jobs).filter((x) => x === 'cancelled').length
      if (stopping) {
        status('Отмена главы · Ожидание завершения активных вызовов')
        return
      }
      if (assembly) {
        status(assembly === 'queued' ? 'Сборка главы в очереди' : 'Сборка главы…')
        return
      }
      const total = Object.keys(jobs).length - cancelled
      const live = active.length
        ? 'Озвучивается ' + active.join(', ')
        : queued
          ? 'Ожидание'
          : 'Завершение озвучки'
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
        displayJobs(batch)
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
          model.state.assembly = null
          model.state.cancelled = false
          model.state.compiled = updated.compiled
          model.state.jobs = {}
          model.state.rows.forEach((row, i) => Object.assign(row, {audio: updated.rows[i].audio, takes: updated.rows[i].takes, takeInfo: updated.rows[i].takeInfo}))
          status(updated.error || 'Есть несохранённые правки', !!updated.error)
          return
        }
        draw(updated)
        if (updated.active && model.batches?.[updated.id]) displayJobs(model.batches[updated.id])
        else if (!updated.active)
          status(
            updated.error ||
              (snapshot.cancelled || Object.values(snapshot.jobs || {}).includes('cancelled')
                ? 'Отмена выполнена'
                : updated.compiled ? 'Глава собрана' : 'Озвучка завершена'),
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
      task(index === undefined ? 'Открытие главы…' : 'Открытие фрагмента…', async () => {
        await save()
        const selection = await chapterList(batch.book, batch.voice, batch.chapter)
        const message = await loadBook(selection)
        if (!model.books.includes(batch.book)) model.books.push(batch.book)
        if (index === undefined || batch.chapter !== selection.chapter) return message
        await nextTick()
        fragments.get(index)?.card.scrollIntoView({ block: 'center' })
      })
    }

    useEvent(document, 'click', (e) => {
      if (!queue.value.contains(e.target)) model.queueOpen = false
    })
    useEvent(document, 'keydown', (e) => {
      if (e.key === 'Escape') model.queueOpen = false
    })
    const changing = ref(false)
    let request = 0
    async function togglePause() {
      changing.value = true
      request++
      try {
        const result = await api('queue-pause', { paused: !paused.value })
        paused.value = result.paused
        if (result.paused) forecasts.value = []
      } catch (e) {
        status(e.message, true)
      } finally {
        changing.value = false
        updateRuntime()
      }
    }
    let runtimeTimer
    function updateRuntime() {
      if (runtimeTimer) return
      runtimeTimer = setTimeout(async () => {
        runtimeTimer = null
        try {
          const id = ++request
          const info = await api('runtime')
          if (id !== request || changing.value) return
          paused.value = !!info.paused
          const stats = info.workers.sort((a, b) => a.gpu - b.gpu)
          forecasts.value = paused.value ? [] : (info.forecasts || []).map(({ book, seconds }) => ({
            book,
            finish: seconds == null ? 'Уточняем прогноз' :
              'Финиш ≈ ' + new Date(Date.now() + seconds * 1000).toLocaleString('ru-RU', {
                day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'
              }),
          }))
          const current = forecasts.value.find((item) => item.book === model.book) || forecasts.value[0]
          runtime.value =
            info.engine +
            (info.chapters ? ' · Глав в работе ' + info.chapters : ' · Очередь пуста') +
            (info.totalRtf != null ? ' · Общий RTF ' + info.totalRtf.toFixed(2) : '') +
            (paused.value ? ' · На паузе' : current ? ' · ' + (current.book === model.book ? '' : current.book + ' · ') + current.finish
              : info.chapters ? ' · Собираем данные' : '')
          runtimeTitle.value = [
            'Старт сервера ' + new Date(info.started * 1000).toLocaleString(),
            ...stats.map(
              (w) =>
                'GPU ' +
                w.gpu +
                ' · RTF ' + w.rtf + ' · PID ' +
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
        model.disconnected = false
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
    const refresh = setInterval(() => {
      if (model.batches && Object.keys(model.batches).length) updateRuntime()
    }, 15000)
    onMounted(connect)
    onUnmounted(() => {
      clearInterval(refresh)
      clearTimeout(runtimeTimer)
      clearTimeout(retry)
      if (socket) {
        socket.onclose = null
        socket.onmessage = null
        socket.close()
      }
    })
    return { model, voiceLabel, queue, paused, changing, togglePause, forecasts, runtime, runtimeTitle, jump, cancelJob, summary, items }
  },
}
