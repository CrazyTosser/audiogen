import { computed } from '../vue.js'
import { model, state, designed } from '../core.js'
import { clearAudio, ready } from '../editor.js'
import FragmentRow from './FragmentRow.js'

export default {
  name: 'ChapterEditor',
  template: /* html */ `
    <h1 id="heading">{{model.heading||"Подготовка текста…"}}</h1>
    <div class="line">
      <small id="stats" class="push">{{state ? "Готово "+ready+" из "+state.rows.length : ""}}</small>
      <button id="clearAudio" @click="clearAudio" :disabled="!state || state.active" class="cancel">
        Очистить кеш озвучки
      </button>
      <a
        id="download"
        :hidden="!state?.compiled || model.dirty"
        :href="state && '/'+state.id+'/chapter.mp3?v='+state.version"
        download
      >
        Скачать MP3 ↓
      </a>
    </div>
    <div class="line" v-if="model.voiceDesign.enabled">
      <small v-if="hasDesigned" class="design-note">Для моих голосов используется Base на SDPA. Интонацию задаёт образец. Профиль влияет только на параметры генерации. Выбор движка относится ко встроенным голосам.</small>
      <label>Движок
        <select id="engine" v-model="model.engine" :disabled="onlyDesigned">
          <option value="sdpa-b2">SDPA ×2 · по длине</option>
          <option value="faster">Faster</option>
        </select>
      </label>
      <label>Интонация
        <select id="profile" v-model="model.profile">
          <option value="stable">Стабильная</option>
          <option value="narrator">Дикторская</option>
          <option value="expressive">Художественная</option>
        </select>
      </label>
      <label>Дублей
        <select v-model.number="model.takeCount">
          <option v-for="n in [2,3,4,5]" :key="n" :value="n">{{n}}</option>
        </select>
      </label>
      <label><input id="mixedTakes" type="checkbox" v-model="model.mixedTakes" /> Смешанные дубли</label>
      <small v-if="model.mixedTakes">Первый дубль — выбранная интонация, следующие — другие профили и температуры.</small>
      <small v-else>Для новых заданий. Готовые записи сохраняются.</small>
    </div>
    <p>
      <label>
        <input id="continuous" v-model="model.continuous" type="checkbox" />
        Связное чтение для главы и книги
      </label>
      <small>· До 4 соседних фрагментов одним дублем. Проверьте разделение на слух.</small>
    </p>
    <div id="list" @contextmenu="$emit('contextmenu',$event)">
      <fragment-row
        v-for="(row,i) in model.drafts"
        :key="state.id+'-'+i"
        :row="row"
        :i="i"
      ></fragment-row>
    </div>
  `,
  emits: ['contextmenu'],
  components: { FragmentRow },
  setup() {
    const voices = computed(() => model.drafts.length
      ? model.drafts.map(row => row.speaker || model.voice) : [model.voice])
    return {
      model, state, ready, clearAudio,
      hasDesigned: computed(() => voices.value.some(designed)),
      onlyDesigned: computed(() => voices.value.every(designed)),
    }
  },
}
