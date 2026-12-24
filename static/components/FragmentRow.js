import { fragments, autoAccent, model, state, status } from '../core.js'
import { chooseTake, stopListening, locked, generate } from '../editor.js'
import { cancelJob } from '../queue.js'
import { computed, ref, onMounted, onUnmounted } from '../vue.js'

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
    <article class="fragment-row" ref="card" :class="{playing:model.playing===i}" :data-job="state.jobs?.[i]">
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
        <button
          class="accent"
          :disabled="locked(i)"
          @click="accent(row,text)"
          title="Поставьте курсор после ударной гласной. Повторное нажатие снимает знак."
        >
          а́ Ударение
        </button>
      </div>
      <textarea
        ref="text"
        maxlength="240"
        rows="2"
        :aria-label="'Текст фрагмента '+(i+1)"
        title="Выделите слово и нажмите правую кнопку мыши, чтобы добавить его в словарь"
        :disabled="locked(i)"
        :value="row.text"
        @input="edit(row,$event.target)"
      ></textarea>
      <small v-if="state.rows[i].spoken && row.text===state.rows[i].text">
        По словарю · {{state.rows[i].spoken}}
      </small>
      <div class="line">
        <label>
          Голос фрагмента
          <select class="speaker" v-model="row.speaker" :disabled="locked(i)" @change="edit(row)">
            <option value="">Как в главе · {{state.voice}}</option>
            <template v-for="name in model.voices" :key="name">
              <option v-if="name!==state.voice || name===state.rows[i].speaker" :value="name">
                {{name}}
              </option>
            </template>
          </select>
        </label>
        <label class="push">
          Пауза после, мс &nbsp;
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
          :hidden="!hasAudio(i)"
          :src="hasAudio(i)?'/'+state.id+'/'+state.rows[i].audio+'?v='+state.version:null"
        ></audio>
        <button class="cancel" :hidden="!!state.assembly||!locked(i)" @click="cancelJob(state.id,i)">Отменить</button>
        <button v-if="!['Irina','Pavel'].includes(model.voice)" :disabled="locked(i)||stopping"
                @click="generate(i,undefined,model.takeCount)">Записать дубли ({{model.takeCount}})</button>
        <button class="gen" :disabled="locked(i)||stopping" @click="generate(i)">
          {{hasAudio(i)?'Переозвучить':'Озвучить'}}
        </button>
      </div>
      <section v-if="state.rows[i].takes?.length && row.text===state.rows[i].text && row.speaker===(state.rows[i].speaker||'')">
        <strong v-if="!hasAudio(i)">Выберите дубль для фрагмента №{{i+1}}</strong>
        <small>Выбранная запись станет основной. Остальные дубли удалятся.</small>
        <div class="line" v-for="(take,n) in state.rows[i].takes" :key="take">
          <span>Дубль {{n+1}}</span>
          <small v-if="state.rows[i].takeInfo?.[take]">{{describeTake(state.rows[i].takeInfo[take])}}</small>
          <audio controls preload="none" @play="playOne($event)" :src="'/'+state.id+'/'+take"></audio>
          <button :disabled="state.active" @click="chooseTake(i,take)">Выбрать дубль {{n+1}}</button>
        </div>
      </section>
    </article>
  `,
  props: { row: Object, i: Number },
  setup(props) {
    const card = ref(null),
      text = ref(null),
      player = ref(null)
    let elements
    onMounted(() => {
      elements = { card: card.value, text: text.value, player: player.value }
      fragments.set(props.i, elements)
    })
    onUnmounted(() => {
      if (fragments.get(props.i) === elements) fragments.delete(props.i)
    })
    return {
      card,
      text,
      player,
      model,
      state,
      stopping: computed(() => model.batches?.[model.state.id]?.cancelled),
      edit,
      accent,
      locked,
      hasAudio,
      playOne(event) {
        stopListening()
        for (const other of document.querySelectorAll('audio')) {
          if (other !== event.target && !other.paused) other.pause()
        }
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
