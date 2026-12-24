// Separate Chrome run so worker and playback checks have their own timeout.
window.WebSocket = class {}
const finish = message => fetch('/test-done?' + encodeURIComponent(message))
window.onerror = message => finish('Error: ' + message)
window.onunhandledrejection = event => finish('Error: ' + event.reason)
function check(ok, message) {
  if (!ok) throw Error(message)
}
async function until(test, message) {
  for (let i = 0; i < 250; i++) {
    if (test()) return
    await new Promise(resolve => setTimeout(resolve, 20))
  }
  throw Error(message)
}

async function calculation() {
  const { rank, edges, pitch } = await import('/static/intonation.js')
  const hz = semitones => 100 * 2 ** (semitones / 12)
  const track = (id, l, r) => ({ id, start: hz(l), end: hz(r) })
  const left = track('left', 12, 0), right = track('right', 0, 12)
  const main = track('main', 4, 1.5)
  const a = track('1.wav', 0.5, 3.5), b = track('2.wav', 2.8, 1.5), c = track('3.wav', 1.2, 1)
  const compare = (...tracks) => rank([left, right, ...tracks])
  const result = compare(main, a, b, c)
  check(result.winner === c.id && Math.abs(result.scores[c.id].max - 1.2) < 1e-6, 'Best worst seam')
  check(compare(main, a, b).winner === b.id, 'Second choice')
  check(compare(main, a, track(b.id, 2.8, 2.5)).reason === 'conflict', 'Right seam regression')
  check(compare(main, a, track(b.id, 2.8, 2)).winner === b.id, 'Allow exactly 0.5')
  check(compare(main, a, track(b.id, 2.8, 2.01)).reason === 'conflict', 'Reject 0.51')
  check(compare(track('main', 0, 0), a, b).winner === 'main', 'Keep original')
  const zero = track('zero.wav', 0, 0)
  for (const gap of [0, 0.49, 0.5]) {
    const other = track('other.wav', gap, 12)
    const one = rank([left, zero, other])
    check(one.sides.join() === 'left' && one.winner === (gap < 0.5 ? null : zero.id), 'Lead ' + gap)
    check(compare(zero, other).scores[other.id].right === 12, 'Octave')
  }
  check(rank([left, { ...right, start: null }, a, b]).winner === a.id, 'Drop unreliable side')
  check(compare(a, { ...b, end: null }).reason === 'unreliable', 'Missing candidate edge')
  check(rank([a, b]).winner === null, 'No neighbors')
  // Numerical period fixture, never encoded or played. 50 ms windows at a 10 ms hop.
  for (const rate of [16000, 24000]) {
    const data = new Float32Array(rate)
    for (let i = rate / 4; i < rate * 3 / 4; i += rate / 200) data[i] = 1
    const { start, end } = edges(data, rate)
    check(start.length <= rate * 0.52 && end.length <= rate * 0.52, 'Trim silence')
    check(pitch(start.slice(0, rate * 0.18), rate) === null, 'Only 14 frames')
    const value = pitch(end.slice(0, rate * 0.19), rate)
    check(Math.abs(value - 200) < 2, '15 frames at ' + rate)
  }
  const worker = new Worker('/static/intonation-worker.js', { type: 'module' })
  const measured = await new Promise((resolve, reject) => {
    worker.onmessage = event => resolve(event.data)
    worker.onerror = reject
    const tracks = ['left', 'main', 'a.wav', 'b.wav', 'right'].map((id, i) => {
      const period = [40, 60, 40, 50, 40][i]
      const data = new Float32Array(4000)
      for (let j = 0; j < data.length; j += period) data[j] = 0.1
      return { id, sampleRate: 8000, start: data, end: data }
    })
    worker.postMessage({ tracks })
  })
  worker.terminate()
  check(measured.winner === 'a.wav' && measured.sides.length === 2, 'Worker ranks both edges')
}

async function inputs() {
  const { comparisonInputs } = await import('/static/comparison.js')
  const rows = ['a', 'b', 'c', 'd'].map(text => ({ text, audio: text + '.wav', speaker: '', takes: [] }))
  const state = { id: 'demo', voice: 'A', version: 1, rows, jobs: {} }
  rows[0].speaker = 'B'
  rows[2].speaker = 'A'
  rows[1].takes = ['one.wav', 'two.wav']
  const drafts = structuredClone(rows)
  const read = i => comparisonInputs(state, drafts, i)
  const both = read(1)
  check(both.neighbors.length === 2 && !both.neighbors[0].sameVoice && both.neighbors[1].sameVoice,
    'Voice inheritance')
  check(both.candidates.map(c => c.id).join() === 'main,one.wav,two.wav', 'Take order')
  check(read(0).neighbors[0].side === 'right' && read(3).neighbors[0].side === 'left', 'Chapter edges')
  rows[1].audio = rows[2].audio = null
  check(read(1).neighbors.length === 1 && read(1).candidates.length === 2, 'No skipping or main')
  rows[2].audio = 'c.wav'
  drafts[2].gap = 450
  check(!read(1).error, 'Unsaved pause')
  drafts[2].text += '!'
  check(read(1).error, 'Unsaved text')
  drafts[2].text = rows[2].text
  drafts[2].speaker = 'B'
  check(read(1).error, 'Unsaved voice')
}

async function run() {
  await until(() => document.getElementById('main')?.getAttribute('aria-busy') === 'false', 'Load')
  await calculation()
  await inputs()
  const { model } = await import('/static/core.js')
  const { nextTick } = Vue
  const [first, second] = model.state.rows
  const get = selector => document.querySelector('article ' + selector)
  const compare = () => get('.compare-takes')
  const result = () => get('.comparison-result')?.textContent || ''
  first.audio = 'test-player.wav'
  first.takes = ['take1.wav', 'take2.wav']
  second.audio = 'neighbor.wav'
  await nextTick()
  const starts = [], requests = []
  const start = AudioBufferSourceNode.prototype.start
  const fetchOriginal = window.fetch
  AudioBufferSourceNode.prototype.start = function (when, ...args) {
    starts.push(when)
    return start.call(this, when, ...args)
  }
  window.fetch = (url, opts) => {
    if (String(url).includes('.wav')) requests.push(String(url).split('?')[0].split('/').pop())
    return fetchOriginal(url, opts)
  }
  const audio = get('audio')
  await audio.play()
  for (const gap of [0, 450]) {
    starts.length = requests.length = 0
    model.drafts[0].gap = gap
    await nextTick()
    get('section audio + .context-play').click()
    await until(() => starts.length === 2, 'Schedule context ' + gap + ': ' + model.message)
    check(audio.paused && requests.join() === 'take1.wav,neighbor.wav', 'Context order and exclusivity')
    check(Math.abs(starts[1] - starts[0] - 1 - gap / 1000) < 0.001, 'Draft gap ' + gap)
    check(!model.drafts.some(d => d.picked), 'Selection unchanged')
    check(!document.getElementById('stopListen').hidden, 'Stop without selection')
  }
  await audio.play()
  check(!model.listenLabel, 'Single playback stops context')
  audio.pause()
  let delayed
  window.fetch = (url, opts) => {
    if (String(url).includes('take1.wav')) delayed = opts.signal
    return fetchOriginal(url, opts)
  }
  get('section audio + .context-play').click()
  await until(() => delayed, 'Context started loading')
  get('.context-play').click()
  check(delayed.aborted, 'Switching to main cancels previous context')
  await until(() => model.playing === 0, 'Main in context')
  document.getElementById('pauseListen').click()
  await until(() => model.listenLabel.includes('Продолжить'), 'Pause context')
  document.getElementById('pauseListen').click()
  await until(() => model.listenLabel.includes('Пауза'), 'Resume context')
  document.querySelectorAll('.pick').forEach(box => box.click())
  await nextTick()
  get('.context-play').click()
  document.getElementById('listen').click()
  await until(() => model.playing === 0, 'Sequential after context')
  await audio.play()
  check(!model.listenLabel, 'Fragment stops sequential playback')
  audio.pause()
  AudioBufferSourceNode.prototype.start = start
  window.fetch = fetchOriginal
  const before = JSON.stringify(model.state)
  const methods = []
  window.fetch = (url, opts) => {
    methods.push(opts?.method || 'GET')
    return fetchOriginal(url, opts)
  }
  compare().click()
  await until(() => result().includes('высот'), 'Real worker on silence')
  window.fetch = fetchOriginal
  check(methods.join() === 'GET,GET,GET,GET', 'Only read the four recordings')
  check(JSON.stringify(model.state) === before, 'Analysis did not mutate the project')
  first.takes = ['missing.wav', 'take2.wav']
  await nextTick()
  check(!result(), 'Clear after replacing takes')
  compare().click()
  await until(() => result().includes('загруз'), 'Deleted WAV')
  first.takes = ['take1.wav', 'take2.wav']
  model.state.active = true
  await nextTick()
  check(compare().disabled, 'Busy chapter')
  model.state.active = false
  await nextTick()
  // Hold a real response until the chapter version changes under the same WAV names.
  let release
  window.fetch = async (url, opts) => {
    const response = await fetchOriginal(url, opts)
    if (!release && String(url).includes('.wav')) await new Promise(resolve => { release = resolve })
    return response
  }
  compare().click()
  await until(() => release, 'Delayed WAV')
  model.state.version++
  await nextTick()
  check(!result(), 'Version invalidates the previous request')
  release()
  window.fetch = fetchOriginal
  compare().click()
  await until(() => result().includes('высот'), 'Retry after replacing WAV')
  // Keep the delayed callback even after termination to simulate an already queued event.
  const WorkerOriginal = window.Worker
  const replies = []
  window.Worker = class {
    terminate() {}
    postMessage({ tracks }) {
      replies.push(winner => this.onmessage({ data: {
        winner, reason: 'best', sides: ['right'],
        scores: Object.fromEntries(tracks.map(({ id }) => [id, { right: id === winner ? 1 : 3 }])),
      } }))
    }
  }
  compare().click()
  await until(() => replies.length === 1, 'First comparison')
  model.state.version++
  await nextTick()
  compare().click()
  await until(() => replies.length === 2, 'Second comparison')
  replies[1]('take2.wav')
  await nextTick()
  check(result().includes('дубль 2') && result().includes('только с'), 'One-sided recommendation')
  check(document.querySelectorAll('.recommended').length === 1 &&
    get('.recommended').parentElement.textContent.includes('Дубль 2'), 'Only the winning take is marked')
  replies[0]('take1.wav')
  model.drafts[0].gap = 100
  await nextTick()
  check(result().includes('дубль 2') && first.audio === 'test-player.wav', 'Ignore stale worker')
  model.drafts[1].text += '!'
  await nextTick()
  check(!result(), 'Clear after editing neighbor')
  model.drafts[1].text = second.text
  await nextTick()
  compare().click()
  await until(() => replies.length === 3, 'Comparison before changing chapter')
  model.state = { ...model.state, id: 'another-chapter' }
  await nextTick()
  replies[2]('take1.wav')
  await nextTick()
  check(!result(), 'Ignore result after switching chapters')
  window.Worker = WorkerOriginal
  finish('Studio UI passed')
}
run()
