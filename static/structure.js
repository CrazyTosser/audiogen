import { computed, nextTick, reactive } from './vue.js'
import { confirmedChange, model, task } from './core.js'
import { draw, focusRow, save, showAll, stopListening } from './editor.js'

export const structureBlocked = computed(() => {
  const s = model.state
  if (!s || model.busy) return 'Дождитесь завершения операции.'
  return s.active || s.assembly || model.batches?.[s.id]
    ? 'Правка структуры и отмена недоступны, пока глава в очереди, озвучивается или собирается.'
    : ''
})

export const insertion = reactive({ index: 0, text: '', side: 'before', id: '', version: 0 })
export async function insertAt(index, side) {
  if (structureBlocked.value) return
  Object.assign(insertion, { index, side, text: '', id: model.state.id, version: model.state.version })
  await nextTick()
  document.getElementById('insertDialog').showModal()
  document.getElementById('insertText').focus()
}

export async function applyStructure(command) {
  if (structureBlocked.value) return
  const action = ['undo', 'redo'].includes(command.kind) ? command.kind : 'structure'
  const indices = command.indices || []
  if (command.kind === 'delete') {
    const recordings = indices.reduce((total, i) => {
      const row = model.state.rows[i]
      return total + Number(!!row.audio) + (row.takes?.length || 0)
    }, 0)
    if (!confirm('Удалить фрагменты? Строк — ' + indices.length + ', записей с дублями — ' + recordings + '.')) return
  }
  let destination
  await task('Изменение структуры главы…', async () => {
    if (command.kind === 'insert' &&
        (insertion.id !== model.state.id || insertion.version !== model.state.version))
      throw Error('Глава изменена. Повторите вставку после обновления.')
    stopListening()
    await save()
    const { id, version } = model.state
    const result = await confirmedChange(action, { id, version, command: action === 'structure' ? command : undefined })
    const offset = command.kind === 'duplicate' || command.side === 'after' || command.kind === 'split' ? 1 : 0
    destination = Math.min(result.rows.length - 1, (indices[0] ?? Math.max(0, model.currentRow)) + offset)
    showAll()
    draw(result)
    return result.historyNotice || 'Структура главы сохранена'
  })
  if (destination !== undefined) await focusRow(destination)
}
