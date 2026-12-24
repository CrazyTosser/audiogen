import { model } from './core.js'
import { edges } from './intonation.js'
import { ref, watch } from './vue.js'

export function comparisonInputs(state, drafts, i) {
  const row = state.rows[i]
  const neighbors = [], candidates = []
  const url = name => '/' + state.id + '/' + name + '?v=' + state.version
  const changed = index => {
    const saved = state.rows[index], draft = drafts[index]
    return !draft || saved.text !== draft.text || (saved.speaker || '') !== (draft.speaker || '')
  }
  let edited = changed(i)
  if (row.audio) candidates.push({ id: 'main', src: url(row.audio), label: 'основная запись' })
  for (const [n, name] of (row.takes || []).entries()) {
    candidates.push({ id: name, src: url(name), label: 'дубль ' + (n + 1) })
  }
  for (const index of [i - 1, i + 1]) {
    const other = state.rows[index]
    if (!other?.audio || ['queued', 'running'].includes(state.jobs?.[index])) continue
    edited ||= changed(index)
    neighbors.push({
      index, src: url(other.audio), side: index < i ? 'left' : 'right',
      sameVoice: (other.speaker || state.voice) === (row.speaker || state.voice),
      label: 'фрагмент № ' + (index + 1),
    })
  }
  const error = edited ? 'Сначала сохраните изменения текста или голоса.'
    : neighbors.length ? '' : 'Сначала озвучьте соседнюю строку.'
  return { neighbors, candidates, error }
}

function describe({ winner, reason, sides, scores }, candidates) {
  const messages = {
    unreliable: 'Не удалось надёжно определить высоту голоса. Сравните записи на слух.',
    'no-neighbors': 'Нет соседних записей с этим голосом.',
    tie: 'Явного преимущества нет.',
    conflict: 'Один переход стал плавнее, другой резче. Сравните на слух.',
  }
  let text = messages[reason]
  if (winner === 'main') text = 'Текущая запись ближе к соседним по высоте голоса.'
  else if (winner) {
    const label = candidates.find(c => c.id === winner).label
    text = 'Попробуйте ' + label + '. '
    if (!scores.main) text += 'Он ближе к соседним записям по высоте голоса.'
    else {
      const better = sides.filter(side => scores[winner][side] < scores.main[side])
      const where = better.length === 2 ? 'На обоих стыках'
        : better[0] === 'left' ? 'В начале фрагмента' : 'В конце фрагмента'
      text += where + ' перепад высоты голоса меньше.'
    }
  }
  if (sides.length === 1)
    text += ' Сравнение только с ' + (sides[0] === 'left' ? 'предыдущей' : 'последующей') + ' строкой.'
  return text
}

export const comparison = ref(null)
let current = null

function release(job) {
  job.abort.abort()
  job.worker?.terminate()
}

export function closeComparison() {
  if (!current) return
  current.unwatch()
  release(current)
  current = null
  comparison.value = null
}

export async function compareTakes(index) {
  closeComparison()
  const state = model.state
  const { neighbors, candidates, error } = comparisonInputs(state, model.drafts, index)
  const references = neighbors.filter(n => n.sameVoice)
  if (error || state.active || !references.length) return
  const job = current = { abort: new AbortController() }
  comparison.value = { index, loading: true, text: 'Сравниваем записи…' }
  // Паузы не меняют высоту голоса. Повторный синтез может сохранить имя WAV.
  job.unwatch = watch([() => model.state, () => !!model.batches?.[state.id], () => [
    state.id, state.version, state.voice, state.active, model.clearing,
    ...[index - 1, index, index + 1].map(i => {
      const row = state.rows[i], draft = model.drafts[i]
      return [row?.audio, row?.speaker, row?.text, draft?.speaker, draft?.text, state.jobs?.[i]]
    }),
    ...(state.rows[index]?.takes || []),
  ]], closeComparison)
  function finish(text, winner = null) {
    if (current !== job) return
    release(job)
    comparison.value = { index, text, winner }
  }
  let label
  try {
    const decoder = new OfflineAudioContext(1, 1, 24000)
    const tracks = []
    for (const entry of [...references, ...candidates]) {
      label = entry.label
      const response = await fetch(entry.src, { signal: job.abort.signal, cache: 'no-store' })
      if (!response.ok) throw Error()
      const audio = await decoder.decodeAudioData(await response.arrayBuffer())
      if (current !== job) return
      const mono = audio.getChannelData(0)
      if (audio.numberOfChannels > 1) {
        for (let c = 1; c < audio.numberOfChannels; c++) {
          const channel = audio.getChannelData(c)
          for (let i = 0; i < mono.length; i++) mono[i] += channel[i]
        }
        for (let i = 0; i < mono.length; i++) mono[i] /= audio.numberOfChannels
      }
      tracks.push({ id: entry.side || entry.id, sampleRate: audio.sampleRate, ...edges(mono, audio.sampleRate) })
    }
    label = null
    const worker = job.worker = new Worker(new URL('./intonation-worker.js', import.meta.url), { type: 'module' })
    worker.onmessage = ({ data }) => {
      if (current === job) finish(describe(data, candidates), data.winner)
    }
    worker.onerror = worker.onmessageerror = () => finish('Не удалось сравнить записи. Повторите сравнение.')
    worker.postMessage({ tracks }, tracks.flatMap(t => [t.start.buffer, t.end.buffer]))
  } catch {
    finish(label ? 'Не удалось загрузить или прочитать запись (' + label + '). Повторите сравнение.'
      : 'Не удалось запустить анализ. Повторите сравнение.')
  }
}
