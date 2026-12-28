import { api, model } from './core.js'
import { draw, stopListening } from './editor.js'

export async function chapterList(book, voice, preferred) {
  const { titles, disabled } = await api('chapters', { book, voice })
  const disabledChapters = new Set(disabled)
  const chapter =
    Number.isInteger(preferred) && preferred > 0 && preferred <= titles.length && !disabledChapters.has(preferred)
      ? preferred
      : titles.findIndex((_, i) => !disabledChapters.has(i + 1)) + 1
  return { book, voice, titles, disabledChapters, chapter }
}

export async function loadBook(selection) {
  const { book, chapter, voice } = selection
  const next = chapter && await api('open', { book, chapter, voice })
  Object.assign(model, selection)
  if (next) {
    draw(next)
    return
  }
  stopListening()
  const heading = 'В книге нет текста для озвучки'
  Object.assign(model, { heading, state: null, drafts: [], selection: null })
  return heading
}

export async function refreshAfterNormalization() {
  const { book, voice, chapter, state } = model
  const selection = await chapterList(book, voice, chapter)
  model.titles = selection.titles
  model.disabledChapters = selection.disabledChapters
  if (state) draw(await api('open', { book, voice, chapter }))
}
