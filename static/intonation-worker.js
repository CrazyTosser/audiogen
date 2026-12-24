import { pitch, rank } from './intonation.js'

self.onmessage = ({ data: { tracks } }) => {
  const tones = tracks.map(({ id, start, end, sampleRate }) => ({
    id,
    start: id === 'left' ? null : pitch(start, sampleRate),
    end: id === 'right' ? null : pitch(end, sampleRate),
  }))
  self.postMessage(rank(tones))
}
