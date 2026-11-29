// Connection quality reports for the device's Health page: every 10 s this browser sends how its
// own connection is doing (packet loss, bitrate, round trip, and whether media goes direct or through
// the relay). Numbers only; the meeting token says who and which meeting. Best effort: a failed
// report is simply skipped.

const INTERVAL = 10000

function pct(lost, total) {
  return total > 0 ? Math.min(100, (lost * 100) / total) : 0
}

export function startStatsReporter(call, token) {
  let prev = null
  let stopped = false
  async function tick() {
    try {
      const now = performance.now()
      const t = await call.sample()
      if (stopped) return
      if (prev) {
        const secs = (now - prev.at) / 1000
        const d = (k) => Math.max(t[k] - prev.t[k], 0)
        const body = {
          quality: t.quality || 'unknown',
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
