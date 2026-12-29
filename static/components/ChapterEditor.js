import { computed, ref } from '../vue.js'
import { model, state, designed, useEvent } from '../core.js'
import {
  clearAudio, ready, restore, visible, filters, clearSelection, showAll, focusRow, checkpoint,
  generate, locked,
} from '../editor.js'
import FragmentRow from './FragmentRow.js'
import { applyStructure, insertion, structureBlocked } from '../structure.js'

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
    <div class="line fragment-tools" v-if="state">
      <input id="fragmentSearch" ref="search" type="search" v-model="model.query"
             placeholder="Текст или № фрагмента" aria-label="Поиск по главе" />
      <div class="filters" role="group" aria-label="Фильтр фрагментов">
        <button v-for="f in filters" :key="f.id" :id="'filter-'+f.id"
                :aria-pressed="model.filter===f.id" @click="model.filter=f.id">
          {{f.label}} ({{f.indices.length}})
        </button>
      </div>
      <button @click="jump('failed')" :disabled="!filters[2].indices.length">Следующая ошибка ↓</button>
      <button @click="jump('missing')" :disabled="!filters[1].indices.length">Без записи ↓</button>
    </div>
    <p v-if="state && !visible.length" role="status">Нет подходящих фрагментов.
      <button @click="showAll">Показать все</button>
    </p>
    <div id="list" @contextmenu="$emit('contextmenu',$event)">
      <fragment-row
        v-for="i in visible"
        :key="state.id+'-'+(state.rows[i].slot ?? i)"
        :row="model.drafts[i]"
        :i="i"
        @word="$emit('contextmenu',$event)"
      ></fragment-row>
    </div>
    <dialog id="insertDialog" ref="insertDialog" aria-labelledby="insertTitle"
            @keydown.esc.prevent.stop="insertDialog.close()">
      <h2 id="insertTitle">Вставить {{insertion.side==='before' ? 'выше' : 'ниже'}} № {{insertion.index+1}}</h2>
      <label>Текст нового фрагмента
        <textarea id="insertText" rows="4" v-model="insertion.text"></textarea>
      </label>
      <p>{{[...insertion.text].length}} / 240 · Голос исходного фрагмента</p>
      <div class="line">
        <button @click="insertDialog.close()">Отмена</button>
        <button class="primary" id="insertConfirm" @click="confirmInsert"
                :disabled="!!structureBlocked || !insertion.text.trim() || [...insertion.text].length>240">Вставить</button>
      </div>
    </dialog>
  `,
  emits: ['contextmenu'],
  components: { FragmentRow },
  setup(_, { expose }) {
    const settings = ref(null)
    const search = ref(null)
    const insertDialog = ref(null)
    function confirmInsert() {
      insertDialog.value.close()
      applyStructure({ kind: 'insert', indices: [insertion.index], side: insertion.side, text: insertion.text })
    }
    function jump(id) {
      const { indices } = filters.value.find(f => f.id === id)
      showAll()
      focusRow(indices.find(i => i > model.currentRow) ?? indices[0])
    }
    useEvent(document, 'keydown', e => {
      if (!state.value || model.busy || e.defaultPrevented || e.isComposing ||
          document.querySelector('dialog[open], .action-menu[open]') ||
          e.target.closest('#lex, #wordMenu, #panel')) return
      const key = e.key.toLowerCase()
      const index = model.currentRow
      const inRow = e.target.closest('.fragment-row')
      if (e.ctrlKey && e.shiftKey && key === 'enter' && inRow && e.target.tagName === 'TEXTAREA') {
        applyStructure({kind: 'split', indices: [index], offset: e.target.selectionStart})
      } else if (e.ctrlKey && !e.shiftKey && ['z', 'я', 'y', 'н'].includes(key) &&
          !e.target.closest('textarea,input,select,[contenteditable]')) {
        const kind = ['z', 'я'].includes(key) ? 'undo' : 'redo'
        if (state.value[kind+'Depth']) applyStructure({kind})
      } else if (e.ctrlKey && !e.shiftKey && (key === 's' || key === 'ы')) {
        if (!model.drafts.every((_, i) => locked(i))) checkpoint()
      } else if (e.ctrlKey && (key === 'f' || key === 'а') && e.target.closest('#main, footer')) {
        search.value.focus()
        search.value.select()
      } else if (e.ctrlKey && !e.shiftKey && key === 'enter' && inRow) {
        if (!locked(index)) generate(index)
      } else if (e.altKey && inRow && ['arrowup', 'arrowdown'].includes(key)) {
        const next = visible.value.indexOf(index) + (key === 'arrowup' ? -1 : 1)
        if (visible.value[next] !== undefined) focusRow(visible.value[next])
      } else if (key === 'escape') {
        clearSelection()
      } else return
      e.preventDefault()
    })
    expose({ showSettings() {
      settings.value.open = true
      settings.value.querySelector('summary').focus()
      settings.value.scrollIntoView({ block: 'nearest' })
    } })
    const voices = computed(() => model.drafts.length
      ? model.drafts.map(row => row.speaker || model.voice) : [model.voice])
    return {
      model, state, ready, clearAudio, restore, settings, search, filters, visible, showAll, jump,
      insertDialog, insertion, confirmInsert, structureBlocked,
      profiles: { stable: 'Стабильная', narrator: 'Дикторская', expressive: 'Художественная' },
      hasDesigned: computed(() => voices.value.some(designed)),
      onlyDesigned: computed(() => voices.value.every(designed)),
    }
  },
}
