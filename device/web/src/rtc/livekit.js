// The LiveKit engine behind vipcon-rtc. The only file in the web app that imports livekit-client:
// everything else uses the neutral call and participant objects defined in ./index.js.
import {
  Room, RoomEvent, Track, ParticipantEvent, DisconnectReason, ExternalE2EEKeyProvider, isE2EESupported,
} from 'livekit-client'

const SOURCE = { camera: Track.Source.Camera, mic: Track.Source.Microphone, screen: Track.Source.ScreenShare }

export function e2eeSupported() {
  try { return isE2EESupported() } catch { return false }
}

// One neutral view per LiveKit participant, so React keys and effects see a stable object.
const views = new WeakMap()

function participantView(p, room) {
  let v = views.get(p)
  if (v) return v
  const pub = (source) => p.getTrackPublication(SOURCE[source])
  v = {
    get id() { return p.sid || p.identity },
    // The name people joined with; also what the moderation API addresses them by.
    get identity() { return p.identity },
    get name() { return p.name || p.identity },
    get isLocal() { return p === room.localParticipant },
    get isHost() {
      try { return !!JSON.parse(p.metadata || '{}').host } catch { return false }
    },
    // Has a track for this source that can be shown or played.
    has(source) { return !!pub(source)?.track },
    // Publishes this source and it is not muted.
    isOn(source) { const x = pub(source); return !!x && !x.isMuted },
    // Plays or shows the source in a <video>/<audio> element; returns the function that stops it.
    attach(source, el) {
      const track = pub(source)?.track
      if (!track || !el) return () => {}
      track.attach(el)
      return () => track.detach(el)
    },
    // Calls fn({ speaking }) when this participant starts or stops speaking, and fn({}) when one of
    // their tracks is muted or unmuted. Returns the function that stops listening.
    onChange(fn) {
      const speaking = (s) => fn({ speaking: s })
      const changed = () => fn({})
      p.on(ParticipantEvent.IsSpeakingChanged, speaking)
      p.on(ParticipantEvent.TrackMuted, changed)
      p.on(ParticipantEvent.TrackUnmuted, changed)
      return () => {
        p.off(ParticipantEvent.IsSpeakingChanged, speaking)
        p.off(ParticipantEvent.TrackMuted, changed)
        p.off(ParticipantEvent.TrackUnmuted, changed)
      }
    },
  }
  views.set(p, v)
  return v
}

const ENDED = {
  [DisconnectReason.PARTICIPANT_REMOVED]: 'removed',
  [DisconnectReason.ROOM_DELETED]: 'ended',
  [DisconnectReason.DUPLICATE_IDENTITY]: 'duplicate',
}

export function createCall({ url, token, e2eeKey }) {
  let keyProvider = null
  let worker = null
  if (e2eeKey) {
    keyProvider = new ExternalE2EEKeyProvider()
    worker = new Worker(new URL('livekit-client/e2ee-worker', import.meta.url), { type: 'module' })
  }
  const room = new Room({ adaptiveStream: true, dynacast: true, ...(keyProvider ? { encryption: { keyProvider, worker } } : {}) })
  const listeners = new Map()
  const emit = (event, ...args) => (listeners.get(event) || []).forEach((fn) => fn(...args))
  let closed = false // disconnected by us: no 'ended' event
  let selfMuting = false // our own mic button, to tell it apart from a host muting us
  const changed = () => emit('change')
  const lp = () => room.localParticipant

  room
    .on(RoomEvent.TrackSubscribed, (track, pub, p) => {
      changed()
      if (pub?.source === Track.Source.ScreenShare) emit('screen-share', participantView(p, room))
    })
    .on(RoomEvent.TrackUnsubscribed, changed)
    .on(RoomEvent.TrackMuted, (pub, p) => {
      changed()
      if (p === room.localParticipant && pub?.source === Track.Source.Microphone && !selfMuting) emit('muted-by-host')
    })
    .on(RoomEvent.TrackUnmuted, changed)
    .on(RoomEvent.TrackPublished, changed)
    .on(RoomEvent.TrackUnpublished, changed)
    .on(RoomEvent.LocalTrackPublished, changed)
    .on(RoomEvent.LocalTrackUnpublished, changed)
    .on(RoomEvent.ParticipantConnected, (p) => { changed(); emit('joined', participantView(p, room)) })
    .on(RoomEvent.ParticipantDisconnected, changed)
    .on(RoomEvent.DataReceived, (payload) => {
      try { emit('data', JSON.parse(new TextDecoder().decode(payload))) } catch { /* not ours */ }
    })
    .on(RoomEvent.EncryptionError, () => emit('e2ee-error'))
    .on(RoomEvent.Reconnecting, () => emit('reconnecting'))
    .on(RoomEvent.Reconnected, () => { emit('reconnected'); changed() })
    .on(RoomEvent.Disconnected, (reason) => { if (!closed) emit('ended', ENDED[reason] || 'lost') })

  return {
    on(event, fn) {
      listeners.set(event, [...(listeners.get(event) || []), fn])
      return () => listeners.set(event, (listeners.get(event) || []).filter((f) => f !== fn))
    },
    async connect() {
      if (keyProvider) {
        await keyProvider.setKey(e2eeKey)
        await room.setE2EEEnabled(true)
      }
      await room.connect(url, token)
    },
    disconnect() {
      closed = true
      room.disconnect()
      worker?.terminate()
    },
    participants() {
      return [room.localParticipant, ...room.remoteParticipants.values()].map((p) => participantView(p, room))
    },
    get micOn() { return !!lp()?.isMicrophoneEnabled },
    get cameraOn() { return !!lp()?.isCameraEnabled },
    get screenOn() { return !!lp()?.isScreenShareEnabled },
    async setMic(on, deviceId) {
      selfMuting = true
      try { await lp().setMicrophoneEnabled(on, deviceId ? { deviceId } : undefined) } finally {
        setTimeout(() => { selfMuting = false }, 500)
      }
    },
    setCamera(on, deviceId) { return lp().setCameraEnabled(on, deviceId ? { deviceId } : undefined) },
    setScreenShare(on) { return lp().setScreenShareEnabled(on, { audio: true }) },
    // A small JSON message to everyone in the call (chat).
    send(message) {
      return lp().publishData(new TextEncoder().encode(JSON.stringify(message)), { reliable: true })
    },
    // Raw counters from the browser's WebRTC stats, for stats.js: cumulative bytes and packets, the
    // current round trips, whether media goes direct or through a relay, and the engine's own verdict.
    async sample() {
      const tracks = []
      for (const pub of lp().trackPublications.values()) if (pub.track) tracks.push(pub.track)
      for (const p of room.remoteParticipants.values()) {
        for (const pub of p.trackPublications.values()) if (pub.track) tracks.push(pub.track)
      }
      const reports = await Promise.all(tracks.map((t) => t.getRTCStatsReport?.().catch(() => undefined)))
      const t = { bytesIn: 0, bytesOut: 0, recv: 0, lost: 0, sent: 0, remoteLost: 0, rtt: [], path: null }
      const seen = new Set()
      for (const report of reports) {
        if (!report) continue
        report.forEach((s) => {
          const key = `${s.type}:${s.id}`
          if (seen.has(key)) return
          seen.add(key)
          if (s.type === 'inbound-rtp') {
            t.bytesIn += s.bytesReceived || 0
            t.recv += s.packetsReceived || 0
            t.lost += Math.max(s.packetsLost || 0, 0)
          } else if (s.type === 'outbound-rtp') {
            t.bytesOut += s.bytesSent || 0
            t.sent += s.packetsSent || 0
          } else if (s.type === 'remote-inbound-rtp') {
            t.remoteLost += Math.max(s.packetsLost || 0, 0)
          } else if (s.type === 'candidate-pair' && s.nominated && s.state === 'succeeded') {
            if (typeof s.currentRoundTripTime === 'number') t.rtt.push(s.currentRoundTripTime * 1000)
            const local = report.get(s.localCandidateId)
            if (local?.candidateType) t.path = local.candidateType === 'relay' || t.path === 'relay' ? 'relay' : 'direct'
          }
        })
      }
      t.quality = String(lp()?.connectionQuality || 'unknown')
      return t
    },
  }
}
