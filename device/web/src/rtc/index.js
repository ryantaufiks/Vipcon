// vipcon-rtc: the meeting engine as the rest of the web app sees it. Room.jsx, VideoTile.jsx,
// Panels.jsx, e2ee.js and stats.js use only this; the engine itself (LiveKit today) lives in
// ./livekit.js. Replacing the engine means a new file with the same exports, chosen here.
//
// createCall({ url, token, e2eeKey }) -> call
//   call.connect() / call.disconnect()
//   call.on(event, fn) -> off(). Events:
//     'change'          participants or their tracks changed (re-read call.participants())
//     'joined' (p)      someone joined          'screen-share' (p)  someone started sharing
//     'muted-by-host'   our microphone was muted by a host
//     'data' (message)  a JSON message from call.send()
//     'e2ee-error'      a stream could not be decrypted
//     'reconnecting' / 'reconnected'
//     'ended' (reason)  'removed' | 'ended' | 'duplicate' | 'lost' (not after our own disconnect)
//   call.participants() -> [participant]   (ourselves first)
//   call.micOn / cameraOn / screenOn, call.setMic(on, deviceId?), setCamera(on, deviceId?), setScreenShare(on)
//   call.send(message), call.sample() -> raw connection counters (see stats.js)
//
// participant: id, identity, name, isLocal, isHost, has(source), isOn(source), attach(source, el) -> stop,
//   onChange(fn) -> off; source is 'camera' | 'mic' | 'screen'.
export { createCall, e2eeSupported } from './livekit.js'
