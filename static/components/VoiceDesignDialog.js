import { computed, onUnmounted, reactive, ref, watch } from '../vue.js'
import { api, model, status, updateCatalog } from '../core.js'
import { stopListening } from '../editor.js'
import { pauseOtherPlayers } from '../playback.js'

const labels = { queued: 'Ожидание GPU', running: 'Создаётся…', ready: 'Готов', error: 'Ошибка' }
const pending = item => ['queued', 'running'].includes(item?.status)
const initial = () => ({
  description: '',
  text: 'К вечеру ветер стих. За рекой зажглись первые огни, и мы наконец увидели дорогу домой.',
  phrase: 'Вы слышали этот шум? Я уверен, кто-то постучал!',
  name: '',
})
function lengthError(value, min, max) {
  const size = [...value.trim()].length
  return size < min || size > max ? 'Введите от ' + min + ' до ' + max + ' символов.' : ''
}

export default {
  name: 'VoiceDesignDialog',
  template: /* html */ `
    <dialog id="voiceDesign" ref="dialog" aria-labelledby="designTitle" @cancel.prevent="cancel">
      <h2 id="designTitle">Создать голос</h2>
      <div v-if="!available" role="alert">
        <p>Для создания голоса установите недостающие модели из каталога проекта и обновите страницу.</p>
        <code v-if="!model.voiceDesign.design">docker compose run --rm download download --model design</code>
        <code v-if="!model.voiceDesign.base">docker compose run --rm download download --model base</code>
      </div>
      <template v-else>
        <label>Описание голоса
          <textarea id="designDescription" v-model="fields.description" rows="3" autofocus
            placeholder="Низкий тёплый голос с лёгкой хрипотцой. Читает неторопливо, с мягкой иронией."></textarea>
          <small>Укажите возраст на слух, высоту, тембр, темп и манеру речи.</small>
          <span role="alert" v-if="errors.description">{{errors.description}}</span>
        </label>
        <label>Текст образца
          <textarea id="designText" v-model="fields.text" rows="2"></textarea>
          <span role="alert" v-if="errors.text">{{errors.text}}</span>
        </label>
        <button id="generateVoices" :disabled="busy || working" @click="start">Создать варианты</button>
        <span role="status" v-if="working"> {{model.paused ? 'Очередь на паузе' : 'Идёт генерация…'}}</span>
        <section v-if="draft" aria-label="Варианты голоса">
          <div class="design-variant" v-for="item in options" :key="item.variantId" :data-job="item.status">
            <label>
              <input type="radio" name="variant" :value="item.variantId" v-model="chosen"
                :disabled="item.status !== 'ready' || !!busy" />
              {{item.label}}
            </label>
            <audio v-if="item.status === 'ready'" controls preload="none" :src="item.url"
              :aria-label="item.label" @play="play"></audio>
            <small v-else role="status">{{item.error || labels[item.status]}}</small>
          </div>
        </section>
        <section v-if="selected" class="design-selected">
          <strong>{{selected.label}}</strong>
          <p>{{selected.description}}</p>
          <details><summary>Текст выбранного образца</summary>{{selected.text}}</details>
          <label>Проверочная фраза
            <textarea id="designPhrase" v-model="fields.phrase" rows="2"></textarea>
            <span role="alert" v-if="errors.phrase">{{errors.phrase}}</span>
          </label>
          <button id="previewVoice" :disabled="busy || working" @click="preview">Проверить на другом тексте</button>
          <template v-if="draft.preview?.variantId === chosen">
            <audio v-if="draft.preview.status === 'ready'" :key="draft.preview.previewId"
              controls :src="draft.preview.url" aria-label="Проверочная запись" @play="play"></audio>
            <small v-else role="status">{{draft.preview.error || labels[draft.preview.status]}}</small>
          </template>
          <label>Название голоса
            <input id="designName" v-model="fields.name" placeholder="Смотритель" />
            <span role="alert" v-if="errors.name">{{errors.name}}</span>
          </label>
        </section>
      </template>
      <p v-if="error" role="alert">{{error}}</p>
      <div class="line design-actions">
        <button id="cancelVoice" :disabled="busy==='save' || busy==='cancel'" @click="cancel">Отмена</button>
        <button v-if="selected" id="saveVoice" class="primary" :disabled="busy || working" @click="save">
          Сохранить голос
        </button>
      </div>
    </dialog>
  `,
  setup(_, { expose }) {
    const dialog = ref(null), fields = reactive(initial()), errors = reactive({})
    const draft = ref(null), chosen = ref(''), busy = ref(''), error = ref('')
    const available = computed(() => model.voiceDesign.design && model.voiceDesign.base)
    const working = computed(() => draft.value?.variants.some(pending) || pending(draft.value?.preview))
    const options = computed(() => {
      if (!draft.value) return []
      const { variants, previous = [] } = draft.value
      return [
        ...variants.map((item, i) => ({ ...item, label: 'Вариант ' + (i + 1) })),
        ...previous.map((item, i) => ({ ...item, label: 'Предыдущий вариант ' + (i + 1) })),
      ]
    })
    const selected = computed(() => options.value.find(item => item.variantId === chosen.value))
    let timer, revision = 0
    watch(chosen, () => {
      for (const player of dialog.value.querySelectorAll('audio')) player.pause()
    })

    function play(event) {
      stopListening()
      pauseOtherPlayers(event.target)
    }
    function stop() {
      clearTimeout(timer)
      for (const player of dialog.value.querySelectorAll('audio')) player.pause()
      revision++
    }
    onUnmounted(() => clearTimeout(timer))
    expose({
      show() {
        Object.assign(fields, initial())
        for (const key in errors) delete errors[key]
        draft.value = null
        chosen.value = busy.value = error.value = ''
        dialog.value.showModal()
      },
    })

    function schedule(token) {
      if (!working.value) return
      timer = setTimeout(async () => {
        const { draftId, runId } = draft.value
        try {
          const result = await api('voice-design-status', { draftId })
          if (revision !== token || result.runId !== runId) return
          draft.value = result
          error.value = ''
        } catch (e) {
          if (revision !== token) return
          if (e.status === 400) {
            draft.value = null
            chosen.value = ''
            error.value = e.message
            return
          }
          error.value = 'Не удалось обновить результаты. Повторяем запрос. ' + e.message
        }
        schedule(token)
      }, 750)
    }
    async function request(action, data) {
      if (busy.value || working.value) return
      stop()
      const token = revision
      busy.value = action
      error.value = ''
      try {
        const result = await api('voice-design-' + action, { draftId: draft.value?.draftId, ...data })
        if (token !== revision) {
          if (action === 'start') await api('voice-design-cancel', { draftId: result.draftId })
          return
        }
        if (action === 'save') {
          try {
            updateCatalog(await api('library'))
          } catch {
            // Saving already succeeded. Keep the ID available even if refresh fails.
            const { id, name } = result
            if (!model.voices.includes(id)) model.voices.push(id)
            model.voiceKinds[id] = 'designed'
            model.voiceLabels[id] = name
          }
          dialog.value.close()
          status('Голос «' + result.name + '» сохранён')
        } else {
          draft.value = result
          schedule(token)
        }
      } catch (e) {
        if (token !== revision) return
        if (action === 'save') errors.name = e.message
        else error.value = e.message
      } finally {
        if (token === revision) busy.value = ''
      }
    }
    function start() {
      const { description, text } = fields
      errors.description = lengthError(description, 1, 500)
      errors.text = lengthError(text, 40, 240)
      if (!errors.description && !errors.text)
        request('start', { description: description.trim(), text: text.trim() })
    }
    function preview() {
      errors.phrase = lengthError(fields.phrase, 1, 240)
      if (!errors.phrase)
        request('preview', { variantId: chosen.value, text: fields.phrase.trim() })
    }
    function save() {
      const name = fields.name.trim()
      errors.name = lengthError(name, 1, 60)
      const key = value => value.normalize('NFC').toLowerCase()
      if (model.voices.some(id => key(model.voiceLabels[id] ?? id) === key(name)
        || (model.voiceKinds[id] !== 'designed' && key(id) === key(name))))
        errors.name = 'Такое название уже занято.'
      if (!errors.name) request('save', { variantId: chosen.value, name })
    }
    async function cancel() {
      if (['save', 'cancel'].includes(busy.value)) return
      if (options.value.some(v => v.status === 'ready') && !confirm('Закрыть окно и удалить несохранённые варианты?')) return
      stop()
      busy.value = 'cancel'
      try {
        if (draft.value) await api('voice-design-cancel', { draftId: draft.value.draftId })
        dialog.value.close()
      } catch {
        dialog.value.close()
        status('Не удалось подтвердить отмену. Временные записи будут удалены автоматически.', true)
      }
    }
    return {
      dialog, model, fields, errors, draft, chosen, busy, error, available, working, labels,
      options, selected, play, start, preview, save, cancel,
    }
  },
}
