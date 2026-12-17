import { api, book, chapter, model } from './core.js'

export async function loadBook() {
  const names = await api('chapters', { book: book.value })
  if (!names.length) throw Error('Книга без текста')
  model.titles = names
  chapter.value = 1
}
