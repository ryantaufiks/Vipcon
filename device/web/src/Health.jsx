import { useEffect, useState } from 'react'
import { deviceHealth } from './api.js'
import { Avatar, Notice, Spinner } from './ui.jsx'
import { Alert, CheckCircle, Video, Wifi, Monitor } from './icons.jsx'
import { elapsed } from './format.js'

// The Client Admin's view of the device: the Pi, its internet links and how each meeting is going.
// Meeting quality comes from the participants' own browsers (every ~10 s) and stays on this device.

const REFRESH = 5000

function since(seconds) {
  if (seconds == null) return '—'
  if (seconds < 90) return `${Math.round(seconds)} s ago`
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`
  return `${Math.round(seconds / 3600)} h ago`
}

function uptime(seconds) {
  if (seconds == null) return '—'
  const d = Math.floor(seconds / 86400)
  const h = Math.floor((seconds % 86400) / 3600)
  return d ? `${d} d ${h} h` : `${h} h ${Math.floor((seconds % 3600) / 60)} min`
}

function Metric({ label, value, tone = '', hint }) {
  return (
    <div className="metric">
      <span className="metric-label">{label}</span>
      <span className={`metric-value ${tone}`}>{value}</span>
      {hint && <span className="metric-hint">{hint}</span>}
    </div>
  )
}

function Status({ ok, children }) {
  const tone = ok === true ? 'ok' : ok === false ? 'bad' : 'off'
  return <span className={`status status-${tone}`}>{children}</span>
}

function num(v, digits = 0, unit = '') {
  return v == null ? '—' : `${Number(v).toFixed(digits)}${unit}`
}

function SystemCard({ system, livekitOk }) {
  const t = system.throttled
  const temp = system.cpu_temp
  return (
    <div className="card">
      <div className="card-head"><span className="card-title">Device</span>
        <Status ok={livekitOk}>{livekitOk ? 'Meeting server running' : 'Meeting server not responding'}</Status>
      </div>
      <div className="metrics">
        <Metric label="Temperature" value={num(temp, 0, '°C')} tone={temp >= 80 ? 'bad' : temp >= 75 ? 'warn' : ''} />
        <Metric label="CPU load" value={num(system.load_pct, 0, '%')} tone={system.load_pct >= 90 ? 'warn' : ''} />
        <Metric label="Memory" value={num(system.mem_pct, 0, '%')} tone={system.mem_pct >= 90 ? 'warn' : ''} />
        <Metric label="Disk" value={num(system.disk_pct, 0, '%')} tone={system.disk_pct >= 95 ? 'bad' : system.disk_pct >= 85 ? 'warn' : ''} />
        <Metric label="Running for" value={uptime(system.uptime)} />
        <Metric label="Power and heat" value={t == null ? '—' : t.now.length ? 'Throttled' : 'Normal'}
                tone={t?.now.length ? 'warn' : ''}
                hint={t?.now.length ? t.now.join(', ') : t?.since_boot.length ? `Earlier since boot: ${t.since_boot.join(', ')}` : null} />
      </div>
    </div>
  )
}

function InternetCard({ internet }) {
  const cp = internet.control_plane_ok
  const tunnel = internet.tunnel || {}
  const wg = internet.wireguard || {}
  const relay = internet.relay || {}
  const fresh = internet.updated_at && Date.now() / 1000 - internet.updated_at < 180
  const wgAge = wg.handshake_age != null && wg.reported_at ? wg.handshake_age + (Date.now() / 1000 - wg.reported_at) : null
  return (
    <div className="card">
      <div className="card-head"><span className="card-title">Internet</span>
        {!fresh && <Status ok={null}>Status not updated recently</Status>}
      </div>
      <div className="link-list">
        <div className="link-row"><span>VIPCON service</span>
          <Status ok={cp}>{cp === true ? 'Connected' : cp === false ? 'Not reachable' : 'Unknown'}</Status></div>
        <div className="link-row"><span>Guest links (Cloudflare)</span>
          {tunnel.enabled ? <Status ok={tunnel.ok}>{tunnel.ok ? 'Connected' : 'Connecting'}</Status> : <Status ok={null}>Off</Status>}</div>
        <div className="link-row"><span>Media relay for guests</span>
          {relay.enabled ? <Status ok>On</Status> : <Status ok={null}>Off</Status>}</div>
        <div className="link-row"><span>Relay tunnel (WireGuard)</span>
          {!wg.address ? <Status ok={null}>Off</Status>
            : <Status ok={wgAge != null && wgAge < 180}>{wgAge == null ? 'No handshake yet' : `Handshake ${since(wgAge)}`}</Status>}</div>
      </div>
      {tunnel.public_fqdn && <p className="subtle small" style={{ padding: '0 20px 16px', margin: 0 }}>Guests join at <span className="mono">{tunnel.public_fqdn}</span></p>}
    </div>
  )
}

const QUALITY = { excellent: 'Excellent', good: 'Good', poor: 'Poor', lost: 'Lost', unknown: '—' }

function Participant({ p, thresholds }) {
  const s = p.stats
  const loss = s ? Math.max(s.loss_in_pct || 0, s.loss_out_pct || 0) : null
  return (
    <tr className={p.poor ? 'row-poor' : ''}>
      <td>
        <div className="person-cell"><Avatar name={p.identity} size={26} /><span>{p.identity}</span>{p.host && <span className="badge">Host</span>}</div>
      </td>
      <td>{s ? <span className={`q q-${s.quality}`}>{QUALITY[s.quality] || '—'}</span> : <span className="subtle">No report yet</span>}</td>
      <td>{s ? (s.path === 'relay' ? 'Relay (internet)' : s.path === 'direct' ? 'Direct' : '—') : '—'}</td>
      <td className={loss >= thresholds.loss_pct ? 'warn-text' : ''}>{s ? num(loss, 1, '%') : '—'}</td>
      <td className={s?.rtt_ms >= thresholds.rtt_ms ? 'warn-text' : ''}>{s ? num(s.rtt_ms, 0, ' ms') : '—'}</td>
      <td>{s ? `${num(s.kbps_out, 0)} / ${num(s.kbps_in, 0)}` : '—'}</td>
    </tr>
  )
}

function MeetingCard({ m, thresholds }) {
  const poor = m.participants.filter((p) => p.poor).length
  const started = m.started_at ? Date.now() - new Date(m.started_at).getTime() : null
  return (
    <div className="card">
      <div className="card-head">
        <span className="card-title">{m.title || 'Meeting'}</span>
        <span className="chips">
          <span className="chip">{m.participants.length} {m.participants.length === 1 ? 'person' : 'people'}</span>
          {started != null && <span className="chip">{elapsed(started)}</span>}
          {poor > 0 ? <span className="badge badge-live">{poor} with a poor connection</span> : <span className="badge badge-success">All good</span>}
        </span>
      </div>
      <div className="table-wrap">
        <table className="data">
          <thead><tr><th>Participant</th><th>Connection</th><th>Path</th><th>Packet loss</th><th>Round trip</th><th>Send / receive kbps</th></tr></thead>
          <tbody>{m.participants.map((p) => <Participant key={p.identity} p={p} thresholds={thresholds} />)}</tbody>
        </table>
      </div>
    </div>
  )
}

export default function HealthPage({ token, fail }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    const load = () => deviceHealth(token).then((d) => { if (alive) { setData(d); setError('') } })
      .catch((err) => { if (!alive) return; if (err.status === 401) fail(err); else setError('Could not load the device status.') })
    load()
    const t = setInterval(load, REFRESH)
    return () => { alive = false; clearInterval(t) }
  }, [token, fail])

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Health</h1>
          <p className="page-sub">How this device and the meetings on it are doing right now. Updates every few seconds.</p>
        </div>
      </div>
      {error && <Notice kind="warning">{error}</Notice>}
      {!data ? <Spinner large /> : (
        <>
          <div className="health-grid">
            <SystemCard system={data.system} livekitOk={data.livekit_ok} />
            <InternetCard internet={data.internet} />
          </div>
          <div className="section-title"><Video size={18} /> Meetings in progress</div>
          {data.meetings.length === 0 ? (
            <div className="card card-pad subtle" style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
              <Monitor size={18} /> No meeting is in progress.
            </div>
          ) : data.meetings.map((m) => <MeetingCard key={m.room_name} m={m} thresholds={data.thresholds} />)}
          <p className="subtle small" style={{ display: 'flex', gap: 8 }}>
            {data.summary.participants_poor ? <Alert size={16} /> : <CheckCircle size={16} />}
            <span>
              A connection counts as poor when the browser reports it so, or packet loss reaches {data.thresholds.loss_pct}% or the
              round trip {data.thresholds.rtt_ms} ms. "Relay" means the participant joined over the internet through the VIPCON relay
              (<Wifi size={13} /> guests outside the office). These details stay on this device; the VIPCON service only receives
              counts and averages.
            </span>
          </p>
        </>
      )}
    </div>
  )
}
