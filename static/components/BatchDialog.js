import { model, api, task, titles, book, chapter, voice } from '../core.js'
import { save, openChapter } from '../editor.js'
import { nextTick, ref } from '../vue.js'

export default {
  name: 'BatchDialog',
  template: /* html */ `
    <dialog id="batchDialog" ref="dialog" aria-labelledby="batchTitle">
      <h2 id="batchTitle">Озвучить главы</h2>
      <strong id="batchInfo">{{model.book}} · {{model.voice}}</strong>
      <p>
        Будут использованы правки для выбранного голоса. Готовые записи и главы в очереди пропускаются.
      </p>
      <div class="line">
        <button id="allChapters" @click="selected=titles.map((_,i)=>i+1)">Выбрать все</button>
        <button id="noChapters" @click="selected=[]">Снять выбор</button>
        <small id="batchCount">Выбрано {{selected.length}} из {{titles.length}}</small>
      </div>
      <div id="chapterChoices">
        <label v-for="(title,i) in titles" :key="i">
          <input type="checkbox" v-model="selected" :value="i+1" />
          {{title}}
        </label>
      </div>
      <div class="line">
        <button id="closeBatch" @click="dialog.close()" class="push">Отмена</button>
        <button id="wholeBook" @click="submitChapters('all')">Всю книгу</button>
        <button
          id="selectedChapters"
          @click="submitChapters([...selected].sort((a,b)=>a-b))"
          :disabled="!selected.length"
          class="primary"
        >
          Озвучить выбранные
        </button>
      </div>
    </dialog>
  `,
  emits: ['report'],
  setup(_, { emit, expose }) {
    const dialog = ref(null),
      selected = ref([])
    async function show() {
      selected.value = [chapter.value]
      await nextTick()
      dialog.value.showModal()
      dialog.value.querySelector(':checked')?.scrollIntoView({ block: 'nearest' })
    }
    expose({ show })
    function submitChapters(chapters) {
      dialog.value.close()
      task('Подготовка глав к озвучке…', async () => {
        await save()
        const result = await api('enqueue-book', {
          book: book.value,
          voice: voice.value,
          chapters,
          engine: model.engine, profile: model.profile,
          continuous: model.continuous,
        })
        const failed = Object.entries(result.failed).map(([n, why]) => 'Глава ' + n + ' — ' + why)
        emit(
          'report',
          [
            book.value,
            voice.value,
            'Добавлено глав ' + result.queued.length,
            'Уже готовы ' + result.ready.length,
            'Уже в работе ' + result.active.length,
            ...failed,
          ].join(' · '),
        )
        if (result.queued.includes(+chapter.value) || result.active.includes(+chapter.value))
          await openChapter()
        return failed.length ? 'Не все главы добавлены. См. отчёт.' : 'Очередь обновлена'
      })
    }
    return { dialog, selected, titles, model, submitChapters }
  },
}
