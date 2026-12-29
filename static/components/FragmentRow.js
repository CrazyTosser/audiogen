import { fragments, autoAccent, model, state, status, voiceLabel, builtinVoices, designedVoices, designed } from '../core.js'
import { chooseTake, stopListening, listenContext, locked, generate } from '../editor.js'
import { comparisonInputs, comparison, compareTakes, closeComparison } from '../comparison.js'
import { pauseOtherPlayers } from '../playback.js'
import { cancelJob } from '../queue.js'
import { structureBlocked, applyStructure, insertAt } from '../structure.js'
import { computed, ref, nextTick, onMounted, onUnmounted, watch } from '../vue.js'

// A textarea exposes offsets but no caret rectangle. Mirror its wrapping only
// after the user stops editing, then discard the measuring element.
function caretRect(input) {
  const box = input.getBoundingClientRect()
  const mirror = document.createElement('div')
  const style = getComputedStyle(input)
  Object.assign(mirror.style, {
    position: 'fixed', visibility: 'hidden', pointerEvents: 'none',
    left: box.left + input.clientLeft - input.scrollLeft + 'px',
    top: box.top + input.clientTop - input.scrollTop + 'px',
    width: input.clientWidth + 'px', padding: style.padding, font: style.font,
    lineHeight: style.lineHeight, letterSpacing: style.letterSpacing,
    whiteSpace: 'pre-wrap', overflowWrap: 'break-word', tabSize: style.tabSize,
  })
  const pos = input.selectionDirection === 'backward' ? input.selectionStart : input.selectionEnd
  mirror.textContent = input.value.slice(0, pos)
  const marker = document.createElement('span')
  marker.textContent = input.value.slice(pos) || '\u200b'
  mirror.append(marker)
  document.body.append(mirror)
  const rect = marker.getClientRects()[0]
  mirror.remove()
  return rect
}

function useEditTools(text) {
  const tools = ref(null), visible = ref(false)
  let timer
  function hideTools() {
    clearTimeout(timer)
    visible.value = false
    window.removeEventListener('scroll', hideTools, true)
    window.removeEventListener('resize', hideTools)
  }
  function scheduleTools() {
    hideTools()
    timer = setTimeout(async () => {
      const input = text.value
      if (!input || input !== document.activeElement || input.disabled) return
      const rect = caretRect(input), box = input.getBoundingClientRect()
      if (!rect || rect.bottom < box.top || rect.top > box.bottom || rect.bottom < 0 || rect.top > innerHeight) return
      visible.value = true
      await nextTick()
      const panel = tools.value
      if (!panel) return
      const above = rect.top - panel.offsetHeight - 6
      panel.style.top = (above >= 4 ? above : rect.bottom + 6) + 'px'
      panel.style.left = Math.max(4, Math.min(rect.left - panel.offsetWidth / 2,
        document.documentElement.clientWidth - panel.offsetWidth - 4)) + 'px'
      window.addEventListener('scroll', hideTools, true)
      window.addEventListener('resize', hideTools)
    }, 350)
  }
  onUnmounted(hideTools)
  return { tools, visible, scheduleTools, hideTools }
}

function useActionMenu() {
  const menu = ref(null)
  function close(event) {
    if (event.type === 'keydown' && event.key !== 'Escape') return
    if (event.type === 'click' && menu.value.contains(event.target)) return
    menu.value.open = false
    detach()
  }
  function detach() {
    document.removeEventListener('click', close, true)
    document.removeEventListener('keydown', close)
  }
  function toggleMenu() {
    menu.value.open = !menu.value.open
    if (!menu.value.open) return detach()
    document.addEventListener('click', close, true)
    document.addEventListener('keydown', close)
  }
  onUnmounted(detach)
  return { menu, toggleMenu }
}

function edit(row, input) {
  stopListening()
  if (input) {
    row.text = autoAccent(input)
  }
  model.dirty = true
  status('Есть несохранённые правки')
}
function accent(row, t) {
  const value = t.value
  let end = t.selectionEnd
  if (value[end - 1] === '\u0301') end--
  if (!/[аеёиоуыэюя]/i.test(value[end - 1] || '')) {
    t.focus()
    return status('Поставьте курсор сразу после ударной гласной', true)
  }
  const start = end - value.slice(0, end).match(/[а-яё\u0301]*$/i)[0].length
  const stop = end + value.slice(end).match(/^[а-яё\u0301]*/i)[0].length
  const left = value.slice(start, end).replace(/\u0301/g, '')
  const right = value.slice(end, stop).replace(/\u0301/g, '')
  const mark = value[end] === '\u0301' ? '' : '\u0301'
  if (value.length - stop + start + left.length + mark.length + right.length > 240)
    return status('Достигнут лимит символов', true)
  t.setRangeText(left + mark + right, start, stop)
  const pos = start + left.length + mark.length
  t.focus()
  t.setSelectionRange(pos, pos)

  edit(row, t)
}
function hasAudio(i) {
  if (model.clearing) return false
  const original = model.state.rows[i],
    draft = model.drafts[i]
  return !!original.audio && draft.text === original.text && draft.speaker === (original.speaker || '')
}
const labels = {
  queued: 'В очереди',
  running: 'Озвучивается',
  done: 'Готово',
  failed: 'Ошибка',
  cancelled: 'Отменено',
}

export default {
  name: 'FragmentRow',
  template: /* html */ `
    <article class="fragment-row" ref="card" tabindex="-1" @focusin="model.currentRow=i"
             :class="{playing:model.playing===i}" :data-job="state.jobs?.[i]">
      <div class="line">
        <input
          class="pick"
          type="checkbox"
          v-model="row.picked"
          :disabled="locked(i)"
          @change="stopListening()"
          :aria-label="'Выбрать фрагмент '+(i+1)"
          title="Выберите соседние фрагменты для прослушивания, объединения или совместной озвучки"
        />
        <span class="num">№ {{String(i+1).padStart(3,'0')}}</span>
        <small class="push">{{ rowLabel }}</small>
        <details ref="menu" class="action-menu" @pointerdown="remember" @keydown.enter="remember" @keydown.space="remember">
          <summary @click.prevent="toggleMenu" :aria-label="'Меню фрагмента '+(i+1)" title="Действия с фрагментом">⋯</summary>
          <div>
            <small v-if="structureBlocked">{{structureBlocked}}</small>
            <button class="split-row" :disabled="!!structureBlocked"
                    @click="applyStructure({kind:'split', indices:[i], offset})">Разделить по курсору</button>
            <button :disabled="!!structureBlocked" @click="insertAt(i,'before')">Вставить выше</button>
            <button class="insert-after" :disabled="!!structureBlocked" @click="insertAt(i,'after')">Вставить ниже</button>
            <button :disabled="!!structureBlocked" @click="applyStructure({kind:'duplicate', indices:[i]})">Дублировать</button>
            <button class="delete-row" :disabled="!!structureBlocked || model.drafts.length===1"
                    @click="applyStructure({kind:'delete', indices:[i]})">Удалить фрагмент</button>
          </div>
        </details>
      </div>
      <div v-if="visible" ref="tools" class="edit-tools" @mousedown.prevent>
        <button class="word" @click="hideTools(); word()" title="Выделите слово в тексте">В словарь</button>
        <button class="accent" @click="hideTools(); accent(row,text)"
                title="Поставьте курсор после ударной гласной">а́ Ударение</button>
      </div>
      <textarea
        ref="text"
        maxlength="240"
        rows="2"
        :aria-label="'Текст фрагмента '+(i+1)"
        title="Выделите слово и нажмите правую кнопку мыши, чтобы добавить его в словарь"
        :disabled="locked(i)"
        :value="row.text"
        @input="edit(row,$event.target); scheduleTools()"
        @focus="scheduleTools" @click="scheduleTools" @select="scheduleTools"
        @keydown="hideTools" @keyup="$event.key !== 'Escape' && scheduleTools()"
        @blur="hideTools" @pointerdown="hideTools"
      ></textarea>
      <small v-if="state.rows[i].spoken && row.text===state.rows[i].text">
        По словарю · {{state.rows[i].spoken}}
      </small>
      <div class="fragment-controls">
        <label>
          Голос
          <select class="speaker" v-model="row.speaker" :disabled="locked(i)" @change="edit(row)">
            <option value="">Как в главе · {{voiceLabel(state.voice)}}</option>
            <template v-for="name in builtinVoices" :key="name">
              <option v-if="name!==state.voice || name===state.rows[i].speaker" :value="name">
                {{voiceLabel(name)}}
              </option>
            </template>
            <optgroup v-if="personal.length" label="Мои голоса">
              <option v-for="name in personal" :key="name" :value="name">{{voiceLabel(name)}}</option>
            </optgroup>
          </select>
        </label>
        <label>
          Пауза, мс
          <input
            type="number"
            min="0"
            max="10000"
            step="1"
            v-model.number="row.gap"
            :disabled="locked(i)||i===model.drafts.length-1"
            @input="edit(row)"
          />
        </label>
        <audio
          ref="player"
          controls
          preload="none"
          @play="playOne($event)"
          :tabindex="hasAudio(i)?0:-1" aria-label="Основная запись"
          :src="hasAudio(i)?'/'+state.id+'/'+state.rows[i].audio+'?v='+state.version:null"
        ></audio>
        <button class="context-play" :disabled="!hasAudio(i)||locked(i)||!!inputs.error"
                :title="inputs.error" @click="playContext('main')">В контексте</button>
        <button class="takes-toggle" :aria-expanded="expanded" @click="expanded=!expanded"
                :disabled="!count && !model.voiceDesign.enabled">Дубли ({{count}}) {{expanded?'▴':'▾'}}</button>
        <button v-if="!state.assembly && locked(i)" class="cancel" @click="cancelJob(state.id,i)">Отменить</button>
        <button v-else class="gen" :disabled="locked(i)||stopping" @click="generate(i)">
          {{hasAudio(i)?'Переозвучить':'Озвучить'}}
        </button>
      </div>
      <small v-if="designed(row.speaker || model.voice) && !model.voiceDesign.base" role="alert">
        Для новой озвучки установите модель Base.
      </small>
      <section v-show="expanded" class="takes">
        <div class="line">
          <button class="record-takes" v-if="model.voiceDesign.enabled" :disabled="locked(i)||stopping"
                  @click="generate(i,undefined,model.takeCount)">Записать дубли ({{model.takeCount}})</button>
          <strong v-if="count && !hasAudio(i) && !changed">Выберите дубль для фрагмента №{{i+1}}</strong>
        </div>
        <small v-if="count && changed">Текст или голос изменён. Сохраните правки и запишите новые дубли для сравнения.</small>
        <template v-else-if="count">
          <strong v-if="result?.winner==='main'" class="recommended">Рекомендуется основная запись</strong>
          <div class="line comparison-controls">
            <button class="compare-takes" :disabled="!!blocked || result?.loading" @click="compareTakes(i)">
              Сравнить с соседями
            </button>
            <small v-if="blocked">{{blocked}}</small>
            <span v-if="result" class="comparison-result" role="status">{{result.text}}</span>
            <button v-if="result" @click="closeComparison">{{result.loading?'Отменить сравнение':'Закрыть сравнение'}}</button>
          </div>
          <small>Выбранная запись станет основной. Остальные дубли удалятся.</small>
          <div class="take-row" v-for="(take,n) in state.rows[i].takes" :key="take">
            <div>
              <b>Дубль {{n+1}}</b>
              <strong v-if="result?.winner===take" class="recommended">Рекомендуется</strong>
              <small v-if="state.rows[i].takeInfo?.[take]">{{describeTake(state.rows[i].takeInfo[take])}}</small>
            </div>
            <audio controls preload="none" @play="playOne($event)" :src="'/'+state.id+'/'+take"></audio>
            <button class="context-play" :disabled="locked(i)||!!inputs.error" @click="playContext(take)">В контексте</button>
            <button :disabled="state.active" @click="chooseTake(i,take)" :aria-label="'Выбрать дубль '+(n+1)">Выбрать дубль</button>
          </div>
        </template>
      </section>
    </article>
  `,
  props: { row: Object, i: Number },
  emits: ['word'],
  setup(props, { emit }) {
    const card = ref(null),
      offset = ref(0),
      text = ref(null),
      player = ref(null)
    let elements
    onMounted(() => {
      elements = { card: card.value, text: text.value, player: player.value }
      fragments.set(props.i, elements)
    })
    watch(() => props.i, (index, previous) => {
      if (fragments.get(previous) === elements) fragments.delete(previous)
      fragments.set(index, elements)
    })
    onUnmounted(() => {
      if (comparison.value?.index === props.i) closeComparison()
      if (fragments.get(props.i) === elements) fragments.delete(props.i)
    })
    const inputs = computed(() => comparisonInputs(model.state, model.drafts, props.i))
    const saved = computed(() => model.state.rows[props.i])
    const count = computed(() => saved.value.takes?.length || 0)
    const changed = computed(() => props.row.text !== saved.value.text ||
      props.row.speaker !== (saved.value.speaker || ''))
    const expanded = ref(false)
    watch([count, () => saved.value.audio, () => model.state.id], () => {
      expanded.value = !!count.value && !saved.value.audio
    }, { immediate: true })
    return {
      ...useActionMenu(), ...useEditTools(text), expanded, count, changed,
      voiceLabel, builtinVoices, designed, inputs, compareTakes, closeComparison,
      structureBlocked, applyStructure, insertAt, offset,
      remember(event) {
        if (event.target.closest('summary')) offset.value = text.value.selectionStart
      },
      personal: computed(() => designedVoices.value.filter(
        id => id !== model.state.voice || id === model.state.rows[props.i].speaker,
      )),
      result: computed(() => comparison.value?.index === props.i ? comparison.value : null),
      blocked: computed(() => {
        if (model.state.active || model.batches?.[model.state.id] || model.clearing)
          return 'Дождитесь завершения озвучки главы.'
        if (inputs.value.error) return inputs.value.error
        return inputs.value.neighbors.some(n => n.sameVoice) ? '' : 'Нет соседних записей с этим голосом.'
      }),
      playContext(id) {
        listenContext(props.i, inputs.value.candidates.find(c => c.id === id).src)
      },
      card,
      text,
      player,
      model,
      state,
      stopping: computed(() => model.batches?.[model.state.id]?.cancelled),
      edit,
      word() {
        if (text.value.selectionStart === text.value.selectionEnd) {
          text.value.focus()
          return status('Выделите слово в тексте фрагмента.', true)
        }
        emit('word', { target: text.value, preventDefault() {} })
      },
      stopListening,
      accent,
      locked,
      hasAudio,
      playOne(event) {
        if (event.target.paused) return
        stopListening()
        pauseOtherPlayers(event.target)
      },
      generate, chooseTake,
      describeTake({ profile, temperature }) {
        const labels = { stable: 'Стабильная', narrator: 'Дикторская', expressive: 'Художественная' }
        return labels[profile] + ' · температура ' + temperature.toLocaleString('ru-RU')
      },
      rowLabel: computed(() => {
        const job = model.state.jobs?.[props.i]
        const audio = hasAudio(props.i) ? 'Готово' : 'Без записи'
        return labels[job] || audio + ' · ' + props.row.text.length + '/240'
      }),
      cancelJob,
    }
  },
}
