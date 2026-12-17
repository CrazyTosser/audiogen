import { $, model, api, task } from './core.js'

export function initLexicon({ draw, save }) {
  function toggleLex(show) {
    $('lex').hidden = !show
    document.body.classList.toggle('lexOpen', show)
    $('lexToggle').setAttribute('aria-expanded', String(show))
    try {
      localStorage.setItem('audiogen.lex', show ? '1' : '0')
    } catch {}
  }
  $('lexClose').onclick = () => toggleLex(false)
  $('lexToggle').onclick = () => toggleLex($('lex').hidden)
  try {
    toggleLex(localStorage.getItem('audiogen.lex') === '1')
  } catch {}
  function autoAccent(input) {
    const value = input.value
    const converted = value.replace(/([аеёиоуыэюя])"/gi, '$1\u0301')
    if (converted !== value) {
      const start = input.selectionStart,
        end = input.selectionEnd
      input.value = converted
      input.setSelectionRange(start, end)
    }
  }
  function stressChoices() {
    const input = $('lexWord')
    model.stressChoices = []
    model.lexWord = input.value
    const base = input.value.replace(/[\u0301\u0341]/g, '')
    if (section !== 'stress' || !/^[а-яё]+$/i.test(base)) return
    for (const m of base.matchAll(/[аеёиоуыэюя]/gi)) {
      const end = m.index + 1,
        word = base.slice(0, end) + '\u0301' + base.slice(end)
      model.stressChoices.push(word)
    }
  }
  function chooseStress(word) {
    $('lexWord').value = word
    stressChoices()
    $('lexWord').focus()
  }
  $('lexWord').oninput = (e) => {
    autoAccent(e.target)
    stressChoices()
  }
  let editingWord = '',
    editingKey = '',
    section = 'stress'
  function editWord(word = '', key = '') {
    editingWord = word
    editingKey = key
    const pronunciation = section === 'pronunciation'
    $('sourceLabel').hidden = !pronunciation
    $('lexSource').required = pronunciation
    $('lexSource').value = pronunciation ? key : ''
    $('wordLabel').textContent = pronunciation ? 'Как произносить' : 'Слово с ударением'
    $('lexWord').placeholder = pronunciation ? 'со́нце' : 'Кэ́мбридж'
    $('lexWord').value = word
    stressChoices()
    $('lexSubmit').textContent = word ? 'Сохранить' : 'Добавить'
    $('lexCancel').hidden = !word
    $('lexError').textContent = ''
    if (word) $('lexWord').focus()
  }
  function switchSection(next) {
    section = next
    for (const name of ['stress', 'pronunciation'])
      $(name).setAttribute('aria-pressed', String(name === next))
    $('lexSearch').value = ''
    editWord()
    renderLex()
  }
  $('lexScope').onchange = () => switchSection(section)
  for (const name of ['stress', 'pronunciation']) $(name).onclick = () => switchSection(name)
  const wordMenu = $('wordMenu')
  let wordTarget = null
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
  function closeWordMenu() {
    wordMenu.hidden = true
    wordTarget = null
  }
  $('list').addEventListener('contextmenu', (e) => {
    closeWordMenu()
    if (model.busy || e.shiftKey || e.target.tagName !== 'TEXTAREA') return
    const word = selectedRussianWord(e.target)
    if (!word) return
    e.preventDefault()
    wordTarget = { word, input: e.target, id: model.state.id }
    $('selectedWord').textContent = '«' + word + '»'
    wordMenu.hidden = false
    const rect = e.target.getBoundingClientRect()
    const x = e.clientX || rect.left,
      y = e.clientY || rect.top
    wordMenu.style.left = Math.max(0, Math.min(x, innerWidth - wordMenu.offsetWidth - 6)) + 'px'
    wordMenu.style.top = Math.max(0, Math.min(y, innerHeight - wordMenu.offsetHeight - 6)) + 'px'
    wordMenu.querySelector('button').focus({ preventScroll: true })
  })
  wordMenu.onclick = (e) => {
    const button = e.target.closest('button')
    if (!button || !wordTarget) return
    const { word, id } = wordTarget
    closeWordMenu()
    if (model.state.id !== id || model.busy) return
    const { scope, kind } = button.dataset
    const source = word.replace(/\u0301/g, ''),
      key = source.toLowerCase()
    const existing = model.state.lexicons[scope][kind][key]
    toggleLex(true)
    $('lexScope').value = scope
    switchSection(kind)
    editWord(existing || '', key)
    if (!existing) {
      $('lexSource').value = kind === 'pronunciation' ? source : ''
      $('lexWord').value = word
      $('lexCancel').hidden = false
      stressChoices()
    }
    $('lexWord').focus()
    if (kind === 'pronunciation') $('lexWord').select()
  }
  document.addEventListener('pointerdown', (e) => {
    if (!wordMenu.contains(e.target)) closeWordMenu()
  })
  document.addEventListener('keydown', (e) => {
    if (wordMenu.hidden) return
    if (e.key === 'Escape') {
      wordTarget.input.focus({ preventScroll: true })
      closeWordMenu()
    }
    if (e.key === 'Tab') closeWordMenu()
    if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
      e.preventDefault()
      const items = Array.from(wordMenu.querySelectorAll('button'))
      items[
        (items.indexOf(document.activeElement) + (e.key === 'ArrowDown' ? 1 : -1) + items.length) %
          items.length
      ].focus()
    }
  })
  window.addEventListener('resize', closeWordMenu)
  window.addEventListener('scroll', closeWordMenu)
  function renderLex() {
    if (!model.state) return
    const fold = (s) => s.toLowerCase().replace(/\u0301/g, '')
    const search = fold($('lexSearch').value),
      scope = $('lexScope').value
    const dict = model.state.lexicons[scope],
      local = model.state.lexicons.book
    const entries = Object.entries(dict[section]).sort(([a], [b]) => a.localeCompare(b, 'ru'))
    $('lexBook').textContent =
      (scope === 'book' ? model.state.book : 'Общий словарь') + ' · ' + entries.length
    model.searching = !!search
    model.entries = []
    for (const [key, word] of entries) {
      if (!key.includes(search) && !fold(word).includes(search)) continue
      const label = section === 'stress' ? word : key + ' → ' + word
      let hint = ''
      if (scope === 'global' && (local.stress[key] || local.pronunciation[key]))
        hint = 'В книге действует своё правило'
      else if (section === 'stress' && dict.pronunciation[key]) hint = 'Применяется произношение'
      model.entries.push({ key, word, label, hint })
    }
  }
  function removeWord({ word, key }) {
    if (confirm('Удалить «' + key + '» из словаря?')) changeWord(word, '', key)
  }
  function changeWord(old, word, oldKey) {
    if (!model.state || model.busy) return
    const changes = {
      scope: $('lexScope').value,
      section,
      source: $('lexSource').value.trim(),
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
        $('lexSearch').value = ''
        draw(next)
        return 'Словарь сохранён'
      } catch (e) {
        $('lexError').textContent = e.message
        throw e
      }
    })
  }
  $('lexForm').onsubmit = (e) => {
    e.preventDefault()
    const word = $('lexWord').value.trim()
    if (word) changeWord(editingWord, word, editingKey)
  }
  $('lexCancel').onclick = () => editWord()
  $('lexSearch').oninput = renderLex
  return { autoAccent, editWord, closeWordMenu, renderLex, chooseStress, removeWord }
}
