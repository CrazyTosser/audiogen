import { model, api, status } from './core.js'
import { computed } from './vue.js'

export async function cancelJob(id, index) {
  const batch = model.batches?.[id]
  if (!batch) return status('Задание уже завершено или нет связи с очередью', true)
  if (
    index !== undefined &&
    batch.groups?.some((g) => g.includes(index)) &&
    !confirm('Отменить общий дубль выбранных фрагментов?')
  )
    return
  if (
    index === undefined &&
    !confirm(
      'Отменить озвучку главы ' +
        batch.chapter +
        ' · ' +
        batch.book +
        ' (' +
        batch.voice +
        ')? Готовые фрагменты сохранятся.',
    )
  )
    return
  try {
    await api('cancel', { id, version: batch.version, index })
    status(
      index === undefined ? 'Запрошена отмена главы' : 'Фрагмент № ' + (index + 1) + ' снят с озвучки',
    )
  } catch (e) {
    status(e.message, true)
  }
}

export const items = computed(() => {
  const result = []
  for (const [id, batch] of Object.entries(model.batches || {})) {
    for (const [index, job] of Object.entries(batch.jobs)) {
      if (job === 'running' || job === 'queued') result.push({ id, batch, index, job })
    }
  }
  return result.sort((a, b) => Number(b.job === 'running') - Number(a.job === 'running'))
})
export const summary = computed(() => {
  if (!model.batches) return model.disconnected ? 'Восстанавливаем соединение…' : 'Подключение…'
  const running = items.value.filter((item) => item.job === 'running').length
  if (items.value.length)
    return 'Озвучивается ' + running + ' · Ожидают ' + (items.value.length - running)
  if (Object.values(model.batches).some((b) => b.cancelled)) return 'Завершение отмены…'
  return Object.keys(model.batches).length ? 'Сборка главы…' : 'Очередь пуста'
})
