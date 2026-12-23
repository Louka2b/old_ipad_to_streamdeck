"""
Per-App PipeWire Audio Mixer + Discord Voice Participants RPC + Cider 4 Now Playing.
- Zero external dependencies beyond Python stdlib + optional Pillow for album art resizing.
"""

import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

IS_WINDOWS = (sys.platform == "win32")
if IS_WINDOWS:
    import win_backend

try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    HAS_PIL = False

if IS_WINDOWS:
    _OD_SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "opendeck", "settings")
else:
    _OD_SETTINGS_DIR = os.path.expanduser("~/.config/opendeck/settings")

DISCORD_SETTINGS_PATH = os.path.join(_OD_SETTINGS_DIR, "me.amankhanna.oadiscord.sdPlugin.json")
CIDER_SETTINGS_PATH = os.path.join(_OD_SETTINGS_DIR, "sh.cider.streamdeck.sdPlugin.json")


# ---------------------------------------------------------------------------
# 1. Per-App PipeWire Mixer (only apps outputting sound) + App Icon Resolver
# ---------------------------------------------------------------------------
_app_icon_cache = {}  # icon_key -> png bytes (or b"" if not found)
_icon_index_built = False
_icon_index = {}  # lowercase stem -> file path


def _build_icon_index():
    global _icon_index_built
    if _icon_index_built:
        return
    _icon_index_built = True
    dirs = [
        "/usr/share/icons/hicolor/64x64/apps",
        "/usr/share/icons/hicolor/48x48/apps",
        "/usr/share/icons/hicolor/128x128/apps",
        "/usr/share/icons/hicolor/256x256/apps",
        "/usr/share/icons/hicolor/96x96/apps",
        "/usr/share/pixmaps",
        "/var/lib/flatpak/exports/share/icons/hicolor/64x64/apps",
        "/var/lib/flatpak/exports/share/icons/hicolor/128x128/apps",
        "/var/lib/flatpak/exports/share/icons/hicolor/256x256/apps",
        os.path.expanduser("~/.local/share/icons/hicolor/64x64/apps"),
        os.path.expanduser("~/.local/share/icons/hicolor/96x96/apps"),
        os.path.expanduser("~/.local/share/icons/hicolor/128x128/apps"),
        os.path.expanduser("~/.local/share/icons/hicolor/256x256/apps"),
    ]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        try:
            for fn in os.listdir(d):
                if fn.lower().endswith(".png"):
                    stem = fn[:-4].lower()
                    if stem not in _icon_index:
                        _icon_index[stem] = os.path.join(d, fn)
        except Exception:
            pass


def _resolve_app_icon(app_name, binary_name="", icon_name=""):
    key = re.sub(r"[^a-z0-9_.-]+", "_", (app_name or binary_name or icon_name or "app").lower()).strip("_") or "app"
    if key in _app_icon_cache:
        return key

    _build_icon_index()
    cands = []
    for raw in (icon_name, binary_name, app_name):
        if not raw:
            continue
        low = raw.strip().lower()
        cands.append(low)
        if "." in low:
            cands.append(low.split(".")[-1])
        if " " in low:
            cands.append(low.split()[0])
    # Helpful aliases for common desktop/browser/voice apps
    joined = " ".join(cands)
    if "discord" in joined or "webrtc" in joined:
        cands.insert(0, "discord")
    if "cider" in joined:
        cands.insert(0, "cider")
    if "obs" in joined:
        cands.insert(0, "com.obsproject.studio")
    if "firefox" in joined:
        cands.insert(0, "firefox")
    if "chrome" in joined or "chromium" in joined:
        cands.extend(["google-chrome", "chromium", "chromium-browser"])
    if "brave" in joined:
        cands.insert(0, "brave-browser")
    if "steam" in joined:
        cands.insert(0, "steam")
    if "vlc" in joined:
        cands.insert(0, "vlc")
    if "spotify" in joined:
        cands.insert(0, "spotify")

    found_path = None
    for c in cands:
        if c in _icon_index:
            found_path = _icon_index[c]
            break
    if not found_path:
        for c in cands:
            if len(c) < 3:
                continue
            for stem, p in _icon_index.items():
                if c in stem:
                    found_path = p
                    break
            if found_path:
                break

    png_bytes = b""
    if found_path and os.path.isfile(found_path):
        try:
            if HAS_PIL:
                im = Image.open(found_path).convert("RGBA")
                im.thumbnail((40, 40), Image.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format="PNG", optimize=True)
                png_bytes = buf.getvalue()
            else:
                with open(found_path, "rb") as f:
                    png_bytes = f.read()
        except Exception:
            png_bytes = b""
    _app_icon_cache[key] = png_bytes
    return key


def get_cached_app_icons():
    return {k: v for k, v in _app_icon_cache.items() if v}


class DiscordSoundboardMuter:
    """Mutes Discord's Electron/Chromium audio streams (Soundboard & SFX) while keeping WEBRTC VoiceEngine untouched."""
    def __init__(self):
        self.muted = False
        self._lock = threading.Lock()
        self._started = False

    def _ensure_watcher(self):
        if self._started or not shutil.which("pactl"):
            return
        self._started = True
        threading.Thread(target=self._watch_loop, daemon=True).start()

    def _apply_now(self, mute_state):
        if not shutil.which("pactl"):
            return
        try:
            out = subprocess.check_output(
                ["pactl", "list", "sink-inputs"], stderr=subprocess.DEVNULL, timeout=1.0
            ).decode("utf-8", "replace")
            cur_id = None
            cur_app = ""
            cur_bin = ""
            targets = []

            def _check():
                if cur_id is None:
                    return
                # Discord Soundboard / Electron audio uses binary "Discord" (or discord)
                # while voice chat uses application.name == "WEBRTC VoiceEngine"
                is_discord = ("discord" in cur_bin.lower()) or ("discord" in cur_app.lower())
                is_voice = ("webrtc" in cur_app.lower())
                if is_discord and not is_voice:
                    targets.append(cur_id)

            for line in out.splitlines():
                s = line.strip()
                if s.startswith("Sink Input #"):
                    _check()
                    cur_id = s.split("#", 1)[1].strip()
                    cur_app = ""
                    cur_bin = ""
                elif s.startswith("application.name ="):
                    cur_app = s.split("=", 1)[1].strip().strip('"')
                elif s.startswith("application.process.binary ="):
                    cur_bin = s.split("=", 1)[1].strip().strip('"')
            _check()

            flag = "1" if mute_state else "0"
            for sid in targets:
                subprocess.run(
                    ["pactl", "set-sink-input-mute", str(sid), flag],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.6
                )
        except Exception:
            pass

    def _watch_loop(self):
        while True:
            try:
                p = subprocess.Popen(
                    ["pactl", "subscribe"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
                )
                for line in p.stdout:
                    if self.muted and "sink-input" in line and ("'new'" in line or "'change'" in line):
                        self._apply_now(True)
            except Exception:
                time.sleep(2.0)

    def toggle(self):
        with self._lock:
            self.muted = not self.muted
            st = self.muted
        self._ensure_watcher()
        self._apply_now(st)
        return st


def read_mixer_apps():
    if IS_WINDOWS:
        return win_backend.read_mixer_apps()
    apps = []
    if not shutil.which("pactl"):
        return apps

    # Application playback streams
    try:
        out = subprocess.check_output(
            ["pactl", "list", "sink-inputs"], stderr=subprocess.DEVNULL, timeout=1.0
        ).decode("utf-8", "replace")
        cur = None

        def _flush(item):
            if item and not item.get("_internal"):
                nm = item.get("name") or f"App #{item['id']}"
                ikey = _resolve_app_icon(nm, item.get("_bin", ""), item.get("_icon", ""))
                apps.append({
                    "id": item["id"],
                    "name": nm,
                    "iconKey": ikey,
                    "volume": item.get("volume", 100),
                    "muted": item.get("muted", False),
                    "isMic": False,
                })

        for line in out.splitlines():
            s = line.strip()
            if s.startswith("Sink Input #"):
                _flush(cur)
                try:
                    sid = int(s.split("#", 1)[1].strip())
                except Exception:
                    sid = 0
                cur = {"id": sid, "volume": 100, "muted": False, "_internal": False, "_bin": "", "_icon": ""}
            elif cur is not None:
                if s.startswith("Mute:"):
                    cur["muted"] = "yes" in s.lower()
                elif s.startswith("Volume:"):
                    m = re.search(r"(\d+)%", s)
                    if m:
                        cur["volume"] = min(150, int(m.group(1)))
                elif s.startswith("application.name ="):
                    val = s.split("=", 1)[1].strip().strip('"')
                    if val:
                        if val == "WEBRTC VoiceEngine":
                            val = "Discord (Voix)"
                        cur["name"] = val
                elif s.startswith("application.process.binary ="):
                    cur["_bin"] = s.split("=", 1)[1].strip().strip('"')
                elif s.startswith("application.icon_name ="):
                    cur["_icon"] = s.split("=", 1)[1].strip().strip('"')
                elif s.startswith("media.name ="):
                    val = s.split("=", 1)[1].strip().strip('"')
                    if "Sortie Virtuelle" in val or "audio_duplique" in val:
                        cur["_internal"] = True
                    elif not cur.get("name") and val:
                        cur["name"] = val
        _flush(cur)
    except Exception:
        pass
    return apps[:10]


def set_app_volume(app_id, volume_pct, toggle_mute=False):
    if IS_WINDOWS:
        win_backend.set_app_volume(app_id, volume_pct, toggle_mute=toggle_mute)
        return
    if not shutil.which("pactl"):
        return
    try:
        if app_id == 0xFFFFFFFF:
            if toggle_mute:
                subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
            else:
                v = max(0, min(150, int(volume_pct)))
                subprocess.run(["pactl", "set-source-volume", "@DEFAULT_SOURCE@", f"{v}%"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
        else:
            if toggle_mute:
                subprocess.run(["pactl", "set-sink-input-mute", str(app_id), "toggle"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
            else:
                v = max(0, min(150, int(volume_pct)))
                subprocess.run(["pactl", "set-sink-input-volume", str(app_id), f"{v}%"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 2. Discord Voice Channel Participants (Local RPC IPC) + Avatar Cache
# ---------------------------------------------------------------------------
_discord_avatar_cache = {}
_discord_avatar_fetching = set()


def _fetch_discord_avatar_async(uid, avatar_hash):
    if uid in _discord_avatar_cache or uid in _discord_avatar_fetching:
        return
    _discord_avatar_fetching.add(uid)

    def _run():
        try:
            if avatar_hash:
                url = f"https://cdn.discordapp.com/avatars/{uid}/{avatar_hash}.png?size=64"
            else:
                idx = (int(uid) >> 22) % 6 if uid.isdigit() else 0
                url = f"https://cdn.discordapp.com/embed/avatars/{idx}.png"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4.0) as r:
                raw = r.read()
            if HAS_PIL:
                im = Image.open(io.BytesIO(raw)).convert("RGBA")
                im.thumbnail((48, 48), Image.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format="PNG", optimize=True)
                raw = buf.getvalue()
            _discord_avatar_cache[uid] = raw
        except Exception:
            _discord_avatar_cache[uid] = b""
        finally:
            _discord_avatar_fetching.discard(uid)

    threading.Thread(target=_run, daemon=True).start()


def get_cached_discord_avatars():
    return {k: v for k, v in _discord_avatar_cache.items() if v}


class DiscordVoiceClient:
    def __init__(self):
        self.lock = threading.Lock()
        self.sock = None
        self.self_user_id = None
        self.last_connect_try = 0.0
        self.channel_name = ""
        self.users = []
        self.saved_vols = {}

    def _find_ipc_path(self):
        if IS_WINDOWS:
            for i in range(10):
                p = rf"\\.\pipe\discord-ipc-{i}"
                if os.path.exists(p):
                    return p
            return None
        runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        for p in (
            os.path.join(runtime, "discord-ipc-0"),
            os.path.join(runtime, "discord-ipc-1"),
            "/tmp/discord-ipc-0",
        ):
            if os.path.exists(p):
                return p
        return None

    def _load_creds(self):
        if not os.path.isfile(DISCORD_SETTINGS_PATH):
            return None, None
        try:
            d = json.load(open(DISCORD_SETTINGS_PATH, "r", encoding="utf-8"))
            cid = d.get("clientId")
            tok = d.get("accessToken")
            if cid and tok:
                return cid, tok
        except Exception:
            pass
        return None, None

    def _send(self, op, obj):
        b = json.dumps(obj).encode("utf-8")
        pkt = struct.pack("<II", op, len(b)) + b
        if IS_WINDOWS:
            self.sock.write(pkt)
            self.sock.flush()
        else:
            self.sock.sendall(pkt)

    def _recv(self):
        if IS_WINDOWS:
            hdr = self.sock.read(8)
            if not hdr or len(hdr) < 8:
                raise ConnectionError("Discord IPC closed")
            op, ln = struct.unpack("<II", hdr)
            body = self.sock.read(ln)
            if not body or len(body) < ln:
                raise ConnectionError("Discord IPC body closed")
            return op, json.loads(body.decode("utf-8", "replace"))
        hdr = b""
        while len(hdr) < 8:
            c = self.sock.recv(8 - len(hdr))
            if not c:
                raise ConnectionError("Discord IPC closed")
            hdr += c
        op, ln = struct.unpack("<II", hdr)
        body = b""
        while len(body) < ln:
            c = self.sock.recv(ln - len(body))
            if not c:
                raise ConnectionError("Discord IPC body closed")
            body += c
        return op, json.loads(body.decode("utf-8", "replace"))

    def _close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def _ensure_connected(self):
        if self.sock:
            return True
        now = time.time()
        if now - self.last_connect_try < 5.0:
            return False
        self.last_connect_try = now
        ipc = self._find_ipc_path()
        cid, tok = self._load_creds()
        if not ipc or not cid or not tok:
            return False
        try:
            if IS_WINDOWS:
                self.sock = open(ipc, "r+b", buffering=0)
            else:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(2.5)
                s.connect(ipc)
                self.sock = s
            self._send(0, {"v": 1, "client_id": cid})
            _, ready = self._recv()
            user = (ready.get("data") or {}).get("user") or {}
            self.self_user_id = user.get("id")
            self._send(1, {"cmd": "AUTHENTICATE", "args": {"access_token": tok}, "nonce": str(uuid.uuid4())})
            _, auth = self._recv()
            if auth.get("evt") == "ERROR":
                self._close()
                return False
            return True
        except Exception:
            self._close()
            return False

    def poll_voice_channel(self):
        with self.lock:
            if not self._ensure_connected():
                self.channel_name = ""
                self.users = []
                return {"channel": "", "users": []}
            try:
                nonce = str(uuid.uuid4())
                self._send(1, {"cmd": "GET_SELECTED_VOICE_CHANNEL", "args": {}, "nonce": nonce})
                _, resp = self._recv()
                data = resp.get("data")
                if not isinstance(data, dict):
                    self.channel_name = ""
                    self.users = []
                else:
                    self.channel_name = data.get("name") or ""
                    out_users = []
                    for vs in (data.get("voice_states") or []):
                        u = vs.get("user") or {}
                        uid = str(u.get("id") or "")
                        if not uid or uid == self.self_user_id:
                            continue
                        name = vs.get("nick") or u.get("global_name") or u.get("username") or uid
                        vol = int(round(float(vs.get("volume", 100))))
                        _fetch_discord_avatar_async(uid, u.get("avatar"))
                        out_users.append({
                            "id": uid,
                            "name": name,
                            "volume": max(0, min(200, vol)),
                            "mute": bool(vs.get("mute", False)),
                        })
                    self.users = out_users[:12]
            except Exception:
                self._close()
                self.channel_name = ""
                self.users = []
            return {"channel": self.channel_name, "users": list(self.users)}

    def set_user_voice(self, user_id, volume=None, toggle_mute=False):
        with self.lock:
            if not self._ensure_connected():
                return
            try:
                uid = str(user_id)
                args = {"user_id": uid}
                if toggle_mute:
                    cur_mute = False
                    cur_vol = 100
                    target_u = None
                    for u in self.users:
                        if u["id"] == uid:
                            target_u = u
                            cur_mute = bool(u["mute"])
                            cur_vol = int(u["volume"])
                            break
                    if (not cur_mute) and cur_vol > 0:
                        self.saved_vols[uid] = cur_vol
                        new_mute = True
                        new_vol = 0
                    else:
                        new_mute = False
                        new_vol = self.saved_vols.get(uid, 100) or 100
                    if target_u is not None:
                        target_u["mute"] = new_mute
                        target_u["volume"] = new_vol
                    args["mute"] = new_mute
                    args["volume"] = new_vol
                elif volume is not None:
                    v = max(0, min(200, int(volume)))
                    if v > 0:
                        self.saved_vols[uid] = v
                    args["volume"] = v
                    args["mute"] = (v == 0)
                    for u in self.users:
                        if u["id"] == uid:
                            u["volume"] = v
                            u["mute"] = (v == 0)
                            break
                self._send(1, {"cmd": "SET_USER_VOICE_SETTINGS", "args": args, "nonce": str(uuid.uuid4())})
                self._recv()
            except Exception:
                self._close()


# ---------------------------------------------------------------------------
# 3. Cider 4 Now Playing + Album Artwork Cache
# ---------------------------------------------------------------------------
class CiderNowPlaying:
    def __init__(self):
        self.last_art_url = ""
        self.art_bytes = b""
        self.info = {"title": "", "artist": "", "album": ""}
        self._active_mpris_bus = ""
        self._dbus_bus = None

    def _get_token(self):
        """Token Cider : variable CIDER_TOKEN, fichier ~/.config/ipad-streamdeck/cider_token, ou reglages du plugin OpenDeck Cider."""
        env = os.environ.get("CIDER_TOKEN", "").strip()
        if env:
            return env
        own = os.path.join(os.path.expanduser("~"), ".config", "ipad-streamdeck", "cider_token")
        try:
            if os.path.isfile(own):
                t = open(own, "r", encoding="utf-8").read().strip()
                if t:
                    return t
        except Exception:
            pass
        if not os.path.isfile(CIDER_SETTINGS_PATH):
            return ""
        try:
            return json.load(open(CIDER_SETTINGS_PATH, "r", encoding="utf-8")).get("token", "")
        except Exception:
            return ""

    def _headers(self):
        tok = self._get_token()
        return {"apptoken": tok} if tok else {}

    _SMTC_LOOP_PS = r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  function Await($op,$type){ $t=$asTask.MakeGenericMethod($type); $n=$t.Invoke($null,@($op)); $n.Wait(-1) | Out-Null; $n.Result }
  [void][Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
  [void][Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime]
  $mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
  $lastKey = ''
  while ($true) {
    $s = $mgr.GetCurrentSession()
    if ($s) {
      $p = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
      $t = [string]$p.Title
      $a = [string]$p.Artist
      $al = [string]$p.AlbumTitle
      $key = "$t|$a|$al"
      if ($key -ne $lastKey) {
        $lastKey = $key
        $art = ''
        try {
          if ($p.Thumbnail) {
            $st = Await ($p.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
            $ms = New-Object System.IO.MemoryStream
            [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($st).CopyTo($ms)
            $art = [Convert]::ToBase64String($ms.ToArray())
          }
        } catch {}
        @{title=$t; artist=$a; album=$al; art=$art} | ConvertTo-Json -Compress
      }
    } elseif ($lastKey -ne '') {
      $lastKey = ''
      '{"title":"","artist":"","album":"","art":""}'
    }
    Start-Sleep -Milliseconds 2000
  }
} catch {}
"""

    def _ensure_smtc_watcher(self):
        if not IS_WINDOWS or getattr(self, "_smtc_started", False):
            return
        self._smtc_started = True
        self._smtc_lock = threading.Lock()
        self._smtc_info = {"title": "", "artist": "", "album": ""}
        self._smtc_new_art = None

        def _watch():
            import base64
            while True:
                proc = None
                try:
                    proc = subprocess.Popen(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", self._SMTC_LOOP_PS],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        creationflags=0x08000000,
                    )
                    for raw_line in proc.stdout:
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line.startswith("{"):
                            continue
                        try:
                            d = json.loads(line)
                        except Exception:
                            continue
                        info = {"title": d.get("title") or "", "artist": d.get("artist") or "", "album": d.get("album") or ""}
                        b64 = d.get("art") or ""
                        art_raw = None
                        if b64:
                            try:
                                raw = base64.b64decode(b64)
                                if HAS_PIL:
                                    im = Image.open(io.BytesIO(raw)).convert("RGB")
                                    im.thumbnail((200, 200))
                                    buf = io.BytesIO()
                                    im.save(buf, format="JPEG", quality=85)
                                    raw = buf.getvalue()
                                art_raw = raw
                            except Exception:
                                art_raw = None
                        with self._smtc_lock:
                            self._smtc_info = info
                            if art_raw:
                                self.art_bytes = art_raw
                                self._smtc_new_art = art_raw
                except Exception:
                    pass
                finally:
                    if proc is not None:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                time.sleep(5.0)

        threading.Thread(target=_watch, daemon=True).start()

    def _poll_smtc(self):
        """Windows : musique en cours via watcher SMTC persistant (zero respawn PowerShell)."""
        if not IS_WINDOWS:
            return None
        self._ensure_smtc_watcher()
        with self._smtc_lock:
            self.info = dict(self._smtc_info)
            art = self._smtc_new_art
            self._smtc_new_art = None
            return art

    def _load_artwork(self, art_url):
        """Fetch/decode artwork from http(s)://, file://, or data:image/... URI -> 200x200 JPEG bytes."""
        if not art_url or art_url == self.last_art_url:
            return None
        art_url_clean = art_url.replace("{w}", "200").replace("{h}", "200")
        raw = None
        try:
            if art_url_clean.startswith(("http://", "https://")):
                req = urllib.request.Request(art_url_clean, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=3.0) as ar:
                    raw = ar.read()
            elif art_url_clean.startswith("file://"):
                from urllib.parse import unquote, urlparse
                fpath = unquote(urlparse(art_url_clean).path)
                if os.path.isfile(fpath):
                    with open(fpath, "rb") as f:
                        raw = f.read()
            elif art_url_clean.startswith("data:") and "," in art_url_clean:
                import base64
                raw = base64.b64decode(art_url_clean.split(",", 1)[1])
        except Exception:
            raw = None
        if not raw:
            return None
        try:
            if HAS_PIL:
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((200, 200))
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=85)
                raw = buf.getvalue()
            self.last_art_url = art_url
            self.art_bytes = raw
            return raw
        except Exception:
            return None

    def _poll_mpris_linux(self):
        """Linux: query all MPRIS2 players on D-Bus (Brave/YouTube, Chromium, Firefox, Cider, Spotify, VLC...)."""
        if IS_WINDOWS:
            return None
        try:
            import dbus
        except Exception:
            return None
        try:
            if self._dbus_bus is None:
                self._dbus_bus = dbus.SessionBus()
            bus = self._dbus_bus
            dbus_obj = bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus")
            names = dbus.Interface(dbus_obj, "org.freedesktop.DBus").ListNames(timeout=0.5)
        except Exception:
            self._dbus_bus = None
            return None

        mpris_names = [str(n) for n in names if str(n).startswith("org.mpris.MediaPlayer2.")]
        if not mpris_names:
            self._active_mpris_bus = ""
            return None

        players = []
        for bus_name in mpris_names:
            try:
                obj = bus.get_object(bus_name, "/org/mpris/MediaPlayer2")
                props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
                status = str(props.Get("org.mpris.MediaPlayer2.Player", "PlaybackStatus", timeout=0.4))
                meta = props.Get("org.mpris.MediaPlayer2.Player", "Metadata", timeout=0.4)
                try:
                    identity = str(props.Get("org.mpris.MediaPlayer2", "Identity", timeout=0.3))
                except Exception:
                    identity = bus_name.split(".")[3] if len(bus_name.split(".")) > 3 else ""
                title = str(meta.get("xesam:title", "") or "").strip()
                raw_artist = meta.get("xesam:artist", "")
                if isinstance(raw_artist, (list, tuple)):
                    artist = ", ".join(str(a) for a in raw_artist if str(a).strip())
                else:
                    artist = str(raw_artist or "").strip()
                album = str(meta.get("xesam:album", "") or "").strip()
                art_url = str(meta.get("mpris:artUrl", "") or "").strip()
                if not artist and identity:
                    artist = identity
                if not album and identity and identity.lower() != artist.lower():
                    album = identity
                players.append({
                    "bus": bus_name,
                    "status": status,
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "art_url": art_url,
                })
            except Exception:
                continue

        if not players:
            return None

        # Priority: Playing (prefer non-cider or currently active if multiple), then previously active paused, then any paused with title
        playing = [p for p in players if p["status"] == "Playing" and p["title"]]
        chosen = None
        if playing:
            # Prefer a playing player that matches active or is newly playing (e.g. YouTube while Cider paused)
            non_cider = [p for p in playing if "cider" not in p["bus"].lower()]
            if non_cider:
                chosen = non_cider[0]
            else:
                chosen = playing[0]
        else:
            with_title = [p for p in players if p["title"]]
            if with_title:
                for p in with_title:
                    if p["bus"] == self._active_mpris_bus:
                        chosen = p
                        break
                if chosen is None:
                    chosen = with_title[0]

        if not chosen:
            return None

        self._active_mpris_bus = chosen["bus"]
        return chosen

    def poll(self):
        """Returns (info_dict, new_artwork_bytes_or_None)."""
        # Linux: universal MPRIS2 (YouTube/Brave/Chromium/Firefox/Spotify/VLC/Cider)
        if not IS_WINDOWS:
            mpris = self._poll_mpris_linux()
            if mpris:
                self.info = {
                    "title": mpris["title"],
                    "artist": mpris["artist"],
                    "album": mpris["album"],
                }
                new_art = self._load_artwork(mpris["art_url"])
                if new_art or "cider" not in mpris["bus"].lower():
                    return self.info, new_art
                # If Cider is active on MPRIS2 without artUrl, fall through to Cider HTTP for artwork

        now = time.monotonic()
        cider_next = getattr(self, "_cider_next_try", 0.0)
        if now >= cider_next:
            try:
                req = urllib.request.Request(
                    "http://127.0.0.1:10767/api/v2/playback/now-playing",
                    headers=self._headers(),
                )
                with urllib.request.urlopen(req, timeout=0.6) as r:
                    d = json.loads(r.read().decode("utf-8")).get("data") or {}
                title = d.get("name") or ""
                artist = d.get("artistName") or ""
                album = d.get("albumName") or ""
                self.info = {"title": title, "artist": artist, "album": album}

                art_url = ((d.get("artwork") or {}).get("url") or "").replace("{w}", "200").replace("{h}", "200")
                new_art = self._load_artwork(art_url)
                if not title:
                    new_art = self._poll_smtc() or new_art
                return self.info, new_art
            except Exception:
                # Back off 20s on Windows when Cider isn't running to avoid TCP refused stalls
                self._cider_next_try = time.monotonic() + (20.0 if IS_WINDOWS else 2.0)
        return self.info, self._poll_smtc()

    def control(self, action):
        """Send playback command ('previous', 'playpause', 'next') to active MPRIS2 player, Cider 4, or playerctl."""
        if action not in ("previous", "playpause", "next"):
            return False
        # Linux: control the active MPRIS2 player directly via D-Bus (works for YouTube, Cider, Spotify, VLC...)
        if not IS_WINDOWS:
            try:
                import dbus
                bus = self._dbus_bus or dbus.SessionBus()
                self._dbus_bus = bus
                target = self._active_mpris_bus
                if not target:
                    m = self._poll_mpris_linux()
                    if m:
                        target = m["bus"]
                if target:
                    method = {"previous": "Previous", "playpause": "PlayPause", "next": "Next"}[action]
                    obj = bus.get_object(target, "/org/mpris/MediaPlayer2")
                    iface = dbus.Interface(obj, "org.mpris.MediaPlayer2.Player")
                    getattr(iface, method)(timeout=0.8)
                    return True
            except Exception:
                pass
        cider_ep = "toggle" if action == "playpause" else action
        if True:
            try:
                hdrs = dict(self._headers())
                hdrs["Content-Type"] = "application/json"
                req = urllib.request.Request(
                    f"http://127.0.0.1:10767/api/v2/playback/{cider_ep}",
                    data=b"{}",
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=1.5) as r:
                    if 200 <= r.status < 300:
                        return True
            except Exception:
                pass
        # Windows : touches multimedia globales
        if IS_WINDOWS:
            try:
                import ctypes
                vk = {"previous": 0xB1, "playpause": 0xB3, "next": 0xB0}[action]
                ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
                ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
                return True
            except Exception:
                pass
        # Fallback to MPRIS via playerctl
        pctl = shutil.which("playerctl")
        if pctl:
            p_act = "play-pause" if action == "playpause" else action
            try:
                subprocess.run([pctl, p_act], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
                return True
            except Exception:
                pass
        return False

    _queue_art_cache = {}
    _queue_art_fetching = set()

    @classmethod
    def _fetch_queue_art_async(cls, art_key, url, on_ready=None):
        if not art_key or not url or art_key in cls._queue_art_cache or art_key in cls._queue_art_fetching:
            return
        cls._queue_art_fetching.add(art_key)

        def _run():
            try:
                small_url = re.sub(r"\{w\}x\{h\}", "100x100", url)
                small_url = re.sub(r"\d+x\d+bb\.(png|jpg|webp)", "100x100bb.jpg", small_url)
                req = urllib.request.Request(small_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=3.5) as r:
                    raw = r.read()
                if HAS_PIL:
                    im = Image.open(io.BytesIO(raw)).convert("RGB")
                    im.thumbnail((48, 48), Image.BILINEAR)
                    buf = io.BytesIO()
                    im.save(buf, format="JPEG", quality=82, optimize=False)
                    raw = buf.getvalue()
                cls._queue_art_cache[art_key] = raw
                if on_ready:
                    on_ready(art_key, raw)
            except Exception:
                cls._queue_art_cache[art_key] = b""
            finally:
                cls._queue_art_fetching.discard(art_key)

        threading.Thread(target=_run, daemon=True).start()

    def get_queue(self, limit=15, on_art_ready=None):
        """Fetch current + upcoming songs from Cider 4 v2 queue API with async album covers."""
        hdrs = self._headers()
        pos = 0
        total = 0
        try:
            req = urllib.request.Request("http://127.0.0.1:10767/api/v2/queue/position", headers=hdrs)
            with urllib.request.urlopen(req, timeout=1.5) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
                inner = d.get("data") or d
                pos = int(inner.get("position", 0))
                total = int(inner.get("total", 0))
        except Exception:
            return {"online": False, "position": 0, "total": 0, "items": []}

        items = []
        try:
            offset = max(0, pos)
            req = urllib.request.Request(
                f"http://127.0.0.1:10767/api/v2/queue?offset={offset}&limit={int(limit)}",
                headers=hdrs,
            )
            with urllib.request.urlopen(req, timeout=2.0) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
                raw_items = (d.get("data") or {}).get("items") or d.get("items") or []
            for i, entry in enumerate(raw_items):
                tr = entry.get("track") or entry
                attrs = tr.get("attributes") or tr
                name = attrs.get("name") or attrs.get("title") or "Sans titre"
                artist = attrs.get("artistName") or attrs.get("artist") or ""
                dur_ms = int(attrs.get("durationInMillis") or 0)
                dur_str = ""
                if dur_ms > 0:
                    sec = dur_ms // 1000
                    dur_str = f"{sec // 60}:{sec % 60:02d}"
                art_url = ((attrs.get("artwork") or {}).get("url") or "").strip()
                art_key = ""
                if art_url:
                    import hashlib
                    art_key = hashlib.md5(art_url.encode("utf-8", "ignore")).hexdigest()[:10]
                    cached = self._queue_art_cache.get(art_key)
                    if cached:
                        if on_art_ready:
                            on_art_ready(art_key, cached)
                    else:
                        self._fetch_queue_art_async(art_key, art_url, on_ready=on_art_ready)
                idx = offset + i
                items.append({
                    "index": idx,
                    "title": str(name)[:70],
                    "artist": str(artist)[:55],
                    "duration": dur_str,
                    "artKey": art_key,
                    "current": (idx == pos),
                })
        except Exception:
            pass
        return {"online": True, "position": pos, "total": total, "items": items}

    def jump_to_queue(self, index):
        """Jump directly to a specific queue index in Cider 4."""
        try:
            hdrs = dict(self._headers())
            hdrs["Content-Type"] = "application/json"
            body = json.dumps({"index": int(index)}).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:10767/api/v2/queue/jump",
                data=body,
                headers=hdrs,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=1.5) as r:
                return 200 <= r.status < 300
        except Exception:
            return False
