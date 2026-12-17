import { $, model, status } from './core.js'

export function initPlayback(chosen) {
  let playback = null
  function stopListening(message = '', error = false) {
    const p = playback
    if (!p) return
    playback = null
    p.abort.abort()
    cancelAnimationFrame(p.frame)
    p.current?.classList.remove('playing')
    p.ctx.close()
    model.listenLabel = ''
    status(message || (model.dirty ? 'Есть несохранённые правки' : 'Прослушивание остановлено'), error)
  }
  function previewTracks() {
    return chosen.value.map((i) => {
      const card = $('list').children[i],
        audio = card.querySelector('audio')
      const gap = card.querySelector('input[type=number]').valueAsNumber
      if (audio.hidden || !audio.src || card.querySelector('.pick').disabled)
        throw Error('Нет готовой записи № ' + (i + 1) + '. Озвучьте её или снимите отметку.')
      if (!Number.isInteger(gap) || gap < 0 || gap > 10000) throw Error('Проверьте паузу у № ' + (i + 1))
      return { card, src: audio.src, gap, number: i + 1 }
    })
  }
  async function loadTrack(p, index) {
    const track = p.tracks[index],
      ctx = p.ctx
    const response = await fetch(track.src, { signal: p.abort.signal })
    if (!response.ok) throw Error('Не удалось загрузить запись № ' + track.number)
    return ctx.decodeAudioData(await response.arrayBuffer())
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
        p.current?.classList.remove('playing')
        p.current = track.card
        p.current.classList.add('playing')
        const rect = p.current.getBoundingClientRect()
        if (rect.top < 0 || rect.bottom > document.querySelector('footer').getBoundingClientRect().top)
          p.current.scrollIntoView({ block: 'center', behavior: 'smooth' })
      }
      const phase =
        p.ctx.state === 'suspended'
          ? 'Приостановлено'
          : time >= track.end
            ? 'Пауза ' + track.gap + ' мс'
            : 'Звучит'
      const label = phase + ' · № ' + track.number + ' · ' + (p.index + 1) + ' из ' + p.tracks.length
      if (label !== p.label || $('msg').textContent !== label) {
        p.label = label
        status(label)
      }
    }
    p.frame = requestAnimationFrame(() => showPlayback(p))
  }
  async function listen() {
    if (model.busy) return
    try {
      if (playback) {
        const ctx = playback.ctx
        if (ctx.state === 'running') await ctx.suspend()
        else await ctx.resume()
        if (playback?.ctx === ctx)
          model.listenLabel = ctx.state === 'running' ? 'Ⅱ Пауза' : '▶ Продолжить'
        return
      }
      const tracks = previewTracks()
      if (tracks.length < 2) return
      document.querySelectorAll('audio').forEach((player) => player.pause())
      const p = (playback = { ctx: new AudioContext(), tracks, abort: new AbortController(), index: 0 })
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
      const initial = await Promise.all(tracks.slice(0, 3).map((_, i) => loadTrack(p, i))).catch((e) => {
        if (p === playback) stopListening(e.message, true)
      })
      if (p !== playback) return
      initial.forEach((buffer, i) => scheduleTrack(p, i, buffer))
      showPlayback(p)
    } catch (e) {
      if (playback) stopListening(e.message, true)
      else status(e.message, true)
    }
  }
  return { listen, stopListening }
}
