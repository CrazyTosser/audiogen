import { model, api, task, useEvent, autoAccent } from '../core.js'
import { ref, reactive, watch, computed, nextTick } from '../vue.js'
import { save, draw } from '../editor.js'

function selectedRussianWord(input) {
  const { value, selectionStart: start, selectionEnd: end } = input
  if (start === end) return ''
  const part = value.slice(start, end)
  const match = part.match(/^[^\p{L}\p{N}\p{M}]*([а-яё\u0301\u0341]+)[^\p{L}\p{N}\p{M}]*$/iu)
  if (!match || !/[а-яё]/i.test(match[1])) return ''
  const left = start + part.indexOf(match[1]),
    right = left + match[1].length
  if (/[\p{L}\p{N}]/u.test((value[left - 1] || '') + (value[right] || ''))) return ''
  return match[1].replace(/\u0341/g, '\u0301')
}

const fold = (s) => s.toLowerCase().replace(/\u0301/g, '')
export default {
  name: 'LexiconPanel',
  template: /* html */ `
    <div
      id="wordMenu"
      ref="menu"
      :hidden="!target"
      :style="position"
      @keydown="keydown"
      role="group"
      aria-labelledby="selectedWord"
    >
      <strong id="selectedWord">«{{target?.word}}»</strong>
      <button @click="useWord('book','stress')">Ударение · Эта книга</button>
      <button @click="useWord('book','pronunciation')">Произношение · Эта книга</button>
      <button @click="useWord('global','stress')">Ударение · Все книги</button>
      <button @click="useWord('global','pronunciation')">Произношение · Все книги</button>
    </div>
    <aside id="lex" :hidden="!model.lexOpen">
      <div class="line">
        <h2>Словари</h2>
        <button id="lexClose" @click="model.lexOpen=false" aria-label="Скрыть словарь">×</button>
      </div>
      <form id="lexForm" @submit.prevent="submit" :inert="model.busy">
        <label>
          Область действия
          <select id="lexScope" v-model="form.scope" @change="switchSection(form.section)">
            <option value="book">Эта книга</option>
            <option value="global">Все книги</option>
          </select>
        </label>
        <p id="lexBook">{{form.scope==='book'?model.state?.book:'Общий словарь'}} · {{words.length}}</p>
        <div id="sections">
          <button
            type="button"
            id="stress"
            :aria-pressed="form.section==='stress'"
            @click="switchSection('stress')"
          >
            Ударения
          </button>
          <button
            type="button"
            id="pronunciation"
            :aria-pressed="form.section==='pronunciation'"
            @click="switchSection('pronunciation')"
          >
            Произношение
          </button>
        </div>
        <label id="sourceLabel" :hidden="!pronunciation">
          Слово в тексте
          <input
            id="lexSource"
            v-model="form.source"
            :required="pronunciation"
            maxlength="100"
            placeholder="солнце"
            autocomplete="off"
          />
        </label>
        <label id="wordLabel" for="lexWord">
          {{pronunciation?'Как произносить':'Слово с ударением'}}
        </label>
        <input
          id="lexWord"
          ref="input"
          :value="form.word"
          @input="form.word=autoAccent($event.target)"
          autocomplete="off"
          spellcheck="false"
          maxlength="100"
          :placeholder="pronunciation?'со́нце':'Кэ́мбридж'"
          required
        />
        <div id="stressChoices" aria-label="Выберите ударную гласную">
          <button
            v-for="word in choices"
            :key="word"
            type="button"
            :aria-pressed="form.word===word"
            @click="chooseStress(word)"
          >
            {{word}}
          </button>
        </div>
        <small>Наберите кавычку после гласной: э&quot; → э́</small>
        <p class="line">
          <button class="primary" id="lexSubmit">{{form.old?'Сохранить':'Добавить'}}</button>
          <button type="button" id="lexCancel" :hidden="!form.key" @click="editWord()">Отмена</button>
        </p>
      </form>
      <p id="lexError" role="status">{{form.error}}</p>
      <label>
        Поиск по словарю
        <input id="lexSearch" v-model="form.search" type="search" placeholder="Найти слово" />
      </label>
      <div id="entries">
        <div v-for="entry in entries" :key="entry.key" class="line">
          <button @click="editWord(entry)">
            {{entry.label}}
            <small v-if="entry.hint">{{entry.hint}}</small>
          </button>
          <button @click="removeWord(entry)" :aria-label="'Удалить '+entry.key">×</button>
        </div>
        <template v-if="!entries.length">
          {{form.search?'Ничего не найдено':'Словарь пока пуст'}}
        </template>
      </div>
      <p class="muted">
        Нажмите на слово для правки. Правила книги важнее общих. В одном словаре произношение важнее
        ударения. Для каждой формы слова нужна отдельная запись.
      </p>
    </aside>
  `,
  setup(_, { expose }) {
    const form = reactive({
      scope: 'book',
      section: 'stress',
      source: '',
      word: '',
      old: '',
      key: '',
      error: '',
      search: '',
    })
    const input = ref(null),
      menu = ref(null),
      target = ref(null),
      position = reactive({ left: '0px', top: '0px' })
    const pronunciation = computed(() => form.section === 'pronunciation')
    const choices = computed(() => {
      const base = form.word.replace(/[\u0301\u0341]/g, '')
      if (pronunciation.value || !/^[а-яё]+$/i.test(base)) return []
      return Array.from(
        base.matchAll(/[аеёиоуыэюя]/gi),
        (m) => base.slice(0, m.index + 1) + '\u0301' + base.slice(m.index + 1),
      )
    })
    const dictionary = computed(() => model.state?.lexicons[form.scope])
    const words = computed(() =>
      Object.entries(dictionary.value?.[form.section] || {}).sort(([a], [b]) =>
        a.localeCompare(b, 'ru'),
      ),
    )
    const entries = computed(() => {
      const search = fold(form.search)
      const local = model.state?.lexicons.book
      return words.value
        .filter(([key, word]) => key.includes(search) || fold(word).includes(search))
        .map(([key, word]) => {
          const label = pronunciation.value ? key + ' → ' + word : word
          let hint = ''
          if (form.scope === 'global' && (local.stress[key] || local.pronunciation[key]))
            hint = 'В книге действует своё правило'
          else if (!pronunciation.value && dictionary.value.pronunciation[key])
            hint = 'Применяется произношение'
          return { key, word, label, hint }
        })
    })
    try {
      model.lexOpen = localStorage.getItem('audiogen.lex') === '1'
    } catch {}
    watch(
      () => model.lexOpen,
      (show) => {
        try {
          localStorage.setItem('audiogen.lex', show ? '1' : '0')
        } catch {}
      },
    )
    function editWord({ word = '', key = '' } = {}) {
      Object.assign(form, { word, key, old: word, source: pronunciation.value ? key : '', error: '' })
      if (word) nextTick(() => input.value.focus())
    }
    function switchSection(section) {
      form.section = section
      form.search = ''
      editWord()
    }
    watch(
      () => model.state?.book,
      () => switchSection(form.section),
    )
    watch(
      () => model.state,
      () => {
        target.value = null
      },
    )
    function chooseStress(word) {
      form.word = word
      input.value.focus()
    }
    async function showMenu(e) {
      target.value = null
      if (model.busy || e.shiftKey || e.target.tagName !== 'TEXTAREA') return
      const word = selectedRussianWord(e.target)
      if (!word) return
      e.preventDefault()
      target.value = { word, input: e.target }
      const rect = e.target.getBoundingClientRect()
      await nextTick()
      if (!target.value) return
      position.left =
        Math.max(0, Math.min(e.clientX || rect.left, innerWidth - menu.value.offsetWidth - 6)) + 'px'
      position.top =
        Math.max(0, Math.min(e.clientY || rect.top, innerHeight - menu.value.offsetHeight - 6)) + 'px'
      menu.value.querySelector('button').focus({ preventScroll: true })
    }
    expose({ showMenu })
    async function useWord(scope, section) {
      if (!target.value || model.busy) return
      const word = target.value.word,
        key = fold(word)
      target.value = null
      model.lexOpen = true
      form.scope = scope
      switchSection(section)
      const existing = dictionary.value[section][key]
      editWord({ word: existing || '', key })
      if (!existing) {
        form.word = word
        if (pronunciation.value) form.source = word.replace(/\u0301/g, '')
      }
      await nextTick()
      input.value.focus()
      if (pronunciation.value) input.value.select()
    }
    function dismiss() {
      target.value = null
    }
    useEvent(window, 'resize', dismiss)
    useEvent(window, 'scroll', dismiss)
    useEvent(document, 'pointerdown', (e) => {
      if (!menu.value.contains(e.target)) dismiss()
    })
    function keydown(e) {
      if (!target.value) return
      if (e.key === 'Escape') target.value.input.focus({ preventScroll: true })
      if (['Escape', 'Tab'].includes(e.key)) dismiss()
      if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
        e.preventDefault()
        const buttons = Array.from(menu.value.querySelectorAll('button'))
        buttons[
          (buttons.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1) + buttons.length) %
            buttons.length
        ].focus()
      }
    }
    function removeWord({ word, key }) {
      if (confirm('Удалить «' + key + '» из словаря?')) changeWord(word, '', key)
    }
    function submit() {
      if (form.word.trim()) changeWord(form.old, form.word.trim(), form.key)
    }
    function changeWord(old, word, oldKey) {
      if (!model.state || model.busy) return
      const changes = {
        scope: form.scope,
        section: form.section,
        source: form.source.trim(),
        oldKey,
        old,
        word,
      }
      task('Сохранение словаря…', async () => {
        try {
          await save()
          const next = await api('accent', {
            id: model.state.id,
            version: model.state.version,
            ...changes,
          })
          editWord()
          form.search = ''
          draw(next)
          return 'Словарь сохранён'
        } catch (e) {
          form.error = e.message
          throw e
        }
      })
    }

    return {
      model,
      form,
      menu,
      input,
      target,
      position,
      choices,
      pronunciation,
      entries,
      words,
      editWord,
      switchSection,
      chooseStress,
      autoAccent,
      useWord,
      keydown,
      removeWord,
      submit,
    }
  },
}
