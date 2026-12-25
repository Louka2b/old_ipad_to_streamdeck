"""
Native USB 2.0 usbmuxd bridge for the iPad 1 Objective-C Stream Deck app.
- Talks directly to /var/run/usbmuxd (pure Python stdlib, zero external deps).
- Auto-detects plugged-in iPad and connects to port 8766 on the iPad over USB.
- Binary length-prefixed frame protocol (<1ms latency, zero Wi-Fi needed).
"""

from collections import OrderedDict
import json
import os
import plistlib
import socket
import struct
import sys
import threading
import time

IS_WINDOWS = (sys.platform == "win32")
USBMUXD_PATH = "/var/run/usbmuxd"
USBMUXD_WIN_ADDR = ("127.0.0.1", 27015)
IPAD_USB_PORT = 8766
WIFI_IP_FILE = os.path.expanduser("~/.config/ipad-streamdeck/wifi_ip")


def get_ipad_wifi_ip():
    env_ip = os.environ.get("IPAD_WIFI_IP", "").strip()
    if env_ip:
        return env_ip
    try:
        if os.path.isfile(WIFI_IP_FILE):
            with open(WIFI_IP_FILE, "r", encoding="utf-8") as f:
                ip = f.read().strip()
                if ip:
                    return ip
    except Exception:
        pass
    return ""


IPAD_WIFI_IP = get_ipad_wifi_ip()

# Frame types PC -> iPad
MSG_CONFIG = 0x01
MSG_WIDGETS = 0x02
MSG_OD_IMG = 0x03
MSG_OD_CLEAR = 0x04
MSG_ASSET_IMG = 0x05
MSG_ARTWORK = 0x06
MSG_CONFIRM_SHUTDOWN = 0x07
MSG_TERM_OUT = 0x08
MSG_AUDIO_PCM = 0x09
MSG_OD_IMG_REF = 0x0A
MSG_CIDER_QUEUE = 0x0B
MSG_OPEN_OVERLAY = 0x0C
MSG_OD_BATCH = 0x0D
MSG_MON_DETAIL = 0x0E
MSG_AGY_SESSIONS = 0x0F
MSG_SCREEN_FRAME = 0x30
OD_IMG_CACHE_MAX = 160


def _fnv1a_64(data):
    h = 0xCBF29CE484222325
    for b in data:
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h

# Frame types iPad -> PC
MSG_OD_KEY_DOWN = 0x10
MSG_OD_KEY_UP = 0x11
MSG_TRIGGER = 0x12
MSG_VOLUME = 0x13
MSG_PING = 0x14
MSG_MONITOR = 0x15
MSG_AUDIO_SINK = 0x16
MSG_APP_VOL = 0x17
MSG_DISCORD_VOL = 0x18
MSG_VOLUME_SET = 0x19
MSG_MEDIA_CMD = 0x1A
MSG_SHUTDOWN_CONFIRM = 0x1B
MSG_TERM_IN = 0x1C
MSG_CLIPBOARD_SELECT = 0x1D
MSG_CIDER_JUMP = 0x1E
MSG_OD_NEED_IMG = 0x1F
MSG_OD_HAVE_HASHES = 0x20
MSG_HAVE_ASSETS = 0x21
MSG_ACTIVE_TAB = 0x22
MSG_SMARTHOME_CMD = 0x23
MSG_MON_SELECT = 0x24
MSG_KILL_PROC = 0x25
MSG_AGY_SELECT = 0x26
MSG_AGY_SEND = 0x27
MSG_AGY_ACTION = 0x28
MSG_SCREEN_CTRL = 0x29
MSG_SCREEN_TOUCH = 0x2A
MSG_SCREEN_KEY = 0x2B


def _usbmux_send(sock, msg_dict, tag=1):
    payload = plistlib.dumps(msg_dict)
    hdr = struct.pack("<IIII", 16 + len(payload), 1, 8, tag)
    sock.sendall(hdr + payload)


def _usbmux_recv(sock):
    hdr = b""
    while len(hdr) < 16:
        chunk = sock.recv(16 - len(hdr))
        if not chunk:
            raise ConnectionError("usbmuxd closed")
        hdr += chunk
    length = struct.unpack("<IIII", hdr)[0]
    body = b""
    while len(body) < length - 16:
        chunk = sock.recv(length - 16 - len(body))
        if not chunk:
            raise ConnectionError("usbmuxd body closed")
        body += chunk
    return plistlib.loads(body)


def _usbmux_open(timeout=3.0):
    if IS_WINDOWS:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(USBMUXD_WIN_ADDR)
        return s
    if not os.path.exists(USBMUXD_PATH):
        raise FileNotFoundError(USBMUXD_PATH)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(USBMUXD_PATH)
    return s


def usbmux_list_devices():
    try:
        s = _usbmux_open(timeout=3.0)
    except Exception:
        return []
    try:
        _usbmux_send(s, {
            "MessageType": "ListDevices",
            "ClientVersionString": "ipad-streamdeck",
            "ProgName": "ipad-streamdeck",
        })
        resp = _usbmux_recv(s)
        return resp.get("DeviceList", [])
    finally:
        s.close()


def usbmux_connect(device_id, port):
    s = _usbmux_open(timeout=4.0)
    # usbmuxd expects port in network byte order (htons)
    port_nbo = socket.htons(port)
    _usbmux_send(s, {
        "MessageType": "Connect",
        "ClientVersionString": "ipad-streamdeck",
        "ProgName": "ipad-streamdeck",
        "DeviceID": int(device_id),
        "PortNumber": int(port_nbo),
    })
    resp = _usbmux_recv(s)
    if resp.get("MessageType") == "Result" and resp.get("Number", -1) == 0:
        s.settimeout(None)
        if IS_WINDOWS:
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
        return s
    s.close()
    raise ConnectionError("usbmuxd connect failed: " + str(resp))


class USBDeckBridge:
    def __init__(self, callbacks):
        """
        callbacks dict:
          get_config() -> dict
          get_widgets_payload() -> dict
          get_opendeck_images() -> dict[str, (bytes, ctype)]
          get_asset_bytes(rel_path) -> bytes | None
          on_od_key(event_name, pos)
          on_trigger(page_idx, btn_idx)
          on_volume(delta)
        """
        self.cb = callbacks
        self.sock = None
        self.send_lock = threading.Lock()
        self.connected = False
        self.active_tab = 0
        self.mon_detail_metric = ""
        self.agy_viewing_id = ""
        self._last_agy_raw = None
        self.device_serial = None
        self._sent_app_icons = set()
        self._od_sent_hashes = OrderedDict()  # uint64 fnv1a -> True (mirrors iPad 64-entry LRU)
        self._running = True
        self._od_lock = threading.Lock()
        self._od_cond = threading.Condition(self._od_lock)
        self._od_clear_pending = False
        self._od_img_pending = {}  # pos -> raw_bytes

    def start(self):
        threading.Thread(target=self._connect_loop, daemon=True).start()
        threading.Thread(target=self._widget_push_loop, daemon=True).start()
        threading.Thread(target=self._od_sender_loop, daemon=True).start()

    def send_frame(self, msg_type, payload=b""):
        with self.send_lock:
            if not self.sock:
                return False
            try:
                hdr = struct.pack(">BI", msg_type, len(payload))
                self.sock.sendall(hdr + payload)
                return True
            except Exception:
                self._drop_connection()
                return False

    def push_config(self):
        if not self.connected:
            return
        cfg = self.cb["get_config"]()
        self.send_frame(MSG_CONFIG, json.dumps(cfg).encode("utf-8"))
        # Also push any custom asset images referenced in config
        seen = set()
        for page in cfg.get("pages", []):
            for btn in page.get("buttons", []):
                if not btn:
                    continue
                img = btn.get("image")
                if img and img.startswith("/assets/") and img not in seen:
                    seen.add(img)
                    data = self.cb["get_asset_bytes"](img)
                    if data:
                        name_b = img.encode("utf-8")
                        self.send_frame(MSG_ASSET_IMG, struct.pack(">H", len(name_b)) + name_b + data)

    def _push_missing_app_icons(self):
        if not self.connected:
            return
        if "get_app_icons" in self.cb:
            try:
                icons = self.cb["get_app_icons"]()
                for key, raw in icons.items():
                    akey = "appicon:" + key
                    if raw and akey not in self._sent_app_icons:
                        name_b = akey.encode("utf-8")
                        if self.send_frame(MSG_ASSET_IMG, struct.pack(">H", len(name_b)) + name_b + raw):
                            self._sent_app_icons.add(akey)
            except Exception:
                pass
        if "get_discord_avatars" in self.cb:
            try:
                avatars = self.cb["get_discord_avatars"]()
                for uid, raw in avatars.items():
                    akey = "dcavatar:" + uid
                    if raw and akey not in self._sent_app_icons:
                        name_b = akey.encode("utf-8")
                        if self.send_frame(MSG_ASSET_IMG, struct.pack(">H", len(name_b)) + name_b + raw):
                            self._sent_app_icons.add(akey)
            except Exception:
                pass

    def push_widgets(self):
        if not self.connected:
            return
        self._push_missing_app_icons()
        w = self.cb["get_widgets_payload"]()
        self.send_frame(MSG_WIDGETS, json.dumps(w).encode("utf-8"))

    def push_od_image(self, pos, raw_bytes):
        if not self.connected:
            return
        with self._od_cond:
            self._od_img_pending[int(pos)] = raw_bytes or b""
            self._od_cond.notify()

    def push_od_clear(self):
        if not self.connected:
            return
        with self._od_cond:
            self._od_img_pending.clear()
            self._od_clear_pending = True
            self._od_cond.notify()

    def push_od_batch(self, clear, img_items):
        """Atomically enqueue clear + all scene icons under one lock (prevents dropped icons!)."""
        if not self.connected:
            return
        with self._od_cond:
            if clear:
                self._od_img_pending.clear()
                self._od_clear_pending = True
            for pos, raw_bytes in img_items:
                self._od_img_pending[int(pos)] = raw_bytes or b""
            self._od_cond.notify()

    def _od_sender_loop(self):
        while self._running:
            clear = False
            items = []
            with self._od_cond:
                while self._running and not self._od_clear_pending and not self._od_img_pending:
                    self._od_cond.wait(timeout=1.0)
                if not self._running:
                    break
                clear = self._od_clear_pending
                self._od_clear_pending = False
                if self._od_img_pending:
                    items = list(self._od_img_pending.items())
                    self._od_img_pending.clear()
            if not self.connected:
                continue
            # Pack entire scene-switch batch into ONE atomic TCP write.
            # Group cached refs + clears into a single MSG_OD_BATCH frame so iPad flips
            # all 15 buttons in ONE GPU frame (zero progressive pop-in, zero flicker!).
            wire = bytearray()
            batch_refs = bytearray()
            new_hashes = []
            if clear:
                wire += struct.pack(">BI", MSG_OD_CLEAR, 0)
            for pos, raw_bytes in items:
                if not raw_bytes:
                    batch_refs += struct.pack(">BQ", int(pos), 0)
                    continue
                h = _fnv1a_64(raw_bytes)
                if h in self._od_sent_hashes:
                    batch_refs += struct.pack(">BQ", int(pos), h)
                else:
                    p = struct.pack(">B", int(pos)) + raw_bytes
                    wire += struct.pack(">BI", MSG_OD_IMG, len(p)) + p
                    new_hashes.append(h)
            if len(batch_refs) == 9:
                pos0, h0 = struct.unpack(">BQ", batch_refs)
                if h0 == 0:
                    p = struct.pack(">B", pos0)
                    wire += struct.pack(">BI", MSG_OD_IMG, len(p)) + p
                else:
                    wire += struct.pack(">BI", MSG_OD_IMG_REF, 9) + batch_refs
            elif len(batch_refs) > 9:
                wire += struct.pack(">BI", MSG_OD_BATCH, len(batch_refs)) + batch_refs
            if wire:
                with self.send_lock:
                    if self.sock:
                        try:
                            self.sock.sendall(bytes(wire))
                            for h in new_hashes:
                                self._od_sent_hashes[h] = True
                                self._od_sent_hashes.move_to_end(h)
                                if len(self._od_sent_hashes) > 2000:
                                    self._od_sent_hashes.popitem(last=False)
                        except Exception:
                            self._drop_connection()

    def push_artwork(self, raw_bytes):
        if not self.connected or not raw_bytes:
            return
        self.send_frame(MSG_ARTWORK, raw_bytes)

    def push_shutdown_prompt(self):
        if not self.connected:
            return
        self.send_frame(MSG_CONFIRM_SHUTDOWN, b"")

    def push_term_out(self, text_bytes):
        if not self.connected or not text_bytes:
            return
        self.send_frame(MSG_TERM_OUT, text_bytes)

    def push_audio_pcm(self, pcm_bytes):
        if not self.connected or not pcm_bytes:
            return
        self.send_frame(MSG_AUDIO_PCM, pcm_bytes)

    def push_cider_queue(self, queue_dict):
        if not self.connected:
            return
        self.send_frame(MSG_CIDER_QUEUE, json.dumps(queue_dict).encode("utf-8"))

    def push_asset_img(self, asset_key, raw_bytes):
        if not self.connected or not raw_bytes or asset_key in self._sent_app_icons:
            return
        name_b = asset_key.encode("utf-8")
        if self.send_frame(MSG_ASSET_IMG, struct.pack(">H", len(name_b)) + name_b + raw_bytes):
            self._sent_app_icons.add(asset_key)

    def push_open_overlay(self, overlay_id):
        if not self.connected:
            return
        self.send_frame(MSG_OPEN_OVERLAY, struct.pack(">B", int(overlay_id)))

    def push_mon_detail(self, payload_dict):
        if not self.connected or not payload_dict:
            return
        self.send_frame(MSG_MON_DETAIL, json.dumps(payload_dict).encode("utf-8"))

    def push_agy_sessions(self, payload_dict, force=False):
        if not self.connected or not payload_dict:
            return
        raw = json.dumps(payload_dict).encode("utf-8")
        if not force and raw == getattr(self, "_last_agy_raw", None):
            return
        self._last_agy_raw = raw
        self.send_frame(MSG_AGY_SESSIONS, raw)

    def push_screen_frame(self, jpg_bytes):
        if not self.connected or not jpg_bytes:
            return
        self.send_frame(MSG_SCREEN_FRAME, jpg_bytes)

    def _drop_connection(self):
        self.connected = False
        self.mon_detail_metric = ""
        self.agy_viewing_id = ""
        self._last_agy_raw = None
        if "on_screen_ctrl" in self.cb:
            try:
                self.cb["on_screen_ctrl"]("")
            except Exception:
                pass
        self._sent_app_icons.clear()
        self._od_sent_hashes.clear()
        with self._od_cond:
            self._od_clear_pending = False
            self._od_img_pending.clear()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def _sync_initial_state(self):
        self.push_config()
        self.push_widgets()
        imgs = self.cb["get_opendeck_images"]()
        for pos_str, item in imgs.items():
            if item and item[0]:
                self.push_od_image(int(pos_str), item[0])
        if "get_artwork_bytes" in self.cb:
            art = self.cb["get_artwork_bytes"]()
            if art:
                self.push_artwork(art)
        if "on_usb_connected" in self.cb:
            self.cb["on_usb_connected"]()

    def _recv_exact(self, sock, n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("USB socket closed")
            buf += chunk
        return buf

    def _read_loop(self, sock):
        try:
            while self._running and self.connected:
                hdr = self._recv_exact(sock, 5)
                msg_type, length = struct.unpack(">BI", hdr)
                if length > 4 * 1024 * 1024:
                    raise ValueError("Frame too large")
                payload = self._recv_exact(sock, length) if length > 0 else b""
                if msg_type == MSG_OD_KEY_DOWN and len(payload) >= 1:
                    self.cb["on_od_key"]("keyDown", payload[0])
                elif msg_type == MSG_OD_KEY_UP and len(payload) >= 1:
                    self.cb["on_od_key"]("keyUp", payload[0])
                elif msg_type == MSG_TRIGGER and len(payload) >= 2:
                    self.cb["on_trigger"](payload[0], payload[1])
                    self.push_widgets()
                elif msg_type == MSG_VOLUME and len(payload) >= 1:
                    delta = struct.unpack(">b", payload[:1])[0]
                    self.cb["on_volume"](delta)
                    self.push_widgets()
                elif msg_type == MSG_VOLUME_SET and len(payload) >= 1:
                    pct = payload[0]
                    if "on_volume_set" in self.cb:
                        self.cb["on_volume_set"](pct)
                elif msg_type == MSG_MEDIA_CMD and len(payload) >= 1:
                    cmd_id = payload[0]
                    if "on_media_cmd" in self.cb:
                        self.cb["on_media_cmd"](cmd_id)
                elif msg_type == MSG_MONITOR and len(payload) >= 3:
                    bus, vcp, val = payload[0], payload[1], payload[2]
                    if "on_monitor" in self.cb:
                        self.cb["on_monitor"](bus, vcp, val)
                elif msg_type == MSG_AUDIO_SINK and len(payload) > 0:
                    sink_name = payload.decode("utf-8", "ignore").strip()
                    if sink_name and "on_audio_sink" in self.cb:
                        self.cb["on_audio_sink"](sink_name)
                        self.push_widgets()
                elif msg_type == MSG_APP_VOL and len(payload) >= 6:
                    app_id, vol_pct, mute_flag = struct.unpack(">IBB", payload[:6])
                    if "on_app_vol" in self.cb:
                        self.cb["on_app_vol"](app_id, vol_pct, mute_flag == 1)
                        if mute_flag == 1:
                            self.push_widgets()
                elif msg_type == MSG_DISCORD_VOL and len(payload) >= 3:
                    vol_pct, mute_flag = payload[0], payload[1]
                    uid = payload[2:].decode("utf-8", "ignore").strip()
                    if uid and "on_discord_vol" in self.cb:
                        self.cb["on_discord_vol"](uid, vol_pct, mute_flag == 1)
                        if mute_flag == 1:
                            self.push_widgets()
                elif msg_type == MSG_SHUTDOWN_CONFIRM:
                    action = payload.decode("utf-8", "ignore").strip() or "shutdown"
                    if "on_shutdown_confirm" in self.cb:
                        self.cb["on_shutdown_confirm"](action)
                elif msg_type == MSG_TERM_IN and len(payload) > 0:
                    if "on_term_in" in self.cb:
                        self.cb["on_term_in"](payload)
                elif msg_type == MSG_CLIPBOARD_SELECT and len(payload) >= 1:
                    idx = payload[0]
                    paste_flag = (len(payload) >= 2 and payload[1] == 1)
                    if "on_clipboard_select" in self.cb:
                        self.cb["on_clipboard_select"](idx, paste_flag)
                        self.push_widgets()
                elif msg_type == MSG_CIDER_JUMP and len(payload) >= 4:
                    idx = struct.unpack(">I", payload[:4])[0]
                    if "on_cider_jump" in self.cb:
                        self.cb["on_cider_jump"](idx)
                elif msg_type == MSG_OD_HAVE_HASHES and len(payload) >= 8:
                    cnt = len(payload) // 8
                    with self.send_lock:
                        for i in range(cnt):
                            h = struct.unpack(">Q", payload[i * 8:(i + 1) * 8])[0]
                            self._od_sent_hashes[h] = True
                elif msg_type == MSG_HAVE_ASSETS and len(payload) > 0:
                    try:
                        keys = payload.decode("utf-8", "ignore").split("\n")
                        for k in keys:
                            if k:
                                self._sent_app_icons.add(k)
                    except Exception:
                        pass
                elif msg_type == MSG_OD_NEED_IMG and len(payload) >= 9:
                    pos = payload[0]
                    h = struct.unpack(">Q", payload[1:9])[0]
                    with self.send_lock:
                        self._od_sent_hashes.pop(h, None)
                    imgs = self.cb["get_opendeck_images"]()
                    item = imgs.get(str(pos))
                    if item and item[0]:
                        self.send_frame(MSG_OD_IMG, struct.pack(">B", int(pos)) + item[0])
                elif msg_type == MSG_ACTIVE_TAB and len(payload) >= 1:
                    self.active_tab = int(payload[0])
                    if self.active_tab == 1:
                        self.push_widgets()
                elif msg_type == MSG_SMARTHOME_CMD and len(payload) > 0:
                    if "on_smarthome_cmd" in self.cb:
                        try:
                            cmd_obj = json.loads(payload.decode("utf-8", "ignore"))
                            self.cb["on_smarthome_cmd"](cmd_obj)
                        except Exception:
                            pass
                elif msg_type == MSG_MON_SELECT:
                    metric = payload.decode("utf-8", "ignore").strip()
                    self.mon_detail_metric = metric
                    if metric and "get_mon_detail" in self.cb:
                        def _send_now(m=metric):
                            try:
                                d = self.cb["get_mon_detail"](m)
                                if d and self.connected and self.mon_detail_metric == m:
                                    self.push_mon_detail(d)
                            except Exception:
                                pass
                        threading.Thread(target=_send_now, daemon=True).start()
                elif msg_type == MSG_KILL_PROC and len(payload) >= 4:
                    pid = struct.unpack(">I", payload[:4])[0]
                    if "on_kill_proc" in self.cb:
                        def _do_kill(p=pid):
                            try:
                                self.cb["on_kill_proc"](p)
                                time.sleep(0.25)
                                m = self.mon_detail_metric
                                if m and self.connected and "get_mon_detail" in self.cb:
                                    d = self.cb["get_mon_detail"](m)
                                    if d:
                                        self.push_mon_detail(d)
                            except Exception:
                                pass
                        threading.Thread(target=_do_kill, daemon=True).start()
                elif msg_type == MSG_AGY_SELECT:
                    cid = payload.decode("utf-8", "ignore").strip()
                    self.agy_viewing_id = cid
                    self._last_agy_raw = None
                    if cid and "get_agy_sessions" in self.cb:
                        def _push_agy(sel=cid):
                            try:
                                d = self.cb["get_agy_sessions"](sel)
                                if d and self.connected and self.agy_viewing_id == sel:
                                    self.push_agy_sessions(d, force=True)
                            except Exception:
                                pass
                        threading.Thread(target=_push_agy, daemon=True).start()
                elif msg_type == MSG_AGY_SEND and len(payload) > 0:
                    if "on_agy_send" in self.cb:
                        try:
                            obj = json.loads(payload.decode("utf-8", "ignore"))
                            cid = (obj.get("id") or "").strip()
                            txt = (obj.get("text") or "").strip()
                            if txt:
                                self.cb["on_agy_send"](cid, txt)
                        except Exception:
                            pass
                elif msg_type == MSG_AGY_ACTION and len(payload) > 0:
                    if "on_agy_action" in self.cb:
                        try:
                            obj = json.loads(payload.decode("utf-8", "ignore"))
                            cid = (obj.get("id") or "").strip()
                            act = (obj.get("action") or "").strip()
                            ttl = (obj.get("title") or "").strip()
                            if cid and act:
                                def _do_act(c=cid, a=act, t=ttl):
                                    try:
                                        self.cb["on_agy_action"](c, a, t)
                                        if self.connected and "get_agy_sessions" in self.cb:
                                            sel = "AUTO" if a == "delete" else (self.agy_viewing_id or "AUTO")
                                            d = self.cb["get_agy_sessions"](sel)
                                            if d:
                                                self.agy_viewing_id = d.get("selected") or ""
                                                self.push_agy_sessions(d)
                                    except Exception:
                                        pass
                                threading.Thread(target=_do_act, daemon=True).start()
                        except Exception:
                            pass
                elif msg_type == MSG_SCREEN_CTRL:
                    scr = payload.decode("utf-8", "ignore").strip()
                    if "on_screen_ctrl" in self.cb:
                        try:
                            self.cb["on_screen_ctrl"](scr)
                        except Exception:
                            pass
                elif msg_type == MSG_SCREEN_TOUCH and len(payload) >= 5:
                    kind = payload[0]
                    if kind >= 10:
                        _, dx, dy = struct.unpack(">Bhh", payload[:5])
                        arg1, arg2 = dx, dy
                    else:
                        _, nx, ny = struct.unpack(">BHH", payload[:5])
                        arg1, arg2 = nx / 65535.0, ny / 65535.0
                    if "on_screen_touch" in self.cb:
                        try:
                            self.cb["on_screen_touch"](kind, arg1, arg2)
                        except Exception:
                            pass
                elif msg_type == MSG_SCREEN_KEY and len(payload) > 0:
                    if "on_screen_key" in self.cb:
                        try:
                            txt = payload.decode("utf-8", "ignore")
                            if txt:
                                self.cb["on_screen_key"](txt)
                        except Exception:
                            pass
                elif msg_type == MSG_PING:
                    pass
        except Exception:
            pass
        finally:
            print("[USB-Deck] iPad deconnecte du cable USB.", flush=True)
            self._drop_connection()

    def _widget_push_loop(self):
        while self._running:
            time.sleep(1.0 if (self.connected and (self.active_tab == 1 or self.mon_detail_metric)) else 2.0)
            if self.connected:
                self.push_widgets()
                m = self.mon_detail_metric
                if m and "get_mon_detail" in self.cb:
                    try:
                        d = self.cb["get_mon_detail"](m)
                        if d and self.connected and self.mon_detail_metric == m:
                            self.push_mon_detail(d)
                    except Exception:
                        pass
                aid = self.agy_viewing_id
                if aid and "get_agy_sessions" in self.cb:
                    try:
                        ad = self.cb["get_agy_sessions"](aid)
                        if ad and self.connected and self.agy_viewing_id == aid:
                            self.push_agy_sessions(ad)
                    except Exception:
                        pass

    def _connect_loop(self):
        woken_ids = set()
        woken_wifi = False
        last_tick = time.time()
        while self._running:
            now = time.time()
            # Detect PC resume from suspend (wall-clock jump > 8s)
            if now - last_tick > 8.0:
                woken_ids.clear()
                woken_wifi = False
            last_tick = now

            if self.connected:
                time.sleep(1.0)
                continue

            # 1. Try USB 2.0 (usbmuxd) first if plugged into PC
            usb_connected = False
            try:
                devices = usbmux_list_devices()
                cur_usb_ids = set()
                for dev in devices:
                    props = dev.get("Properties", {})
                    if props.get("ConnectionType") != "USB":
                        continue
                    dev_id = dev.get("DeviceID") or props.get("DeviceID")
                    if dev_id is not None:
                        cur_usb_ids.add(dev_id)

                woken_ids.intersection_update(cur_usb_ids)

                for dev in devices:
                    props = dev.get("Properties", {})
                    if props.get("ConnectionType") != "USB":
                        continue
                    dev_id = dev.get("DeviceID") or props.get("DeviceID")
                    try:
                        s = usbmux_connect(dev_id, IPAD_USB_PORT)
                        with self.send_lock:
                            self.sock = s
                            self.connected = True
                            self.device_serial = props.get("SerialNumber", "USB")
                        woken_ids.add(dev_id)
                        usb_connected = True
                        print(f"[USB-Deck] iPad connecte en USB 2.0 (DeviceID={dev_id}) !", flush=True)
                        self._sync_initial_state()
                        self._read_loop(s)
                        last_tick = time.time()
                        break
                    except Exception:
                        if dev_id not in woken_ids:
                            woken_ids.add(dev_id)
                            if "on_usb_need_wake" in self.cb:
                                print(f"[USB-Deck] iPad USB en veille (DeviceID={dev_id}), reveil auto...", flush=True)
                                self.cb["on_usb_need_wake"]()
                                time.sleep(2.5)
            except Exception:
                pass

            # 2. Fallback to Wi-Fi LAN (works when iPad is on a 10W wall charger!)
            wifi_ip = get_ipad_wifi_ip()
            if not usb_connected and not self.connected and wifi_ip:
                try:
                    s = socket.create_connection((wifi_ip, IPAD_USB_PORT), timeout=1.5)
                    s.settimeout(None)
                    try:
                        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    with self.send_lock:
                        self.sock = s
                        self.connected = True
                        self.device_serial = f"WiFi:{wifi_ip}"
                    woken_wifi = True
                    print(f"[USB-Deck] iPad connecte en Wi-Fi ({wifi_ip}:{IPAD_USB_PORT}) !", flush=True)
                    self._sync_initial_state()
                    self._read_loop(s)
                    last_tick = time.time()
                except Exception:
                    # Check if iPad is reachable on Wi-Fi SSH (port 22) -> asleep or app closed!
                    ssh_ok = False
                    try:
                        p = socket.create_connection((wifi_ip, 22), timeout=0.8)
                        p.close()
                        ssh_ok = True
                    except Exception:
                        woken_wifi = False  # iPad left Wi-Fi / turned off -> allow wake next time
                    if ssh_ok and not woken_wifi:
                        woken_wifi = True
                        if "on_usb_need_wake" in self.cb:
                            print(f"[USB-Deck] iPad Wi-Fi detecte ({wifi_ip}), reveil + lancement app...", flush=True)
                            self.cb["on_usb_need_wake"]()
                            time.sleep(2.5)
            time.sleep(0.7)
