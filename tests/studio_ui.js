// Simulate queue messages without launching either speech engine.
window.WebSocket = class {
  constructor() {
    window.queueSocket = this
  }
}
function finish(message) {
  document.title = message
  fetch('/test-done?' + encodeURIComponent(message))
}
window.onerror = (message) => finish('Error: ' + message)
window.onunhandledrejection = (e) => finish('Error: ' + e.reason)
const get = (id) => document.getElementById(id)
function check(ok, message) {
  if (!ok) throw Error(message)
}
function idle() {
  return new Promise((resolve) => {
    const observer = new MutationObserver(() => {
      if (get('main')?.getAttribute('aria-busy') === 'false') {
        observer.disconnect()
        resolve()
      }
    })
    observer.observe(document, { subtree: true, attributes: true, attributeFilter: ['aria-busy'] })
  })
}
function checkOptions(select, expected) {
  const values = Array.from(select.options, o => [o.value, o.text])
  check(JSON.stringify(values) === JSON.stringify(expected), 'Voice options: ' + JSON.stringify(values))
}
function choose(select, value) {
  select.value = value
  select.dispatchEvent(new Event('change'))
}
function checkWidth(select) {
  const style = getComputedStyle(select)
  const context = document.createElement('canvas').getContext('2d')
  context.font = style.fontSize + ' ' + style.fontFamily
  const width = context.measureText(select.selectedOptions[0].text).width
  check(width + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + 20 <= select.clientWidth,
    'Clipped voice label: ' + select.selectedOptions[0].text)
}
const showSwitch = () => new Promise((resolve) => {
  const observer = new MutationObserver(() => {
    observer.disconnect()
    resolve()
  })
  observer.observe(get('switchVoice'), { attributes: true, attributeFilter: ['open'] })
})
async function voiceDesigner(model) {
  const { nextTick } = Vue
  const originalFetch = window.fetch
  const originalConfirm = window.confirm
  const { state, drafts, voice, dirty } = model
  const originalText = drafts[0].text
  const snapshot = { voices: model.voices, voiceLabels: model.voiceLabels }
  const created = 'design_1234'
  const reply = data => ({ ok: true, json: async () => JSON.parse(JSON.stringify(data)) })
  const settle = async () => {
    await new Promise(resolve => setTimeout(resolve, 0))
    await nextTick()
  }
  function type(id, text) {
    get(id).value = text
    get(id).dispatchEvent(new Event('input'))
  }
  let draft, saved, cancelled, runs = 0
  window.fetch = async (path, options) => {
    if (path === '/library') return reply({
      ...snapshot,
      voices: [...snapshot.voices, created],
      voiceLabels: { ...snapshot.voiceLabels, [created]: 'Смотритель' },
      voiceKinds: { [created]: 'designed' },
      voiceDesign: { enabled: true, base: true, design: true },
    })
    if (!String(path).startsWith('/voice-design-')) return originalFetch(path, options)
    const data = JSON.parse(options.body)
    if (path === '/voice-design-start') {
      runs++
      const variants = [1, 2, 3].map(i => ({
        ...data, variantId: runs + '-' + i, status: runs === 2 ? 'queued' : i === 3 ? 'error' : 'ready',
        url: '/test-player.wav', error: i === 3 ? 'Не удалось создать вариант' : '',
      }))
      draft = { draftId: 'draft', runId: runs, variants, previous: runs === 2 ? draft.variants.slice(0, 2) : [] }
    }
    if (path === '/voice-design-preview')
      draft.preview = { ...data, previewId: 'preview', status: 'ready', url: '/take1.wav' }
    if (path === '/voice-design-save') {
      saved = data
      return reply({ id: created, name: data.name })
    }
    if (path === '/voice-design-cancel') cancelled = data.draftId
    return reply(draft)
  }
  try {
    const book = model.book
    model.book = ''
    model.voiceDesign = { enabled: true, base: false, design: false }
    await nextTick()
    get('createVoice').click()
    check(get('voiceDesign').open && get('voiceDesign').querySelectorAll('code').length === 2,
      'Подсказки установки до выбора книги')
    get('cancelVoice').click()
    model.book = book
    model.voiceDesign = { enabled: true, base: true, design: true }
    model.dirty = true
    drafts[0].text = 'Новая правка'
    await nextTick()
    get('createVoice').click()
    await nextTick()
    const dialog = get('voiceDesign')
    check(dialog.open && document.activeElement === get('designDescription'), 'Фокус описания голоса')
    get('generateVoices').click()
    await nextTick()
    check(dialog.querySelector('[role=alert]') && !runs, 'Пустое описание')
    type('designDescription', 'Низкий тёплый голос')
    get('generateVoices').click()
    await settle()
    check(dialog.querySelectorAll('audio').length === 2 && dialog.textContent.includes('Не удалось создать вариант'),
      'Частичная ошибка генерации ' + runs + ' ' + dialog.innerText)
    const [first, second] = dialog.querySelectorAll('audio')
    let paused = false
    Object.defineProperty(first, 'paused', { configurable: true, value: false })
    first.pause = () => { paused = true }
    second.dispatchEvent(new Event('play'))
    check(paused, 'Запуск второго плеера останавливает первый')
    check(!dialog.querySelectorAll('[name=variant]')[1].disabled, 'Готовый вариант доступен')
    dialog.querySelectorAll('[name=variant]')[1].click()
    await nextTick()
    check(get('previewVoice'), 'Доступность проверки выбранного варианта')
    get('previewVoice').click()
    await settle()
    check(draft.preview.variantId === '1-2' && dialog.querySelectorAll('audio').length === 3, 'Проверка второго варианта')
    type('designDescription', 'Новый голос')
    get('generateVoices').click()
    await settle()
    check(dialog.querySelectorAll('audio').length === 2 && dialog.textContent.includes('Низкий тёплый голос'),
      'Старые варианты до получения новых')
    window.confirm = () => false
    dialog.dispatchEvent(new Event('cancel', { cancelable: true }))
    check(dialog.open && !cancelled, 'Подтверждение закрытия')
    window.confirm = () => true
    get('cancelVoice').click()
    await settle()
    check(!dialog.open && cancelled === 'draft', 'Отмена повторной генерации')
    get('createVoice').click()
    await nextTick()
    type('designDescription', 'Тихий голос')
    get('generateVoices').click()
    await settle()
    check(!dialog.querySelectorAll('[name=variant]')[1].disabled, 'Готовый вариант доступен')
    dialog.querySelectorAll('[name=variant]')[1].click()
    await nextTick()
    type('designName', ' ryan ')
    get('saveVoice').click()
    await nextTick()
    check(!saved && dialog.textContent.includes('занято'), 'Повтор имени')
    type('designName', 'Смотритель')
    get('saveVoice').click()
    await settle()
    check(!dialog.open && saved.variantId === '3-2', 'Сохранение выбранного варианта')
    for (const select of [get('voice'), document.querySelector('.speaker')]) {
      const option = select.querySelector('optgroup[label="Мои голоса"] option')
      check(option?.value === created && option.text === 'Смотритель', 'Обновление списка голосов')
    }
    check(model.voice === voice && model.state === state && model.dirty && model.drafts[0].text === 'Новая правка',
      'Сохранность правок и выбранного голоса')
  } finally {
    drafts[0].text = originalText
    model.dirty = dirty
    window.fetch = originalFetch
    window.confirm = originalConfirm
  }
}
async function qwenVoices(model) {
  const { save } = await import('/static/editor.js')
  const labels = ['Ryan (М)', 'Vivian (Ж)', 'Aiden (М)', 'Serena (Ж)', 'Uncle_Fu (М)',
    'Dylan (М)', 'Eric (М)', 'Ono_Anna (Ж)', 'Sohee (Ж)']
  const options = labels.map(label => [label.split(' ')[0], label])
  const chapter = get('voice')
  const speaker = i => document.querySelectorAll('.speaker')[i]
  checkOptions(chapter, options)
  async function switchTo(name) {
    const shown = showSwitch()
    choose(chapter, name)
    await shown
    get('switchVoice').querySelector('[value=existing]').click()
    await idle()
    check(chapter.value === name, 'Chapter voice ' + name)
  }
  if (!sessionStorage.voiceSaved) {
    check(chapter.value === 'Ryan', 'Default chapter voice')
    checkOptions(speaker(1), [['', 'Как в главе · Ryan (М)'], ...options.slice(1)])
    choose(speaker(1), 'Ono_Anna')
    await save()
    await switchTo('Ono_Anna')
    check(JSON.parse(localStorage['audiogen.selection'])[2] === 'Ono_Anna', 'Stored voice ID')
    sessionStorage.voiceSaved = 'yes'
    location.reload()
    return
  }
  check(chapter.value === 'Ono_Anna', 'Restored chapter voice')
  checkWidth(chapter)
  checkWidth(speaker(0))
  checkOptions(speaker(1), [['', 'Как в главе · Ono_Anna (Ж)'], ...options])
  check(speaker(1).value === 'Ono_Anna', 'Explicit chapter voice')
  await switchTo('Uncle_Fu')
  check(speaker(0).selectedOptions[0].text === 'Как в главе · Uncle_Fu (М)', 'Inherited Uncle_Fu label')
  checkWidth(chapter)
  checkWidth(speaker(0))
  await switchTo('Ryan')
  check(model.state.rows[0].text === 'Моя правка', 'Existing project')
  check(speaker(0).value === '' && speaker(1).value === 'Ono_Anna', 'Saved fragment voices')
  check(speaker(1).selectedOptions[0].text === 'Ono_Anna (Ж)', 'Selected fragment label')
  choose(speaker(1), '')
  await save()
  await Vue.nextTick()
  check(!model.state.rows[1].speaker && speaker(1).value === '', 'Reset fragment voice')
  await voiceDesigner(model)
  finish('Studio UI passed')
}
async function renormalization(model) {
  const { fetch: originalFetch, confirm: originalConfirm } = window
  const settle = () => new Promise(resolve => setTimeout(resolve, 10))
  const row = text => ({ text, gap: 0 })
  async function toggleChapter(dialog) {
    const details = dialog.querySelector('details')
    const toggled = new Promise(resolve => details.addEventListener('toggle', resolve, { once: true }))
    details.querySelector('summary').click()
    await toggled
    await Vue.nextTick()
  }
  let started = 0, cancelled, applied
  window.fetch = async (path, options) => {
    if (!String(path).startsWith('/renorm-')) return originalFetch(path, options)
    const data = JSON.parse(options.body)
    const reply = value => ({ ok: true, json: async () => value })
    if (path === '/renorm-start') return reply({ token: String(++started) })
    if (path === '/renorm-cancel') cancelled = data.token
    if (path === '/renorm-status') return reply({
      status: 'ready', done: 2, total: 2, chapters: [
        { chapter: 1, changes: [
          { id: 'a', before: null, working: [row('Мой текст')], fresh: [row('Текст')], kind: 'unknown', selected: false },
          { id: 'b', before: [row('Пять')], working: [row('В пять')], fresh: [row('В пять часов')], kind: 'conflict', selected: false },
        ] },
        { chapter: 2, changes: [], unopened: true, prepare: true },
      ],
    })
    if (path === '/renorm-apply') applied = data
    return reply({ chapters: 1, warnings: [], rerecord: 0, rebuild: 0, missing: 0 })
  }
  try {
    model.dirty = true
    window.confirm = () => false
    get('renorm').click()
    await settle()
    check(!started && model.dirty, 'Отмена запуска с несохранённым текстом')
    model.dirty = false
    get('renorm').click()
    await settle()
    const dialog = get('renormDialog')
    check(!dialog.querySelector('.renorm-change'), 'Свернутая глава не создаёт элементы сравнения')
    await toggleChapter(dialog)
    check(dialog.open && dialog.textContent.includes('Прежняя нормализация недоступна'), 'Старая глава без базы')
    check(dialog.textContent.includes('В пять часов') && dialog.textContent.includes('Пять'), 'Три версии')
    check(get('applyRenorm').disabled, 'Конфликты исключены по умолчанию')
    dialog.querySelector('.renorm-prepare').click()
    await settle()
    check(!get('applyRenorm').disabled, 'Подготовка без изменения проектов')
    get('cancelRenorm').click()
    await settle()
    check(cancelled === '1' && !applied, 'Отмена без применения')
    get('renorm').click()
    await settle()
    await toggleChapter(dialog)
    dialog.querySelectorAll('input[value=edit]')[1].click()
    await Vue.nextTick()
    const input = dialog.querySelector('textarea')
    input.value = 'К пяти'
    input.dispatchEvent(new Event('input'))
    await settle()
    await toggleChapter(dialog)
    check(!dialog.querySelector('.renorm-change'), 'При сворачивании освобождаются элементы сравнения')
    await toggleChapter(dialog)
    check(dialog.querySelector('textarea').value === 'К пяти', 'Правка сохраняется после сворачивания')
    get('applyRenorm').click()
    await settle()
    check(applied?.choices['1'].b.texts[0] === 'К пяти' && !applied.choices['1'].a, 'Частичное применение')
    if (model.busy) await idle()
  } finally {
    window.fetch = originalFetch
    window.confirm = originalConfirm
  }
  const originalState = model.state
  const dialog = get('renormDialog')
  get('renorm').click()
  await Vue.nextTick()
  const deadline = performance.now() + 5000
  while (dialog.querySelector('progress') && performance.now() < deadline) await settle()
  check(dialog.open && dialog.textContent.includes('Всего глав 2') &&
    dialog.textContent.includes('Без рабочей версии 1') && !dialog.querySelector('[role=alert]'),
    'Сравнение demo.fb2 на сервере. ' + dialog.innerText)
  check(dialog.querySelector('.renorm-prepare') && !dialog.querySelector('details'),
    'Для demo.fb2 нужно подготовить только вторую главу')
  get('cancelRenorm').click()
  await Vue.nextTick()
  check(!dialog.open && model.state === originalState && !model.dirty, 'Отмена сохраняет редактор')
}
async function run() {
  await idle()
  const { model } = await import('/static/core.js')
  const tick = Vue.nextTick
  const rows = () => document.querySelectorAll('article')
  check(rows().length === 2, 'Demo chapter')
  const search = get('fragmentSearch')
  check(search && document.querySelectorAll('.filters button').length === 4, 'Фильтры и поиск главы')
  const keypress = (target, key, props) => target.dispatchEvent(
    new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key, ...props }))
  const firstText = rows()[0].querySelector('textarea')
  firstText.focus()
  check(!rows()[0].querySelector('.edit-tools'), 'Отложенная панель редактора')
  keypress(firstText, 'ArrowDown', { altKey: true })
  await tick()
  check(document.activeElement === rows()[1].querySelector('textarea'), 'Следующий фрагмент')
  keypress(document.activeElement, 'f', { ctrlKey: true })
  check(document.activeElement === search, 'Фокус поиска')
  rows()[0].querySelector('.pick').click()
  search.value = '№002'
  search.dispatchEvent(new Event('input'))
  await tick()
  check(rows().length === 1 && rows()[0].querySelector('.num').textContent.includes('002') &&
    !model.drafts[0].picked, 'Поиск по номеру и сброс выбора')
  search.value = 'город'
  search.dispatchEvent(new Event('input'))
  await tick()
  check(rows().length === 1 && rows()[0].querySelector('.num').textContent.includes('002'), 'Поиск по тексту')
  search.value = ''
  search.dispatchEvent(new Event('input'))
  get('filter-failed').click()
  await tick()
  check(!rows().length, 'Фильтр ошибок')
  get('filter-all').click()
  await tick()
  for (const [menu, actions] of [
    ['bookMenu', ['renorm', 'batch', 'add']],
    ['chapterMenu', ['clearAudio', 'restore']],
    ['readingSettings', ['continuous']],
  ]) {
    const section = get(menu)
    check(section && !section.open && actions.every(id => section.contains(get(id))), 'Компактное меню ' + menu)
    const summary = section.querySelector('summary')
    summary.focus()
    check(document.activeElement === summary, 'Доступ к меню с клавиатуры ' + menu)
    summary.click()
    check(section.open && get(actions[0]).getClientRects().length, 'Открытие меню ' + menu)
    summary.click()
  }
  check(get('stats').querySelector('progress')?.max === 2, 'Прогресс главы')
  check(document.documentElement.scrollWidth <= innerWidth, 'Ширина студии ' + innerWidth)
  if (model.voiceDesign.enabled)
    check(get('voiceMenu')?.contains(get('createVoice')), 'Создание голоса в меню')
  if (model.voices.includes('Ryan')) return qwenVoices(model)
  await renormalization(model)
  checkOptions(get('voice'), [['Irina', 'Irina (Ж)'], ['Pavel', 'Pavel (М)']])
  checkOptions(document.querySelector('.speaker'), [['', 'Как в главе · Irina (Ж)'], ['Pavel', 'Pavel (М)']])
  check(!get('createVoice'), 'Создание голоса скрыто в режиме Windows')
  const capabilities = model.voiceDesign
  model.voiceDesign = { enabled: true }
  const previousVoice = model.voice
  model.voice = 'Ryan'
  await tick()
  check(get('engine').value === 'sdpa-b2', 'Default neural engine')
  get('mixedTakes').click()
  await tick()
  check(model.mixedTakes, 'Mixed takes')
  model.mixedTakes = false
  check(get('profile').options.length === 3, 'Intonation profiles')
  const toggleTakes = () => rows()[0].querySelector('.takes-toggle')
  check(!toggleTakes().disabled && toggleTakes().getAttribute('aria-expanded') === 'false',
    'Можно открыть пустую секцию дублей')
  toggleTakes().click()
  await tick()
  const record = rows()[0].querySelector('.record-takes')
  check(record?.getClientRects().length && !record.disabled && record.textContent.includes(model.takeCount),
    'Запись первой серии дублей с числом из настроек главы')
  toggleTakes().click()
  await tick()
  check(!record.getClientRects().length, 'Секция дублей закрыта')
  model.voiceDesign = capabilities
  model.voice = previousVoice
  await tick()
  const footer = document.querySelector('footer')
  check(getComputedStyle(footer).position === 'fixed', 'Editor controls stylesheet')
  check(getComputedStyle(get('batchReport')).display === 'none', 'Hidden report')
  check(getComputedStyle(rows()[0]).borderRadius === '14px', 'Fragment stylesheet')
  get('lexToggle').click()
  await tick()
  check(!get('lex').hidden, 'Dictionary visibility')
  const sidebar = get('lex').getBoundingClientRect()
  const offset = matchMedia('(min-width: 981px)').matches ? sidebar.width : 0
  check(sidebar.width > 0 && footer.getBoundingClientRect().left === offset, 'Sidebar layout')
  const t = document.querySelector('textarea')
  t.value = 'замок'
  t.dispatchEvent(new Event('input'))
  await tick()
  t.select()
  t.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }))
  await tick()
  check(!get('wordMenu').hidden, 'Word menu')
  get('wordMenu').querySelector('button').click()
  await tick()
  check(get('stressChoices').children.length === 2, 'Stress options')
  get('stressChoices').children[0].click()
  await tick()
  check(get('lexWord').value === 'за́мок', 'Stress selection')
  get('lexClose').click()
  get('batch').click()
  await tick()
  await tick()
  check(get('batchDialog').open, 'Batch dialog')
  check(keypress(get('batchDialog'), 'f', { ctrlKey: true }), 'Не перехватывать поиск в диалоге')
  check(!get('wholeBook') && get('selectedChapters').textContent.trim() === 'Озвучить выбранные (1)',
    'Один запуск выбранных глав')
  check(footer.getBoundingClientRect().left === 0, 'Sidebar closed')
  get('noChapters').click()
  await tick()
  check(get('selectedChapters').disabled, 'Batch selection')
  get('closeBatch').click()
  model.state.active = true
  const batch = {
    ...model.state,
    jobs: { 1: 'running' },
    speakers: { 1: 'Test' },
    texts: { 1: 'sample' },
  }
  get('queue').open = true
  get('queue').dispatchEvent(new Event('toggle'))
  const fetchOriginal = window.fetch
  window.fetch = (url, opts) => url === '/runtime'
    ? Promise.resolve(new Response(JSON.stringify({
        engine: 'Qwen3-TTS', chapters: 1, totalRtf: 1.25, workers: [],
        forecasts: [{book: model.book, seconds: 3600}],
      })))
    : fetchOriginal(url, opts)
  queueSocket.onmessage({ data: JSON.stringify({ [batch.id]: batch }) })
  await tick()
  check(
    rows()[1].querySelector('textarea').disabled && get('jobs').querySelector('.jobrow'),
    'Queue lock',
  )
  for (let n = 0; n < 40 && !get('runtime').textContent.includes('1.25'); n++) {
    await new Promise(resolve => setTimeout(resolve, 50))
  }
  check(get('runtime').textContent.includes('Общий RTF 1.25'), 'Total RTF')
  check(get('runtime').textContent.includes('Финиш') && get('panel').querySelector('.forecast'), 'Forecast')
  const mixed = {
    speech: { ...batch, chapter: 3, jobs: { 0: 'queued', 1: 'running', 2: 'queued' } },
    waiting: { ...batch, chapter: 4, voice: 'Pavel', jobs: {}, assembly: 'queued' },
    [batch.id]: { ...batch, jobs: {}, assembly: 'running' },
  }
  const updateQueue = async (batches) => {
    queueSocket.onmessage({ data: JSON.stringify(batches) })
    await tick()
    return [...get('jobs').querySelectorAll('.jobrow')]
  }
  let jobs = await updateQueue(mixed)
  const groups = get('jobs').querySelectorAll('.queue-chapter')
  check(groups.length === 3 && groups[1].querySelector('summary').textContent.includes('Pavel') &&
    groups[2].querySelectorAll('.jobrow').length === 3 && groups[2].querySelector('progress').max === 3,
    'Группы очереди и прогресс отдельных глав')
  const alternate = { ...mixed.speech, voice: 'Pavel' }
  await updateQueue({ ...mixed, alternate })
  check(get('jobs').querySelectorAll('.queue-chapter').length === 4, 'Разные голоса одной главы')
  jobs = await updateQueue(mixed)
  check(get('count').textContent === '5', 'Two assemblies and three fragments')
  check(get('summary').textContent === 'Сборок 2 · Фрагментов на озвучку 3', 'Queue breakdown')
  check(
    jobs[0].textContent.includes('Сборка · Собирается') &&
    jobs[0].textContent.includes(batch.book) &&
    jobs[1].textContent.includes('Сборка · В очереди') &&
    jobs[2].textContent.includes('Озвучка · № 2') &&
    jobs[3].textContent.includes('Озвучка · № 1') &&
    jobs[4].textContent.includes('Озвучка · № 3'),
    'Queue sort by task, status and original order',
  )
  check(
    get('build').disabled && get('build').textContent.includes('Сборка главы…') &&
    t.disabled && get('save').disabled && rows()[0].querySelector('.gen').disabled &&
    !rows()[0].querySelector('.cancel')?.getClientRects().length,
    'Assembly lock',
  )
  mixed.waiting.assembly = 'running'
  mixed[batch.id].assembly = 'queued'
  jobs = await updateQueue(mixed)
  check(jobs[0].textContent.includes('Глава 4') && get('msg').textContent.includes('в очереди'),
    'Reorder on status change')
  const confirmOriginal = window.confirm
  let cancelled
  window.confirm = () => true
  window.fetch = (url, opts) => {
    if (url !== '/cancel') return fetchOriginal(url, opts)
    cancelled = JSON.parse(opts.body)
    return Promise.resolve(new Response('{"ok":true}'))
  }
  jobs[1].closest('.queue-chapter').querySelector('.stop').click()
  await tick()
  window.confirm = confirmOriginal
  check(cancelled.id === batch.id && !('index' in cancelled), 'Cancel assembly by chapter')
  jobs = await updateQueue({ [batch.id]: batch })
  check(jobs.length === 1 && jobs[0].dataset.kind === 'speech' && !t.disabled, 'Assembly removed')
  model.state.rows[1].takes = ['test.wav']
  await tick()
  check(rows()[1].querySelector('.takes-toggle').getAttribute('aria-expanded') === 'true' &&
    rows()[1].querySelector('.take-row')?.getClientRects().length, 'Дубли без основной записи раскрыты')
  model.state.rows[1].takes = []
  window.fetch = fetchOriginal
  get('pauseQueue').click()
  for (let n = 0; n < 40 && !get('pauseQueue').classList.contains('paused'); n++) {
    await new Promise(resolve => setTimeout(resolve, 50))
  }
  check(get('pauseQueue').textContent.includes('Возобновить'), 'Queue paused')
  get('pauseQueue').click()
  for (let n = 0; n < 40 && get('pauseQueue').classList.contains('paused'); n++) {
    await new Promise(resolve => setTimeout(resolve, 50))
  }
  check(!get('pauseQueue').classList.contains('paused'), 'Queue resumed')
  check(!t.disabled && t.value === 'замок', 'Draft preserved')
  model.state.active = false
  model.state.jobs = {}
  model.batches = {}
  await tick()
  get('save').click()
  await idle()
  check(!get('restore').hidden && t.value === 'замок', 'Checkpoint')
  document.querySelectorAll('.pick').forEach((box) => box.click())
  await tick()
  check(!get('merge').disabled && !get('listen').hidden, 'Selection')
  const [first, second] = model.state.rows
  first.audio = second.audio = 'test-player.wav'
  first.takes = ['test-player.wav']
  await tick()
  check(toggleTakes().getAttribute('aria-expanded') === 'false', 'Дубли при основной записи свёрнуты')
  toggleTakes().click()
  await tick()
  check(rows()[0].querySelector('.take-row')?.getClientRects().length, 'Открытие дублей при основной записи')
  const [main, take] = rows()[0].querySelectorAll('audio')
  const next = rows()[1].querySelector('audio')
  await main.play()
  await next.play()
  check(main.paused && !next.paused, 'Only the latest fragment plays')
  await take.play()
  check(next.paused && !take.paused, 'Take stops the previous fragment')
  get('listen').click()
  await tick()
  check(take.paused && model.listenLabel, 'Sequential playback stops the take')
  await main.play()
  check(!model.listenLabel && !main.paused, 'Fragment stops sequential playback')
  main.pause()
  first.audio = second.audio = null
  first.takes = []
  await tick()
  get('merge').click()
  await idle()
  check(rows().length === 1, 'Merge')
  window.confirm = text => !text.includes('Будет удалена история')
  get('restore').click()
  await idle()
  check(rows().length === 1 && model.state.undoDepth === 1, 'Отмена сброса истории')
  window.confirm = () => true
  get('restore').click()
  await idle()
  check(rows().length === 2, 'Restore')
  const voice = get('voice'),
    old = voice.value
  const shown = showSwitch()
  voice.selectedIndex = 1
  voice.dispatchEvent(new Event('change'))
  await shown
  get('switchVoice').querySelector('[value=cancel]').click()
  await idle()
  check(voice.value === old, 'Voice selection after cancellation')
  const transfer = new DataTransfer()
  const xml = `<FictionBook><body>
    <section><p>***</p></section><section><p>⁂</p><p>Два</p></section>
    <section><p>———</p></section><section><p>Четыре</p></section>
  </body></FictionBook>`
  transfer.items.add(new File([xml], 'browser.fb2'))
  get('file').files = transfer.files
  get('file').dispatchEvent(new Event('change'))
  await idle()
  const chapters = get('chapter')
  check(get('book').value === 'browser.fb2' && chapters.options.length === 4, 'Import')
  check(model.state.chapter === 2 && get('heading').textContent.includes('Два'), 'First available')
  check(chapters.options[0].disabled && chapters.options[2].disabled &&
    chapters.options[2].textContent === '3 · Разделитель сцен', 'Disabled scene sections')
  for (const label of ['Озвучить и собрать', 'Собрать главу']) {
    check(get('build').textContent.trim() === label, label)
    get('build').click()
    await idle()
    for (let n = 0; n < 100 && model.state.active; n++) {
      await updateQueue(await (await fetch('/test-queue')).json())
      await new Promise(resolve => setTimeout(resolve, 30))
    }
    check(!model.state.active && !get('download').hidden, 'Download available after ' + label)
  }
  get('download').click()
  check((await fetch('/test-download')).ok, 'Downloaded gl-002.mp3')
  get('batch').click()
  await tick()
  await tick()
  get('allChapters').click()
  await tick()
  const choices = [...get('chapterChoices').querySelectorAll('input')]
  check(choices.map(box => box.disabled ? '-' : box.value).join() === '-,2,-,4' &&
    choices.filter(box => box.checked).map(box => box.value).join() === '2,4' &&
    get('batchCount').textContent === 'Выбрано 2 из 2', 'Select all available')
  choices[1].click()
  await tick()
  check(get('selectedChapters').textContent.trim() === 'Озвучить выбранные (1)', 'Счётчик после снятия выбора')
  get('selectedChapters').click()
  await idle()
  const report = get('batchText').textContent
  check(report.includes('Добавлено глав 1') && report.includes('Уже готовы 0') &&
    report.includes('Пропущено разделителей сцен 0'), 'Только отмеченная глава в отчёте ' + report)
  for (let n = 0; n < 100; n++) {
    if (!Object.keys(await (await fetch('/test-queue')).json()).length) break
    await new Promise(resolve => setTimeout(resolve, 30))
  }
  chapters.value = '4'
  chapters.dispatchEvent(new Event('change'))
  await idle()
  check(model.state.chapter === 4 && model.state.compiled, 'Built chapter after separator')
  check((await fetch('/test-legacy')).ok, 'Seed saved project for second voice')
  const switching = showSwitch()
  voice.selectedIndex = 1
  voice.dispatchEvent(new Event('change'))
  await switching
  get('switchVoice').querySelector('[value=existing]').click()
  await idle()
  check(!chapters.options[0].disabled, 'Saved project available for second voice')
  chapters.value = '1'
  chapters.dispatchEvent(new Event('change'))
  await idle()
  check(model.state.rows[0].text === 'Моя правка', 'Saved project opens')
  voice.value = old
  voice.dispatchEvent(new Event('change'))
  await idle()
  check(chapters.options[0].disabled && model.state.chapter === 2 &&
    model.state.voice === old, 'Switch away from saved scene section')
  get('book').value = 'demo.fb2'
  get('book').dispatchEvent(new Event('change'))
  await idle()
  check(model.state.book === 'demo.fb2' && rows().length === 2, 'Book selection')
  finish('Studio UI passed')
}
run()
