const margin = 0.5
// Погрешность log2 на границе ровно в полутон.
const epsilon = 1e-10

function valid(hz) {
  return Number.isFinite(hz) && hz > 0
}

function distance(a, b) {
  return 12 * Math.abs(Math.log2(a / b))
}

// Для всех вариантов используем одни и те же опорные края.
export function rank(tracks) {
  const left = tracks.find((t) => t.id === 'left')?.end
  const right = tracks.find((t) => t.id === 'right')?.start
  const candidates = tracks.filter((t) => t.id !== 'left' && t.id !== 'right')
  const sides = []
  if (valid(left)) sides.push('left')
  if (valid(right)) sides.push('right')
  const scores = {}
  const result = (reason, winner = null) => ({ winner, reason, scores, sides })
  if (tracks.length === candidates.length) return result('no-neighbors')
  if (!sides.length || candidates.length < 2) return result('unreliable')
  if (candidates.some((t) => (valid(left) && !valid(t.start)) || (valid(right) && !valid(t.end))))
    return result('unreliable')

  for (const t of candidates) {
    const l = valid(left) ? distance(left, t.start) : null
    const r = valid(right) ? distance(t.end, right) : null
    scores[t.id] = { left: l, right: r, max: Math.max(l ?? 0, r ?? 0) }
  }
  candidates.sort((a, b) => scores[a.id].max - scores[b.id].max)
  const best = scores[candidates[0].id]
  if (scores[candidates[1].id].max - best.max < margin - epsilon) return result('tie')
  if (scores.main && sides.some((side) => best[side] - scores.main[side] > margin + epsilon))
    return result('conflict')
  return result('best', candidates[0].id)
}

const edgeSeconds = 0.8
const frameSeconds = 0.05
const stepSeconds = 0.01
const minHz = 65
const maxHz = 400
const maxDifference = 0.15
const minFrames = 15
// Как в neural.split_take, для Float32 вместо PCM16.
const silenceFloor = 12 / 32768
const relativeSilence = 0.012

function peak(samples, start, end) {
  let value = 0
  for (let i = start; i < end; i++) value = Math.max(value, Math.abs(samples[i]))
  return value
}

export function edges(samples, sampleRate) {
  const step = Math.max(1, Math.round(stepSeconds * sampleRate))
  const limit = Math.round(edgeSeconds * sampleRate)
  const threshold = Math.max(silenceFloor, peak(samples, 0, samples.length) * relativeSilence)
  let first = 0, last = samples.length
  while (first < last && peak(samples, first, Math.min(first + step, last)) <= threshold)
    first += step
  while (last > first && peak(samples, Math.max(first, last - step), last) <= threshold)
    last -= step
  return {
    start: samples.slice(first, Math.min(last, first + limit)),
    end: samples.slice(Math.max(first, last - limit), last),
  }
}

// Уменьшаем стоимость расчёта YIN на высоких частотах дискретизации.
function averageBlocks(samples, size) {
  if (size === 1) return samples
  const reduced = new Float32Array(Math.floor(samples.length / size))
  for (let i = 0; i < reduced.length; i++) {
    let sum = 0
    for (let j = 0; j < size; j++) sum += samples[i * size + j]
    reduced[i] = sum / size
  }
  return reduced
}

function yin(samples, start, length, rate, diff) {
  // Одинаковое число пар при каждом сдвиге. Последняя точка нужна для интерполяции.
  const stop = start + length - (diff.length - 1)
  let sum = 0
  diff[0] = 1
  for (let lag = 1; lag < diff.length; lag++) {
    let energy = 0
    for (let i = start; i < stop; i++) {
      const delta = samples[i] - samples[i + lag]
      energy += delta * delta
    }
    sum += energy
    diff[lag] = sum ? (energy * lag) / sum : 1
    // Проверяем и короткие периоды, иначе высокий тон можно принять за его субгармонику.
    if (lag < 2) continue
    const a = diff[lag - 2], b = diff[lag - 1], c = diff[lag]
    if (b > maxDifference || b >= a || b > c) continue
    const period = lag - 1 + (a - c) / (2 * (a + c - 2 * b))
    // У границы диапазона округление периода может сдвинуть результат на долю отсчёта.
    if (period < rate / maxHz - 0.5 || period > rate / minHz + 0.5) return null
    return Math.max(minHz, Math.min(maxHz, rate / period))
  }
  return null
}

export function pitch(samples, sampleRate) {
  if (!Number.isFinite(sampleRate) || sampleRate < 2 * maxHz || !samples?.length) return null
  const size = Math.max(1, Math.floor(sampleRate / 8000))
  const data = averageBlocks(samples, size)
  const rate = sampleRate / size
  const length = Math.round(rate * frameSeconds)
  const diff = new Float64Array(Math.ceil(rate / minHz) + 2)
  const frequencies = []
  for (let frame = 0; ; frame++) {
    const start = Math.round(frame * rate * stepSeconds)
    if (start + length > data.length) break
    if (peak(data, start, start + length) <= silenceFloor) continue
    const hz = yin(data, start, length, rate, diff)
    if (hz !== null) frequencies.push(hz)
  }
  if (frequencies.length < minFrames) return null
  frequencies.sort((a, b) => a - b)
  const mid = Math.floor(frequencies.length / 2)
  return frequencies.length % 2 ? frequencies[mid] : (frequencies[mid - 1] + frequencies[mid]) / 2
}
