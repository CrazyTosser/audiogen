import { model, api, status, voiceLabel } from './core.js'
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
      (batch.assembly ? 'Отменить сборку главы ' : 'Отменить озвучку главы ') +
        batch.chapter +
        ' · ' +
        batch.book +
        ' (' +
        voiceLabel(batch.voice) +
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
    if (batch.cancelled) continue
    if (batch.assembly) result.push({ id, batch, kind: 'assembly', job: batch.assembly })
    for (const [index, job] of Object.entries(batch.jobs)) {
      if (job === 'running' || job === 'queued')
        result.push({ id, batch, kind: 'speech', index: Number(index), job })
    }
  }
  return result.sort((a, b) =>
    Number(b.kind === 'assembly') - Number(a.kind === 'assembly') ||
    Number(b.job === 'running') - Number(a.job === 'running'),
  )
})
// A batch id identifies one chapter and main voice, even for the same FB2.
export const queueBooks = computed(() => {
  const books = new Map(), chapters = new Map()
  for (const item of items.value) {
    const { id, batch } = item
    if (!books.has(batch.book)) books.set(batch.book, { book: batch.book, chapters: [] })
    if (!chapters.has(id)) {
      const jobs = Object.values(batch.jobs).filter(job => job !== 'cancelled')
      const chapter = {
        id, batch, items: [], total: jobs.length,
        done: jobs.filter(job => job === 'done').length,
        failed: jobs.filter(job => job === 'failed').length,
      }
      chapters.set(id, chapter)
      books.get(batch.book).chapters.push(chapter)
    }
    chapters.get(id).items.push(item)
  }
  return [...books.values()]
})

export const summary = computed(() => {
  if (!model.batches) return model.disconnected ? 'Восстанавливаем соединение…' : 'Подключение…'
  const assemblies = items.value.filter((item) => item.kind === 'assembly').length
  if (items.value.length)
    return 'Сборок ' + assemblies + ' · Фрагментов на озвучку ' + (items.value.length - assemblies)
  if (Object.values(model.batches).some((b) => b.cancelled)) return 'Завершение отмены…'
  return Object.keys(model.batches).length ? 'Завершение обработки…' : 'Очередь пуста'
})
