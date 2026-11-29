import { useEffect, useRef, useState } from 'react'
import { Avatar } from './ui.jsx'
import { Mic, Expand, Monitor } from './icons.jsx'

// One participant's camera (or, with source="screen", their shared screen). `participant` is a
// vipcon-rtc participant (see rtc/index.js).
export default function VideoTile({ participant, version, source = 'camera', displayName }) {
  const videoRef = useRef(null)
  const audioRef = useRef(null)
  const tileRef = useRef(null)
  const [micOn, setMicOn] = useState(true)
  const [videoOn, setVideoOn] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const screen = source === 'screen'
  const isLocal = participant.isLocal

  useEffect(() => {
    const video = screen ? 'screen' : 'camera'
    const stopVideo = participant.attach(video, videoRef.current)
    // Audio plays from the camera tile only (and never for yourself).
    const stopAudio = !screen && !isLocal ? participant.attach('mic', audioRef.current) : () => {}
    const sync = () => {
      setMicOn(participant.isOn('mic'))
      setVideoOn(participant.has(video) && participant.isOn(video))
    }
    sync()
    const off = participant.onChange(({ speaking: s }) => {
      if (s !== undefined) setSpeaking(s)
      else sync()
    })
    return () => { stopVideo(); stopAudio(); off() }
  }, [participant, version, screen, isLocal])

  function fullscreen() {
    if (document.fullscreenElement) document.exitFullscreen()
    else tileRef.current?.requestFullscreen?.().catch(() => {})
  }

  const name = displayName || participant.name || 'Guest'
  return (
    <div ref={tileRef} className={`tile ${speaking && !screen ? 'speaking' : ''}`}>
      <video ref={videoRef} autoPlay playsInline muted
             className={screen ? 'screen' : isLocal ? 'mirror' : ''}
             style={{ display: videoOn ? 'block' : 'none' }} />
      {!screen && <audio ref={audioRef} autoPlay />}
      {!videoOn && <div className="tile-avatar"><Avatar name={name} size={96} /></div>}
      <div className="tile-label">
        {screen ? <Monitor size={14} /> : !micOn && <Mic off size={14} className="muted-ic" />}
        <span>{screen ? `${name}’s screen` : `${name}${isLocal ? ' (you)' : ''}`}</span>
      </div>
      {screen && (
        <div className="tile-corner">
          <button type="button" className="tile-btn" onClick={fullscreen} title="Full screen" aria-label="Full screen">
            <Expand size={16} />
          </button>
        </div>
      )}
    </div>
  )
}
