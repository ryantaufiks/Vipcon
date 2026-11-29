"""The media engine layer (LiveKit). The only backend module that knows LiveKit: its tokens, its
Twirp API and the shape of its rooms and participants. The rest of the app uses the neutral
functions below (join_token, verify_join_token, active_rooms, participants, close_room,
remove_participant, mute_participant, mute_all), so another engine would replace this file only.
The browser side has the same boundary in device/web/src/rtc/.
"""

import json
import os
import time

import jwt
import requests

LIVEKIT_HTTP = os.environ.get("LIVEKIT_HTTP", "http://127.0.0.1:7880")
# Where browsers connect (Caddy proxies /rtc on the device's own name, so this is rarely used).
LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
JOIN_TOKEN_TTL = 600  # short-lived: a removed guest's token soon stops working (LiveKit cannot revoke one)


def _read(path):
    with open(path) as f:
        return f.read().strip()


def _credentials():
    key = os.environ.get("LIVEKIT_API_KEY") or _read("/etc/appliance/livekit_key")
    secret = os.environ.get("LIVEKIT_API_SECRET") or _read("/etc/appliance/livekit_secret")
    return key, secret


# ---------------------------------------------------------------- join tokens

def join_token(identity, room, moderator):
    """What a browser needs to join `room` as `identity`: {"token", "ws_url"}. Moderators (the
    meeting's host or the Client Admin) may mute and remove others."""
    key, secret = _credentials()
    now = int(time.time())
    payload = {
        "iss": key,
        "sub": identity,
        "nbf": now,
        # LiveKit hands connected people fresh tokens, so a short lifetime costs nothing.
        "exp": now + JOIN_TOKEN_TTL,
        "metadata": json.dumps({"room": room, "host": bool(moderator)}),
        "video": {
            "roomJoin": True,
            "room": room,
            "canPublish": True,
            "canSubscribe": True,
            "canPublishData": True,
            "roomAdmin": bool(moderator),
        },
    }
    return {"token": jwt.encode(payload, secret, algorithm="HS256"), "ws_url": LIVEKIT_URL}


def verify_join_token(token, max_age):
    """(room, identity) if `token` is a join token this device issued at most `max_age` seconds ago,
    else None. An expired token still counts (the one a connected browser holds is refreshed by
    LiveKit, so the browser may only have the original)."""
    _, secret = _credentials()
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], options={"verify_exp": False, "verify_nbf": False})
    except jwt.PyJWTError:
        return None
    room, identity = (claims.get("video") or {}).get("room"), claims.get("sub")
    try:
        issued = float(claims.get("nbf") or 0)
    except (TypeError, ValueError):
        return None
    if not room or not identity or time.time() - issued > max_age:
        return None
    return str(room), str(identity)


def _admin_token(room, grants=None):
    key, secret = _credentials()
    now = int(time.time())
    payload = {
        "iss": key,
        "sub": "admin",
        "nbf": now,
        "exp": now + 300,
        "video": grants or {"roomJoin": True, "room": room, "roomAdmin": True},
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def _rpc(method, body, room, grants=None):
    token = _admin_token(room, grants)
    url = f"{LIVEKIT_HTTP}/twirp/livekit.RoomService/{method}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.post(url, json=body, headers=headers, timeout=10)
    if r.status_code != 200:
        raise Exception(f"{method} failed: {r.status_code} {r.text[:200]}")
    return r.json()


# ---------------------------------------------------------------- rooms and participants

def _int(obj, snake, camel):
    # Twirp JSON may use proto (snake_case) or JSON (camelCase) names; int64 come as strings.
    value = obj.get(snake, obj.get(camel))
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def active_rooms():
    """{room: {"participants": n, "started": unix}} for rooms with people in them right now."""
    out = {}
    for r in list_rooms():
        name = r.get("name")
        if not name:
            continue
        count = _int(r, "num_participants", "numParticipants")
        if count == 0:  # the room summary can lag; ask for the participants themselves
            try:
                count = len(list_participants(name).get("participants") or [])
            except Exception:
                count = 0
        if count > 0:
            out[name] = {"participants": count, "started": _int(r, "creation_time", "creationTime")}
    return out


def participants(room):
    """Who is in `room`: [{"identity", "host"}]."""
    return [{"identity": p.get("identity") or "", "host": _is_host(p)}
            for p in list_participants(room).get("participants") or []]


def list_rooms():
    """Rooms LiveKit currently has open, with their participant counts."""
    return _rpc("ListRooms", {}, None, grants={"roomList": True}).get("rooms", [])


def list_participants(room):
    return _rpc("ListParticipants", {"room": room}, room)


def delete_room(room):
    """Close the room: everyone still in it is disconnected."""
    return _rpc("DeleteRoom", {"room": room}, room, grants={"roomCreate": True})


def close_room(room):
    return delete_room(room)


def remove_participant(room, identity):
    return _rpc("RemoveParticipant", {"room": room, "identity": identity}, room)


def _mic(participant):
    """The participant's microphone track (not a screen share's audio), if they publish one."""
    tracks = participant.get("tracks", [])
    for t in tracks:
        if t.get("source") in ("MICROPHONE", 2):
            return t
    for t in tracks:  # older servers may leave the source out
        if t.get("type") in ("AUDIO", 1) and t.get("source") in (None, "UNKNOWN", 0):
            return t
    return None


def _is_host(participant):
    try:
        return bool(json.loads(participant.get("metadata") or "{}").get("host"))
    except ValueError:
        return False


def _mute(room, identity, track, muted=True):
    return _rpc("MutePublishedTrack", {"room": room, "identity": identity, "track_sid": track.get("sid"), "muted": muted}, room)


def mute_participant(room, identity, muted):
    for p in list_participants(room).get("participants", []):
        if p.get("identity") == identity:
            mic = _mic(p)
            if mic:
                return _mute(room, identity, mic, muted)
    raise Exception("microphone track not found")


def mute_all(room):
    """Mute every unmuted microphone except the hosts'. Returns how many were muted."""
    count = 0
    for p in list_participants(room).get("participants", []):
        mic = _mic(p)
        if mic and not mic.get("muted") and not _is_host(p):
            _mute(room, p.get("identity"), mic)
            count += 1
    return count
