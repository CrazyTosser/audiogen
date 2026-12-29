import { fragments, model, status } from './core.js'
import { comparisonInputs } from './comparison.js'

export function pauseOtherPlayers(current = null) {
  for (const player of document.querySelectorAll('audio')) {
    if (player !== current && !player.paused) player.pause()
  }
}

export function initPlayback(chosen) {
  let playback = null
  function stopListening(message = '', error = false) {
    const p = playback
    if (!p) return
    playback = null
    p.abort.abort()
    cancelAnimationFrame(p.frame)
    model.playing = null
    p.ctx.close()
    model.listenLabel = ''
    status(message || (model.dirty ? 'Есть несохранённые правки' : 'Прослушивание остановлено'), error)
  }
  function contextTracks(index, src) {
    const { neighbors, candidates, error } = comparisonInputs(model.state, model.drafts, index)
    if (error) throw Error(error)
    const candidate = candidates.find((item) => item.src === src)
    if (!candidate) throw Error('Запись устарела. Обновите главу.')
    return [...neighbors, { index, src, name: candidate.label }].sort((a, b) => a.index - b.index)
  }
  function previewTracks(index, src) {
    const entries = index === undefined
      ? chosen.value.map((i) => ({ index: i }))
      : contextTracks(index, src)
    return entries.map(({ index: i, src, name }, n) => {
      const { card, player } = fragments.get(i) || {}
      const gap = n === entries.length - 1 ? 0 : model.drafts[i].gap
      const url = src || (player && !player.hidden && player.src)
      if (!url || ['running', 'queued'].includes(model.state.jobs?.[i]))
        throw Error('Нет готовой записи № ' + (i + 1) + '.')
      if (!Number.isInteger(gap) || gap < 0 || gap > 10000) throw Error('Проверьте паузу у № ' + (i + 1))
      return { card, src: url, gap, number: i + 1, name }
    })
  }
  async function loadTrack(p, index) {
    const track = p.tracks[index],
      ctx = p.ctx
    try {
      const response = await fetch(track.src, { signal: p.abort.signal, cache: 'no-store' })
      if (response.ok) return await ctx.decodeAudioData(await response.arrayBuffer())
    } catch (error) {
      if (p.abort.signal.aborted) throw error
    }
    throw Error('Не удалось воспроизвести запись № ' + track.number + '. Повторите прослушивание.')
  }
  function scheduleTrack(p, index, buffer) {
    if (p !== playback) return
    const track = p.tracks[index],
      ctx = p.ctx
    const source = ctx.createBufferSource()
    source.buffer = buffer
    source.connect(ctx.destination)
    const prev = p.tracks[index - 1]
    track.start = prev ? prev.end + prev.gap / 1000 : ctx.currentTime + 0.06
    if (track.start < ctx.currentTime)
      throw Error('Запись не успела загрузиться. Повторите прослушивание.')
    track.end = track.start + buffer.duration
    source.onended = () => {
      if (p !== playback) return
      if (index === p.tracks.length - 1) stopListening('Прослушивание завершено')
      else if (index + 3 < p.tracks.length) p.load(index + 3)
    }
    source.start(track.start)
  }
  function showPlayback(p) {
    if (p !== playback) return
    const time = p.ctx.currentTime
    while (p.tracks[p.index + 1]?.start <= time) p.index++
    const track = p.tracks[p.index]
    if (track.start !== undefined) {
      if (p.current !== track.card) {
        p.current = track.card
        model.playing = track.number - 1
        const rect = p.current?.getBoundingClientRect()
        if (rect && (rect.top < 0 || rect.bottom > document.querySelector('footer').getBoundingClientRect().top))
          p.current.scrollIntoView({ block: 'center', behavior: 'smooth' })
      }
      const phase =
        p.ctx.state === 'suspended'
          ? 'Приостановлено'
          : time >= track.end
            ? 'Пауза ' + track.gap + ' мс'
            : 'Звучит'
      const title = '№ ' + track.number + (track.name ? ' · ' + track.name : '')
      const label = phase + ' · ' + title + ' · ' + (p.index + 1) + ' из ' + p.tracks.length
      if (label !== p.label || model.message !== label) {
        p.label = label
        status(label)
      }
    }
    p.frame = requestAnimationFrame(() => showPlayback(p))
  }
  async function pauseListening() {
    const p = playback
    if (!p) return
    try {
      if (p.ctx.state === 'running') await p.ctx.suspend()
      else await p.ctx.resume()
      if (p === playback)
        model.listenLabel = p.ctx.state === 'running' ? 'Ⅱ Пауза' : '▶ Продолжить'
    } catch (error) {
      if (p === playback) stopListening(error.message, true)
    }
  }
  async function listen(index, src) {
    if (model.busy) return
    stopListening()
    let p
    try {
      const tracks = previewTracks(index, src)
      if (tracks.length < 2) return
      pauseOtherPlayers()
      p = playback = { ctx: new AudioContext(), tracks, abort: new AbortController(), index: 0 }
      model.listenLabel = 'Ⅱ Пауза'

      status('Загрузка записей…')
      await p.ctx.resume()
      if (p !== playback) return
      let chain = Promise.resolve()
      p.load = (i) => {
        chain = chain
          .then(async () => {
            if (p === playback) scheduleTrack(p, i, await loadTrack(p, i))
          })
          .catch((e) => {
            if (p === playback) stopListening(e.message, true)
          })
      }
      const initial = await Promise.all(tracks.slice(0, 3).map((_, i) => loadTrack(p, i)))
      if (p !== playback) return
      initial.forEach((buffer, i) => scheduleTrack(p, i, buffer))
      showPlayback(p)
    } catch (e) {
      if (!p) status(e.message, true)
      else if (p === playback) stopListening(e.message, true)
    }
  }
  return { listen, pauseListening, stopListening }
}
