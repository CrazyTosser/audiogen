import { api, model, status } from '../core.js'
import { save } from '../editor.js'
import { exportProject, importProject, refreshProjects } from '../transfer.js'
import { reactive, ref } from '../vue.js'

const headings = { remove: 'Удалить книгу', export: 'Выгрузить проект', import: 'Импорт проекта' }

export default {
  name: 'ProjectDialog',
  emits: ['changed'],
  template: /* html */ `
    <input id="projectFile" type="file" accept=".zip" ref="picker" hidden @change="pick" />
    <dialog id="projectDialog" ref="dialog" aria-labelledby="projectTitle" @cancel="cancel">
      <h2 id="projectTitle">{{headings[form.mode]}}</h2>
      <strong>{{form.book}}</strong>
      <p v-if="form.pending" role="status">{{form.pending}}</p>
      <fieldset :disabled="!!form.pending">
        <template v-if="form.mode==='import'">
          <template v-if="form.conflict">
            <p>Книга «{{form.conflict}}» уже есть в библиотеке. Укажите другое имя или отмените импорт.</p>
            <label>Новое имя файла с расширением .fb2
              <input v-model.trim="form.name" id="projectName" />
            </label>
            <button class="primary" :disabled="!form.name || form.name===form.conflict"
                    @click="upload">Импортировать под новым именем</button>
          </template>
        </template>
        <template v-else-if="(form.mode==='export' && form.ready) || form.preview">
          <template v-if="form.preview">
            <p>Будут удалены все версии книги по голосам, ручные правки, словари книги,
              записи, дубли, сборки, копии, кеш и история. Общие словари и голоса сохранятся.</p>
            <p>Версий глав — {{form.preview.chapters}} · Голосов — {{form.preview.voices}}
              · Файлов WAV — {{form.preview.recordings}}</p>
            <label><input id="keepArchive" type="checkbox" v-model="form.keep"
                          @change="form.saved=false" /> Выгрузить проект перед удалением</label>
            <label><input id="removeFb2" type="checkbox" v-model="form.deleteFb2"
                          :disabled="form.preview.demo" /> Удалить исходный файл FB2</label>
            <small v-if="form.preview.demo">Демонстрационная книга останется на диске.</small>
          </template>
          <template v-if="form.keep">
            <p>В ZIP войдут исходная книга, подготовка всех голосов, настройки, словари и образцы
              личных голосов. Рабочие записи, дубли, история и копии в архив не входят.</p>
            <button id="prepareArchive" class="primary" @click="download">
              {{form.receipt ? 'Скачать ещё раз' : 'Подготовить и скачать ZIP'}}
            </button>
            <p v-if="form.receipt">Проверьте, что файл появился в загрузках браузера.</p>
            <label v-if="form.receipt && form.preview">
              <input id="archiveSaved" type="checkbox" v-model="form.saved" /> Архив сохранён
            </label>
          </template>
          <p v-else role="alert">Подготовку этой книги невозможно будет восстановить без архива.</p>
          <button v-if="form.preview" class="cancel" id="confirmRemoval"
                  :disabled="form.keep && !(form.receipt && form.saved)" @click="remove">Удалить книгу</button>
        </template>
      </fieldset>
      <p v-if="form.error" id="projectError" role="alert">{{form.error}}</p>
      <button :disabled="!!form.pending" @click="dialog.close()">
        {{form.mode==='export' && form.receipt ? 'Закрыть' : 'Отмена'}}
      </button>
    </dialog>
  `,
  setup(_, { expose, emit }) {
    const dialog = ref(null), picker = ref(null)
    const form = reactive({})
    let file
    async function run(label, action) {
      if (form.pending || model.busy) return
      form.pending = label
      form.error = ''
      model.busy = true
      try {
        await action()
      } catch (error) {
        form.error = error.message
      } finally {
        model.busy = false
        form.pending = ''
      }
    }
    async function show(mode) {
      if (mode === 'import') return picker.value.click()
      if (model.dirty && !confirm('Сохранить текущие правки перед операцией с проектом?')) return
      Object.assign(form, { mode, book: mode === 'upload' ? file.name : model.book,
        ready: false, preview: null, receipt: null, saved: false, keep: true, deleteFb2: false,
        conflict: '', name: '', error: '', pending: '' })
      if (mode === 'upload') form.mode = 'import'
      dialog.value.showModal()
      await run('Подготовка проекта…', async () => {
        await save()
        form.ready = true
        if (mode === 'remove') form.preview = await api('project-preview', { book: form.book })
        if (mode === 'upload') await acceptImport()
      })
    }
    function pick(event) {
      file = event.target.files[0]
      event.target.value = ''
      if (file) show('upload')
    }
    async function finish(message, result = {}) {
      emit('changed')
      dialog.value.close()
      try {
        await refreshProjects(result.name, result.options)
        status(message)
      } catch (error) {
        status(message + '. Не удалось обновить библиотеку. ' + error.message, true)
      }
    }
    async function acceptImport() {
      const result = await importProject(file, form.name)
      if (result.conflict) {
        form.conflict = result.name
        return
      }
      file = null
      await finish('Проект импортирован', result)
    }
    function download() {
      form.saved = false
      form.receipt = null
      run('Подготовка и проверка архива…', async () => {
        form.receipt = await exportProject(form.book, form.preview?.revision)
      })
    }
    function remove() {
      if (form.keep && !(form.saved && form.receipt)) return
      if (!confirm('Удалить книгу «' + form.book + '» со всеми версиями и записями?')) return
      run('Удаление проекта…', async () => {
        await api('project-remove', { book: form.book, revision: form.preview.revision,
          deleteFb2: form.deleteFb2, skipExport: !form.keep, receipt: form.keep ? form.receipt : null,
          confirmed: form.keep && form.saved })
        await finish('Книга удалена')
      })
    }
    expose({ show })
    return { form, headings, picker, dialog, pick, download, remove,
      upload: () => run('Импорт проекта…', acceptImport),
      cancel(event) { if (form.pending) event.preventDefault() },
    }
  },
}
