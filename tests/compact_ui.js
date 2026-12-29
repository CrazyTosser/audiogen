// Изолированная библиотека и один браузер без настоящей очереди.
window.WebSocket = class {}
const byId = id => document.getElementById(id)
const rows = () => [...document.querySelectorAll('article.fragment-row')]
const field = i => rows()[i].querySelector('textarea')
const finish = text => fetch('/test-done?' + encodeURIComponent(text))
function check(value, message) {
  if (!value) throw Error(message)
}
async function waitFor(test, label) {
  for (let i = 0; i < 250; i++) {
    if (test()) return
    await new Promise(resolve => setTimeout(resolve, 20))
  }
  throw Error(label + ' — ' + (byId('projectError')?.textContent || byId('msg')?.textContent))
}
function type(field, value) {
  field.focus()
  field.value = value
  field.dispatchEvent(new Event('input', { bubbles: true }))
}
async function fragmentEditing() {
  const row = rows()[0]
  const editor = field(0)
  const menu = row.querySelector('.action-menu')
  const toggle = menu.querySelector('summary')
  const escape = target => target.dispatchEvent(new KeyboardEvent('keydown', {
    bubbles: true, cancelable: true, key: 'Escape',
  }))
  toggle.click()
  await waitFor(() => menu.open, 'Открытие меню фрагмента')
  document.body.click()
  await waitFor(() => !menu.open, 'Закрытие меню по внешнему клику')
  toggle.focus()
  toggle.click()
  await waitFor(() => menu.open, 'Повторное открытие меню')
  escape(toggle)
  await waitFor(() => !menu.open, 'Закрытие меню по Escape')

  const tools = () => row.querySelector('.edit-tools')
  type(editor, 'Утро. Ветер.')
  editor.setSelectionRange(1, 1)
  await Vue.nextTick()
  const height = row.offsetHeight
  check(!tools(), 'Панель не появляется во время ввода')
  await waitFor(tools, 'Панель у курсора')
  const rect = tools().getBoundingClientRect()
  check(rect.width > 0 && rect.left >= 0 && rect.right <= innerWidth && row.offsetHeight === height,
    'Панель в пределах окна без сдвига карточки')
  tools().querySelector('.accent').click()
  await Vue.nextTick()
  check(editor.value === 'У\u0301тро. Ветер.' && editor.selectionStart === 2, 'Ударение у курсора')
  editor.setSelectionRange(0, 5)
  await waitFor(() => tools()?.querySelector('.word'), 'Команды над выделением')
  escape(editor)
  await Vue.nextTick()
  check(!tools() && editor.selectionEnd === 5, 'Escape скрывает панель и сохраняет выделение')
}
async function compact() {
  await waitFor(() => rows().length === 2, 'Открытие книги')
  const { model, api } = await import('/static/core.js')
  const tick = Vue.nextTick
  check(byId('undo')?.disabled && byId('redo')?.disabled, 'Глубина истории при открытии')
  const split = () => {
    field(0).setSelectionRange(5, 5)
    field(0).dispatchEvent(new KeyboardEvent('keydown', {
      bubbles: true, cancelable: true, ctrlKey: true, shiftKey: true, key: 'Enter',
    }))
  }
  await fragmentEditing()
  type(field(0), 'Утро. Ветер.')
  split()
  await waitFor(() => rows().length === 3 && !model.busy, 'Разделение')
  check(field(0).value === 'Утро.' && field(1).value === 'Ветер.', 'Курсор и черновик')
  byId('undo').click()
  await waitFor(() => rows().length === 2 && !model.busy, 'Отмена')
  check(field(0).value === 'Утро. Ветер.', 'Отмена сохраняет введённый текст')
  byId('redo').click()
  await waitFor(() => rows().length === 3 && !model.busy, 'Повтор')
  const version = model.state.version
  rows()[0].querySelector('.insert-after').click()
  await tick()
  check(byId('insertConfirm').disabled, 'Пустая вставка')
  byId('insertText').dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'Escape' }))
  await tick()
  check(!byId('insertDialog').open && model.state.version === version, 'Отмена вставки')
  for (const i of [0, 2]) rows()[i].querySelector('.pick').click()
  await tick()
  window.confirm = () => false
  byId('deleteChosen').click()
  await tick()
  check(!model.busy && model.state.version === version, 'Отмена удаления')
  window.confirm = () => true
  byId('deleteChosen').click()
  await waitFor(() => rows().length === 1 && !model.busy, 'Групповое удаление')
  check(field(0).value === 'Ветер.', 'Удалены только отмеченные')
  byId('undo').click()
  await waitFor(() => rows().length === 3 && !model.busy, 'Отмена группы')
  const original = window.fetch
  let download, fail = true, removes = 0
  window.fetch = async (url, opts) => {
    if (url === '/project-remove') removes++
    if (String(url).startsWith('/project-download/')) {
      if (fail) return new Response('', { status: 500 })
      const response = await original(url, opts)
      download = await response.clone().blob()
      return response
    }
    return original(url, opts)
  }
  byId('removeProject').click()
  await waitFor(() => byId('prepareArchive') && !byId('prepareArchive').disabled, 'Обзор проекта')
  check(byId('keepArchive').checked && !byId('removeFb2').checked, 'Безопасные параметры')
  byId('prepareArchive').click()
  await waitFor(() => byId('projectError')?.textContent, 'Ошибка скачивания')
  check(removes === 0 && byId('confirmRemoval').disabled, 'Запрет удаления после ошибки')
  fail = false
  byId('prepareArchive').click()
  await waitFor(() => byId('archiveSaved'), 'Выгрузка проекта')
  check(download?.size && byId('confirmRemoval').disabled, 'Требуется подтверждение скачивания')
  byId('archiveSaved').click()
  await tick()
  byId('confirmRemoval').click()
  await waitFor(() => !model.book && !model.busy && !byId('projectDialog').open, 'Удаление')
  check(removes === 1 && !rows().length, 'Пустая библиотека')
  const files = new DataTransfer()
  files.items.add(new File([download], 'demo.zip', { type: 'application/zip' }))
  byId('projectFile').files = files.files
  byId('projectFile').dispatchEvent(new Event('change'))
  await waitFor(() => rows().length === 3 && !model.busy && !byId('projectDialog').open, 'Импорт')
  check(field(1).value === 'Ветер.' && !model.state.undoDepth, 'Структура без истории')
  await api('checkpoint', { id: model.state.id, version: model.state.version })
  type(field(0), 'Правка в устаревшей вкладке')
  split()
  await waitFor(() => !model.busy && model.error, 'Конфликт версий')
  check(model.dirty && field(0).value === 'Правка в устаревшей вкладке', 'Черновик сохранён')
  byId('exportProject').click()
  await waitFor(() => byId('projectError')?.textContent && !model.busy, 'Ошибка сохранения перед экспортом')
  check(!byId('prepareArchive'), 'После ошибки сохранения выгрузка недоступна')
  window.fetch = original
  finish('Studio UI passed')
}
compact().catch(error => finish(String(error)))
