import { api, model, updateCatalog } from './core.js'
import { showAll, stopListening } from './editor.js'
import { chapterList, loadBook } from './library.js'

export async function exportProject(book, revision) {
  const { voice, chapter, profile, engine, mixedTakes, takeCount, continuous } = model
  const options = { voice, chapter, profile, engine, mixedTakes, takeCount, continuous }
  const archive = await api('project-export', { book, options })
  if (revision && revision !== archive.revision)
    throw Error('Проект изменился. Откройте окно удаления заново.')
  const response = await fetch(archive.url, { cache: 'no-store' })
  if (!response.ok) throw Error('Не удалось скачать архив. Повторите выгрузку.')
  const data = await response.blob()
  const length = Number(response.headers.get('Content-Length'))
  if (!data.size || (length && length !== data.size)) throw Error('Архив скачан не полностью.')
  const link = document.createElement('a')
  link.href = URL.createObjectURL(data)
  link.download = book.replace(/\.fb2$/i, '') + '.project.zip'
  try {
    link.click()
  } finally {
    setTimeout(() => URL.revokeObjectURL(link.href), 60000)
  }
  return archive.receipt
}

export async function importProject(file, name = '') {
  const response = await fetch('/project-import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream', 'X-Book-Name': encodeURIComponent(name) },
    body: file,
  })
  const result = await response.json().catch(() => { throw Error('Не удалось загрузить проект.') })
  if (!response.ok) throw Error(result)
  return result
}

export async function refreshProjects(name, options = {}) {
  const lib = await api('library')
  updateCatalog(lib)
  model.books = lib.books
  const book = name || lib.books[0] || ''
  const voice = [options.voice, model.voice, lib.voices[0]].find(id => lib.voices.includes(id))
  stopListening()
  showAll()
  Object.assign(model, { book, voice, state: null, drafts: [], selection: null, dirty: false,
    heading: '', chapter: 1, titles: [], disabledChapters: new Set(), lexOpen: false, currentRow: -1 })
  try { localStorage.removeItem('audiogen.selection') } catch {}
  if (!book) return
  if (['stable', 'expressive', 'narrator'].includes(options.profile)) model.profile = options.profile
  if (['sdpa-b2', 'faster'].includes(options.engine)) model.engine = options.engine
  if ([2, 3, 4, 5].includes(options.takeCount)) model.takeCount = options.takeCount
  for (const key of ['mixedTakes', 'continuous']) {
    if (typeof options[key] === 'boolean') model[key] = options[key]
  }
  await loadBook(await chapterList(book, voice, options.chapter))
}
