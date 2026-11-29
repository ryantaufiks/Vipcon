// Connection quality reports for the device's Health page: every 10 s this browser sends how its
// own connection is doing (packet loss, bitrate, round trip, and whether media goes direct or through
// the relay). Numbers only; the meeting token says who and which meeting. Best effort: a failed
// report is simply skipped.

const INTERVAL = 10000

async function collect(room) {
  const tracks = []
  for (const pub of room.localParticipant.trackPublications.values()) if (pub.track) tracks.push(pub.track)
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
  return t
}

function pct(lost, total) {
  return total > 0 ? Math.min(100, (lost * 100) / total) : 0
}

export function startStatsReporter(room, token) {
  let prev = null
  let stopped = false
  async function tick() {
    try {
      const now = performance.now()
      const t = await collect(room)
      if (stopped) return
      if (prev) {
        const secs = (now - prev.at) / 1000
        const d = (k) => Math.max(t[k] - prev.t[k], 0)
        const body = {
          quality: String(room.localParticipant.connectionQuality || 'unknown'),
          path: t.path || 'unknown',
          loss_in_pct: pct(d('lost'), d('lost') + d('recv')),
          loss_out_pct: pct(d('remoteLost'), d('sent')),
          rtt_ms: t.rtt.length ? Math.max(...t.rtt) : null,
          kbps_in: (d('bytesIn') * 8) / secs / 1000,
          kbps_out: (d('bytesOut') * 8) / secs / 1000,
        }
        fetch('/api/v1/stats', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
          body: JSON.stringify(body),
          keepalive: true,
        }).catch(() => {})
      }
      prev = { at: now, t }
    } catch { /* stats are optional */ }
  }
  tick()
  const timer = setInterval(tick, INTERVAL)
  return () => { stopped = true; clearInterval(timer) }
}
