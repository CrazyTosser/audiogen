import { computed, ref } from '../vue.js'
import { model, state, designed } from '../core.js'
import { clearAudio, ready, restore } from '../editor.js'
import FragmentRow from './FragmentRow.js'

export default {
  name: 'ChapterEditor',
  template: /* html */ `
    <div class="line chapter-bar" v-if="model.book">
      <h1 id="heading" class="push">{{model.heading||"Подготовка текста…"}}</h1>
      <small id="stats" v-if="state">
        Готово {{ready}} из {{state.rows.length}}
        <progress :max="state.rows.length" :value="ready" aria-label="Готовые записи"></progress>
      </small>
      <a
        id="download"
        :hidden="!state?.compiled || model.dirty"
        :href="state && '/'+state.id+'/chapter.mp3?v='+state.version"
        download
      >
        Скачать MP3 ↓
      </a>
      <details class="action-menu" id="chapterMenu" v-if="state">
        <summary>Меню главы</summary>
        <div>
          <button id="restore" @click="restore" :disabled="!state.saved || state.active">Восстановить копию</button>
          <button id="clearAudio" @click="clearAudio" :disabled="state.active" class="cancel">
            Удалить записи главы
          </button>
        </div>
      </details>
    </div>
    <details id="readingSettings" ref="settings">
      <summary>
        Настройки озвучки
        <span v-if="model.voiceDesign.enabled">
          · {{onlyDesigned ? 'Base · SDPA' : model.engine === 'sdpa-b2' ? 'SDPA ×2' : 'Faster'}}
          · {{profiles[model.profile]}} · {{model.mixedTakes ? 'Смешанные дубли' : 'Дубли'}} ×{{model.takeCount}}
        </span>
        · {{model.continuous ? 'Связное чтение' : 'По фрагментам'}}
      </summary>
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
          <option v-for="(label,id) in profiles" :key="id" :value="id">{{label}}</option>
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
    </details>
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
  setup(_, { expose }) {
    const settings = ref(null)
    expose({ showSettings() {
      settings.value.open = true
      settings.value.querySelector('summary').focus()
      settings.value.scrollIntoView({ block: 'nearest' })
    } })
    const voices = computed(() => model.drafts.length
      ? model.drafts.map(row => row.speaker || model.voice) : [model.voice])
    return {
      model, state, ready, clearAudio, restore, settings,
      profiles: { stable: 'Стабильная', narrator: 'Дикторская', expressive: 'Художественная' },
      hasDesigned: computed(() => voices.value.some(designed)),
      onlyDesigned: computed(() => voices.value.every(designed)),
    }
  },
}
