const AUTH_KEY = 'vipcon-auth'
const USER_KEY = 'vipcon-user'

export function getToken() {
  return localStorage.getItem(AUTH_KEY)
}

export function getUsername() {
  return localStorage.getItem(USER_KEY) || ''
}

export function saveAuth(token, username) {
  localStorage.setItem(AUTH_KEY, token)
  localStorage.setItem(USER_KEY, username)
}

export function clearAuth() {
  localStorage.removeItem(AUTH_KEY)
  localStorage.removeItem(USER_KEY)
}

async function api(method, path, body, token) {
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers.Authorization = 'Bearer ' + token
  const res = await fetch('/api/v1' + path, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : 'Request failed'
    const err = new Error(detail)
    err.status = res.status
    throw err
  }
  return data
}

export async function joinRoom(room, identity, passcode) {
  return api('POST', '/join', { room, identity, passcode: passcode || null })
}

export async function hostToken(room, identity, token) {
  return api('POST', '/token', { room, identity }, token)
}

export async function lobbyStatus(room, identity, ticket) {
  const q = new URLSearchParams({ room, identity, ticket: ticket || '' })
  return api('GET', `/lobby/status?${q}`)
}

export async function login(username, password, totp) {
  return api('POST', '/login', { username, password, totp: totp || null })
}

export async function listMeetings(token) {
  return api('GET', '/meetings', undefined, token)
}

export async function createMeeting(token, data) {
  return api('POST', '/meetings', data, token)
}

export async function endMeeting(token, id) {
  return api('POST', `/meetings/${id}/end`, undefined, token)
}

export async function deleteMeeting(token, id) {
  return api('DELETE', `/meetings/${id}`, undefined, token)
}

export async function listUsers(token) {
  return api('GET', '/users', undefined, token)
}

export async function createUser(token, data) {
  return api('POST', '/users', data, token)
}

export async function deleteUser(token, id) {
  return api('DELETE', `/users/${id}`, undefined, token)
}

export async function meetingByRoom(room, token) {
  return api('GET', `/meetings/by-room/${room}`, undefined, token)
}

export async function listLobby(token, meetingId) {
  return api('GET', `/meetings/${meetingId}/lobby`, undefined, token)
}

export async function admitLobby(token, meetingId, reqId) {
  return api('POST', `/meetings/${meetingId}/lobby/${reqId}/admit`, undefined, token)
}

export async function rejectLobby(token, meetingId, reqId) {
  return api('POST', `/meetings/${meetingId}/lobby/${reqId}/reject`, undefined, token)
}

export async function kickParticipant(token, meetingId, identity) {
  return api('POST', `/meetings/${meetingId}/moderate/kick`, { identity }, token)
}

export async function muteParticipant(token, meetingId, identity, muted) {
  return api('POST', `/meetings/${meetingId}/moderate/mute`, { identity, muted }, token)
}

export async function muteAll(token, meetingId) {
  return api('POST', `/meetings/${meetingId}/moderate/mute-all`, {}, token)
}

export async function lockMeeting(token, meetingId, locked) {
  return api('POST', `/meetings/${meetingId}/lock`, { locked }, token)
}

export async function claimStatus() {
  return api('GET', '/claim/status')
}

export async function claimDevice(data) {
  return api('POST', '/claim', data)
}

export async function meetingsNow(key) {
  return api('GET', '/meetings/now' + (key ? '?k=' + encodeURIComponent(key) : ''))
}

export async function meetingInfo(room) {
  return api('GET', '/meeting-info?room=' + encodeURIComponent(room))
}

export async function me(token) {
  return api('GET', '/me', undefined, token)
}

export async function getSettings(token) {
  return api('GET', '/settings', undefined, token)
}

export async function saveSettings(token, data) {
  return api('POST', '/settings', data, token)
}

export async function changePassword(token, currentPassword, newPassword) {
  return api('POST', '/me/password', { current_password: currentPassword, new_password: newPassword }, token)
}

export async function resetUserPassword(token, id, newPassword) {
  return api('POST', `/users/${id}/password`, { new_password: newPassword }, token)
}

export async function recoveryStatus(token) {
  return api('GET', '/me/recovery-codes', undefined, token)
}

export async function newRecoveryCodes(token, password) {
  return api('POST', '/me/recovery-codes', { password }, token)
}

export async function recoveryReset(username, code, newPassword) {
  return api('POST', '/recovery/reset', { username, code, new_password: newPassword })
}

export async function screenReset(username, code, newPassword) {
  return api('POST', '/recovery/screen', { username, code, new_password: newPassword })
}

export async function securityEvents(token) {
  return api('GET', '/security/events', undefined, token)
}

export async function backupStatus(token) {
  return api('GET', '/backup', undefined, token)
}

export async function backupEnable(token, password) {
  return api('POST', '/backup/enable', { password }, token)
}

export async function backupRun(token) {
  return api('POST', '/backup/run', undefined, token)
}

export async function backupDisable(token, password) {
  return api('POST', '/backup/disable', { password }, token)
}

export async function backupRestore(token, backupKey, password) {
  return api('POST', '/backup/restore', { backup_key: backupKey, password }, token)
}

export async function totpSetup(token) {
  return api('POST', '/me/2fa/setup', undefined, token)
}

export async function totpEnable(token, code) {
  return api('POST', '/me/2fa/enable', { code }, token)
}

export async function totpDisable(token, password, code) {
  return api('POST', '/me/2fa/disable', { password, code }, token)
}

export async function resetUser2fa(token, id) {
  return api('POST', `/users/${id}/2fa/reset`, undefined, token)
}

export async function deviceHealth(token) {
  return api('GET', '/health', undefined, token)
}
