#!/usr/bin/env python3
"""
iPad 1 (iOS 5.1.1) Ultra-Customizable Stream Deck Server + Native OpenDeck Bridge
- Serves iOS 5.1.1 Safari client at /
- Serves modern PC Visual Web Studio at /studio
- Connects natively to OpenDeck via com.ipad.streamdeck.sdPlugin (virtual hardware device)
- Zero mandatory external dependencies (optional Pillow for image optimization/WebP->PNG)
"""

import base64
import glob
import hashlib
import io
import json
import mimetypes
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

IS_WINDOWS = (sys.platform == "win32")
if not IS_WINDOWS:
    import fcntl
    import pty
    import termios
else:
    import win_backend

from web_ipad import IPAD_HTML
from web_studio import STUDIO_HTML
from web_home import HOME_HTML
from web_smarthome import SMARTHOME_HTML
from web_settings import SETTINGS_HTML
import smart_home
from usb_bridge import USBDeckBridge
from mixer_discord import DiscordVoiceClient, DiscordSoundboardMuter, CiderNowPlaying, read_mixer_apps, set_app_volume, get_cached_app_icons, get_cached_discord_avatars

try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    HAS_PIL = False

PORT = int(os.environ.get("STREAMDECK_PORT", "8765"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "deck_config.json")
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
PLUGIN_SRC_DIR = os.path.join(BASE_DIR, "opendeck_plugin", "com.ipad.streamdeck.sdPlugin")

os.makedirs(ASSETS_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Thread-safe In-Memory Config & Runtime State
# ---------------------------------------------------------------------------
_config_lock = threading.Lock()
_config_cache = None
_config_version = 1
_config_mtime = 0.0
_toggle_states = {}
_state_cond = threading.Condition()


def notify_state_change():
    with _state_cond:
        _state_cond.notify_all()


def load_config():
    global _config_cache, _config_version, _config_mtime
    with _config_lock:
        try:
            mt = os.path.getmtime(CONFIG_PATH)
        except OSError:
            mt = 0.0
        if _config_cache is None or mt != _config_mtime:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                _config_cache = json.load(f)
            _config_mtime = mt
            _config_version += 1
        return _config_cache


def save_config(cfg):
    global _config_cache, _config_version, _config_mtime
    with _config_lock:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp, CONFIG_PATH)
        _config_cache = cfg
        _config_mtime = os.path.getmtime(CONFIG_PATH)
        _config_version += 1
    notify_state_change()
    if USB_BRIDGE is not None:
        USB_BRIDGE.push_config()


# ---------------------------------------------------------------------------
# OpenDeck Bridge State (Long-Poll Queue + Live Button Images)
# ---------------------------------------------------------------------------
class OpenDeckState:
    def __init__(self):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.connected = False
        self.last_seen = 0.0
        self.device = {"id": "ip-ipad1", "name": "iPad Stream Deck", "rows": 3, "columns": 5}
        self.images_raw = {}      # str(position) -> (bytes, content_type)
        self.image_hashes = {}    # str(position) -> bytes digest of data_uri
        self.image_raw_hashes = {}  # str(position) -> bytes digest of decoded raw_bytes
        self.image_versions = {}  # str(position) -> int
        self.brightness = 100
        self.version = 1
        self.pending_events = []
        self.current_profile = "Default"
        self._optimistic_until = 0.0
        self._optimistic_cleared = True
        self._profile_meta_cache = {}  # profile -> (mtime, switch_targets, active_slots)
        self.scene_snapshots = {}      # profile -> {int(pos): raw_bytes}
        self._snap_dirty = False
        self._snap_last_save = 0.0
        self._snap_path = os.path.join(
            os.environ.get("APPDATA", os.path.expanduser("~")) if IS_WINDOWS else os.path.expanduser("~/.config"),
            "ipad-streamdeck",
            "scene_snapshots.json",
        )
        self._load_scene_snapshots()

    def _opendeck_profiles_dir(self):
        if IS_WINDOWS:
            return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "opendeck", "profiles")
        return os.path.expanduser("~/.config/opendeck/profiles")

    def _read_selected_profile(self):
        try:
            p = os.path.join(self._opendeck_profiles_dir(), "ip-ipad1.json")
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f).get("selected_profile") or "Default"
        except Exception:
            return self.current_profile or "Default"

    def _get_profile_meta(self, profile_name):
        p = os.path.join(self._opendeck_profiles_dir(), "ip-ipad1", f"{profile_name}.json")
        try:
            mt = os.path.getmtime(p)
        except OSError:
            return {}, None
        cached = self._profile_meta_cache.get(profile_name)
        if cached and cached[0] == mt:
            return cached[1], cached[2]
        targets = {}
        active = set()
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            for idx, slot in enumerate(data.get("keys", [])):
                if not slot:
                    continue
                active.add(idx)
                act_uuid = (slot.get("action") or {}).get("uuid", "")
                if act_uuid == "com.amansprojects.starterpack.switchprofile":
                    targets[idx] = (slot.get("settings") or {}).get("profile") or "Default"
                elif act_uuid == "opendeck.multiaction":
                    for child in slot.get("children") or []:
                        if (child.get("action") or {}).get("uuid") == "com.amansprojects.starterpack.switchprofile":
                            targets[idx] = (child.get("settings") or {}).get("profile") or "Default"
                            break
        except Exception:
            return {}, None
        self._profile_meta_cache[profile_name] = (mt, targets, active)
        return targets, active

    def _load_scene_snapshots(self):
        try:
            if not os.path.isfile(self._snap_path):
                return
            with open(self._snap_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            for prof, mapping in raw.items():
                if not isinstance(mapping, dict):
                    continue
                d = {}
                for k, v in mapping.items():
                    try:
                        d[int(k)] = base64.b64decode(v)
                    except Exception:
                        pass
                if d:
                    self.scene_snapshots[prof] = d
        except Exception:
            pass

    def _maybe_save_scene_snapshots(self):
        now = time.time()
        if not self._snap_dirty or (now - self._snap_last_save) < 2.0:
            return
        self._snap_dirty = False
        self._snap_last_save = now
        snap_copy = {
            prof: {str(k): base64.b64encode(v).decode("ascii") for k, v in m.items() if v}
            for prof, m in self.scene_snapshots.items()
        }
        def _write():
            try:
                os.makedirs(os.path.dirname(self._snap_path), exist_ok=True)
                tmp = self._snap_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(snap_copy, f)
                os.replace(tmp, self._snap_path)
            except Exception:
                pass
        threading.Thread(target=_write, daemon=True).start()

    def on_key_down(self, pos):
        """Instant 0ms optimistic scene switch when tapping a Switch Profile key."""
        img_items = None
        with self.lock:
            now = time.time()
            if now >= self._optimistic_until:
                self.current_profile = self._read_selected_profile()
            targets, _ = self._get_profile_meta(self.current_profile)
            target = targets.get(int(pos))
            if not target or target == self.current_profile:
                return
            snap = self.scene_snapshots.get(target)
            if not snap:
                return
            self.current_profile = target
            _, active_slots = self._get_profile_meta(target)
            total_slots = max(1, int(self.device.get("rows", 3)) * int(self.device.get("columns", 5)))
            self._optimistic_until = now + 1.5
            self._optimistic_cleared = False
            self.images_raw.clear()
            self.image_hashes.clear()
            self.image_raw_hashes.clear()
            img_items = []
            for p in range(total_slots):
                if (active_slots is None or p in active_slots) and p in snap and snap[p]:
                    rb = snap[p]
                    key = str(p)
                    self.images_raw[key] = (rb, "image/jpeg")
                    self.image_raw_hashes[key] = hashlib.blake2b(rb, digest_size=12).digest()
                    self.image_versions[key] = self.image_versions.get(key, 0) + 1
                    img_items.append((p, rb))
                else:
                    img_items.append((p, b""))
            self.version += 1
        if img_items and USB_BRIDGE is not None:
            USB_BRIDGE.push_od_batch(False, img_items)

    def sync_device_from_config(self, cfg):
        od = cfg.get("opendeck") or {}
        with self.lock:
            self.device["name"] = od.get("deviceName", self.device["name"])
            self.device["rows"] = int(od.get("rows", self.device["rows"]))
            self.device["columns"] = int(od.get("columns", self.device["columns"]))

    def is_connected(self):
        with self.lock:
            if self.connected and (time.time() - self.last_seen) > 35:
                self.connected = False
            return self.connected

    def push_event(self, ev):
        with self.cond:
            self.pending_events.append(ev)
            self.cond.notify_all()

    def pop_events_long_poll(self, timeout=15.0):
        with self.cond:
            self.connected = True
            self.last_seen = time.time()
            if not self.images_raw and not any(e.get("event") == "rerenderImages" for e in self.pending_events):
                self.pending_events.append({"event": "rerenderImages"})
            if not self.pending_events:
                self.cond.wait(timeout=timeout)
            self.last_seen = time.time()
            evs = list(self.pending_events)
            self.pending_events.clear()
            return evs, dict(self.device)

    def handle_bridge_event(self, payload):
        msgs = payload if isinstance(payload, list) else [payload]
        usb_actions = []
        changed = False
        with self.lock:
            self.last_seen = time.time()
            for msg in msgs:
                if not isinstance(msg, dict):
                    continue
                ev = msg.get("event")
                if ev == "bridgeConnected":
                    self.connected = True
                    if msg.get("rows"):
                        self.device["rows"] = int(msg["rows"])
                    if msg.get("columns"):
                        self.device["columns"] = int(msg["columns"])
                    if msg.get("name"):
                        self.device["name"] = msg["name"]
                    self.version += 1
                    changed = True
                elif ev == "bridgeDisconnected":
                    self.connected = False
                    self.version += 1
                    changed = True
                elif ev == "setBrightness":
                    self.connected = True
                    new_b = max(10, min(100, int(msg.get("brightness", 100))))
                    if new_b != self.brightness:
                        self.brightness = new_b
                        self.version += 1
                        changed = True
                elif ev == "setImage":
                    self.connected = True
                    pos = msg.get("position")
                    img = msg.get("image")
                    if pos is None and img is None:
                        if time.time() < self._optimistic_until:
                            # OpenDeck has now switched to the target profile!
                            # Accept subsequent setImage events, but suppress blank-flash CLEAR.
                            self._optimistic_cleared = True
                            continue
                        self._optimistic_cleared = True
                        self.current_profile = self._read_selected_profile()
                        if self.images_raw:
                            self.images_raw.clear()
                            self.image_hashes.clear()
                            self.image_raw_hashes.clear()
                            self.image_versions.clear()
                            self.version += 1
                            changed = True
                        usb_actions.append(("clear", None, None))
                    elif pos is not None:
                        if time.time() < self._optimistic_until and not self._optimistic_cleared:
                            # Ignore trailing setImage from the OLD scene (e.g. clicked key re-render)
                            # until OpenDeck sends CLEAR for the new scene!
                            continue
                        key = str(pos)
                        if img:
                            h = hashlib.blake2b(img.encode("latin1", "ignore"), digest_size=16).digest()
                            if self.image_hashes.get(key) == h:
                                continue
                            raw_bytes, ctype = decode_image_for_ios5(img)
                            if raw_bytes:
                                rh = hashlib.blake2b(raw_bytes, digest_size=12).digest()
                                # Save to scene snapshot for instant future switches
                                prof = self.current_profile or "Default"
                                psnap = self.scene_snapshots.setdefault(prof, {})
                                if psnap.get(int(pos)) != raw_bytes:
                                    psnap[int(pos)] = raw_bytes
                                    self._snap_dirty = True
                                self.image_hashes[key] = h
                                if self.image_raw_hashes.get(key) == rh:
                                    # iPad already shows this exact icon from optimistic replay!
                                    continue
                                self.images_raw[key] = (raw_bytes, ctype)
                                self.image_raw_hashes[key] = rh
                                self.image_versions[key] = self.image_versions.get(key, 0) + 1
                                self.version += 1
                                changed = True
                                usb_actions.append(("img", int(pos), raw_bytes))
                        else:
                            if key not in self.images_raw and key not in self.image_hashes and key not in self.image_raw_hashes:
                                continue
                            self.images_raw.pop(key, None)
                            self.image_hashes.pop(key, None)
                            self.image_raw_hashes.pop(key, None)
                            self.image_versions.pop(key, None)
                            self.version += 1
                            changed = True
                            usb_actions.append(("img", int(pos), b""))
            self._maybe_save_scene_snapshots()
        if usb_actions and USB_BRIDGE is not None:
            has_clear = False
            img_items = []
            for act in usb_actions:
                if act[0] == "clear":
                    has_clear = True
                    img_items.clear()
                else:
                    img_items.append((act[1], act[2]))
            USB_BRIDGE.push_od_batch(has_clear, img_items)
        if changed:
            notify_state_change()

    def get_image_bytes(self, pos_str):
        with self.lock:
            return self.images_raw.get(pos_str)

    def snapshot(self, since_version=-1):
        conn = self.is_connected()
        with self.lock:
            out = {
                "connected": conn,
                "device": dict(self.device),
                "brightness": self.brightness,
                "version": self.version,
            }
            if since_version != self.version:
                out["imageVersions"] = dict(self.image_versions)
            return out


OPENDECK = OpenDeckState()
USB_BRIDGE = None


_decoded_uri_cache = {}
_decoded_uri_order = []


def decode_image_for_ios5(data_uri):
    """Decode data URI to ultra-compact iOS 5.1.1-safe JPEG/PNG (cached by content hash)."""
    if not isinstance(data_uri, str) or "," not in data_uri:
        return None, None
    key = hashlib.blake2b(data_uri.encode("latin1", "ignore"), digest_size=12).digest()
    cached = _decoded_uri_cache.get(key)
    if cached is not None:
        return cached
    try:
        header, b64 = data_uri.split(",", 1)
        raw = base64.b64decode(b64)
        ctype = "image/png"
        if "image/jpeg" in header or "image/jpg" in header:
            ctype = "image/jpeg"
        elif "image/svg" in header:
            ctype = "image/svg+xml"
        elif "image/gif" in header:
            ctype = "image/gif"
        res = (raw, ctype)
        # Render crisp 180x180 (exact iPad button size) with LANCZOS + lossless PNG for sharp UI/text icons!
        if HAS_PIL and ctype != "image/svg+xml":
            im = Image.open(io.BytesIO(raw))
            if im.width > 180 or im.height > 180:
                im.thumbnail((180, 180), Image.LANCZOS)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (10, 11, 14))
                bg.paste(im, mask=im.split()[3])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            pbuf = io.BytesIO()
            im.save(pbuf, format="PNG", compress_level=4)
            png_bytes = pbuf.getvalue()
            if len(png_bytes) <= 28672:
                res = (png_bytes, "image/png")
            else:
                jbuf = io.BytesIO()
                im.save(jbuf, format="JPEG", quality=94, subsampling=0, optimize=False)
                res = (jbuf.getvalue(), "image/jpeg")
        _decoded_uri_cache[key] = res
        _decoded_uri_order.append(key)
        if len(_decoded_uri_order) > 512:
            old = _decoded_uri_order.pop(0)
            _decoded_uri_cache.pop(old, None)
        return res
    except Exception:
        return None, None


# ---------------------------------------------------------------------------
# Dynamic System Widgets (Cached every 2s, zero external deps)
# ---------------------------------------------------------------------------
_widget_cache = {"ts": 0.0, "values": {}, "sinks": [], "mixerApps": [], "discordVoice": {"channel": "", "users": []}, "nowPlaying": {"title": "", "artist": "", "album": ""}}
_prev_cpu = None
_prev_gpu_eng = None
_prev_net = None
_prev_disk = None
_ping_str = "Ping -- ms"
_clipboard_lock = threading.Lock()
_clipboard_history = []  # newest first, up to 5 text entries
DISCORD_VOICE = DiscordVoiceClient()
SOUNDBOARD_MUTER = DiscordSoundboardMuter()
CIDER_NP = CiderNowPlaying()


def _read_cpu_speed():
    if IS_WINDOWS:
        return win_backend.read_cpu_speed()
    try:
        freqs = []
        base = "/sys/devices/system/cpu"
        for name in os.listdir(base):
            if name.startswith("cpu") and name[3:].isdigit():
                p = os.path.join(base, name, "cpufreq", "scaling_cur_freq")
                try:
                    freqs.append(int(open(p).read().strip()))
                except OSError:
                    pass
        if freqs:
            # Show active boost clock (top quartile / max) in GHz
            ghz = max(freqs) / 1_000_000.0
            return f"{ghz:.1f} GHz"
    except Exception:
        pass
    return ""


def _read_disk_detail():
    if IS_WINDOWS:
        return win_backend.read_disk_detail()
    global _prev_disk
    busy_pct = "0%"
    rw_str = "0 KB/s"
    free_str = ""
    try:
        u = shutil.disk_usage("/")
        if u.total > 0:
            free_str = f"{u.free / (1024 ** 3):.0f}G free"
    except Exception:
        pass
    try:
        io_ms = None
        sectors = 0
        with open("/proc/diskstats", "r", encoding="utf-8") as f:
            for line in f:
                cols = line.split()
                if len(cols) < 13:
                    continue
                dev = cols[2]
                # Prefer primary NVMe drive (nvme0n1), else any whole disk
                if dev == "nvme0n1" or (io_ms is None and (dev.startswith("nvme") and "p" not in dev)):
                    io_ms = int(cols[12])
                    sectors = int(cols[5]) + int(cols[9])
                    if dev == "nvme0n1":
                        break
        now = time.monotonic()
        if io_ms is not None:
            if _prev_disk is not None:
                dt = now - _prev_disk[0]
                if dt > 0.1:
                    d_ms = max(0, io_ms - _prev_disk[1])
                    d_bytes = max(0, sectors - _prev_disk[2]) * 512.0
                    pct = int(round(100.0 * d_ms / (dt * 1000.0)))
                    busy_pct = f"{max(0, min(100, pct))}%"
                    mbps = d_bytes / (dt * 1024.0 * 1024.0)
                    if mbps >= 1.0:
                        rw_str = f"{mbps:.1f} MB/s"
                    else:
                        rw_str = f"{d_bytes / (dt * 1024.0):.0f} KB/s"
            _prev_disk = (now, io_ms, sectors)
    except Exception:
        pass
    return busy_pct, rw_str, free_str


def _read_hwmon_sensors():
    if IS_WINDOWS:
        return win_backend.read_hwmon_sensors()
    cpu_temp = "--°C"
    gpu_temp = "--°C"
    gpu_power = "--W"
    gpu_clk = ""
    nvme_temp = ""
    try:
        for entry in sorted(os.listdir("/sys/class/hwmon")):
            d = os.path.join("/sys/class/hwmon", entry)
            try:
                name = open(os.path.join(d, "name"), "r").read().strip()
            except OSError:
                continue
            if name == "k10temp":
                try:
                    t = int(open(os.path.join(d, "temp1_input")).read().strip())
                    cpu_temp = f"{int(round(t / 1000.0))}°C"
                except OSError:
                    pass
            elif name == "nvme" and not nvme_temp:
                try:
                    t = int(open(os.path.join(d, "temp1_input")).read().strip())
                    nvme_temp = f"{int(round(t / 1000.0))}°C"
                except OSError:
                    pass
            elif name == "amdgpu":
                try:
                    t = int(open(os.path.join(d, "temp1_input")).read().strip())
                    gpu_temp = f"{int(round(t / 1000.0))}°C"
                except OSError:
                    pass
                try:
                    pw = int(open(os.path.join(d, "power1_average")).read().strip())
                    gpu_power = f"{int(round(pw / 1000000.0))}W"
                except OSError:
                    pass
                try:
                    hz = int(open(os.path.join(d, "freq1_input")).read().strip())
                    mhz = int(round(hz / 1_000_000.0))
                    gpu_clk = f"{mhz / 1000.0:.2f} GHz" if mhz >= 1000 else f"{mhz} MHz"
                except OSError:
                    pass
    except Exception:
        pass
    return cpu_temp, gpu_temp, gpu_power, gpu_clk, nvme_temp


def _fmt_rate(bps_bytes):
    mbps = (bps_bytes * 8.0) / 1_000_000.0
    if mbps >= 100.0:
        return f"{mbps:.0f} Mb/s"
    if mbps >= 1.0:
        return f"{mbps:.1f} Mb/s"
    return f"{bps_bytes / 1024.0:.0f} KB/s"


def _read_net_speed():
    if IS_WINDOWS:
        return win_backend.read_net_speed()
    global _prev_net
    try:
        rx_tot = 0
        tx_tot = 0
        with open("/proc/net/dev", "r", encoding="utf-8") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                iface, rest = line.split(":", 1)
                iface = iface.strip()
                if iface == "lo" or iface.startswith(("docker", "br-", "veth", "virbr")):
                    continue
                cols = rest.split()
                if len(cols) >= 9:
                    rx_tot += int(cols[0])
                    tx_tot += int(cols[8])
        now = time.monotonic()
        if _prev_net is None:
            _prev_net = (now, rx_tot, tx_tot)
            return "0 KB/s", "Down 0 KB/s\nUp 0 KB/s", "0%"
        dt = max(0.1, now - _prev_net[0])
        drx = max(0, rx_tot - _prev_net[1])
        dtx = max(0, tx_tot - _prev_net[2])
        _prev_net = (now, rx_tot, tx_tot)
        rx_bps = drx / dt
        tx_bps = dtx / dt
        tot_mbps = ((drx + dtx) * 8.0) / (dt * 1_000_000.0)
        label = _fmt_rate(rx_bps + tx_bps)
        info = f"Down {_fmt_rate(rx_bps)}\nUp {_fmt_rate(tx_bps)}"
        pct = max(0, min(100, int(round(tot_mbps))))
        return label, info, f"{pct}%"
    except Exception:
        return "0 KB/s", "Down 0 KB/s\nUp 0 KB/s", "0%"


def _read_ram_detail():
    if IS_WINDOWS:
        return win_backend.read_ram_detail()
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k.strip()] = int(v.strip().split()[0])
                if "MemAvailable" in info and "MemTotal" in info:
                    break
        total_kb = info.get("MemTotal", 1)
        avail_kb = info.get("MemAvailable", 0)
        used_kb = max(0, total_kb - avail_kb)
        pct = int(round(100.0 * used_kb / total_kb))
        used_g = used_kb / (1024.0 * 1024.0)
        tot_g = total_kb / (1024.0 * 1024.0)
        return f"{max(0, min(100, pct))}%", f"{used_g:.1f}/{tot_g:.0f}G"
    except Exception:
        return "--%", ""


_ipad_null_module_id = None
_audio_none_active = False


def _ensure_ipad_null_sink():
    """Dynamically create the temporary ipad_speaker PipeWire null-sink only when manually selected."""
    global _ipad_null_module_id
    if IS_WINDOWS or not shutil.which("pactl"):
        return
    try:
        out = subprocess.check_output(
            ["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0
        ).decode("utf-8", "replace")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "ipad_speaker":
                return
        mod_id = subprocess.check_output(
            [
                "pactl", "load-module", "module-null-sink",
                "sink_name=ipad_speaker",
                "sink_properties=device.description=iPad_1_(Haut-parleur)",
                "rate=44100", "channels=2",
            ],
            stderr=subprocess.DEVNULL, timeout=2.0
        ).decode("utf-8", "replace").strip()
        if mod_id.isdigit():
            _ipad_null_module_id = mod_id
        # Brief wait for PipeWire to register the sink
        for _ in range(10):
            time.sleep(0.05)
            out = subprocess.check_output(
                ["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0
            ).decode("utf-8", "replace")
            if any(len(l.split()) >= 2 and l.split()[1] == "ipad_speaker" for l in out.splitlines()):
                break
    except Exception:
        pass


def _unload_ipad_null_sink():
    """Remove the temporary ipad_speaker sink so it never clutters PC sound settings."""
    global _ipad_null_module_id
    if IS_WINDOWS or not shutil.which("pactl"):
        return
    try:
        if _ipad_null_module_id:
            subprocess.run(
                ["pactl", "unload-module", str(_ipad_null_module_id)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0
            )
            _ipad_null_module_id = None
        out = subprocess.check_output(
            ["pactl", "list", "short", "modules"], stderr=subprocess.DEVNULL, timeout=1.0
        ).decode("utf-8", "replace")
        for line in out.splitlines():
            if "module-null-sink" in line and "sink_name=ipad_speaker" in line:
                mid = line.split()[0]
                if mid.isdigit():
                    subprocess.run(
                        ["pactl", "unload-module", mid],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0
                    )
    except Exception:
        pass


def _ensure_none_null_sink():
    """Create a silent null sink when 'Aucune sortie' is selected — NEVER mutes any real device!"""
    if IS_WINDOWS or not shutil.which("pactl"):
        return
    try:
        out = subprocess.check_output(["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "ipad_none_sink":
                return
        subprocess.check_output(
            [
                "pactl", "load-module", "module-null-sink",
                "sink_name=ipad_none_sink",
                "sink_properties=device.description=Aucune_sortie",
            ],
            stderr=subprocess.DEVNULL, timeout=2.0
        )
        for _ in range(10):
            time.sleep(0.05)
            out = subprocess.check_output(["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
            if any(len(l.split()) >= 2 and l.split()[1] == "ipad_none_sink" for l in out.splitlines()):
                break
    except Exception:
        pass


def _unload_none_null_sink():
    if IS_WINDOWS or not shutil.which("pactl"):
        return
    try:
        out = subprocess.check_output(["pactl", "list", "short", "modules"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
        for line in out.splitlines():
            if "module-null-sink" in line and "sink_name=ipad_none_sink" in line:
                mid = line.split()[0]
                if mid.isdigit():
                    subprocess.run(["pactl", "unload-module", mid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)
    except Exception:
        pass


def _read_audio_sinks():
    if IS_WINDOWS:
        return win_backend.read_audio_sinks()
    if not shutil.which("pactl"):
        return []
    try:
        default_sink = subprocess.check_output(
            ["pactl", "get-default-sink"], stderr=subprocess.DEVNULL, timeout=0.8
        ).decode("utf-8", "replace").strip()
        out = subprocess.check_output(
            ["pactl", "list", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0
        ).decode("utf-8", "replace")
        sinks = []
        cur_name = None
        cur_desc = None
        def _is_hidden_sink(name, desc):
            low = ((name or "") + " " + (desc or "")).lower()
            if "ipad_speaker" in low:
                return False
            return (
                ("ipad_none_sink" in low)
                or ("audio_duplique_casque" in low)
                or ("sortie virtuelle" in low)
                or ("as-aftmm" in low)
                or ("raop_sink" in low)
                or ("apple" in low)
                or ("macbook" in low)
            )

        for line in out.splitlines():
            s = line.strip()
            if s.startswith("Sink #"):
                if cur_name and not _is_hidden_sink(cur_name, cur_desc):
                    lbl = "iPad 1 (Haut-parleur)" if cur_name == "ipad_speaker" else (cur_desc or cur_name)
                    sinks.append({"name": cur_name, "label": lbl, "active": cur_name == default_sink})
                cur_name = None
                cur_desc = None
            elif s.startswith("Name:"):
                cur_name = s.split(":", 1)[1].strip()
            elif s.startswith("Description:"):
                cur_desc = s.split(":", 1)[1].strip()
        if cur_name and not _is_hidden_sink(cur_name, cur_desc):
            lbl = "iPad 1 (Haut-parleur)" if cur_name == "ipad_speaker" else (cur_desc or cur_name)
            sinks.append({"name": cur_name, "label": lbl, "active": cur_name == default_sink})
        # Always offer iPad speaker as an on-demand option on the iPad (unloaded from PC settings when inactive)
        if not any(sk.get("name") == "ipad_speaker" for sk in sinks):
            sinks.append({"name": "ipad_speaker", "label": "iPad 1 (Haut-parleur)", "active": False})

        global _audio_none_active
        _audio_none_active = (default_sink == "ipad_none_sink")
        none_active = _audio_none_active or (not any(sk.get("active") for sk in sinks))
        sinks.append({"name": "none", "label": "No output (None)", "active": none_active})
        return sinks[:6]
    except Exception:
        return []


def _set_default_audio_sink(sink_name):
    global _audio_none_active
    if IS_WINDOWS:
        win_backend.set_default_audio_sink(sink_name)
        _widget_cache["sinks"] = _read_audio_sinks()
        return
    if not shutil.which("pactl") or not sink_name:
        return
    try:
        if sink_name == "none":
            _audio_none_active = True
            _unload_ipad_null_sink()
            _ensure_none_null_sink()
            target_sink = "ipad_none_sink"
        else:
            _audio_none_active = False
            _unload_none_null_sink()
            if sink_name == "ipad_speaker":
                _ensure_ipad_null_sink()
            target_sink = sink_name

        # 1. Find numeric PipeWire node ID for wpctl + set default on both pactl and wpctl
        sinks_out = subprocess.check_output(
            ["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0
        ).decode("utf-8", "replace")
        target_id = None
        for line in sinks_out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == target_sink:
                target_id = parts[0]
                break

        subprocess.run(["pactl", "set-default-sink", target_sink], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)
        if target_id and shutil.which("wpctl"):
            subprocess.run(["wpctl", "set-default", target_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)

        # 2. Ensure target sink is unmuted (NEVER mute any other device!)
        subprocess.run(["pactl", "set-sink-mute", target_sink, "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)

        # 3. Move ONLY real application streams (skip internal combine/loopback outputs!)
        si_out = subprocess.check_output(
            ["pactl", "list", "sink-inputs"], stderr=subprocess.DEVNULL, timeout=1.0
        ).decode("utf-8", "replace")
        cur_id = None
        is_internal = False
        for line in si_out.splitlines():
            s = line.strip()
            if s.startswith("Sink Input #"):
                if cur_id and not is_internal:
                    subprocess.run(["pactl", "move-sink-input", cur_id, target_sink], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.6)
                cur_id = s.split("#", 1)[1].strip()
                is_internal = False
            elif "Sortie Virtuelle Casque Separee" in s or "audio_duplique_casque" in s or "node.passive = \"true\"" in s:
                is_internal = True
        if cur_id and not is_internal:
            subprocess.run(["pactl", "move-sink-input", cur_id, target_sink], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.6)

        if target_sink != "ipad_speaker":
            _unload_ipad_null_sink()

        _widget_cache["sinks"] = _read_audio_sinks()
    except Exception:
        pass


def _find_amd_card_dir():
    drm = "/sys/class/drm"
    try:
        for name in sorted(os.listdir(drm)):
            if re.match(r"^card\d+$", name):
                dev = os.path.join(drm, name, "device")
                if os.path.isfile(os.path.join(dev, "gpu_busy_percent")):
                    return dev
    except Exception:
        pass
    return None


def _read_drm_engine_ns():
    """Sum unique DRM client encode/decode engine nanoseconds from /proc/*/fdinfo/*."""
    clients = {}  # client_id -> (enc_ns, dec_ns)
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            fdir = f"/proc/{pid}/fdinfo"
            try:
                fds = os.listdir(fdir)
            except OSError:
                continue
            for fd in fds:
                try:
                    with open(f"{fdir}/{fd}", "r", encoding="utf-8", errors="ignore") as f:
                        txt = f.read(4096)
                except OSError:
                    continue
                if "drm-client-id:" not in txt:
                    continue
                cid = None
                enc_ns = 0
                dec_ns = 0
                for line in txt.splitlines():
                    if line.startswith("drm-client-id:"):
                        cid = line.split(":", 1)[1].strip()
                    elif line.startswith("drm-engine-enc") or line.startswith("drm-engine-vcn_enc"):
                        parts = line.split(":", 1)[1].strip().split()
                        if parts and parts[0].isdigit():
                            enc_ns += int(parts[0])
                    elif line.startswith("drm-engine-dec") or line.startswith("drm-engine-vcn_dec"):
                        parts = line.split(":", 1)[1].strip().split()
                        if parts and parts[0].isdigit():
                            dec_ns += int(parts[0])
                if cid is not None and cid not in clients:
                    clients[cid] = (enc_ns, dec_ns)
    except Exception:
        pass
    tot_enc = sum(v[0] for v in clients.values())
    tot_dec = sum(v[1] for v in clients.values())
    return tot_enc, tot_dec


def _read_gpu_stats():
    if IS_WINDOWS:
        return win_backend.read_gpu_stats()
    global _prev_gpu_eng
    gpu_pct = "--%"
    vram_str = "--%"
    enc_pct = "0%"
    dec_pct = "0%"

    card_dir = _find_amd_card_dir()
    if card_dir:
        try:
            with open(os.path.join(card_dir, "gpu_busy_percent"), "r", encoding="utf-8") as f:
                gpu_pct = f"{int(f.read().strip())}%"
        except Exception:
            pass
        try:
            with open(os.path.join(card_dir, "mem_info_vram_used"), "r", encoding="utf-8") as f:
                used = int(f.read().strip())
            with open(os.path.join(card_dir, "mem_info_vram_total"), "r", encoding="utf-8") as f:
                total = int(f.read().strip())
            if total > 0:
                used_gb = used / (1024 ** 3)
                total_gb = total / (1024 ** 3)
                vram_str = f"{used_gb:.1f}/{total_gb:.0f}G"
        except Exception:
            pass

        now = time.monotonic()
        enc_ns, dec_ns = _read_drm_engine_ns()
        if _prev_gpu_eng is not None:
            dt = now - _prev_gpu_eng[0]
            if dt > 0.1:
                d_enc = max(0, enc_ns - _prev_gpu_eng[1])
                d_dec = max(0, dec_ns - _prev_gpu_eng[2])
                e_val = int(round(100.0 * d_enc / (dt * 1e9)))
                d_val = int(round(100.0 * d_dec / (dt * 1e9)))
                enc_pct = f"{max(0, min(100, e_val))}%"
                dec_pct = f"{max(0, min(100, d_val))}%"
        _prev_gpu_eng = (now, enc_ns, dec_ns)

    return gpu_pct, vram_str, enc_pct, dec_pct


def _read_cpu_percent():
    if IS_WINDOWS:
        return win_backend.read_cpu_percent()
    global _prev_cpu
    try:
        with open("/proc/stat", "r", encoding="utf-8") as f:
            parts = f.readline().split()[1:]
        nums = [int(x) for x in parts[:7]]
        idle = nums[3] + nums[4]
        total = sum(nums)
        if _prev_cpu is None:
            _prev_cpu = (idle, total)
            return "0%"
        d_idle = idle - _prev_cpu[0]
        d_total = total - _prev_cpu[1]
        _prev_cpu = (idle, total)
        if d_total <= 0:
            return "0%"
        pct = int(round(100.0 * (d_total - d_idle) / d_total))
        return f"{max(0, min(100, pct))}%"
    except Exception:
        return "--%"


def _read_ram_percent():
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k.strip()] = int(v.strip().split()[0])
                if "MemAvailable" in info and "MemTotal" in info:
                    break
        total = info.get("MemTotal", 1)
        avail = info.get("MemAvailable", 0)
        pct = int(round(100.0 * (total - avail) / total))
        return f"{max(0, min(100, pct))}%"
    except Exception:
        return "--%"


def _is_sink_muted():
    try:
        if shutil.which("pactl"):
            out = subprocess.check_output(
                ["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                stderr=subprocess.DEVNULL, timeout=0.6
            ).decode("utf-8", "replace")
            return "yes" in out.lower()
    except Exception:
        pass
    return False


def _toggle_all_audio_mute():
    if IS_WINDOWS:
        ok, msg = win_backend.toggle_all_audio_mute()
        _widget_cache["values"]["volume"] = _read_volume()
        return ok, msg
    if not shutil.which("pactl"):
        return False, "pactl introuvable"
    currently_muted = _is_sink_muted()
    target = "0" if currently_muted else "1"
    try:
        out = subprocess.check_output(["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
        sinks = [line.split()[0] for line in out.splitlines() if line.strip()]
    except Exception:
        sinks = ["@DEFAULT_SINK@"]
    if "@DEFAULT_SINK@" not in sinks:
        sinks.append("@DEFAULT_SINK@")
    for s in sinks:
        subprocess.run(["pactl", "set-sink-mute", s, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
    vol = _read_volume()
    _widget_cache["values"]["volume"] = vol
    return True, ("Audio MUTE" if target == "1" else "Audio ON (" + vol + ")")


def _toggle_all_mic_mute():
    if IS_WINDOWS:
        return win_backend.toggle_all_mic_mute()
    if not shutil.which("pactl"):
        return False, "pactl introuvable"
    try:
        cur = subprocess.check_output(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"], stderr=subprocess.DEVNULL, timeout=0.6).decode("utf-8", "replace")
        target = "0" if "yes" in cur.lower() else "1"
        out = subprocess.check_output(["pactl", "list", "short", "sources"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
        sources = [line.split()[0] for line in out.splitlines() if line.strip() and ".monitor" not in line]
    except Exception:
        target = "toggle"
        sources = ["@DEFAULT_SOURCE@"]
    if not sources:
        sources = ["@DEFAULT_SOURCE@"]
    for src in sources:
        subprocess.run(["pactl", "set-source-mute", src, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
    return True, ("Micro MUTE" if target == "1" else "Micro ON")


def _read_volume():
    if IS_WINDOWS:
        return win_backend.read_volume()
    try:
        if shutil.which("pactl"):
            if _is_sink_muted():
                return "MUTE"
            out = subprocess.check_output(
                ["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                stderr=subprocess.DEVNULL, timeout=0.6
            ).decode("utf-8", "replace")
            m = re.search(r"(\d+)%", out)
            if m:
                return m.group(1) + "%"
    except Exception:
        pass
    return "--%"


def _read_media():
    title = (CIDER_NP.info.get("title") or "").strip()
    if title:
        return (title[:14] + "...") if len(title) > 15 else title
    try:
        if shutil.which("playerctl"):
            out = subprocess.check_output(
                ["playerctl", "metadata", "--format", "{{title}}"],
                stderr=subprocess.DEVNULL, timeout=0.6
            ).decode("utf-8", "replace").strip()
            if out:
                return (out[:14] + "...") if len(out) > 15 else out
    except Exception:
        pass
    return "Pause"


def _read_pc_clipboard_text():
    if IS_WINDOWS:
        return win_backend.get_clipboard_text()
    try:
        if shutil.which("wl-paste"):
            out = subprocess.check_output(
                ["wl-paste", "--no-newline", "--type", "text/plain"],
                stderr=subprocess.DEVNULL, timeout=0.6
            ).decode("utf-8", "replace")
            return out
        if shutil.which("xsel"):
            return subprocess.check_output(["xsel", "-ob"], stderr=subprocess.DEVNULL, timeout=0.6).decode("utf-8", "replace")
        if shutil.which("xclip"):
            return subprocess.check_output(["xclip", "-o", "-selection", "clipboard"], stderr=subprocess.DEVNULL, timeout=0.6).decode("utf-8", "replace")
    except Exception:
        pass
    return ""


def _set_pc_clipboard_text(text):
    if IS_WINDOWS:
        return win_backend.set_clipboard_text(text)
    try:
        if shutil.which("wl-copy"):
            p = subprocess.Popen(["wl-copy"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.communicate(text.encode("utf-8"), timeout=1.0)
            return True
        if shutil.which("xsel"):
            p = subprocess.Popen(["xsel", "-ib"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.communicate(text.encode("utf-8"), timeout=1.0)
            return True
        if shutil.which("xclip"):
            p = subprocess.Popen(["xclip", "-i", "-selection", "clipboard"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.communicate(text.encode("utf-8"), timeout=1.0)
            return True
    except Exception:
        pass
    return False


def _clipboard_and_ping_worker_loop():
    global _ping_str
    last_clip = ""
    last_ping_ts = 0.0
    while True:
        try:
            txt = _read_pc_clipboard_text()
            if txt and txt.strip() and txt != last_clip:
                last_clip = txt
                clean = txt[:500]
                with _clipboard_lock:
                    if clean in _clipboard_history:
                        _clipboard_history.remove(clean)
                    _clipboard_history.insert(0, clean)
                    del _clipboard_history[5:]
        except Exception:
            pass

        now = time.monotonic()
        if now - last_ping_ts >= 3.0:
            last_ping_ts = now
            try:
                if IS_WINDOWS:
                    out = subprocess.check_output(
                        ["ping", "-n", "1", "-w", "1000", "1.1.1.1"],
                        stderr=subprocess.DEVNULL, timeout=2.0, creationflags=0x08000000
                    ).decode("utf-8", "replace")
                else:
                    out = subprocess.check_output(
                        ["ping", "-c", "1", "-W", "1", "1.1.1.1"],
                        stderr=subprocess.DEVNULL, timeout=2.0
                    ).decode("utf-8", "replace")
                m = re.search(r"(?:time|temps)\s*[=<]\s*([\d.]+)\s*ms", out, re.IGNORECASE)
                if m:
                    ms = int(round(float(m.group(1))))
                    _ping_str = f"Ping {max(1, ms)} ms"
                else:
                    _ping_str = "Ping -- ms"
            except Exception:
                _ping_str = "Ping -- ms"
        time.sleep(1.5)


def _widget_worker_loop():
    last_slow = 0.0
    while True:
        try:
            now = time.monotonic()
            fast_mode = (USB_BRIDGE is not None and USB_BRIDGE.connected and getattr(USB_BRIDGE, "active_tab", 0) == 1)
            do_slow = (now - last_slow) >= 2.0
            gpu_u, gpu_v, gpu_e, gpu_d = _read_gpu_stats()
            cpu_t, gpu_t, gpu_p, gpu_clk, nvme_t = _read_hwmon_sensors()
            cpu_spd = _read_cpu_speed()
            disk_pct, disk_rw, disk_free = _read_disk_detail()
            net_lbl, net_info, net_pct = _read_net_speed()
            net_info = f"{net_info}\n{_ping_str}"
            ram_pct, ram_gb = _read_ram_detail()
            cpu_info = f"{cpu_t}\n{cpu_spd}" if cpu_spd else cpu_t
            gpu_info = f"{gpu_t}\n{gpu_p}\n{gpu_clk}" if gpu_clk else f"{gpu_t}\n{gpu_p}"
            disk_lines = [x for x in (disk_rw, nvme_t, disk_free) if x]
            disk_info = "\n".join(disk_lines)
            prev_vals = _widget_cache.get("values") or {}
            _widget_cache["values"] = {
                "clock": time.strftime("%H:%M"),
                "date": time.strftime("%d/%m"),
                "cpu": _read_cpu_percent(),
                "cpu_temp": cpu_t,
                "cpu_info": cpu_info,
                "ram": ram_pct,
                "ram_gb": ram_gb,
                "disk_pct": disk_pct,
                "disk_info": disk_info,
                "volume": _read_volume() if do_slow else prev_vals.get("volume", "0%"),
                "media": _read_media() if do_slow else prev_vals.get("media", ""),
                "gpu_usage": gpu_u,
                "gpu_temp": gpu_t,
                "gpu_power": gpu_p,
                "gpu_info": gpu_info,
                "gpu_vram": gpu_v,
                "gpu_enc": gpu_e,
                "gpu_dec": gpu_d,
                "net": net_lbl,
                "net_info": net_info,
                "net_pct": net_pct,
            }
            if do_slow:
                last_slow = now
                _widget_cache["sinks"] = _read_audio_sinks()
                _widget_cache["mixerApps"] = read_mixer_apps()
                _widget_cache["discordVoice"] = DISCORD_VOICE.poll_voice_channel()
                np_info, new_art = CIDER_NP.poll()
                _widget_cache["nowPlaying"] = np_info
                if new_art and USB_BRIDGE is not None:
                    USB_BRIDGE.push_artwork(new_art)
            _widget_cache["ts"] = time.time()
        except Exception:
            pass
        time.sleep(1.0 if (USB_BRIDGE is not None and USB_BRIDGE.connected and getattr(USB_BRIDGE, "active_tab", 0) == 1) else 2.0)


def get_widgets():
    return _widget_cache["values"]


# ---------------------------------------------------------------------------
# Per-Metric Top Processes Collector (for iPad Full-Screen Monitoring Detail)
# ---------------------------------------------------------------------------
_prev_proc_io = {}    # pid -> (ts, total_bytes)
_prev_proc_drm = {}   # (pid, engine_key) -> (ts, ns)


def _fmt_mem_kb(kb):
    if kb >= 1024 * 1024:
        return f"{kb / (1024.0 * 1024.0):.2f} GB"
    if kb >= 1024:
        return f"{kb / 1024.0:.0f} MB"
    return f"{kb:.0f} KB"


def _scan_drm_fdinfo():
    """Read per-process AMDGPU/DRM VRAM & engine times from /proc/<pid>/fdinfo/*."""
    import glob
    my_pid = os.getpid()
    per_pid = {}  # pid -> {"name": str, "vram_kb": int, "gfx_ns": int, "enc_ns": int, "dec_ns": int}
    for pid_dir in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(pid_dir.rsplit("/", 1)[1])
            if pid <= 1 or pid == my_pid:
                continue
            fdinfo_dir = os.path.join(pid_dir, "fdinfo")
            if not os.path.isdir(fdinfo_dir):
                continue
            seen_clients = set()
            vram_kb = 0
            gfx_ns = 0
            enc_ns = 0
            dec_ns = 0
            for fn in os.listdir(fdinfo_dir):
                try:
                    with open(os.path.join(fdinfo_dir, fn), "r", encoding="utf-8", errors="ignore") as f:
                        txt = f.read()
                except OSError:
                    continue
                if "drm-driver:" not in txt:
                    continue
                cid = None
                c_vram = 0
                c_gfx = 0
                c_enc = 0
                c_dec = 0
                for line in txt.splitlines():
                    if line.startswith("drm-client-id:"):
                        cid = line.split(":", 1)[1].strip()
                    elif line.startswith("drm-memory-vram:"):
                        parts = line.split(":", 1)[1].strip().split()
                        if parts and parts[0].isdigit():
                            v = int(parts[0])
                            unit = parts[1].lower() if len(parts) > 1 else "kib"
                            if "mib" in unit or "mb" in unit:
                                v *= 1024
                            c_vram += v
                    elif line.startswith("drm-engine-gfx:") or line.startswith("drm-engine-compute:"):
                        parts = line.split(":", 1)[1].strip().split()
                        if parts and parts[0].isdigit():
                            c_gfx += int(parts[0])
                    elif line.startswith("drm-engine-enc:") or line.startswith("drm-engine-vcn_enc:"):
                        parts = line.split(":", 1)[1].strip().split()
                        if parts and parts[0].isdigit():
                            c_enc += int(parts[0])
                    elif line.startswith("drm-engine-dec:") or line.startswith("drm-engine-vcn_dec:"):
                        parts = line.split(":", 1)[1].strip().split()
                        if parts and parts[0].isdigit():
                            c_dec += int(parts[0])
                if cid and cid in seen_clients:
                    continue
                if cid:
                    seen_clients.add(cid)
                vram_kb += c_vram
                gfx_ns += c_gfx
                enc_ns += c_enc
                dec_ns += c_dec
            if vram_kb > 0 or gfx_ns > 0 or enc_ns > 0 or dec_ns > 0:
                try:
                    name = open(os.path.join(pid_dir, "comm"), "r", encoding="utf-8", errors="ignore").read().strip()
                except OSError:
                    name = f"PID {pid}"
                per_pid[pid] = {"name": name, "vram_kb": vram_kb, "gfx_ns": gfx_ns, "enc_ns": enc_ns, "dec_ns": dec_ns}
        except Exception:
            continue
    return per_pid


def get_top_processes_for_metric(metric):
    """Return top 15 apps/processes sorted by the selected Monitoring metric."""
    metric = (metric or "cpu").strip()
    my_pid = os.getpid()
    rows = []

    if IS_WINDOWS:
        try:
            import psutil
            for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
                try:
                    info = proc.info
                    pid = info.get("pid", 0)
                    if pid <= 4 or pid == my_pid:
                        continue
                    name = info.get("name") or f"PID {pid}"
                    if metric == "ram":
                        mi = info.get("memory_info")
                        kb = (mi.rss // 1024) if mi else 0
                        rows.append((kb, pid, name, _fmt_mem_kb(kb)))
                    elif metric == "disk_pct":
                        io_c = proc.io_counters()
                        tot = (io_c.read_bytes + io_c.write_bytes) if io_c else 0
                        rows.append((tot, pid, name, _fmt_mem_kb(tot / 1024.0)))
                    else:
                        cpu = float(info.get("cpu_percent") or 0.0)
                        rows.append((cpu, pid, name, f"{cpu:.1f}%"))
                except Exception:
                    continue
        except Exception:
            pass
    else:
        try:
            if metric == "cpu":
                out = subprocess.check_output(
                    ["ps", "-eo", "pid=,pcpu=,comm=", "--sort=-pcpu"],
                    stderr=subprocess.DEVNULL, timeout=1.5
                ).decode("utf-8", "ignore")
                for line in out.splitlines():
                    parts = line.strip().split(None, 2)
                    if len(parts) < 3:
                        continue
                    pid = int(parts[0])
                    if pid <= 1 or pid == my_pid:
                        continue
                    val = float(parts[1].replace(",", "."))
                    name = parts[2].strip()
                    if name.startswith(("kworker", "ksoftirqd", "migration", "rcu_", "ps")):
                        continue
                    rows.append((val, pid, name, f"{val:.1f}%"))
                    if len(rows) >= 24:
                        break

            elif metric == "ram":
                out = subprocess.check_output(
                    ["ps", "-eo", "pid=,rss=,pmem=,comm=", "--sort=-rss"],
                    stderr=subprocess.DEVNULL, timeout=1.5
                ).decode("utf-8", "ignore")
                for line in out.splitlines():
                    parts = line.strip().split(None, 3)
                    if len(parts) < 4:
                        continue
                    pid = int(parts[0])
                    if pid <= 1 or pid == my_pid:
                        continue
                    rss_kb = int(parts[1])
                    pmem = parts[2].replace(",", ".")
                    name = parts[3].strip()
                    rows.append((rss_kb, pid, name, f"{_fmt_mem_kb(rss_kb)} ({pmem}%)"))
                    if len(rows) >= 24:
                        break

            elif metric == "disk_pct":
                import glob
                now = time.monotonic()
                for pid_dir in glob.glob("/proc/[0-9]*"):
                    try:
                        pid = int(pid_dir.rsplit("/", 1)[1])
                        if pid <= 1 or pid == my_pid:
                            continue
                        with open(os.path.join(pid_dir, "io"), "r", encoding="utf-8", errors="ignore") as f:
                            txt = f.read()
                        rb = wb = 0
                        for ln in txt.splitlines():
                            if ln.startswith("read_bytes:"):
                                rb = int(ln.split(":", 1)[1].strip())
                            elif ln.startswith("write_bytes:"):
                                wb = int(ln.split(":", 1)[1].strip())
                        tot = rb + wb
                        prev = _prev_proc_io.get(pid)
                        _prev_proc_io[pid] = (now, tot)
                        rate = 0.0
                        if prev and (now - prev[0]) > 0.1:
                            rate = max(0.0, (tot - prev[1]) / (now - prev[0]))
                        if tot > 0 or rate > 0:
                            name = open(os.path.join(pid_dir, "comm"), "r", encoding="utf-8", errors="ignore").read().strip()
                            if rate >= 1024.0:
                                lbl = f"{rate / (1024.0 * 1024.0):.1f} MB/s" if rate >= 1024 * 1024 else f"{rate / 1024.0:.0f} KB/s"
                                score = rate + 1e12
                            else:
                                lbl = f"{_fmt_mem_kb(tot / 1024.0)} total"
                                score = float(tot)
                            rows.append((score, pid, name, lbl))
                    except Exception:
                        continue

            elif metric == "net":
                out = subprocess.check_output(
                    ["ss", "-tupn"], stderr=subprocess.DEVNULL, timeout=1.5
                ).decode("utf-8", "ignore")
                counts = {}  # pid -> [count, name]
                for line in out.splitlines():
                    for m in re.finditer(r'\("([^"]+)",pid=(\d+),', line):
                        name, pid = m.group(1), int(m.group(2))
                        if pid <= 1 or pid == my_pid:
                            continue
                        if pid in counts:
                            counts[pid][0] += 1
                        else:
                            counts[pid] = [1, name]
                for pid, (cnt, name) in counts.items():
                    rows.append((cnt, pid, name, f"{cnt} conn" + ("s" if cnt != 1 else "")))

            elif metric in ("gpu_usage", "gpu_vram", "gpu_enc", "gpu_dec"):
                now = time.monotonic()
                drm = _scan_drm_fdinfo()
                for pid, info in drm.items():
                    if metric == "gpu_vram":
                        vk = info["vram_kb"]
                        if vk > 0:
                            rows.append((vk, pid, info["name"], _fmt_mem_kb(vk)))
                    else:
                        ekey = "gfx_ns" if metric == "gpu_usage" else ("enc_ns" if metric == "gpu_enc" else "dec_ns")
                        cur_ns = info[ekey]
                        pkey = (pid, ekey)
                        prev = _prev_proc_drm.get(pkey)
                        _prev_proc_drm[pkey] = (now, cur_ns)
                        pct = 0.0
                        if prev and (now - prev[0]) > 0.1:
                            dt_ns = (now - prev[0]) * 1e9
                            pct = max(0.0, min(100.0, 100.0 * max(0, cur_ns - prev[1]) / dt_ns))
                        if pct >= 0.1:
                            rows.append((pct + 1e6, pid, info["name"], f"{pct:.1f}%"))
                        elif cur_ns > 0 or info["vram_kb"] > 0:
                            rows.append((float(info["vram_kb"]), pid, info["name"], f"0.0% · {_fmt_mem_kb(info['vram_kb'])}"))
        except Exception:
            pass

    rows.sort(key=lambda x: x[0], reverse=True)
    procs = [
        {"pid": pid, "name": name[:28], "val": val_str, "sub": f"PID {pid}"}
        for _, pid, name, val_str in rows[:15]
    ]
    return {"metric": metric, "procs": procs}


def kill_process_by_pid(pid):
    """Safely terminate a process by PID (never kills init or ipad_streamdeck itself)."""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 1 or pid == os.getpid():
        return False
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return True
    try:
        import signal
        os.kill(pid, signal.SIGTERM)
        def _force_if_alive(p=pid):
            time.sleep(0.6)
            try:
                os.kill(p, 0)
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        threading.Thread(target=_force_if_alive, daemon=True).start()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Antigravity Local Sessions & Live Transcript Viewer (for iPad)
# ---------------------------------------------------------------------------
def _find_agy_bin():
    p = shutil.which("agy")
    if p:
        return p
    for cand in (os.path.expanduser("~/.local/bin/agy"), "/usr/local/bin/agy", "/usr/bin/agy"):
        if os.path.isfile(cand):
            return cand
    return None


def _render_md_inline(s):
    import html as _html
    s = _html.escape(s)
    # Inline code
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    # Links [label](url)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<span class="lnk">\1</span>', s)
    # Bold **text**
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    # Italic *text*
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    return s


def _render_markdown_html(md_text):
    import html as _html
    lines = md_text.replace("\r\n", "\n").split("\n")
    out = []
    in_code = False
    in_ul = False
    code_buf = []

    def _close_ul():
        nonlocal in_ul
        if in_ul:
            out.append("</ul>")
            in_ul = False

    for line in lines:
        if line.strip().startswith("```"):
            _close_ul()
            if not in_code:
                in_code = True
                code_buf = []
            else:
                in_code = False
                out.append("<pre><code>" + _html.escape("\n".join(code_buf)) + "</code></pre>")
            continue
        if in_code:
            code_buf.append(line)
            continue
        st = line.strip()
        if not st:
            _close_ul()
            continue
        if st.startswith("### "):
            _close_ul()
            out.append("<h3>" + _render_md_inline(st[4:]) + "</h3>")
        elif st.startswith("## "):
            _close_ul()
            out.append("<h2>" + _render_md_inline(st[3:]) + "</h2>")
        elif st.startswith("# "):
            _close_ul()
            out.append("<h1>" + _render_md_inline(st[2:]) + "</h1>")
        elif st.startswith(("- ", "* ")) or re.match(r"^\d+\.\s+", st):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            item = re.sub(r"^([-*]|\d+\.)\s+", "", st)
            out.append("<li>" + _render_md_inline(item) + "</li>")
        elif st.startswith("> "):
            _close_ul()
            out.append("<blockquote>" + _render_md_inline(st[2:]) + "</blockquote>")
        elif st in ("---", "***"):
            _close_ul()
            out.append("<hr>")
        else:
            _close_ul()
            out.append("<p>" + _render_md_inline(st) + "</p>")
    if in_code and code_buf:
        out.append("<pre><code>" + _html.escape("\n".join(code_buf)) + "</code></pre>")
    _close_ul()
    return "\n".join(out)


def _wrap_agy_html(body_html):
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">'
        '<style>'
        '*{box-sizing:border-box;}'
        'html,body{max-width:100%;overflow-x:hidden;background:#090c12;color:#e6edf8;'
        'font-family:"Helvetica Neue",Helvetica,sans-serif;'
        'font-size:14.5px;line-height:1.48;margin:0;padding:12px 14px 22px;word-wrap:break-word;}'
        '.msg{border-radius:6px;padding:10px 13px;margin-bottom:10px;max-width:100%;}'
        '.user{background:#122747;border:1px solid #244a80;}'
        '.ai{background:#111724;border:1px solid #1e283c;}'
        '.tgroup{background:#0d121d;border:1px solid #1b2538;border-radius:6px;margin-bottom:9px;max-width:100%;}'
        '.thead{padding:8px 12px;color:#7dd3fc;font-size:12.5px;font-weight:700;cursor:pointer;'
        '-webkit-tap-highlight-color:rgba(56,189,248,0.18);display:block;}'
        '.thead .arr{display:inline-block;width:0;height:0;margin-right:8px;vertical-align:middle;'
        'border-top:4px solid transparent;border-bottom:4px solid transparent;border-left:6px solid #38bdf8;}'
        '.tgroup.open .thead .arr{border-left:4px solid transparent;border-right:4px solid transparent;'
        'border-top:6px solid #38bdf8;border-bottom:0;}'
        '.tbody{display:none;border-top:1px solid #182132;padding:7px 12px;background:#080b12;}'
        '.tgroup.open .tbody{display:block;}'
        '.trow{font-family:Courier,monospace;font-size:11.5px;color:#cbd5e1;padding:3px 0;'
        'border-bottom:1px solid #131b2b;word-break:break-word;}'
        '.trow:last-child{border-bottom:none;}'
        '.tname{color:#38bdf8;font-weight:700;}'
        '.targ{color:#8fa0b8;}'
        '.role{font-size:10.5px;font-weight:700;letter-spacing:.7px;margin-bottom:5px;text-transform:uppercase;}'
        '.user .role{color:#60a5fa;} .ai .role{color:#34d399;}'
        'h1,h2,h3{margin:8px 0 5px;color:#fff;} h1{font-size:17px;} h2{font-size:15.5px;} h3{font-size:14.5px;}'
        'p{margin:0 0 6px;word-break:break-word;} p:last-child{margin-bottom:0;}'
        'ul{margin:4px 0 6px;padding-left:18px;} li{margin-bottom:3px;word-break:break-word;}'
        'code{background:#070a10;color:#7dd3fc;padding:1px 5px;font-family:Courier,monospace;font-size:12.5px;word-break:break-all;}'
        'pre{background:#06080d;border:1px solid #1b2436;padding:8px 10px;margin:6px 0;max-width:100%;}'
        'pre code{background:none;padding:0;color:#dbe4f2;font-size:12px;white-space:pre-wrap;word-break:break-all;}'
        'blockquote{margin:5px 0;padding:4px 10px;border-left:3px solid #38bdf8;color:#94a3b8;background:#0f141e;}'
        '.lnk{color:#38bdf8;text-decoration:underline;} hr{border:0;border-top:1px solid #222c40;margin:8px 0;}'
        '.empty{color:#64748b;text-align:center;margin-top:40px;font-size:14px;}'
        '</style></head><body>'
        + body_html +
        '<script>'
        'function tg(el){'
        'var p=el.parentNode;'
        'p.className=(p.className.indexOf("open")>=0)?"tgroup":"tgroup open";'
        '}'
        'window.scrollTo(0,document.body.scrollHeight);'
        '</script></body></html>'
    )


def _format_tool_entry(tc):
    import html as _html
    fn = tc.get("name") or (tc.get("function") or {}).get("name") or "tool"
    args = tc.get("arguments") or tc.get("args") or (tc.get("function") or {}).get("arguments") or ""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            pass
    summary = ""
    if isinstance(args, dict):
        summary = (
            args.get("toolSummary")
            or args.get("CommandLine")
            or args.get("Path")
            or args.get("query")
            or ""
        )
    elif isinstance(args, str):
        summary = args
    summary = str(summary).strip().replace("\n", " ")[:140]
    if summary:
        return f'<div class="trow"><span class="tname">{_html.escape(fn)}</span> <span class="targ">— {_html.escape(summary)}</span></div>'
    return f'<div class="trow"><span class="tname">{_html.escape(fn)}</span></div>'


def _read_agy_transcript_html(conv_id):
    if not conv_id or "/" in conv_id or "\\" in conv_id or ".." in conv_id:
        return _wrap_agy_html('<div class="empty">Select a session on the left.</div>')
    if IS_WINDOWS:
        base = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli", "brain")
    else:
        base = os.path.expanduser("~/.gemini/antigravity-cli/brain")
    tpath = os.path.join(base, conv_id, ".system_generated", "logs", "transcript.jsonl")
    if not os.path.isfile(tpath):
        return _wrap_agy_html('<div class="empty">No transcript log yet for this session.</div>')
    try:
        sz = os.path.getsize(tpath)
        with open(tpath, "rb") as f:
            if sz > 196608:
                f.seek(sz - 196608)
                f.readline()
            raw = f.read().decode("utf-8", "ignore")
        blocks = []
        pending_tools = []  # group consecutive tool calls into one expandable card!

        def _flush_tools():
            if not pending_tools:
                return
            cnt = len(pending_tools)
            lbl = f"Tools · {cnt} step" + ("s" if cnt != 1 else "")
            blocks.append(
                '<div class="tgroup">'
                '<div class="thead" onclick="tg(this)"><span class="arr"></span>' + lbl + '</div>'
                '<div class="tbody">' + "".join(pending_tools) + '</div>'
                '</div>'
            )
            pending_tools.clear()

        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            t = obj.get("type", "")
            if t == "USER_INPUT":
                c = obj.get("content") or ""
                m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", c, re.S)
                txt = (m.group(1) if m else c).strip()
                if txt:
                    _flush_tools()
                    blocks.append('<div class="msg user"><div class="role">You</div>' + _render_markdown_html(txt[:2000]) + '</div>')
            elif t == "PLANNER_RESPONSE":
                c = (obj.get("content") or "").strip()
                tcs = obj.get("tool_calls") or []
                for tc in tcs:
                    pending_tools.append(_format_tool_entry(tc))
                if c:
                    _flush_tools()
                    blocks.append('<div class="msg ai"><div class="role">Antigravity</div>' + _render_markdown_html(c[:8000]) + '</div>')
        _flush_tools()
        if not blocks:
            return _wrap_agy_html('<div class="empty">Session started — waiting for messages...</div>')
        return _wrap_agy_html("\n".join(blocks[-28:]))
    except Exception as e:
        return _wrap_agy_html(f'<div class="empty">Could not read transcript: {e}</div>')


_agy_running_procs = {}  # conv_id -> Popen


def _find_agy_pid_for_conv(conv_id):
    """Return the PID of the running interactive agy process holding presence/<conv_id>.lock, or None."""
    if IS_WINDOWS or not conv_id or conv_id == "NEW":
        return None
    suffix = os.path.join("antigravity-cli", "presence", f"{conv_id}.lock")
    for fd_path in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            target = os.readlink(fd_path)
            if target.endswith(suffix):
                return int(fd_path.split("/")[2])
        except Exception:
            pass
    return None


def _try_send_via_kitty(conv_id, text):
    """If conv_id is currently open in a Kitty terminal with remote control enabled, inject live!"""
    if IS_WINDOWS or not conv_id or conv_id == "NEW" or not shutil.which("kitty"):
        return False
    target_pid = _find_agy_pid_for_conv(conv_id)
    if not target_pid:
        return False
    socks = sorted(glob.glob("/tmp/kitty-agy*"))
    if not socks:
        return False
    for sock in socks:
        try:
            r = subprocess.run(
                ["kitty", "@", "--to", f"unix:{sock}", "ls"],
                capture_output=True, text=True, timeout=2, stdin=subprocess.DEVNULL
            )
            if r.returncode != 0 or not r.stdout:
                continue
            os_wins = json.loads(r.stdout)
            for ow in os_wins:
                for tab in ow.get("tabs", []):
                    for win in tab.get("windows", []):
                        pids = {win.get("pid")}
                        for fp in win.get("foreground_processes", []):
                            if fp.get("pid"):
                                pids.add(fp["pid"])
                        if target_pid in pids:
                            wid = str(win.get("id"))
                            clean_txt = text.replace("\r\n", " ").replace("\n", " ")
                            subprocess.run(
                                ["kitty", "@", "--to", f"unix:{sock}", "send-text", "--match", f"id:{wid}", "--", clean_txt],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, stdin=subprocess.DEVNULL
                            )
                            time.sleep(0.06)
                            subprocess.run(
                                ["kitty", "@", "--to", f"unix:{sock}", "send-text", "--match", f"id:{wid}", "\r"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, stdin=subprocess.DEVNULL
                            )
                            print(f"[AGY-Send] injected LIVE into Kitty window {wid} (pid {target_pid})!", flush=True)
                            return True
        except Exception:
            pass
    return False


def send_agy_message(conv_id, text):
    """Send a prompt into an existing (live Kitty if open, else agy -p) or new Antigravity session."""
    agy_bin = _find_agy_bin()
    if not agy_bin or not text:
        print(f"[AGY-Send] skipped: bin={agy_bin} text_len={len(text or '')}", flush=True)
        return
    def _run():
        try:
            # 1) Try live injection into the exact open Kitty terminal running this conversation!
            if _try_send_via_kitty(conv_id, text):
                for delay in (0.6, 1.5, 3.0):
                    time.sleep(delay)
                    if USB_BRIDGE is not None and USB_BRIDGE.connected and USB_BRIDGE.agy_viewing_id:
                        d = get_agy_sessions_payload(USB_BRIDGE.agy_viewing_id)
                        if d:
                            USB_BRIDGE.push_agy_sessions(d)
                return

            # 2) Fallback: run via agy CLI (-p) in its own independent systemd scope
            #    so restarting ipad-streamdeck.service NEVER kills a running turn,
            #    and --dangerously-skip-permissions prevents headless permission stalls.
            env = dict(os.environ)
            local_bin = os.path.expanduser("~/.local/bin")
            if local_bin not in env.get("PATH", ""):
                env["PATH"] = local_bin + os.pathsep + env.get("PATH", "/usr/local/bin:/usr/bin")
            cmd = []
            if not IS_WINDOWS and shutil.which("systemd-run"):
                cmd += ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"]
            cmd += [agy_bin]
            if conv_id and conv_id != "NEW":
                cmd += ["--conversation", conv_id]
            cmd += ["--mode", "auto", "--dangerously-skip-permissions", "-p", text]
            print(f"[AGY-Send] running: {cmd[:6]} ...", flush=True)
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                cwd=BASE_DIR,
                env=env,
                start_new_session=True,
            )
            if conv_id:
                _agy_running_procs[conv_id] = proc
            # Push quick refreshes so iPad sees the new user message immediately!
            for delay in (0.8, 2.0, 4.0):
                time.sleep(delay)
                if USB_BRIDGE is not None and USB_BRIDGE.connected and USB_BRIDGE.agy_viewing_id:
                    sel = "AUTO" if (conv_id == "NEW" or USB_BRIDGE.agy_viewing_id == "NEW") else USB_BRIDGE.agy_viewing_id
                    d = get_agy_sessions_payload(sel)
                    if d:
                        if sel == "AUTO" and d.get("selected"):
                            USB_BRIDGE.agy_viewing_id = d["selected"]
                        USB_BRIDGE.push_agy_sessions(d)
            _, err = proc.communicate()
            if proc.returncode not in (0, -2, -15) and err:
                print("[AGY-Send] stderr:", err.decode("utf-8", "ignore")[:240], flush=True)
            # Final forced refresh when the turn finishes so iPad never misses the final answer!
            if USB_BRIDGE is not None and USB_BRIDGE.connected and USB_BRIDGE.agy_viewing_id:
                d = get_agy_sessions_payload(USB_BRIDGE.agy_viewing_id)
                if d:
                    USB_BRIDGE.push_agy_sessions(d, force=True)
        except Exception as e:
            print("[AGY-Send] err:", e, flush=True)
    threading.Thread(target=_run, daemon=True).start()


def _agy_pins_path():
    base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "ipad-streamdeck") if IS_WINDOWS else os.path.expanduser("~/.config/ipad-streamdeck")
    return os.path.join(base, "agy_pinned.json")


def _load_agy_pins():
    try:
        with open(_agy_pins_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return set(data) if isinstance(data, list) else set()
    except Exception:
        return set()


def _save_agy_pins(pins_set):
    try:
        p = _agy_pins_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(sorted(pins_set), f)
    except Exception:
        pass


def _agy_titles_path():
    base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "ipad-streamdeck") if IS_WINDOWS else os.path.expanduser("~/.config/ipad-streamdeck")
    return os.path.join(base, "agy_titles.json")


def _load_agy_titles():
    try:
        with open(_agy_titles_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_agy_titles(titles_dict):
    try:
        p = _agy_titles_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(titles_dict, f, indent=2)
    except Exception:
        pass


def handle_agy_session_action(conv_id, action, title=""):
    """Pin, unpin, rename, stop, or delete a local Antigravity conversation."""
    if not conv_id or "/" in conv_id or "\\" in conv_id or ".." in conv_id:
        return
    if action in ("pin", "unpin"):
        pins = _load_agy_pins()
        if action == "pin":
            pins.add(conv_id)
        else:
            pins.discard(conv_id)
        _save_agy_pins(pins)
    elif action == "rename":
        titles = _load_agy_titles()
        t = (title or "").strip()[:60]
        if t:
            titles[conv_id] = t
        else:
            titles.pop(conv_id, None)
        _save_agy_titles(titles)
    elif action == "stop":
        import signal
        stopped_any = False
        proc = _agy_running_procs.pop(conv_id, None)
        if proc is not None and proc.poll() is None:
            try:
                if IS_WINDOWS:
                    proc.terminate()
                else:
                    proc.send_signal(signal.SIGINT)
                stopped_any = True
            except Exception:
                pass
        if not IS_WINDOWS:
            try:
                out = subprocess.check_output(["ps", "-eo", "pid=,comm=,args="], stderr=subprocess.DEVNULL, timeout=2).decode("utf-8", "ignore")
                matched_pids = []
                fallback_agy_pids = []
                for line in out.splitlines():
                    parts = line.strip().split(None, 2)
                    if len(parts) < 3:
                        continue
                    pid, comm, args = int(parts[0]), parts[1], parts[2]
                    if pid <= 1 or pid == os.getpid():
                        continue
                    if "agy" in comm and "server" not in args:
                        if conv_id in args:
                            matched_pids.append(pid)
                        elif comm == "agy":
                            fallback_agy_pids.append(pid)
                targets = matched_pids if matched_pids else ([] if stopped_any else fallback_agy_pids)
                for tp in targets:
                    try:
                        os.kill(tp, signal.SIGINT)
                    except OSError:
                        pass
            except Exception:
                pass
    elif action == "delete":
        pins = _load_agy_pins()
        if conv_id in pins:
            pins.discard(conv_id)
            _save_agy_pins(pins)
        titles = _load_agy_titles()
        if conv_id in titles:
            titles.pop(conv_id, None)
            _save_agy_titles(titles)
        agy_bin = _find_agy_bin()
        if agy_bin:
            try:
                subprocess.run(
                    [agy_bin, "conversations", "clean", "--yes", conv_id],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
            except Exception:
                pass


def get_agy_sessions_payload(selected_id="AUTO"):
    agy_bin = _find_agy_bin()
    pins = _load_agy_pins()
    titles = _load_agy_titles()
    sessions = []
    if agy_bin:
        try:
            out = subprocess.check_output(
                [agy_bin, "conversations", "list"],
                stderr=subprocess.DEVNULL,
                timeout=8,
            ).decode("utf-8", "ignore")
            for line in out.splitlines():
                m = re.match(
                    r"^([0-9a-f-]{36})\s+(\S+\s+\S+)\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(active|idle)\s+(.*)$",
                    line.strip(),
                )
                if m:
                    cid = m.group(1)
                    raw_title = (m.group(5).strip() or "(untitled)")
                    sessions.append({
                        "id": cid,
                        "size": m.group(2),
                        "modified": m.group(3),
                        "status": m.group(4),
                        "pinned": (cid in pins),
                        "title": (titles.get(cid) or raw_title)[:48],
                    })
        except Exception:
            pass
    pinned_list = sorted([s for s in sessions if s["pinned"]], key=lambda s: (0 if s["status"] == "active" else 1, s["modified"]), reverse=False)
    active_list = [s for s in sessions if (not s["pinned"]) and s["status"] == "active"]
    idle_list = sorted([s for s in sessions if (not s["pinned"]) and s["status"] != "active"], key=lambda s: s["modified"], reverse=True)
    sessions = (pinned_list + active_list + idle_list)[:20]

    sel = selected_id if (selected_id and selected_id != "AUTO" and any(s["id"] == selected_id for s in sessions)) else (sessions[0]["id"] if sessions else "")
    html_doc = _read_agy_transcript_html(sel) if sel else _wrap_agy_html('<div class="empty">No local Antigravity sessions found.</div>')
    return {"sessions": sessions, "selected": sel, "html": html_doc}


# ---------------------------------------------------------------------------
# Action Runner
# ---------------------------------------------------------------------------
def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _run_single_action(action):
    action_type = action.get("type", "shell")

    if action_type == "shell":
        cmd = action.get("command", "")
        if not cmd:
            return False, "Commande vide"
        subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "OK: " + action.get("label", cmd)

    elif action_type == "key":
        keys = action.get("keys", "")
        if not keys:
            return False, "Aucune touche definie"
        if IS_WINDOWS:
            return win_backend.send_hotkey(keys)
        if shutil.which("xdotool"):
            subprocess.Popen(["xdotool", "key", "--clearmodifiers", keys],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Touche: " + keys
        elif shutil.which("wtype"):
            subprocess.Popen(["wtype", keys], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Touche: " + keys
        elif shutil.which("ydotool"):
            subprocess.Popen(["ydotool", "key", keys], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Touche: " + keys
        return False, "Installe xdotool (X11) ou wtype/ydotool (Wayland)"

    elif action_type == "opendeck_key":
        pos = int(action.get("position", 0))
        if not OPENDECK.is_connected():
            return False, "OpenDeck non connecte"
        OPENDECK.push_event({"event": "keyDown", "position": pos})
        def _up():
            time.sleep(0.08)
            OPENDECK.push_event({"event": "keyUp", "position": pos})
        threading.Thread(target=_up, daemon=True).start()
        return True, f"OpenDeck #{pos + 1}"

    elif action_type == "url":
        url = action.get("url", "")
        if not url:
            return False, "URL vide"
        if IS_WINDOWS:
            os.startfile(url)
        else:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "URL ouverte"

    elif action_type == "webhook":
        url = action.get("url", "")
        method = action.get("method", "GET").upper()
        if not url:
            return False, "URL webhook vide"
        def _send():
            try:
                req = urllib.request.Request(url, method=method)
                urllib.request.urlopen(req, timeout=5)
            except Exception:
                pass
        threading.Thread(target=_send, daemon=True).start()
        return True, f"Webhook {method} envoye"

    elif action_type == "streamcontroller":
        args = action.get("args", [])
        if isinstance(args, str):
            args = args.split()
        if shutil.which("flatpak"):
            cmd = ["flatpak", "run", "com.core447.StreamController"] + args
        elif shutil.which("streamcontroller"):
            cmd = ["streamcontroller"] + args
        else:
            return False, "StreamController introuvable"
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "StreamController OK"

    elif action_type == "streamdeck_ui":
        args = action.get("args", [])
        if isinstance(args, str):
            args = args.split()
        binary = shutil.which("streamdeckc") or shutil.which("streamdeck")
        if not binary:
            return False, "streamdeckc / streamdeck introuvable"
        subprocess.Popen([binary] + args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "streamdeck-ui OK"

    elif action_type == "multi":
        steps = action.get("actions") or []
        def _run_macro():
            for st in steps:
                if st.get("type") == "delay":
                    time.sleep(max(0.01, int(st.get("ms", 200)) / 1000.0))
                else:
                    _run_single_action(st)
        threading.Thread(target=_run_macro, daemon=True).start()
        return True, f"Macro ({len(steps)} etapes)"

    elif action_type == "mute_audio":
        return _toggle_all_audio_mute()

    elif action_type == "mute_mic":
        return _toggle_all_mic_mute()

    elif action_type == "page":
        return True, "Changement de page"

    return False, "Type inconnu: " + str(action_type)


def run_button_action(btn, page_idx, btn_idx):
    extra = {}
    if btn.get("toggle"):
        key = f"{page_idx}:{btn_idx}"
        new_state = not _toggle_states.get(key, False)
        _toggle_states[key] = new_state
        extra["toggleState"] = new_state
        if new_state and btn.get("stateOn") and btn["stateOn"].get("command"):
            ok, msg = _run_single_action({"type": "shell", "command": btn["stateOn"]["command"], "label": btn["stateOn"].get("label", btn.get("label", ""))})
            return ok, msg, extra
    ok, msg = _run_single_action(btn)
    return ok, msg, extra


def install_opendeck_plugin():
    if not os.path.isdir(PLUGIN_SRC_DIR):
        return False, "Dossier plugin introuvable: " + PLUGIN_SRC_DIR
    home = os.path.expanduser("~")
    targets = []
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))
        targets.append(os.path.join(appdata, "opendeck", "plugins"))
    else:
        native_cfg = os.path.join(home, ".config", "opendeck")
        flatpak_cfg = os.path.join(home, ".var", "app", "me.amankhanna.opendeck", "config", "opendeck")
        if os.path.isdir(native_cfg) or shutil.which("opendeck"):
            targets.append(os.path.join(native_cfg, "plugins"))
        if os.path.isdir(flatpak_cfg) or (shutil.which("flatpak") and subprocess.run(["flatpak", "info", "me.amankhanna.opendeck"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0):
            targets.append(os.path.join(flatpak_cfg, "plugins"))
        if not targets:
            targets.append(os.path.join(native_cfg, "plugins"))

    installed = []
    for tdir in targets:
        os.makedirs(tdir, exist_ok=True)
        dest = os.path.join(tdir, "com.ipad.streamdeck.sdPlugin")
        if os.path.exists(dest):
            shutil.rmtree(dest)
        shutil.copytree(PLUGIN_SRC_DIR, dest)
        for exe in ("run.sh", "bridge.py"):
            p = os.path.join(dest, exe)
            if os.path.exists(p):
                os.chmod(p, 0o755)
        installed.append(dest)
    return True, "Plugin installe dans : " + ", ".join(installed) + " (redemarre OpenDeck !)"


# ---------------------------------------------------------------------------
# HTTP Server
# ---------------------------------------------------------------------------
class StreamDeckHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass

    def log_message(self, format, *args):
        path = str(args[0]) if args else ""
        if "/api/state" in path or "/api/opendeck/poll" in path or "/api/opendeck/status" in path or "/api/opendeck/img/" in path:
            return
        sys.stdout.write("[iPad-Deck] %s - %s\n" % (self.address_string(), format % args))
        sys.stdout.flush()

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html, code=200):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._send_html(HOME_HTML)
        elif path in ("/deck", "/deck/"):
            self._send_html(IPAD_HTML)
        elif path == "/api/hub/status":
            self._send_json({
                "ipadConnected": bool(USB_BRIDGE is not None and getattr(USB_BRIDGE, "connected", False)),
                "transport": (getattr(USB_BRIDGE, "transport", "") if USB_BRIDGE is not None else ""),
                "opendeckConnected": bool(OPENDECK.connected),
                "matterOnline": smart_home.is_matter_online(),
            })
        elif path in ("/studio", "/editor", "/studio/"):
            self._send_html(STUDIO_HTML)
        elif path in ("/smarthome", "/smarthome/"):
            self._send_html(SMARTHOME_HTML)
        elif path in ("/settings", "/settings/"):
            self._send_html(SETTINGS_HTML)
        elif path == "/api/ipad/settings":
            cfg = load_config()
            st = dict(cfg.get("ipadSettings") or {})
            od = cfg.get("opendeck") or {}
            st.setdefault("showTopBar", True)
            st.setdefault("showBattery", True)
            st.setdefault("showClockBtn", True)
            st.setdefault("showVolumeBar", True)
            st.setdefault("showTabBar", True)
            st.setdefault("showControlsBtn", True)
            st.setdefault("showSmartHomeBtn", True)
            st.setdefault("keepAwake", True)
            st.setdefault("brightness", (cfg.get("theme") or {}).get("brightness", 100))
            st.setdefault("ciderQueueLimit", 50)
            st["odCols"] = int(od.get("columns", 5))
            st["odRows"] = int(od.get("rows", 3))
            self._send_json(st)
        elif path == "/api/smarthome/status":
            st = smart_home.get_public_config()
            st["lan_url"] = f"http://{get_lan_ip()}:{PORT}/smarthome"
            self._send_json(st)
        elif path == "/api/monitors/list":
            self._send_json({"monitors": _list_pc_monitors()})
        elif path == "/api/smarthome/qr.svg":
            try:
                import segno
                url = f"http://{get_lan_ip()}:{PORT}/smarthome"
                buf = io.BytesIO()
                segno.make(url).save(buf, kind="svg", scale=6, border=2, dark="#0b0e14", light="#ffffff")
                data = buf.getvalue()
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self._send_json({"ok": False, "message": str(e)}, 500)
        elif path == "/api/config":
            try:
                cfg = load_config()
                OPENDECK.sync_device_from_config(cfg)
                self._send_json(cfg)
            except Exception as e:
                self._send_json({"ok": False, "message": str(e)}, 500)
        elif path == "/api/state":
            qs = parse_qs(parsed.query)
            cv = int(qs.get("cv", ["-1"])[0])
            ov = int(qs.get("ov", ["-1"])[0])
            wait = qs.get("wait", ["0"])[0] == "1"
            load_config()
            if wait and cv == _config_version and ov == OPENDECK.version:
                with _state_cond:
                    _state_cond.wait(timeout=15.0)
            self._send_json({
                "configVersion": _config_version,
                "widgets": get_widgets(),
                "toggleStates": dict(_toggle_states),
                "opendeck": OPENDECK.snapshot(since_version=ov),
            })
        elif path == "/api/assets":
            files = []
            if os.path.isdir(ASSETS_DIR):
                for fn in sorted(os.listdir(ASSETS_DIR), reverse=True):
                    if not fn.startswith("."):
                        files.append("/assets/" + fn)
            self._send_json({"ok": True, "assets": files})
        elif path.startswith("/download/"):
            fn = os.path.basename(path[len("/download/"):])
            full = os.path.join(BASE_DIR, "dist", fn)
            if os.path.isfile(full):
                with open(full, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fn}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
        elif path.startswith("/assets/"):
            fn = os.path.basename(path[len("/assets/"):])
            full = os.path.join(ASSETS_DIR, fn)
            if os.path.isfile(full):
                ctype, _ = mimetypes.guess_type(full)
                with open(full, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
        elif path == "/api/opendeck/status":
            self._send_json(OPENDECK.snapshot(since_version=-1))
        elif path.startswith("/api/opendeck/img/"):
            pos_str = path[len("/api/opendeck/img/"):].strip("/")
            item = OPENDECK.get_image_bytes(pos_str)
            if item:
                data, ctype = item
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=31536000")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
        elif path == "/api/opendeck/poll":
            evs, dev = OPENDECK.pop_events_long_poll(timeout=15.0)
            self._send_json({"ok": True, "events": evs, "device": dev})
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/config":
                cfg = self._read_json_body()
                save_config(cfg)
                OPENDECK.sync_device_from_config(cfg)
                self._send_json({"ok": True, "version": _config_version})

            elif path == "/api/trigger":
                payload = self._read_json_body()
                page_idx = int(payload.get("page", 0))
                btn_idx = int(payload.get("index", 0))
                cfg = load_config()
                btn = cfg["pages"][page_idx]["buttons"][btn_idx]
                ok, msg, extra = run_button_action(btn, page_idx, btn_idx)
                resp = {"ok": ok, "message": msg}
                resp.update(extra)
                self._send_json(resp)

            elif path == "/api/volume":
                payload = self._read_json_body()
                if not shutil.which("pactl"):
                    self._send_json({"ok": False, "message": "pactl introuvable"})
                    return
                if payload.get("mute"):
                    ok, msg = _toggle_all_audio_mute()
                    vol = _widget_cache["values"].get("volume", _read_volume())
                    self._send_json({"ok": ok, "volume": vol, "message": msg})
                    return
                elif "delta" in payload:
                    delta = int(payload["delta"])
                    sign = "+" if delta >= 0 else ""
                    try:
                        out = subprocess.check_output(["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
                        sinks = [line.split()[0] for line in out.splitlines() if line.strip()]
                    except Exception:
                        sinks = ["@DEFAULT_SINK@"]
                    for s in sinks:
                        subprocess.run(["pactl", "set-sink-volume", s, f"{sign}{delta}%"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
                vol = _read_volume()
                _widget_cache["values"]["volume"] = vol
                self._send_json({"ok": True, "volume": vol, "message": "Volume: " + vol})

            elif path == "/api/upload":
                payload = self._read_json_body()
                fname = re.sub(r"[^a-zA-Z0-9._-]", "_", payload.get("filename", "img.png"))
                data_url = payload.get("data", "")
                if "," not in data_url:
                    self._send_json({"ok": False, "message": "Data URI invalide"}, 400)
                    return
                _, b64 = data_url.split(",", 1)
                raw = base64.b64decode(b64)
                stem = os.path.splitext(fname)[0][:32]
                out_name = f"{int(time.time())}_{stem}.png"
                out_path = os.path.join(ASSETS_DIR, out_name)
                if HAS_PIL:
                    im = Image.open(io.BytesIO(raw))
                    im.thumbnail((1024, 1024))
                    im.save(out_path, format="PNG", optimize=True)
                else:
                    ext = os.path.splitext(fname)[1] or ".png"
                    out_name = f"{int(time.time())}_{stem}{ext}"
                    out_path = os.path.join(ASSETS_DIR, out_name)
                    with open(out_path, "wb") as f:
                        f.write(raw)
                self._send_json({"ok": True, "path": "/assets/" + out_name})

            elif path == "/api/opendeck/event":
                msg = self._read_json_body()
                OPENDECK.handle_bridge_event(msg)
                self._send_json({"ok": True})

            elif path == "/api/opendeck/key":
                payload = self._read_json_body()
                ev = payload.get("event", "keyDown")
                pos = int(payload.get("position", 0))
                if not OPENDECK.is_connected():
                    self._send_json({"ok": False, "message": "OpenDeck non connecte"})
                    return
                OPENDECK.push_event({"event": ev, "position": pos})
                self._send_json({"ok": True})

            elif path == "/api/opendeck/resize":
                payload = self._read_json_body()
                name = payload.get("name", "iPad Stream Deck")
                rows = max(1, min(8, int(payload.get("rows", 3))))
                cols = max(1, min(10, int(payload.get("columns", 5))))
                with OPENDECK.lock:
                    OPENDECK.device["name"] = name
                    OPENDECK.device["rows"] = rows
                    OPENDECK.device["columns"] = cols
                    OPENDECK.images_raw.clear()
                    OPENDECK.image_hashes.clear()
                    OPENDECK.image_versions.clear()
                    OPENDECK.version += 1
                notify_state_change()
                OPENDECK.push_event({"event": "resize", "name": name, "rows": rows, "columns": cols})
                self._send_json({"ok": True})

            elif path == "/api/opendeck/rerender":
                OPENDECK.push_event({"event": "rerenderImages"})
                self._send_json({"ok": True})

            elif path == "/api/opendeck/install":
                ok, msg = install_opendeck_plugin()
                self._send_json({"ok": ok, "message": msg})

            elif path == "/api/discord/soundboard_mute":
                st = SOUNDBOARD_MUTER.toggle()
                dv = dict(_widget_cache.get("discordVoice") or {"channel": DISCORD_VOICE.channel_name, "users": list(DISCORD_VOICE.users)})
                dv["soundboardMuted"] = st
                _widget_cache["discordVoice"] = dv
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": True, "soundboardMuted": st})

            elif path == "/api/system/shutdown_prompt":
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_shutdown_prompt()
                self._send_json({"ok": True})

            elif path == "/api/system/lock":
                def _do_lock():
                    if IS_WINDOWS:
                        try:
                            import ctypes
                            ctypes.windll.user32.LockWorkStation()
                        except Exception:
                            pass
                    else:
                        if shutil.which("loginctl"):
                            subprocess.run(["loginctl", "lock-session"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        elif shutil.which("qdbus6"):
                            subprocess.run(["qdbus6", "org.freedesktop.ScreenSaver", "/ScreenSaver", "Lock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                threading.Thread(target=_do_lock, daemon=True).start()
                self._send_json({"ok": True})

            elif path == "/api/system/screens_off":
                def _do_screens_off():
                    time.sleep(0.25)
                    if IS_WINDOWS:
                        try:
                            import ctypes
                            # HWND_BROADCAST=0xFFFF, WM_SYSCOMMAND=0x0112, SC_MONITORPOWER=0xF170, POWER_OFF=2
                            ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
                        except Exception:
                            pass
                    else:
                        if shutil.which("kscreen-doctor"):
                            subprocess.run(["kscreen-doctor", "--dpms", "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3.0)
                        elif shutil.which("qdbus6"):
                            subprocess.run(["qdbus6", "org.kde.kglobalaccel", "/component/org_kde_powerdevil", "invokeShortcut", "Turn Off Screen"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3.0)
                        elif shutil.which("xset"):
                            subprocess.run(["xset", "dpms", "force", "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3.0)
                threading.Thread(target=_do_screens_off, daemon=True).start()
                self._send_json({"ok": True})

            elif path == "/api/system/keepawake":
                body = self._read_json_body()
                act = (body.get("action") or "toggle").lower()
                if act == "status":
                    active = _get_keepawake_state()
                elif act == "on":
                    active = _set_keepawake_state(True)
                elif act == "off":
                    active = _set_keepawake_state(False)
                else:
                    active = _set_keepawake_state(not _get_keepawake_state())
                self._send_json({"ok": True, "active": active})

            elif path == "/api/system/sunshine":
                body = self._read_json_body()
                act = (body.get("action") or "toggle").lower()
                if act == "status":
                    active = _get_sunshine_state()
                elif act == "on":
                    active = _set_sunshine_state(True)
                elif act == "off":
                    active = _set_sunshine_state(False)
                else:
                    active = _set_sunshine_state(not _get_sunshine_state())
                self._send_json({"ok": True, "active": active})

            elif path == "/api/system/screenshot":
                body = self._read_json_body()
                mode = (body.get("mode") or "region").lower()
                def _do_screenshot(m=mode):
                    if IS_WINDOWS:
                        try:
                            import ctypes
                            # Win+Shift+S -> Windows Snipping Tool to clipboard
                            u32 = ctypes.windll.user32
                            u32.keybd_event(0x5B, 0, 0, 0)
                            u32.keybd_event(0x10, 0, 0, 0)
                            u32.keybd_event(0x53, 0, 0, 0)
                            u32.keybd_event(0x53, 0, 2, 0)
                            u32.keybd_event(0x10, 0, 2, 0)
                            u32.keybd_event(0x5B, 0, 2, 0)
                        except Exception:
                            pass
                        return
                    if shutil.which("spectacle"):
                        flag = {"region": "-r", "active": "-a", "monitor": "-m", "full": "-f"}.get(m, "-r")
                        subprocess.Popen(
                            ["spectacle", flag, "-b", "-n", "-c"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        )
                threading.Thread(target=_do_screenshot, daemon=True).start()
                self._send_json({"ok": True})

            elif path == "/api/smarthome/quick_toggle":
                body = self._read_json_body()
                dev_id = (body.get("deviceId") or "__ALL_BOOT__").strip()
                mode = (body.get("mode") or "toggle").strip()
                act = (body.get("action") or "toggle").strip().lower()
                res = _smarthome_quick_toggle(dev_id, mode, act)
                self._send_json(res)

            elif path == "/api/system/sunshine":
                body = self._read_json_body()
                act = (body.get("action") or "toggle").lower()
                if act == "status":
                    active = _is_sunshine_running()
                elif act == "on":
                    active = _set_sunshine_state(True)
                elif act == "off":
                    active = _set_sunshine_state(False)
                else:
                    active = _set_sunshine_state(not _is_sunshine_running())
                self._send_json({"ok": True, "active": active})

            elif path == "/api/cider/queue_open":
                def _push_q():
                    def _on_art(ak, raw):
                        if USB_BRIDGE is not None and raw:
                            USB_BRIDGE.push_asset_img("cqart:" + ak, raw)
                    q = CIDER_NP.get_queue(limit=int((load_config().get("ipadSettings") or {}).get("ciderQueueLimit", 50)), on_art_ready=_on_art)
                    if USB_BRIDGE is not None:
                        USB_BRIDGE.push_cider_queue(q)
                threading.Thread(target=_push_q, daemon=True).start()
                self._send_json({"ok": True})

            elif path == "/api/ipad/open_terminal":
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_open_overlay(1)
                self._send_json({"ok": True})

            elif path == "/api/ipad/open_clipboard":
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_open_overlay(2)
                self._send_json({"ok": True})

            elif path == "/api/ipad/open_agy_sessions":
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_open_overlay(3)
                    def _push_init():
                        d = get_agy_sessions_payload("AUTO")
                        if d and USB_BRIDGE is not None and USB_BRIDGE.connected:
                            USB_BRIDGE.agy_viewing_id = d.get("selected") or "AUTO"
                            USB_BRIDGE.push_agy_sessions(d)
                    threading.Thread(target=_push_init, daemon=True).start()
                self._send_json({"ok": True})

            elif path == "/api/ipad/open_screen_preview":
                body = self._read_json_body()
                scr = (body.get("screen") or "DP-1").strip()
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_open_overlay(4)
                _set_screen_preview(scr)
                self._send_json({"ok": True, "screen": scr})

            elif path == "/api/ipad/settings":
                body = self._read_json_body()
                cfg = load_config()
                st = dict(cfg.get("ipadSettings") or {})
                for k in ("showTopBar", "showBattery", "showClockBtn", "showVolumeBar", "showTabBar", "showControlsBtn", "showSmartHomeBtn", "keepAwake"):
                    if k in body:
                        st[k] = bool(body[k])
                if "brightness" in body:
                    st["brightness"] = max(10, min(100, int(body["brightness"])))
                    cfg.setdefault("theme", {})["brightness"] = st["brightness"]
                if "ciderQueueLimit" in body:
                    st["ciderQueueLimit"] = max(5, min(200, int(body["ciderQueueLimit"])))
                if "odCols" in body:
                    cfg.setdefault("opendeck", {})["columns"] = max(2, min(8, int(body["odCols"])))
                if "odRows" in body:
                    cfg.setdefault("opendeck", {})["rows"] = max(1, min(6, int(body["odRows"])))
                cfg["ipadSettings"] = st
                save_config(cfg)
                OPENDECK.sync_device_from_config(cfg)
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_config()
                self._send_json({"ok": True, "settings": st})

            elif path == "/api/smarthome/sync/govee":
                body = self._read_json_body()
                ok, msg, devs = smart_home.sync_govee(body.get("api_key"))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg, "devices": devs})

            elif path == "/api/smarthome/sync/meross":
                body = self._read_json_body()
                ok, msg, devs = smart_home.sync_meross(body.get("email"), body.get("password"), body.get("region"))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg, "devices": devs})

            elif path == "/api/smarthome/sync/homeassistant":
                body = self._read_json_body()
                ok, msg, devs = smart_home.sync_homeassistant(body.get("url"), body.get("token"))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg, "devices": devs})

            elif path == "/api/smarthome/matter/pair":
                body = self._read_json_body()
                ok, msg, devs = smart_home.pair_matter(body.get("code"), body.get("name"))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg, "devices": devs})

            elif path == "/api/smarthome/sync/matter":
                ok, msg, devs = smart_home.sync_matter()
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg, "devices": devs})

            elif path == "/api/smarthome/googlehome/add":
                body = self._read_json_body()
                ok, msg, dev = smart_home.add_google_home_routine(body.get("name"), body.get("on_url"), body.get("off_url"))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg, "device": dev})

            elif path == "/api/smarthome/device/remove":
                body = self._read_json_body()
                ok, msg = smart_home.remove_device(body.get("device_id", ""))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg})

            elif path == "/api/smarthome/device/toggle":
                body = self._read_json_body()
                ok, msg = smart_home.set_device_enabled(body.get("device_id", ""), body.get("enabled", True))
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg})

            elif path == "/api/smarthome/control":
                body = self._read_json_body()
                ok, msg = smart_home.control_device(body.get("device_id", ""), body.get("action", "on"), body.get("value"))
                self._send_json({"ok": ok, "message": msg})

            elif path == "/api/smarthome/all":
                body = self._read_json_body()
                ok, msg, res = smart_home.control_all(body.get("action", "on"))
                self._send_json({"ok": ok, "message": msg, "results": res})

            elif path == "/api/smarthome/automations":
                body = self._read_json_body()
                ok, msg = smart_home.update_automations(body)
                if ok and USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                self._send_json({"ok": ok, "message": msg})

            elif path == "/api/smarthome/run":
                body = self._read_json_body()
                ok, msg, res = smart_home.run_automation(body.get("trigger", "on_boot"), force=True)
                self._send_json({"ok": ok, "message": msg, "results": res})

            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
        except Exception as e:
            self._send_json({"ok": False, "message": str(e)}, 500)


_monitor_lock = threading.Lock()
_monitor_cond = threading.Condition(_monitor_lock)
_monitor_pending = {}  # (bus, vcp) -> val


def _monitor_worker_loop():
    all_buses = [6, 5]
    while True:
        with _monitor_cond:
            while not _monitor_pending:
                _monitor_cond.wait()
            items = list(_monitor_pending.items())
            _monitor_pending.clear()
        if IS_WINDOWS:
            for (bus, vcp), val in items:
                win_backend.apply_monitor_vcp(bus, vcp, val)
            continue
        if not shutil.which("ddcutil"):
            continue
        for (bus, vcp), val in items:
            vcp_hex = f"0x{vcp:02x}"
            val_arg = f"0x{val:02x}" if vcp == 0x60 else str(int(val))
            target_buses = all_buses if bus == 0 else [bus]
            threads = []
            for b in target_buses:
                def _run_one(bus_id=b):
                    try:
                        subprocess.run(
                            ["ddcutil", "--bus", str(bus_id), "--noverify", "setvcp", vcp_hex, val_arg],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0
                        )
                    except Exception:
                        pass
                t = threading.Thread(target=_run_one, daemon=True)
                t.start()
                threads.append(t)
            # Also control vertical monitor (DP-2, PHL 223V5 without DDC/CI) via KDE kscreen-doctor!
            if bus == 0 and vcp == 0x10 and shutil.which("kscreen-doctor"):
                def _run_kscreen(v=max(10, min(100, int(val)))):
                    try:
                        subprocess.run(
                            ["kscreen-doctor", f"output.DP-2.brightness.{v}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3.0
                        )
                    except Exception:
                        pass
                tk = threading.Thread(target=_run_kscreen, daemon=True)
                tk.start()
                threads.append(tk)
            for t in threads:
                t.join(timeout=4.5)


def _queue_monitor_vcp(bus, vcp, val):
    with _monitor_cond:
        _monitor_pending[(int(bus), int(vcp))] = int(val)
        _monitor_cond.notify_all()


# ---------------------------------------------------------------------------
# On-Demand Screen Preview Streamer (0% CPU/GPU when closed!)
# ---------------------------------------------------------------------------
_scr_lock = threading.Lock()
_scr_cond = threading.Condition(_scr_lock)
_scr_target = ""  # "" = stopped (0% CPU), else monitor name ("DP-1", "DP-2", "HDMI-A-1", "ALL")
_scr_cached_mons = []
_scr_uinput = None
_scr_uinput_rel = None
_scr_uinput_kbd = None
_scr_uinput_lock = threading.Lock()


def _get_uinput_mouse():
    global _scr_uinput
    if IS_WINDOWS:
        return None
    with _scr_uinput_lock:
        if _scr_uinput is not None:
            return _scr_uinput
        try:
            from evdev import UInput, AbsInfo, ecodes as e
            cap = {
                e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
                e.EV_ABS: [
                    (e.ABS_X, AbsInfo(value=0, min=0, max=65535, fuzz=0, flat=0, resolution=0)),
                    (e.ABS_Y, AbsInfo(value=0, min=0, max=65535, fuzz=0, flat=0, resolution=0)),
                ],
            }
            _scr_uinput = UInput(cap, name="iPad-StreamDeck-TouchPointer")
            return _scr_uinput
        except Exception as ex:
            print("[Screen-Touch] UInput error:", ex, flush=True)
            return None


def _get_uinput_trackpad():
    global _scr_uinput_rel
    if IS_WINDOWS:
        return None
    with _scr_uinput_lock:
        if _scr_uinput_rel is not None:
            return _scr_uinput_rel
        try:
            from evdev import UInput, ecodes as e
            cap = {
                e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
                e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL],
            }
            _scr_uinput_rel = UInput(cap, name="iPad-StreamDeck-Trackpad")
            return _scr_uinput_rel
        except Exception as ex:
            print("[Screen-Trackpad] UInput error:", ex, flush=True)
            return None


def _get_uinput_keyboard():
    global _scr_uinput_kbd
    if IS_WINDOWS:
        return None
    with _scr_uinput_lock:
        if _scr_uinput_kbd is not None:
            return _scr_uinput_kbd
        try:
            from evdev import UInput, ecodes as e
            keys = [
                e.KEY_ESC, e.KEY_1, e.KEY_2, e.KEY_3, e.KEY_4, e.KEY_5, e.KEY_6, e.KEY_7, e.KEY_8, e.KEY_9, e.KEY_0,
                e.KEY_MINUS, e.KEY_EQUAL, e.KEY_BACKSPACE, e.KEY_TAB,
                e.KEY_Q, e.KEY_W, e.KEY_E, e.KEY_R, e.KEY_T, e.KEY_Y, e.KEY_U, e.KEY_I, e.KEY_O, e.KEY_P,
                e.KEY_LEFTBRACE, e.KEY_RIGHTBRACE, e.KEY_ENTER, e.KEY_LEFTCTRL,
                e.KEY_A, e.KEY_S, e.KEY_D, e.KEY_F, e.KEY_G, e.KEY_H, e.KEY_J, e.KEY_K, e.KEY_L,
                e.KEY_SEMICOLON, e.KEY_APOSTROPHE, e.KEY_GRAVE, e.KEY_LEFTSHIFT, e.KEY_BACKSLASH,
                e.KEY_Z, e.KEY_X, e.KEY_C, e.KEY_V, e.KEY_B, e.KEY_N, e.KEY_M,
                e.KEY_COMMA, e.KEY_DOT, e.KEY_SLASH, e.KEY_SPACE, e.KEY_DELETE,
            ]
            _scr_uinput_kbd = UInput({e.EV_KEY: keys}, name="iPad-StreamDeck-Keyboard")
            return _scr_uinput_kbd
        except Exception as ex:
            print("[Screen-Key] UInput error:", ex, flush=True)
            return None


def _on_screen_key(text):
    """Inject live keystrokes / text typed on the iPad Screen Preview keyboard into the PC."""
    if not text:
        return
    if IS_WINDOWS:
        try:
            import ctypes
            u32 = ctypes.windll.user32
            for ch in text:
                vk = None
                if ch == "\b":
                    vk = 0x08
                elif ch in ("\n", "\r"):
                    vk = 0x0D
                elif ch == "\t":
                    vk = 0x09
                elif ch == "\x1b":
                    vk = 0x1B
                elif ch == "\x7f":
                    vk = 0x2E
                if vk is not None:
                    u32.keybd_event(vk, 0, 0, 0)
                    u32.keybd_event(vk, 0, 2, 0)
                else:
                    # SendInput Unicode char
                    class KEYBDINPUT(ctypes.Structure):
                        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]
                    class INPUT(ctypes.Structure):
                        _fields_ = [("type", ctypes.c_ulong), ("ki", KEYBDINPUT)]
                    code = ord(ch)
                    inp_dn = INPUT(1, KEYBDINPUT(0, code, 0x0004, 0, None))
                    inp_up = INPUT(1, KEYBDINPUT(0, code, 0x0006, 0, None))
                    arr = (INPUT * 2)(inp_dn, inp_up)
                    u32.SendInput(2, arr, ctypes.sizeof(INPUT))
        except Exception:
            pass
        return

    ui = _get_uinput_keyboard()
    if ui is None:
        return
    try:
        from evdev import ecodes as e
        us_map = {
            "a": (e.KEY_A, False), "b": (e.KEY_B, False), "c": (e.KEY_C, False), "d": (e.KEY_D, False),
            "e": (e.KEY_E, False), "f": (e.KEY_F, False), "g": (e.KEY_G, False), "h": (e.KEY_H, False),
            "i": (e.KEY_I, False), "j": (e.KEY_J, False), "k": (e.KEY_K, False), "l": (e.KEY_L, False),
            "m": (e.KEY_M, False), "n": (e.KEY_N, False), "o": (e.KEY_O, False), "p": (e.KEY_P, False),
            "q": (e.KEY_Q, False), "r": (e.KEY_R, False), "s": (e.KEY_S, False), "t": (e.KEY_T, False),
            "u": (e.KEY_U, False), "v": (e.KEY_V, False), "w": (e.KEY_W, False), "x": (e.KEY_X, False),
            "y": (e.KEY_Y, False), "z": (e.KEY_Z, False),
            "0": (e.KEY_0, False), "1": (e.KEY_1, False), "2": (e.KEY_2, False), "3": (e.KEY_3, False),
            "4": (e.KEY_4, False), "5": (e.KEY_5, False), "6": (e.KEY_6, False), "7": (e.KEY_7, False),
            "8": (e.KEY_8, False), "9": (e.KEY_9, False),
            " ": (e.KEY_SPACE, False), "-": (e.KEY_MINUS, False), "=": (e.KEY_EQUAL, False),
            "[": (e.KEY_LEFTBRACE, False), "]": (e.KEY_RIGHTBRACE, False), "\\": (e.KEY_BACKSLASH, False),
            ";": (e.KEY_SEMICOLON, False), "'": (e.KEY_APOSTROPHE, False), "`": (e.KEY_GRAVE, False),
            ",": (e.KEY_COMMA, False), ".": (e.KEY_DOT, False), "/": (e.KEY_SLASH, False),
            "!": (e.KEY_1, True), "@": (e.KEY_2, True), "#": (e.KEY_3, True), "$": (e.KEY_4, True),
            "%": (e.KEY_5, True), "^": (e.KEY_6, True), "&": (e.KEY_7, True), "*": (e.KEY_8, True),
            "(": (e.KEY_9, True), ")": (e.KEY_0, True), "_": (e.KEY_MINUS, True), "+": (e.KEY_EQUAL, True),
            "{": (e.KEY_LEFTBRACE, True), "}": (e.KEY_RIGHTBRACE, True), "|": (e.KEY_BACKSLASH, True),
            ":": (e.KEY_SEMICOLON, True), '"': (e.KEY_APOSTROPHE, True), "~": (e.KEY_GRAVE, True),
            "<": (e.KEY_COMMA, True), ">": (e.KEY_DOT, True), "?": (e.KEY_SLASH, True),
        }
        special = {
            "\b": e.KEY_BACKSPACE,
            "\n": e.KEY_ENTER,
            "\r": e.KEY_ENTER,
            "\t": e.KEY_TAB,
            "\x1b": e.KEY_ESC,
            "\x7f": e.KEY_DELETE,
        }

        def _tap(kc, shift=False):
            with _scr_uinput_lock:
                if shift:
                    ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
                    ui.syn()
                ui.write(e.EV_KEY, kc, 1)
                ui.syn()
                ui.write(e.EV_KEY, kc, 0)
                ui.syn()
                if shift:
                    ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                    ui.syn()

        for ch in text:
            if ch in special:
                _tap(special[ch], False)
            elif ch in us_map:
                kc, sh = us_map[ch]
                _tap(kc, sh)
            elif "A" <= ch <= "Z":
                kc, _ = us_map[ch.lower()]
                _tap(kc, True)
            else:
                # Non-ASCII / accented UTF-8 (é, è, à, ç, €...) -> wl-copy + Ctrl+V
                if shutil.which("wl-copy"):
                    try:
                        subprocess.run(["wl-copy", "--", ch], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)
                        with _scr_uinput_lock:
                            ui.write(e.EV_KEY, e.KEY_LEFTCTRL, 1)
                            ui.syn()
                            ui.write(e.EV_KEY, e.KEY_V, 1)
                            ui.syn()
                            ui.write(e.EV_KEY, e.KEY_V, 0)
                            ui.syn()
                            ui.write(e.EV_KEY, e.KEY_LEFTCTRL, 0)
                            ui.syn()
                    except Exception:
                        pass
    except Exception:
        pass


def _on_screen_touch(kind, nx, ny):
    """Handle both Direct Touch (kind 0..2, normalized 0..1) and Trackpad (kind 10..13, relative dx/dy)."""
    global _scr_cached_mons
    if not _scr_target:
        return

    # Trackpad relative mode (kind 10=move, 11=left click, 12=right click, 13=scroll)
    if kind >= 10:
        dx = int(nx)
        dy = int(ny)
        if IS_WINDOWS:
            try:
                import ctypes
                u32 = ctypes.windll.user32
                if kind == 10 and (dx or dy):
                    u32.mouse_event(0x0001, dx, dy, 0, 0)
                elif kind == 11:
                    u32.mouse_event(0x0002, 0, 0, 0, 0)
                    u32.mouse_event(0x0004, 0, 0, 0, 0)
                elif kind == 12:
                    u32.mouse_event(0x0008, 0, 0, 0, 0)
                    u32.mouse_event(0x0010, 0, 0, 0, 0)
                elif kind == 13 and dy:
                    u32.mouse_event(0x0800, 0, 0, dy * 120, 0)
            except Exception:
                pass
            return
        ui = _get_uinput_trackpad()
        if ui is None:
            return
        try:
            from evdev import ecodes as e
            with _scr_uinput_lock:
                if kind == 10:
                    if dx:
                        ui.write(e.EV_REL, e.REL_X, dx)
                    if dy:
                        ui.write(e.EV_REL, e.REL_Y, dy)
                    if dx or dy:
                        ui.syn()
                elif kind == 11:
                    ui.write(e.EV_KEY, e.BTN_LEFT, 1)
                    ui.syn()
                    ui.write(e.EV_KEY, e.BTN_LEFT, 0)
                    ui.syn()
                elif kind == 12:
                    ui.write(e.EV_KEY, e.BTN_RIGHT, 1)
                    ui.syn()
                    ui.write(e.EV_KEY, e.BTN_RIGHT, 0)
                    ui.syn()
                elif kind == 13 and dy:
                    ui.write(e.EV_REL, e.REL_WHEEL, dy)
                    ui.syn()
        except Exception:
            pass
        return

    nx = max(0.0, min(1.0, float(nx)))
    ny = max(0.0, min(1.0, float(ny)))
    target = _scr_target
    if not _scr_cached_mons:
        _scr_cached_mons = _list_pc_monitors()
    mons = _scr_cached_mons

    # Compute normalized (gx, gy) in 0..1 across the full virtual desktop
    gx, gy = nx, ny
    if mons:
        min_x = min(m["x"] for m in mons)
        min_y = min(m["y"] for m in mons)
        max_x = max(m["x"] + m["w"] for m in mons)
        max_y = max(m["y"] + m["h"] for m in mons)
        tot_w = max(1, max_x - min_x)
        tot_h = max(1, max_y - min_y)
        if target.upper() != "ALL":
            mon = next((m for m in mons if m["name"].lower() == target.lower()), None)
            if mon:
                px = (mon["x"] - min_x) + nx * mon["w"]
                py = (mon["y"] - min_y) + ny * mon["h"]
                gx = max(0.0, min(1.0, px / tot_w))
                gy = max(0.0, min(1.0, py / tot_h))

    ax = int(round(gx * 65535.0))
    ay = int(round(gy * 65535.0))

    if IS_WINDOWS:
        try:
            import ctypes
            u32 = ctypes.windll.user32
            MOUSEEVENTF_MOVE = 0x0001
            MOUSEEVENTF_LEFTDOWN = 0x0002
            MOUSEEVENTF_LEFTUP = 0x0004
            MOUSEEVENTF_RIGHTDOWN = 0x0008
            MOUSEEVENTF_RIGHTUP = 0x0010
            MOUSEEVENTF_ABSOLUTE = 0x8000
            MOUSEEVENTF_VIRTUALDESK = 0x4000
            u32.mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay, 0, 0)
            if kind == 1:
                u32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            elif kind == 2:
                u32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
                u32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
        except Exception:
            pass
        return

    ui = _get_uinput_mouse()
    if ui is None:
        return
    try:
        from evdev import ecodes as e
        with _scr_uinput_lock:
            ui.write(e.EV_ABS, e.ABS_X, ax)
            ui.write(e.EV_ABS, e.ABS_Y, ay)
            ui.syn()
            if kind == 1:
                ui.write(e.EV_KEY, e.BTN_LEFT, 1)
                ui.syn()
                ui.write(e.EV_KEY, e.BTN_LEFT, 0)
                ui.syn()
            elif kind == 2:
                ui.write(e.EV_KEY, e.BTN_RIGHT, 1)
                ui.syn()
                ui.write(e.EV_KEY, e.BTN_RIGHT, 0)
                ui.syn()
    except Exception:
        pass


def _list_pc_monitors():
    mons = []
    if IS_WINDOWS:
        try:
            import ctypes
            from PIL import ImageGrab
            im = ImageGrab.grab(all_screens=True)
            mons.append({"name": "ALL", "x": 0, "y": 0, "w": im.width, "h": im.height, "label": f"All Screens ({im.width}x{im.height})"})
        except Exception:
            pass
        return mons
    try:
        out = subprocess.check_output(["kscreen-doctor", "-o"], stderr=subprocess.DEVNULL, timeout=2.5).decode("utf-8", "ignore")
        # Strip ANSI color escapes
        out = re.sub(r"\x1b\[[0-9;]*m", "", out)
        cur_name = None
        for line in out.splitlines():
            m = re.match(r"^\s*Output:\s+\d+\s+(\S+)", line)
            if m:
                cur_name = m.group(1)
            elif cur_name and "Geometry:" in line:
                gm = re.search(r"Geometry:\s+(-?\d+),(-?\d+)\s+(\d+)x(\d+)", line)
                if gm:
                    x, y, w, h = int(gm.group(1)), int(gm.group(2)), int(gm.group(3)), int(gm.group(4))
                    mons.append({"name": cur_name, "x": x, "y": y, "w": w, "h": h, "label": f"{cur_name} ({w}x{h})"})
                    cur_name = None
    except Exception:
        pass
    return mons


_keepawake_lock = threading.Lock()
_keepawake_active = False
_keepawake_proc = None
_keepawake_dbus_cookies = []  # list of (dbus.Interface, cookie)


def _get_keepawake_state():
    with _keepawake_lock:
        return bool(_keepawake_active)


def _set_keepawake_state(enable):
    global _keepawake_active, _keepawake_proc, _keepawake_dbus_cookies
    enable = bool(enable)
    with _keepawake_lock:
        if enable == _keepawake_active:
            return _keepawake_active
        if enable:
            if IS_WINDOWS:
                try:
                    import ctypes
                    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
                    ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)
                except Exception:
                    pass
            else:
                # 1) Block systemd idle + suspend + lid switch
                if shutil.which("systemd-inhibit"):
                    try:
                        _keepawake_proc = subprocess.Popen(
                            [
                                "systemd-inhibit",
                                "--what=idle:sleep:handle-lid-switch",
                                "--who=iPad Stream Deck",
                                "--why=Keep PC Awake (Caffeine)",
                                "--mode=block",
                                "sleep",
                                "infinity",
                            ],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    except Exception:
                        _keepawake_proc = None
                # 2) Also inhibit KDE Plasma / FreeDesktop ScreenSaver & PowerManagement
                _keepawake_dbus_cookies = []
                try:
                    import dbus
                    bus = dbus.SessionBus()
                    for svc, obj_path, iface_name in (
                        ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver"),
                        ("org.freedesktop.PowerManagement.Inhibit", "/org/freedesktop/PowerManagement/Inhibit", "org.freedesktop.PowerManagement.Inhibit"),
                    ):
                        try:
                            iface = dbus.Interface(bus.get_object(svc, obj_path), iface_name)
                            cookie = iface.Inhibit("iPad Stream Deck", "Keep PC Awake (Caffeine)")
                            _keepawake_dbus_cookies.append((iface, cookie))
                        except Exception:
                            pass
                except Exception:
                    pass
            _keepawake_active = True
            print("[KeepAwake] ENABLED (PC sleep & screen blanking inhibited)", flush=True)
        else:
            if IS_WINDOWS:
                try:
                    import ctypes
                    # ES_CONTINUOUS (clear sleep/display requirements)
                    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
                except Exception:
                    pass
            else:
                if _keepawake_proc is not None:
                    try:
                        _keepawake_proc.terminate()
                        _keepawake_proc.wait(timeout=1.5)
                    except Exception:
                        try:
                            _keepawake_proc.kill()
                        except Exception:
                            pass
                    _keepawake_proc = None
                for iface, cookie in _keepawake_dbus_cookies:
                    try:
                        iface.UnInhibit(cookie)
                    except Exception:
                        pass
                _keepawake_dbus_cookies = []
            _keepawake_active = False
            print("[KeepAwake] DISABLED (normal power management restored)", flush=True)
        return _keepawake_active


def _is_sunshine_running():
    if IS_WINDOWS:
        try:
            out = subprocess.check_output(["tasklist", "/FI", "IMAGENAME eq sunshine.exe"], stderr=subprocess.DEVNULL, timeout=2).decode("utf-8", "ignore")
            return "sunshine.exe" in out.lower()
        except Exception:
            return False
    try:
        if shutil.which("flatpak"):
            out = subprocess.check_output(["flatpak", "ps", "--columns=application"], stderr=subprocess.DEVNULL, timeout=2).decode("utf-8", "ignore")
            if "dev.lizardbyte.app.Sunshine" in out:
                return True
    except Exception:
        pass
    try:
        r = subprocess.run(["pgrep", "-x", "sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
        return r.returncode == 0
    except Exception:
        return False


def _set_sunshine_state(enable):
    enable = bool(enable)
    if IS_WINDOWS:
        try:
            if enable:
                subprocess.run(["sc", "start", "SunshineService"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
            else:
                subprocess.run(["sc", "stop", "SunshineService"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        except Exception:
            pass
        time.sleep(0.5)
        return _is_sunshine_running()

    if enable:
        if _is_sunshine_running():
            return True
        has_flatpak = False
        if shutil.which("flatpak"):
            try:
                r = subprocess.run(["flatpak", "info", "dev.lizardbyte.app.Sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
                has_flatpak = (r.returncode == 0)
            except Exception:
                pass
        cmd = []
        if shutil.which("systemd-run"):
            cmd += ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"]
        if has_flatpak:
            cmd += ["flatpak", "run", "dev.lizardbyte.app.Sunshine"]
        elif shutil.which("sunshine"):
            cmd += [shutil.which("sunshine")]
        else:
            return False
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            print("[Sunshine] STARTED:", " ".join(cmd), flush=True)
        except Exception as e:
            print("[Sunshine] start err:", e, flush=True)
            return False
        for _ in range(10):
            time.sleep(0.2)
            if _is_sunshine_running():
                return True
        return _is_sunshine_running()
    else:
        try:
            if shutil.which("flatpak"):
                subprocess.run(["flatpak", "kill", "dev.lizardbyte.app.Sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        except Exception:
            pass
        try:
            subprocess.run(["pkill", "-x", "sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
        except Exception:
            pass
        print("[Sunshine] STOPPED", flush=True)
        for _ in range(8):
            time.sleep(0.15)
            if not _is_sunshine_running():
                return False
        return _is_sunshine_running()


_sunshine_lock = threading.Lock()


def _get_sunshine_state():
    if IS_WINDOWS:
        try:
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq sunshine.exe"], capture_output=True, text=True, timeout=2)
            return "sunshine.exe" in (r.stdout or "").lower()
        except Exception:
            return False
    try:
        r = subprocess.run(["pgrep", "-x", "sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
        if r.returncode == 0:
            return True
        if shutil.which("flatpak"):
            r2 = subprocess.run(["flatpak", "ps", "--columns=application"], capture_output=True, text=True, timeout=2)
            if "dev.lizardbyte.app.Sunshine" in (r2.stdout or ""):
                return True
    except Exception:
        pass
    return False


def _set_sunshine_state(enable):
    enable = bool(enable)
    with _sunshine_lock:
        if IS_WINDOWS:
            try:
                if enable:
                    r = subprocess.run(["net", "start", "SunshineService"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                    if r.returncode != 0:
                        exe = r"C:\Program Files\Sunshine\sunshine.exe"
                        if os.path.isfile(exe):
                            subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    subprocess.run(["net", "stop", "SunshineService"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                    subprocess.run(["taskkill", "/IM", "sunshine.exe", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            except Exception:
                pass
            time.sleep(0.4)
            return _get_sunshine_state()

        if enable:
            if not _get_sunshine_state():
                # Prefer Flatpak dev.lizardbyte.app.Sunshine if installed, else native sunshine
                use_flatpak = False
                if shutil.which("flatpak"):
                    try:
                        chk = subprocess.run(["flatpak", "info", "dev.lizardbyte.app.Sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
                        use_flatpak = (chk.returncode == 0)
                    except Exception:
                        pass
                cmd = []
                if shutil.which("systemd-run"):
                    cmd += ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"]
                if use_flatpak:
                    cmd += ["flatpak", "run", "dev.lizardbyte.app.Sunshine"]
                elif shutil.which("sunshine"):
                    cmd += ["sunshine"]
                if cmd:
                    try:
                        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                        print(f"[Sunshine] STARTED ({'flatpak' if use_flatpak else 'native'})", flush=True)
                    except Exception as ex:
                        print("[Sunshine] start err:", ex, flush=True)
                for _ in range(10):
                    time.sleep(0.25)
                    if _get_sunshine_state():
                        break
        else:
            if shutil.which("flatpak"):
                try:
                    subprocess.run(["flatpak", "kill", "dev.lizardbyte.app.Sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
                except Exception:
                    pass
            try:
                subprocess.run(["pkill", "-x", "sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
            except Exception:
                pass
            print("[Sunshine] STOPPED", flush=True)
            for _ in range(8):
                time.sleep(0.2)
                if not _get_sunshine_state():
                    break
        return _get_sunshine_state()


_sunshine_lock = threading.Lock()


def _get_sunshine_state():
    if IS_WINDOWS:
        try:
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq sunshine.exe"], capture_output=True, text=True, timeout=2)
            return "sunshine.exe" in (r.stdout or "").lower()
        except Exception:
            return False
    try:
        if shutil.which("flatpak"):
            r = subprocess.run(["flatpak", "ps", "--columns=application"], capture_output=True, text=True, timeout=2)
            if "dev.lizardbyte.app.Sunshine" in (r.stdout or ""):
                return True
    except Exception:
        pass
    try:
        r = subprocess.run(["pgrep", "-x", "sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
        if r.returncode == 0:
            return True
    except Exception:
        pass
    return False


def _set_sunshine_state(enable):
    enable = bool(enable)
    with _sunshine_lock:
        if IS_WINDOWS:
            try:
                if enable:
                    r = subprocess.run(["net", "start", "SunshineService"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
                    if r.returncode != 0:
                        for cand in (r"C:\Program Files\Sunshine\sunshine.exe", r"C:\Program Files (x86)\Sunshine\sunshine.exe"):
                            if os.path.isfile(cand):
                                subprocess.Popen([cand], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                                break
                else:
                    subprocess.run(["net", "stop", "SunshineService"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
                    subprocess.run(["taskkill", "/IM", "sunshine.exe", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            except Exception:
                pass
            time.sleep(0.6)
            return _get_sunshine_state()

        if enable:
            if not _get_sunshine_state():
                use_flatpak = False
                if shutil.which("flatpak"):
                    try:
                        r = subprocess.run(["flatpak", "info", "dev.lizardbyte.app.Sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
                        use_flatpak = (r.returncode == 0)
                    except Exception:
                        pass
                cmd = []
                if shutil.which("systemd-run"):
                    cmd += ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"]
                if use_flatpak:
                    cmd += ["flatpak", "run", "dev.lizardbyte.app.Sunshine"]
                elif shutil.which("sunshine"):
                    cmd += [shutil.which("sunshine")]
                else:
                    return False
                try:
                    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    print("[Sunshine] STARTING:", cmd, flush=True)
                except Exception as ex:
                    print("[Sunshine] start err:", ex, flush=True)
                for _ in range(10):
                    time.sleep(0.25)
                    if _get_sunshine_state():
                        return True
        else:
            try:
                if shutil.which("flatpak"):
                    subprocess.run(["flatpak", "kill", "dev.lizardbyte.app.Sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
                subprocess.run(["pkill", "-x", "sunshine"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
                print("[Sunshine] STOPPED", flush=True)
            except Exception:
                pass
            for _ in range(8):
                time.sleep(0.2)
                if not _get_sunshine_state():
                    return False
        return _get_sunshine_state()


_sh_quick_states = {}  # key -> bool


def _smarthome_quick_toggle(dev_id, mode="toggle", action="toggle"):
    """Read or toggle a Smart Home device (synced with Controls menu & PC Boot/Shutdown)."""
    try:
        cfg = smart_home.load_smarthome_config()
        states = dict(cfg.get("device_states") or {})
        if dev_id == "__ALL_BOOT__":
            name = "All LEDs"
            enabled_ids = [d.get("id") for d in (cfg.get("devices") or []) if d.get("enabled", True)]
            if "__ALL_BOOT__" in states:
                cur = bool(states["__ALL_BOOT__"])
            elif enabled_ids:
                cur = any(bool(states.get(did, False)) for did in enabled_ids)
            else:
                cur = False
            if action == "status":
                return {"ok": True, "active": cur, "name": name}
            nxt = not cur
            smart_home._record_device_state("__ALL_BOOT__", nxt)
            for did in enabled_ids:
                smart_home._record_device_state(did, nxt)
            trig = "on_boot" if nxt else "on_shutdown"
            acts = ((cfg.get("automations") or {}).get(trig) or {}).get("actions") or []
            if acts:
                threading.Thread(target=smart_home.run_automation, args=(trig, True), daemon=True).start()
            else:
                threading.Thread(target=smart_home.control_all, args=("on" if nxt else "off",), daemon=True).start()
            return {"ok": True, "active": nxt, "name": name}

        dev = next((d for d in (cfg.get("devices") or []) if d.get("id") == dev_id), None)
        name = (dev.get("name") if dev else "") or "LED"
        cur = bool(states.get(dev_id, False))
        if action == "status":
            return {"ok": True, "active": cur, "name": name}
        if not dev:
            return {"ok": False, "active": cur, "name": name}
        nxt = not cur
        smart_home._record_device_state(dev_id, nxt)
        if mode == "govee_scene" and dev.get("brand") == "govee":
            def _do_govee():
                if nxt:
                    smart_home.control_device(dev_id, "on", None)
                    smart_home.control_device(dev_id, "color", "#38BDF8")
                else:
                    sd_acts = ((cfg.get("automations") or {}).get("on_shutdown") or {}).get("actions") or []
                    ambi = next((a for a in sd_acts if a.get("device_id") == dev_id and a.get("action") in ("work_mode", "snapshot")), None)
                    if ambi:
                        smart_home.control_device(dev_id, ambi["action"], ambi.get("value"))
                    else:
                        wms = dev.get("work_modes") or []
                        vm = next((w for w in wms if "video" in str(w.get("name", "")).lower() or "ambi" in str(w.get("name", "")).lower()), None)
                        if vm:
                            smart_home.control_device(dev_id, "work_mode", {"workMode": vm.get("value", 21), "modeValue": 0})
                        else:
                            smart_home.control_device(dev_id, "off", None)
            threading.Thread(target=_do_govee, daemon=True).start()
        else:
            act = "on" if nxt else "off"
            threading.Thread(target=smart_home.control_device, args=(dev_id, act, None), daemon=True).start()
        return {"ok": True, "active": nxt, "name": name}
    except Exception as ex:
        print("[SmartHome-Toggle] err:", ex, flush=True)
        return {"ok": False, "active": False, "name": "LED"}


def _set_screen_preview(target):
    global _scr_target
    with _scr_cond:
        _scr_target = (target or "").strip()
        _scr_cond.notify_all()


def _kwin_capture_screen(kwin_iface, target):
    """Fast (~16-22ms) in-memory KDE Plasma Wayland capture via org.kde.KWin.ScreenShot2."""
    import dbus
    r_fd, w_fd = os.pipe()
    try:
        opts = {"include-cursor": dbus.Boolean(True)}
        if target and target.upper() != "ALL":
            res = kwin_iface.CaptureScreen(target, opts, dbus.types.UnixFd(w_fd))
        else:
            res = kwin_iface.CaptureWorkspace(opts, dbus.types.UnixFd(w_fd))
        os.close(w_fd)
        w_fd = -1
        chunks = []
        while True:
            c = os.read(r_fd, 1048576)
            if not c:
                break
            chunks.append(c)
        os.close(r_fd)
        r_fd = -1
        raw = b"".join(chunks)
        W = int(res["width"])
        H = int(res["height"])
        stride = int(res["stride"])
        fmt = int(res["format"])
        if W <= 0 or H <= 0 or len(raw) < stride * H:
            return None
        # Qt QImage::Format: 16/17/18 = RGBX8888/RGBA8888, 4/5/6 = RGB32/ARGB32 (BGRX on LE)
        raw_mode = "RGBX" if fmt in (16, 17, 18) else "BGRX"
        return Image.frombuffer("RGB", (W, H), raw, "raw", raw_mode, stride, 1)
    finally:
        if w_fd >= 0:
            try: os.close(w_fd)
            except Exception: pass
        if r_fd >= 0:
            try: os.close(r_fd)
            except Exception: pass


def _screen_preview_worker_loop():
    global _scr_cached_mons
    tmp_path = "/dev/shm/ipad_screen_preview.jpg" if (not IS_WINDOWS and os.path.isdir("/dev/shm")) else os.path.join(os.path.expanduser("~"), ".cache", "ipad_screen_preview.jpg")
    last_mon_ts = 0.0
    kwin_iface = None
    kwin_failed = False
    last_jpg = None
    last_target = ""
    while True:
        with _scr_cond:
            while not _scr_target:
                last_jpg = None
                last_target = ""
                _scr_cond.wait()  # 0.0% CPU while closed!
            target = _scr_target
        if USB_BRIDGE is None or not USB_BRIDGE.connected:
            _set_screen_preview("")
            continue
        if target != last_target:
            last_jpg = None
            last_target = target
        t0 = time.monotonic()
        try:
            if not _scr_cached_mons or (t0 - last_mon_ts) > 15.0:
                _scr_cached_mons = _list_pc_monitors()
                last_mon_ts = t0
            cached_mons = _scr_cached_mons
            im = None
            used_kwin = False
            if IS_WINDOWS and HAS_PIL:
                from PIL import ImageGrab
                im = ImageGrab.grab(all_screens=True)
            elif not IS_WINDOWS and HAS_PIL:
                if not kwin_failed:
                    try:
                        if kwin_iface is None:
                            import dbus
                            bus = dbus.SessionBus()
                            kwin_iface = dbus.Interface(
                                bus.get_object("org.kde.KWin", "/org/kde/KWin/ScreenShot2"),
                                "org.kde.KWin.ScreenShot2",
                            )
                        im = _kwin_capture_screen(kwin_iface, target)
                        if im is not None:
                            used_kwin = True
                    except Exception:
                        kwin_iface = None
                        kwin_failed = True
                if im is None and shutil.which("spectacle"):
                    r = subprocess.run(["spectacle", "-b", "-n", "-f", "-o", tmp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
                    if r.returncode == 0 and os.path.isfile(tmp_path):
                        im = Image.open(tmp_path)
                        im.load()
            if im is not None:
                if not used_kwin and target and target.upper() != "ALL" and cached_mons:
                    mon = next((m for m in cached_mons if m["name"].lower() == target.lower()), None)
                    if mon:
                        min_x = min(m["x"] for m in cached_mons)
                        min_y = min(m["y"] for m in cached_mons)
                        cx = max(0, mon["x"] - min_x)
                        cy = max(0, mon["y"] - min_y)
                        cx2 = min(im.width, cx + mon["w"])
                        cy2 = min(im.height, cy + mon["h"])
                        if cx2 > cx + 10 and cy2 > cy + 10:
                            im = im.crop((cx, cy, cx2, cy2))
                if im.mode != "RGB":
                    im = im.convert("RGB")
                # Scale to 800x480 max (800x450 for 16:9) for crisp 25 FPS decode on iPad 1 A4
                w0, h0 = im.size
                if w0 > 800 or h0 > 480:
                    sc = min(800.0 / w0, 480.0 / h0)
                    im = im.resize((max(2, int(w0 * sc)), max(2, int(h0 * sc))), Image.BILINEAR)
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=62, subsampling=2, optimize=False)
                jpg = buf.getvalue()
                if jpg and jpg != last_jpg and _scr_target and USB_BRIDGE is not None and USB_BRIDGE.connected:
                    last_jpg = jpg
                    USB_BRIDGE.push_screen_frame(jpg)
        except Exception:
            pass
        # Pace to ~25 FPS (40ms/frame) so we stay buttery smooth without flooding iPad 1 A4
        dt = time.monotonic() - t0
        if dt < 0.04:
            time.sleep(0.04 - dt)


def _init_usb_bridge():
    global USB_BRIDGE

    def _get_widgets_payload():
        return {
            "widgets": get_widgets(),
            "audioSinks": list(_widget_cache.get("sinks") or []),
            "mixerApps": list(_widget_cache.get("mixerApps") or []),
            "discordVoice": {
                "channel": (_widget_cache.get("discordVoice") or {}).get("channel", ""),
                "users": list((_widget_cache.get("discordVoice") or {}).get("users") or []),
                "soundboardMuted": SOUNDBOARD_MUTER.muted,
            },
            "nowPlaying": dict(_widget_cache.get("nowPlaying") or {"title": "", "artist": "", "album": ""}),
            "smartHome": smart_home.get_ipad_payload(),
            "clipboard": list(_clipboard_history),
            "toggleStates": dict(_toggle_states),
            "opendeckConnected": OPENDECK.is_connected(),
            "transport": "Wi-Fi" if (USB_BRIDGE and str(USB_BRIDGE.device_serial or "").startswith("WiFi:")) else "USB",
            "brightness": OPENDECK.brightness,
        }

    def _get_asset_bytes(rel_path):
        fn = os.path.basename(rel_path)
        full = os.path.join(ASSETS_DIR, fn)
        if os.path.isfile(full):
            with open(full, "rb") as f:
                return f.read()
        return None

    def _on_od_key(ev_name, pos):
        if OPENDECK.is_connected():
            if ev_name == "keyDown":
                OPENDECK.on_key_down(int(pos))
            OPENDECK.push_event({"event": ev_name, "position": int(pos)})

    def _on_trigger(page_idx, btn_idx):
        try:
            cfg = load_config()
            btn = cfg["pages"][page_idx]["buttons"][btn_idx]
            if btn:
                run_button_action(btn, page_idx, btn_idx)
        except Exception:
            pass

    def _on_volume(delta):
        if IS_WINDOWS:
            _widget_cache["values"]["volume"] = win_backend.change_volume_delta(delta)
            return
        if not shutil.which("pactl"):
            return
        if delta == 0:
            _toggle_all_audio_mute()
        else:
            sign = "+" if delta > 0 else ""
            try:
                out = subprocess.check_output(["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
                sinks = [line.split()[0] for line in out.splitlines() if line.strip()]
            except Exception:
                sinks = ["@DEFAULT_SINK@"]
            for s in sinks:
                subprocess.run(["pactl", "set-sink-volume", s, f"{sign}{delta}%"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.8)
            _widget_cache["values"]["volume"] = _read_volume()

    def _on_volume_set(pct):
        if IS_WINDOWS:
            _widget_cache["values"]["volume"] = win_backend.set_volume_pct(pct)
            return
        if not shutil.which("pactl"):
            return
        v = max(0, min(100, int(pct)))
        try:
            out = subprocess.check_output(["pactl", "list", "short", "sinks"], stderr=subprocess.DEVNULL, timeout=1.0).decode("utf-8", "replace")
            sinks = [line.split()[0] for line in out.splitlines() if line.strip()]
        except Exception:
            sinks = ["@DEFAULT_SINK@"]
        for s in sinks:
            subprocess.run(["pactl", "set-sink-volume", s, f"{v}%"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.6)
        _widget_cache["values"]["volume"] = f"{v}%"

    def _on_usb_connected():
        if OPENDECK.is_connected():
            OPENDECK.current_profile = "Default"
            OPENDECK.push_event({"event": "switchProfile", "profile": "Default"})
            if not OPENDECK.images_raw:
                OPENDECK.push_event({"event": "rerenderImages"})

    def _on_usb_need_wake():
        def _wake():
            try:
                subprocess.run(
                    [sys.executable, os.path.join(BASE_DIR, "ipad_power.py"), "wake"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15.0
                )
            except Exception:
                pass
        threading.Thread(target=_wake, daemon=True).start()

    def _on_app_vol(app_id, vol_pct, toggle_mute):
        set_app_volume(app_id, vol_pct, toggle_mute=toggle_mute)
        if toggle_mute:
            _widget_cache["mixerApps"] = read_mixer_apps()

    def _on_discord_vol(uid, vol_pct, toggle_mute):
        if uid == "__soundboard__":
            SOUNDBOARD_MUTER.toggle()
            _widget_cache["discordVoice"] = {
                "channel": DISCORD_VOICE.channel_name,
                "users": list(DISCORD_VOICE.users),
                "soundboardMuted": SOUNDBOARD_MUTER.muted,
            }
            return
        DISCORD_VOICE.set_user_voice(uid, volume=None if toggle_mute else vol_pct, toggle_mute=toggle_mute)
        _widget_cache["discordVoice"] = {
            "channel": DISCORD_VOICE.channel_name,
            "users": list(DISCORD_VOICE.users),
            "soundboardMuted": SOUNDBOARD_MUTER.muted,
        }

    def _on_media_cmd(cmd_id):
        mapping = {1: "previous", 2: "playpause", 3: "next"}
        act = mapping.get(int(cmd_id))
        if not act:
            return
        def _run():
            CIDER_NP.control(act)
            time.sleep(0.35)
            np_info, new_art = CIDER_NP.poll()
            _widget_cache["nowPlaying"] = np_info
            if USB_BRIDGE is not None:
                USB_BRIDGE.push_widgets()
                if new_art:
                    USB_BRIDGE.push_artwork(new_art)
        threading.Thread(target=_run, daemon=True).start()

    def _on_shutdown_confirm(action="shutdown"):
        def _run():
            if IS_WINDOWS:
                win_backend.system_power("reboot" if action in ("reboot", "windows") else "shutdown")
            else:
                if action == "windows":
                    try:
                        out = subprocess.check_output(["efibootmgr"], stderr=subprocess.DEVNULL, timeout=2.0).decode("utf-8", "replace")
                        m = re.search(r"Boot([0-9A-Fa-f]{4})\*?\s+Windows Boot Manager", out)
                        if m:
                            subprocess.run(["sudo", "-n", "/usr/sbin/efibootmgr", "-n", m.group(1)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3.0)
                    except Exception:
                        pass
                    subprocess.run(["systemctl", "reboot"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    cmd = "reboot" if action == "reboot" else "poweroff"
                    subprocess.run(["systemctl", cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=_run, daemon=True).start()

    # Interactive PC bash/fish PTY with real 28x96 xterm-256color + TrueColor VT100 screen buffer
    _ANSI16 = {
        30: "484F58", 31: "F87171", 32: "4ADE80", 33: "FACC15",
        34: "60A5FA", 35: "C084FC", 36: "22D3EE", 37: "E6EDF3",
        90: "8B949E", 91: "FCA5A5", 92: "86EFAC", 93: "FDE047",
        94: "93C5FD", 95: "D8B4FE", 96: "67E8F9", 97: "FFFFFF",
    }

    def _ansi256_hex(n):
        if n < 8:
            return _ANSI16[30 + n]
        if n < 16:
            return _ANSI16[90 + (n - 8)]
        if n < 232:
            n -= 16
            b = n % 6
            g = (n // 6) % 6
            r = n // 36
            lvl = (0, 95, 135, 175, 215, 255)
            return f"{lvl[r]:02X}{lvl[g]:02X}{lvl[b]:02X}"
        v = 8 + (n - 232) * 10
        return f"{v:02X}{v:02X}{v:02X}"

    class _PCTerminal:
        ROWS = 38
        COLS = 140
        DEF_FG = "E6EDF3"

        def __init__(self):
            self.lock = threading.Lock()
            self.master_fd = None
            self.proc = None
            self.fg = self.DEF_FG
            self.grid = [[(" ", self.DEF_FG)] * self.COLS for _ in range(self.ROWS)]
            self.scrollback = []
            self.r = 0
            self.c = 0
            self._esc_state = 0  # 0=normal, 1=ESC, 2=CSI, 3=OSC, 4=charset
            self._esc_buf = ""
            self._dirty = False

        def _encode_row(self, row):
            end = self.COLS
            while end > 0 and row[end - 1][0] == " ":
                end -= 1
            if end == 0:
                return ""
            out = []
            cur_col = self.DEF_FG
            for ch, col in row[:end]:
                if col != cur_col:
                    out.append("\x1b" + col)
                    cur_col = col
                out.append(ch)
            return "".join(out)

        def _scroll_up(self):
            top = self._encode_row(self.grid.pop(0))
            self.scrollback.append(top)
            if len(self.scrollback) > 80:
                self.scrollback = self.scrollback[-80:]
            self.grid.append([(" ", self.DEF_FG)] * self.COLS)

        def _put_char(self, ch):
            if ch == "\r":
                self.c = 0
            elif ch == "\n":
                self.r += 1
                if self.r >= self.ROWS:
                    self.r = self.ROWS - 1
                    self._scroll_up()
            elif ch == "\b":
                if self.c > 0:
                    self.c -= 1
            elif ch == "\t":
                self.c = min(self.COLS - 1, ((self.c // 8) + 1) * 8)
            elif ord(ch) >= 32:
                if self.c >= self.COLS:
                    self.c = 0
                    self.r += 1
                    if self.r >= self.ROWS:
                        self.r = self.ROWS - 1
                        self._scroll_up()
                self.grid[self.r][self.c] = (ch, self.fg)
                self.c += 1

        def _handle_sgr(self, parts):
            if not parts:
                self.fg = self.DEF_FG
                return
            i = 0
            n = len(parts)
            while i < n:
                p = parts[i]
                if p == 0 or p == 39:
                    self.fg = self.DEF_FG
                elif p in _ANSI16:
                    self.fg = _ANSI16[p]
                elif p == 38 and i + 1 < n:
                    if parts[i + 1] == 5 and i + 2 < n:
                        self.fg = _ansi256_hex(max(0, min(255, parts[i + 2])))
                        i += 2
                    elif parts[i + 1] == 2 and i + 4 < n:
                        r = max(0, min(255, parts[i + 2]))
                        g = max(0, min(255, parts[i + 3]))
                        b = max(0, min(255, parts[i + 4]))
                        self.fg = f"{r:02X}{g:02X}{b:02X}"
                        i += 4
                elif p == 48 and i + 1 < n:
                    # Skip background extended color params
                    if parts[i + 1] == 5 and i + 2 < n:
                        i += 2
                    elif parts[i + 1] == 2 and i + 4 < n:
                        i += 4
                i += 1

        def _handle_csi(self, seq, cmd):
            raw_parts = seq.lstrip("?>=").split(";") if seq else []
            parts = [int(p) if p.isdigit() else 0 for p in raw_parts]
            if cmd == "m":
                self._handle_sgr(parts)
            elif cmd == "n" and parts and parts[0] == 6:
                # CRITICAL for fish/starship: reply immediately to DSR cursor position query!
                if self.master_fd is not None:
                    try:
                        os.write(self.master_fd, f"\x1b[{self.r + 1};{self.c + 1}R".encode("ascii"))
                    except OSError:
                        pass
            elif cmd == "c" and (not seq or seq == "0"):
                # Reply to Primary Device Attributes query so fish never stalls!
                if self.master_fd is not None:
                    try:
                        os.write(self.master_fd, b"\x1b[?1;2c")
                    except OSError:
                        pass
            elif cmd in ("H", "f"):
                row = (parts[0] if len(parts) >= 1 and parts[0] > 0 else 1) - 1
                col = (parts[1] if len(parts) >= 2 and parts[1] > 0 else 1) - 1
                self.r = max(0, min(self.ROWS - 1, row))
                self.c = max(0, min(self.COLS - 1, col))
            elif cmd == "J":
                mode = parts[0] if parts else 0
                if mode in (2, 3):
                    self.grid = [[(" ", self.DEF_FG)] * self.COLS for _ in range(self.ROWS)]
                    if mode == 3:
                        self.scrollback.clear()
                    self.r = 0
                    self.c = 0
                elif mode == 0:
                    for x in range(self.c, self.COLS):
                        self.grid[self.r][x] = (" ", self.DEF_FG)
                    for y in range(self.r + 1, self.ROWS):
                        self.grid[y] = [(" ", self.DEF_FG)] * self.COLS
            elif cmd == "K":
                mode = parts[0] if parts else 0
                if mode == 0:
                    for x in range(self.c, self.COLS):
                        self.grid[self.r][x] = (" ", self.DEF_FG)
                elif mode == 1:
                    for x in range(0, self.c + 1):
                        self.grid[self.r][x] = (" ", self.DEF_FG)
                elif mode == 2:
                    self.grid[self.r] = [(" ", self.DEF_FG)] * self.COLS
            elif cmd == "A":
                n = parts[0] if (parts and parts[0] > 0) else 1
                self.r = max(0, self.r - n)
            elif cmd == "B":
                n = parts[0] if (parts and parts[0] > 0) else 1
                self.r = min(self.ROWS - 1, self.r + n)
            elif cmd == "C":
                n = parts[0] if (parts and parts[0] > 0) else 1
                self.c = min(self.COLS - 1, self.c + n)
            elif cmd == "D":
                n = parts[0] if (parts and parts[0] > 0) else 1
                self.c = max(0, self.c - n)
            elif cmd == "G":
                col = (parts[0] if (parts and parts[0] > 0) else 1) - 1
                self.c = max(0, min(self.COLS - 1, col))

        def _feed(self, text):
            for ch in text:
                if self._esc_state == 0:
                    if ch == "\x1b":
                        self._esc_state = 1
                        self._esc_buf = ""
                    elif ch == "\x07":
                        pass
                    else:
                        self._put_char(ch)
                elif self._esc_state == 1:
                    if ch == "[":
                        self._esc_state = 2
                        self._esc_buf = ""
                    elif ch == "]":
                        self._esc_state = 3
                        self._esc_buf = ""
                    elif ch in ("(", ")"):
                        self._esc_state = 4
                    else:
                        self._esc_state = 0
                elif self._esc_state == 2:
                    if "@" <= ch <= "~":
                        self._handle_csi(self._esc_buf, ch)
                        self._esc_state = 0
                    else:
                        self._esc_buf += ch
                elif self._esc_state == 3:
                    if ch == "\x07" or ch == "\\":
                        self._esc_state = 0
                elif self._esc_state == 4:
                    self._esc_state = 0
            self._dirty = True

        def _render_screen(self):
            lines = [self._encode_row(row) for row in self.grid]
            while len(lines) > 1 and lines[-1] == "":
                lines.pop()
            all_lines = self.scrollback[-40:] + lines
            return "\x0c" + "\n".join(all_lines)

        def _ensure_started(self):
            if IS_WINDOWS:
                if getattr(self, "win_pty", None) is not None and self.win_pty.isalive():
                    return
                try:
                    from winpty import PtyProcess
                    shell = shutil.which("pwsh") or shutil.which("powershell") or "cmd.exe"
                    self.win_pty = PtyProcess.spawn(shell, dimensions=(self.ROWS, self.COLS))
                    threading.Thread(target=self._win_read_loop, args=(self.win_pty,), daemon=True).start()
                    return
                except Exception:
                    self.win_pty = None
                if self.proc is not None and self.proc.poll() is None:
                    return
                shell = shutil.which("powershell") or "cmd.exe"
                self.proc = subprocess.Popen(
                    [shell],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    cwd=os.path.expanduser("~"),
                    creationflags=0x08000000,
                )
                threading.Thread(target=self._win_pipe_read_loop, args=(self.proc,), daemon=True).start()
                return
            if self.proc is not None and self.proc.poll() is None and self.master_fd is not None:
                return
            if self.master_fd is not None:
                try:
                    os.close(self.master_fd)
                except Exception:
                    pass
                self.master_fd = None
            master, slave = pty.openpty()
            try:
                fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", self.ROWS, self.COLS, 0, 0))
            except Exception:
                pass
            env = os.environ.copy()
            env["TERM"] = "xterm-256color"
            env["COLORTERM"] = "truecolor"
            env["PS1"] = r"\[\e[32m\][\w]\[\e[0m\] $ "
            env["PROMPT_COMMAND"] = ""
            env["COLUMNS"] = str(self.COLS)
            env["LINES"] = str(self.ROWS)
            self.proc = subprocess.Popen(
                ["/bin/bash", "--norc", "--noprofile", "-i"],
                stdin=slave, stdout=slave, stderr=slave,
                cwd=os.path.expanduser("~"),
                env=env,
                close_fds=True,
                preexec_fn=os.setsid,
            )
            os.close(slave)
            self.master_fd = master
            threading.Thread(target=self._read_loop, args=(master,), daemon=True).start()

        def _read_loop(self, fd):
            last_push = 0.0
            while True:
                try:
                    rlist, _, _ = select.select([fd], [], [], 0.03)
                    if rlist:
                        chunk = os.read(fd, 8192)
                        if not chunk:
                            break
                        with self.lock:
                            self._feed(chunk.decode("utf-8", "replace"))
                    now = time.monotonic()
                    screen = None
                    with self.lock:
                        if self._dirty and (now - last_push >= 0.04 or not rlist):
                            self._dirty = False
                            last_push = now
                            screen = self._render_screen()
                    if screen and USB_BRIDGE is not None:
                        USB_BRIDGE.push_term_out(screen.encode("utf-8"))
                except OSError:
                    break
                except Exception as e:
                    print("[TERM ERR]", e, flush=True)

        def _win_read_loop(self, p):
            last_push = 0.0
            while p.isalive():
                try:
                    chunk = p.read(4096)
                    if not chunk:
                        break
                    with self.lock:
                        self._feed(chunk)
                        now = time.monotonic()
                        screen = None
                        if self._dirty and (now - last_push >= 0.04):
                            self._dirty = False
                            last_push = now
                            screen = self._render_screen()
                    if screen and USB_BRIDGE is not None:
                        USB_BRIDGE.push_term_out(screen.encode("utf-8"))
                except Exception:
                    break

        def _win_pipe_read_loop(self, proc):
            while True:
                try:
                    chunk = proc.stdout.read(1024)
                    if not chunk:
                        break
                    with self.lock:
                        self._feed(chunk.decode("utf-8", "replace"))
                        self._dirty = False
                        screen = self._render_screen()
                    if screen and USB_BRIDGE is not None:
                        USB_BRIDGE.push_term_out(screen.encode("utf-8"))
                except Exception:
                    break

        def write(self, data_bytes):
            with self.lock:
                self._ensure_started()
                try:
                    if data_bytes == b"\x00":
                        if USB_BRIDGE is not None:
                            USB_BRIDGE.push_term_out(self._render_screen().encode("utf-8"))
                        return
                    if data_bytes == b"\x0c":
                        self.scrollback.clear()
                        self.grid = [[(" ", self.DEF_FG)] * self.COLS for _ in range(self.ROWS)]
                        self.r = 0
                        self.c = 0
                        if IS_WINDOWS:
                            if getattr(self, "win_pty", None) is not None and self.win_pty.isalive():
                                self.win_pty.write("\r\n")
                            elif self.proc and self.proc.stdin:
                                self.proc.stdin.write(b"\r\n")
                                self.proc.stdin.flush()
                        else:
                            os.write(self.master_fd, b"\n")
                        return
                    if IS_WINDOWS:
                        if getattr(self, "win_pty", None) is not None and self.win_pty.isalive():
                            self.win_pty.write(data_bytes.decode("utf-8", "replace"))
                        elif self.proc and self.proc.stdin:
                            self.proc.stdin.write(data_bytes)
                            self.proc.stdin.flush()
                    else:
                        os.write(self.master_fd, data_bytes)
                except OSError:
                    self.proc = None

    _PC_TERM = _PCTerminal()

    def _on_term_in(data_bytes):
        _PC_TERM.write(data_bytes)

    def _on_clipboard_select(idx, paste_flag=False):
        if idx == 0xFF:
            with _clipboard_lock:
                _clipboard_history.clear()
            return
        with _clipboard_lock:
            if 0 <= idx < len(_clipboard_history):
                txt = _clipboard_history.pop(idx)
                _clipboard_history.insert(0, txt)
            else:
                txt = None
        if txt is not None:
            _set_pc_clipboard_text(txt)
            if paste_flag:
                def _do_paste():
                    time.sleep(0.06)
                    if IS_WINDOWS:
                        win_backend.send_paste_shortcut()
                    elif shutil.which("wtype"):
                        subprocess.run(["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)
                    elif shutil.which("xdotool"):
                        subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+v"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)
                threading.Thread(target=_do_paste, daemon=True).start()

    def _on_cider_jump(idx):
        def _run():
            if idx != 0xFFFFFFFF:
                CIDER_NP.jump_to_queue(idx)
                time.sleep(0.35)
                np_info, new_art = CIDER_NP.poll()
                _widget_cache["nowPlaying"] = np_info
                if USB_BRIDGE is not None:
                    USB_BRIDGE.push_widgets()
                    if new_art:
                        USB_BRIDGE.push_artwork(new_art)
            def _on_art(ak, raw):
                if USB_BRIDGE is not None and raw:
                    USB_BRIDGE.push_asset_img("cqart:" + ak, raw)
            q = CIDER_NP.get_queue(limit=int((load_config().get("ipadSettings") or {}).get("ciderQueueLimit", 50)), on_art_ready=_on_art)
            if USB_BRIDGE is not None:
                USB_BRIDGE.push_cider_queue(q)
        threading.Thread(target=_run, daemon=True).start()

    def _on_smarthome_cmd(cmd_dict):
        def _do():
            if not isinstance(cmd_dict, dict):
                return
            if cmd_dict.get("all"):
                smart_home.control_all(cmd_dict["all"])
            elif cmd_dict.get("run"):
                smart_home.run_automation(cmd_dict["run"], force=True)
            elif cmd_dict.get("device_id"):
                smart_home.control_device(cmd_dict["device_id"], cmd_dict.get("action", "on"), cmd_dict.get("value"))
        threading.Thread(target=_do, daemon=True).start()

    USB_BRIDGE = USBDeckBridge({
        "get_config": load_config,
        "get_widgets_payload": _get_widgets_payload,
        "get_opendeck_images": lambda: dict(OPENDECK.images_raw),
        "get_artwork_bytes": lambda: CIDER_NP.art_bytes,
        "get_asset_bytes": _get_asset_bytes,
        "get_app_icons": get_cached_app_icons,
        "get_discord_avatars": get_cached_discord_avatars,
        "on_od_key": _on_od_key,
        "on_trigger": _on_trigger,
        "on_volume": _on_volume,
        "on_volume_set": _on_volume_set,
        "on_monitor": _queue_monitor_vcp,
        "on_audio_sink": _set_default_audio_sink,
        "on_app_vol": _on_app_vol,
        "on_discord_vol": _on_discord_vol,
        "on_media_cmd": _on_media_cmd,
        "on_usb_connected": _on_usb_connected,
        "on_usb_need_wake": _on_usb_need_wake,
        "on_shutdown_confirm": _on_shutdown_confirm,
        "on_term_in": _on_term_in,
        "on_clipboard_select": _on_clipboard_select,
        "on_cider_jump": _on_cider_jump,
        "on_smarthome_cmd": _on_smarthome_cmd,
        "get_mon_detail": get_top_processes_for_metric,
        "on_kill_proc": kill_process_by_pid,
        "get_agy_sessions": get_agy_sessions_payload,
        "on_agy_send": send_agy_message,
        "on_agy_action": handle_agy_session_action,
        "on_screen_ctrl": _set_screen_preview,
        "on_screen_touch": _on_screen_touch,
        "on_screen_key": _on_screen_key,
    })
    USB_BRIDGE.start()


def _ipad_audio_streamer_loop():
    """Streams live 44.1kHz 16-bit stereo PCM to iPad 1 speakers (PipeWire on Linux / WASAPI Loopback on Windows)."""
    if IS_WINDOWS:
        win_backend.ipad_audio_streamer_loop(lambda: USB_BRIDGE)
        return
    proc = None
    pending = b""
    while True:
        try:
            active_ipad = False
            if USB_BRIDGE is not None and USB_BRIDGE.connected and shutil.which("parec"):
                for s in (_widget_cache.get("sinks") or []):
                    if s.get("name") == "ipad_speaker" and s.get("active"):
                        active_ipad = True
                        break
            if active_ipad:
                if proc is None or proc.poll() is not None:
                    pending = b""
                    proc = subprocess.Popen(
                        [
                            "parec",
                            "--device=ipad_speaker.monitor",
                            "--format=s16le",
                            "--rate=44100",
                            "--channels=2",
                            "--latency-msec=25",
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                    print("[Audio-iPad] Streaming audio PC -> iPad 1 demarre !", flush=True)
                # Non-blocking select + strict 4096-byte (23.2ms stereo frame) alignment: low latency + zero Wi-Fi crackle!
                rlist, _, _ = select.select([proc.stdout], [], [], 0.25)
                if not rlist:
                    continue
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    proc.terminate()
                    proc = None
                    pending = b""
                    time.sleep(0.2)
                    continue
                pending += chunk
                while len(pending) >= 4096:
                    frame = pending[:4096]
                    pending = pending[4096:]
                    if USB_BRIDGE is not None and USB_BRIDGE.connected:
                        USB_BRIDGE.push_audio_pcm(frame)
            else:
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    proc = None
                    pending = b""
                    _unload_ipad_null_sink()
                    print("[Audio-iPad] Streaming audio PC -> iPad 1 arrete.", flush=True)
                time.sleep(0.35)
        except Exception:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
                proc = None
            pending = b""
            time.sleep(1.0)


def _reset_opendeck_profile_to_default():
    """Ensure OpenDeck always boots on the 'Default' profile (Linux & Windows)."""
    try:
        if IS_WINDOWS:
            base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "opendeck", "profiles")
        else:
            base = os.path.expanduser("~/.config/opendeck/profiles")
        p = os.path.join(base, "ip-ipad1.json")
        if os.path.isdir(base):
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"selected_profile": "Default"}, f, indent=2)
    except Exception:
        pass


def _obs_online_watcher_loop():
    """When OBS WebSocket (127.0.0.1:4455) transitions offline -> online, refresh OpenDeck OBS keys!"""
    was_online = False
    while True:
        online = False
        try:
            s = socket.create_connection(("127.0.0.1", 4455), timeout=0.4)
            s.close()
            online = True
        except Exception:
            online = False
        if online and not was_online:
            # Give obs-tools 2.5s to connect to OBS WebSocket, then trigger a clean profile refresh
            time.sleep(2.5)
            if OPENDECK.is_connected():
                OPENDECK.push_event({"event": "refreshObsProfile"})
        was_online = online
        time.sleep(2.0)


def main():
    _reset_opendeck_profile_to_default()
    try:
        cfg = load_config()
        OPENDECK.sync_device_from_config(cfg)
    except Exception:
        pass
    threading.Thread(target=_widget_worker_loop, daemon=True).start()
    threading.Thread(target=_clipboard_and_ping_worker_loop, daemon=True).start()
    threading.Thread(target=_screen_preview_worker_loop, daemon=True).start()
    threading.Thread(target=_obs_online_watcher_loop, daemon=True).start()
    threading.Thread(target=_monitor_worker_loop, daemon=True).start()
    _init_usb_bridge()
    threading.Thread(target=_ipad_audio_streamer_loop, daemon=True).start()
    ip = get_lan_ip()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), StreamDeckHandler)
    print("======================================================")
    print("  iPad Stream Deck Studio + OpenDeck pret sur %s !" % ("Windows" if IS_WINDOWS else "Linux"))
    print("  -> Sur ton iPad  : http://%s:%d" % (ip, PORT))
    print("  -> Studio PC     : http://127.0.0.1:%d/studio" % PORT)
    print("  -> Config        : %s" % CONFIG_PATH)
    print("======================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArret du serveur.")
        server.server_close()


if __name__ == "__main__":
    main()
