import { model, state } from '../core.js'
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
    return { model, state, ready, clearAudio }
  },
}
