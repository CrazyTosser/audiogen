import { api, model, task, voiceLabel } from '../core.js'
import { save } from '../editor.js'
import { refreshAfterNormalization } from '../library.js'
import { ref, computed, watch } from '../vue.js'

function selection(chapters) {
  const choices = {}, prepareChapters = []
  for (const chapter of chapters) {
    if (chapter.prepare && chapter.checked) prepareChapters.push(chapter.chapter)
    for (const change of chapter.changes) {
      const mode = change.mode
      if (mode === 'keep') continue
      const group = choices[chapter.chapter] ??= {}
      group[change.id] = mode === 'edit' ? { mode, texts: [...change.texts] } : { mode }
    }
  }
  return prepareChapters.length || Object.keys(choices).length ? { choices, prepareChapters } : null
}

function select(chapters, checked) {
  for (const chapter of chapters) {
    chapter.checked = checked
    for (const change of chapter.changes) {
      if (!checked) change.mode = 'keep'
      else if (change.selected && change.mode === 'keep') change.mode = 'replace'
    }
  }
}

function interval(start, end) {
  if (start === end) return 'нет строк'
  return end === start + 1 ? start + 1 : (start + 1) + '–' + end
}

export default {
  name: 'RenormalizationDialog',
  template: /* html */ `
    <dialog id="renormDialog" ref="dialog" aria-labelledby="renormTitle" @cancel.prevent="cancel">
      <h2 id="renormTitle">Повторная нормализация книги</h2>
      <strong>{{model.book}} · {{voiceLabel(model.voice)}}</strong>
      <p v-if="running" role="status">Обработано глав {{done}} из {{total || '…'}}
        <progress :max="total || 1" :value="total ? done : null"></progress>
      </p>
      <template v-if="ready && issues.length">
        <p role="alert">Для части глав границы не подтверждены. Эти главы останутся без изменений.</p>
        <details>
          <summary>Подробнее ({{issues.length}})</summary>
          <ol class="renorm-list">
            <li v-for="issue in issues" :key="issue.chapter + ':' + issue.reason">
              <strong>Глава {{issue.chapter}}<span v-if="issue.title"> · {{issue.title}}</span></strong>
              <p>{{issue.detail}}</p>
            </li>
          </ol>
        </details>
      </template>
      <template v-if="ready">
        <p>Всего глав {{chapters.length}} · С изменениями {{changed}} · Без изменений {{chapters.length - changed - blocked}} · Заблокировано {{blocked}}
          · Без рабочей версии {{chapters.filter(c => c.unopened).length}}<br>
          Изменённых участков {{changes.length}} · Конфликтов {{changes.filter(c => c.kind === 'conflict').length}}
        </p>
        <p v-if="!changed">{{blocked ? 'Нет доступных изменений' : 'Обновление не требуется'}}</p>
        <fieldset v-else :disabled="applying">
          <div class="line">
            <button @click="select(chapters, true)">Выбрать бесконфликтные изменения</button>
            <button @click="select(chapters, false)">Снять выбор</button>
          </div>
          <div class="renorm-list">
            <section v-for="c in chapters" :key="c.chapter">
              <strong>Глава {{c.chapter}} · {{model.titles[c.chapter - 1]}}</strong>
              <small v-if="c.blocked">Границы не подтверждены</small>
              <label v-else-if="c.prepare">
                <input type="checkbox" class="renorm-prepare" v-model="c.checked"> Обновить подготовку
              </label>
              <small v-else-if="!c.changes.length">{{c.unopened ? 'Подготовка актуальна' : 'Без изменений'}}</small>
              <details v-if="c.changes.length" @toggle="c.expanded = $event.target.open">
                <summary>Выбрано {{c.changes.filter(x => x.mode !== 'keep').length}} из {{c.changes.length}}</summary>
                <template v-if="c.expanded">
                  <div class="line">
                    <button v-if="c.changes.some(x => x.selected)" @click="select([c], true)">Выбрать бесконфликтные в главе</button>
                    <button @click="select([c], false)">Снять выбор в главе</button>
                  </div>
                  <section v-for="x in c.changes" :key="x.id" class="renorm-change">
                    <strong>Фрагменты {{interval(x.start, x.end)}} → {{interval(x.freshStart, x.freshEnd)}}</strong>
                    <span v-if="x.kind === 'conflict'"> · Ручная правка</span>
                    <span v-if="!x.before"> · Прежняя нормализация недоступна</span>
                    <span v-if="x.kind === 'structure'"> · Проверьте разбиение</span>
                    <p v-if="x.previous" class="muted">{{x.previous}}</p>
                    <div class="renorm-versions">
                      <div v-for="(rows, title) in versions(x)" :key="title">
                        <strong>{{title}}</strong>
                        <p v-if="!rows.length">Нет строк</p>
                        <p v-for="(row,i) in rows" :key="i">
                          {{row.text}}<br>
                          <small v-if="row.spoken">Произношение — {{row.spoken}}<br></small>
                          <small>Пауза {{row.gap}} мс {{row.scene_after ? '· Конец сцены' : ''}}</small>
                        </p>
                      </div>
                    </div>
                    <p v-if="x.next" class="muted">{{x.next}}</p>
                    <div class="line">
                      <label><input type="radio" value="keep" v-model="x.mode"> Сохранить рабочую</label>
                      <label><input type="radio" value="replace" v-model="x.mode"> Принять новую</label>
                      <label v-if="x.working.length"><input type="radio" value="edit" v-model="x.mode"> Изменить вручную</label>
                    </div>
                    <template v-if="x.mode === 'edit'">
                      <label v-for="(_,i) in x.texts" :key="i">Итоговый текст {{i+1}}
                        <textarea v-model="x.texts[i]" rows="2" maxlength="240" required></textarea>
                      </label>
                    </template>
                  </section>
                </template>
              </details>
            </section>
          </div>
        </fieldset>
        <p v-if="impact" aria-live="polite">
          Выбрано глав {{impact.chapters}} · Переозвучить {{impact.rerecord}} · Новых строк без записи {{impact.missing}}
          · Пересобрать глав {{impact.rebuild}}
          <span v-for="warning in impact.warnings" :key="warning"><br>{{warning}}</span>
        </p>
        <p v-else-if="payload && !error">Оцениваем изменения…</p>
      </template>
      <p v-if="error" role="alert">{{error}}</p>
      <div class="line">
        <button id="cancelRenorm" class="push" @click="cancel" :disabled="applying">Отмена</button>
        <button v-if="error || issues.length" @click="retry">Сравнить заново</button>
        <button id="applyRenorm" class="primary" @click="apply" :disabled="!impact || applying">
          {{applying ? 'Сохранение…' : 'Применить выбранные изменения'}}
        </button>
      </div>
    </dialog>
  `,
  setup(_, { expose }) {
    const dialog = ref(null), chapters = ref([]), issues = ref([]), impact = ref(null), error = ref('')
    const running = ref(false), applying = ref(false), ready = ref(false), done = ref(0), total = ref(0)
    const blocked = computed(() => chapters.value.filter(c => c.blocked).length)
    const changes = computed(() => chapters.value.flatMap(c => c.changes))
    const changed = computed(() => chapters.value.filter(c => c.prepare || c.changes.length).length)
    const payload = computed(() => selection(chapters.value))
    let token, run = 0

    function versions(change) {
      return {
        ...(change.before && { 'Прежняя нормализация': change.before }),
        'Рабочая версия': change.working,
        'Новая нормализация': change.fresh,
      }
    }

    async function show() {
      if (model.dirty) {
        if (!confirm('Сохранить правки перед повторной нормализацией?')) return
        await task('Сохранение правок…', () => save())
        if (model.dirty) return
      }
      const current = ++run
      running.value = true
      done.value = total.value = 0
      error.value = ''
      dialog.value.showModal()
      try {
        const result = await api('renorm-start', { book: model.book, voice: model.voice })
        if (current !== run) return discard(result.token)
        token = result.token
        while (current === run) {
          const report = await api('renorm-status', { token })
          if (current !== run) return
          done.value = report.done
          total.value = report.total
          if (report.status === 'ready') {
            issues.value = [...(report.issues ?? [])]
            const reasons = new Set(issues.value.map(issue => issue.chapter))
            for (const {chapter, blocked} of report.chapters) {
              if (blocked && !reasons.has(chapter)) issues.value.push({
                chapter, title: model.titles[chapter - 1], reason: 'uncertain_range',
                detail: 'После изменения границ нет подтверждения источника главы.',
              })
            }
            issues.value.sort((a, b) => a.chapter - b.chapter)
            for (const chapter of report.chapters) {
              for (const change of chapter.changes) {
                change.mode = change.selected ? 'replace' : 'keep'
                change.texts = change.working.map(row => row.text)
              }
            }
            chapters.value = report.chapters
            ready.value = true
            return
          }
          if (report.status !== 'running') throw Error(report.error || 'Сравнение прервано')
          await new Promise(resolve => setTimeout(resolve, 300))
        }
      } catch (e) {
        if (current === run) error.value = e.message
      } finally {
        if (current === run) running.value = false
      }
    }

    watch(payload, async choice => {
      impact.value = null
      if (!choice) return
      error.value = ''
      try {
        const result = await api('renorm-estimate', { token, ...choice })
        if (choice === payload.value) impact.value = result
      } catch (e) {
        if (choice === payload.value) error.value = e.message
      }
    })

    function discard(id) {
      if (id) api('renorm-cancel', { token: id }).catch(e => console.warn(e.message))
    }
    function close() {
      run++
      token = null
      chapters.value = []
      issues.value = []
      impact.value = null
      running.value = ready.value = false
      dialog.value.close()
    }
    function cancel() {
      if (applying.value) return
      discard(token)
      close()
    }
    async function apply() {
      if (!impact.value || applying.value) return
      const confirmHistory = Boolean(impact.value.historyLoss)
      if (confirmHistory && !confirm('Очистить историю изменяемых глав? Операций будет удалено ' + impact.value.historyLoss)) return
      applying.value = true
      try {
        await api('renorm-apply', { token, ...payload.value, confirmHistory })
        close()
        await task('Обновление книги…', async () => {
          await refreshAfterNormalization()
          return 'Выбранные изменения применены'
        })
      } catch (e) {
        impact.value = null
        error.value = e.message
      } finally {
        applying.value = false
      }
    }
    expose({ show })
    return {
      model, voiceLabel, dialog, ready, applying, running, done, total, chapters, issues, changes, changed, blocked,
      payload, impact, error, select, versions, interval, cancel, apply, retry() { cancel(); show() },
    }
  },
}
