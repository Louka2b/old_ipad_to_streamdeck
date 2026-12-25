#!/usr/bin/env python3
"""
OpenDeck Device Plugin Bridge for iPad Stream Deck.
- Connects to OpenDeck's local WebSocket server (RFC6455, pure Python stdlib - zero deps).
- Registers the iPad as a real OpenDeck virtual hardware device (DeviceNamespace: "ip").
- Receives setImage / setBrightness events from OpenDeck and forwards them to ipad_streamdeck.py.
- Polls keyDown / keyUp / resize events from ipad_streamdeck.py and sends them to OpenDeck.
"""

import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

SERVER_URL = os.environ.get("IPAD_DECK_SERVER", "http://127.0.0.1:8765").rstrip("/")
_PARSED_URL = urlparse(SERVER_URL)
SERVER_HOST = _PARSED_URL.hostname or "127.0.0.1"
SERVER_PORT = _PARSED_URL.port or 8765


class SimpleWSClient:
    """Minimal RFC6455 WebSocket text client using Python stdlib only."""

    def __init__(self, host, port, path="/"):
        self.host = host
        self.port = int(port)
        self.path = path
        self.sock = None
        self._send_lock = threading.Lock()
        self.closed = False

    def connect(self, timeout=10):
        self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
        self.sock.settimeout(None)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            resp += chunk
        if b"101 " not in resp.split(b"\r\n", 1)[0]:
            raise ConnectionError("WebSocket handshake rejected: " + resp.decode("utf-8", "replace"))
        self._buf = resp.split(b"\r\n\r\n", 1)[1]

    def _recv_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("WebSocket closed")
            self._buf += chunk
        out = self._buf[:n]
        self._buf = self._buf[n:]
        return out

    def send_text(self, text):
        if self.closed or not self.sock:
            return
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray()
        header.append(0x81)  # FIN + text frame
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(bytes(header) + masked)

    def send_pong(self, payload=b""):
        if self.closed or not self.sock:
            return
        mask = os.urandom(4)
        header = bytearray([0x8A, 0x80 | len(payload)]) + bytearray(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(bytes(header) + masked)

    def recv_text(self):
        fragments = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            data = self._recv_exact(length)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:  # Close
                self.closed = True
                return None
            elif opcode == 0x9:  # Ping
                self.send_pong(data)
                continue
            elif opcode == 0xA:  # Pong
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", "replace")

    def close(self):
        self.closed = True
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass


def parse_args(argv):
    args = {}
    i = 1
    while i < len(argv):
        if argv[i].startswith("-") and i + 1 < len(argv):
            args[argv[i].lstrip("-")] = argv[i + 1]
            i += 2
        else:
            i += 1
    return args


class KeepAliveHTTP:
    """Persistent HTTP/1.1 Keep-Alive client with TCP_NODELAY for <1ms local IPC."""

    def __init__(self, host, port, timeout=5):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self.conn = None

    def _ensure(self):
        if self.conn is None:
            self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            self.conn.connect()
            try:
                self.conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def request_json(self, method, path, payload=None):
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Connection": "keep-alive"}
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        for attempt in range(2):
            try:
                self._ensure()
                self.conn.request(method, path, body=body, headers=headers)
                resp = self.conn.getresponse()
                raw = resp.read()
                if resp.status >= 400:
                    raise ConnectionError(f"HTTP {resp.status}")
                return json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                self.close()
                if attempt == 1:
                    raise


def http_post_json(path, payload, timeout=5):
    c = KeepAliveHTTP(SERVER_HOST, SERVER_PORT, timeout=timeout)
    try:
        return c.request_json("POST", path, payload)
    finally:
        c.close()


def http_get_json(path, timeout=25):
    c = KeepAliveHTTP(SERVER_HOST, SERVER_PORT, timeout=timeout)
    try:
        return c.request_json("GET", path)
    finally:
        c.close()


class OpenDeckBridge:
    def __init__(self, port, plugin_uuid, register_event):
        self.port = int(port)
        self.plugin_uuid = plugin_uuid
        self.register_event = register_event or "registerPlugin"
        self.ws = None
        self.device_id = "ip-ipad1"
        self.device_name = "iPad Stream Deck"
        self.rows = 3
        self.columns = 5
        self.registered = False
        self.running = True
        self._ev_lock = threading.Lock()
        self._ev_cond = threading.Condition(self._ev_lock)
        self._pending_clear = False
        self._pending_images = {}  # position -> msg dict
        self._pending_brightness = None
        self._agy_lock = threading.Lock()
        self._agy_contexts = set()
        self._agy_last_svg = None
        self._agy_fetching = False
        self._agysess_contexts = set()
        self._agysess_last_svg = None
        self._agysess_fetching = False
        self._keepawake_contexts = set()
        self._keepawake_active = False
        self._keepawake_last_svg = None
        self._sunshine_contexts = set()
        self._sunshine_active = False
        self._sunshine_last_svg = None
        self._wclock_contexts = set()
        self._wclock_show_sec = False
        self._wclock_last_svg = None
        self._wweather_contexts = set()
        self._wweather_last_svg = None
        self._wweather_ts = 0.0
        self._wweather_fetching = False
        self._wperf_contexts = set()
        self._wperf_mode = 0  # 0=CPU/GPU/RAM, 1=Net/Ping
        self._wperf_last_svg = None
        self._sh_states = {}  # ctx -> bool (active)
        self._sh_contexts = {}  # ctx -> settings dict
        self._sh_last_svg = {}  # ctx -> last data URI

    def _render_keepawake_svg(self, active):
        if active:
            border = '<rect x="6" y="6" width="276" height="276" rx="34" fill="none" stroke="#10B981" stroke-width="6"/>'
            steam = (
                '<path d="M110 82 C104 66 118 58 112 42" fill="none" stroke="#34D399" stroke-width="8" stroke-linecap="round"/>'
                '<path d="M138 78 C132 62 146 54 140 38" fill="none" stroke="#34D399" stroke-width="8" stroke-linecap="round"/>'
                '<path d="M166 82 C160 66 174 58 168 42" fill="none" stroke="#34D399" stroke-width="8" stroke-linecap="round"/>'
            )
            cup_col = "#F8FAFC"
            pill_bg = "#064E3B"
            pill_fg = "#34D399"
            pill_txt = "AWAKE"
            dot = '<circle cx="94" cy="242" r="7" fill="#34D399"/>'
            txt_x = "154"
        else:
            border = ""
            steam = ""
            cup_col = "#64748B"
            pill_bg = "#161B26"
            pill_fg = "#64748B"
            pill_txt = "OFF"
            dot = ""
            txt_x = "144"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            + border
            + steam
            + f'<path d="M84 104 H192 V158 C192 184 170 202 138 202 C106 202 84 184 84 158 Z" fill="none" stroke="{cup_col}" stroke-width="11" stroke-linejoin="round"/>'
            + f'<path d="M192 118 H212 C226 118 234 128 234 142 C234 156 226 166 212 166 H192" fill="none" stroke="{cup_col}" stroke-width="11" stroke-linecap="round" stroke-linejoin="round"/>'
            + f'<line x1="76" y1="212" x2="204" y2="212" stroke="{cup_col}" stroke-width="9" stroke-linecap="round"/>'
            + f'<rect x="74" y="226" width="140" height="32" rx="16" fill="{pill_bg}"/>'
            + dot
            + f'<text x="{txt_x}" y="249" text-anchor="middle" fill="{pill_fg}" font-family="DejaVu Sans,sans-serif" font-size="19" font-weight="700" letter-spacing="1.5">{pill_txt}</text>'
            + '</svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _sync_keepawake_badge(self, toggle=False):
        try:
            action = "toggle" if toggle else "status"
            res = http_post_json("/api/system/keepawake", {"action": action}, timeout=2)
            active = bool(res.get("active")) if isinstance(res, dict) else False
            uri = self._render_keepawake_svg(active)
            with self._agy_lock:
                self._keepawake_active = active
                self._keepawake_last_svg = uri
                ctxs = list(self._keepawake_contexts)
            for ctx in ctxs:
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass

    def _render_sunshine_svg(self, active):
        if active:
            border = '<rect x="6" y="6" width="276" height="276" rx="34" fill="none" stroke="#22C55E" stroke-width="6"/>'
            c0, c1, c2, c3 = "#6EE7B7", "#34D399", "#16A34A", "#22C55E"
        else:
            border = ""
            c0, c1, c2, c3 = "#475569", "#334155", "#1E293B", "#273549"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            + border
            + '<g transform="translate(32,32) scale(0.875)">'
            + f'<path fill="{c0}" d="M118.77,20.71c0,0-63.83,26-74.33,83.83s37.17,91.5,86.33,75.33s70.33-51,81.83-87c0,0-9.33,100.5-96.17,115.5s-118.17-50-82.17-119.83C44.27,67.05,80.52,29.63,118.77,20.71z"/>'
            + f'<path fill="{c1}" d="M118.77,20.71c0,0-41.13,3.67-83.25,61.04s-28.13,139.13,34.25,149.38s115.87-44.88,133.5-82.38s15.17-61.46,9.75-77.87c0,0,0.67,36.42-13.33,59.67s-29.75,46.33-65.08,62.17s-74.17,13.75-95.42-19.25s-5.92-76.08-0.29-85.33S72.39,33.8,118.77,20.71z"/>'
            + f'<path fill="{c2}" d="M73.02,39.63c0,0,38.13-28.13,76.87-28.13s63,28.25,68.5,52.25s6,54.13-11.5,87.62s-37.38,56-79.12,76.13s-84.63,2.75-84.63,2.75s25.98,25.88,71.05,16.5c45.07-9.38,82.24-40.88,98.41-69.5s28.79-57.37,27.67-92.25s-23.75-54.5-31.25-60.25s-23.19-17.81-58.19-16.56S86.46,29.82,73.02,39.63z"/>'
            + f'<path fill="{c3}" d="M73.02,39.63c0,0,35-32.81,82.44-32.81s69.19,24.81,78.88,44.69s21.81,70-12.19,123s-74.63,67.38-93.63,71.63s-42.43,4.27-59.11-1.23c0,0,35.19,8.4,66.78-7.44s51.67-32.17,74.08-68.83s25.92-72.75,22.17-93.92s-12.17-42.42-36.5-56.33s-56.73-10.53-74.48-4.53S91.99,26.41,73.02,39.63z"/>'
            + '</g></svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _sync_sunshine_badge(self, toggle=False):
        try:
            action = "toggle" if toggle else "status"
            res = http_post_json("/api/system/sunshine", {"action": action}, timeout=4)
            active = bool(res.get("active")) if isinstance(res, dict) else False
            uri = self._render_sunshine_svg(active)
            with self._agy_lock:
                self._sunshine_active = active
                self._sunshine_last_svg = uri
                ctxs = list(self._sunshine_contexts)
            for ctx in ctxs:
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass

    def _render_widget_clock_svg(self, show_sec=False):
        lt = time.localtime()
        days = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
        months = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
        day_str = f"{days[lt.tm_wday]} · {lt.tm_mday:02d} {months[lt.tm_mon - 1]}"
        hm = f"{lt.tm_hour:02d}:{lt.tm_min:02d}"
        sec_str = f":{lt.tm_sec:02d}"
        bar_w = max(8, int(round(208.0 * lt.tm_sec / 59.0)))
        if show_sec:
            time_el = (
                f'<text x="144" y="150" text-anchor="middle" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="56" font-weight="700">{hm}</text>'
                f'<text x="144" y="196" text-anchor="middle" fill="#38BDF8" font-family="DejaVu Sans,sans-serif" font-size="30" font-weight="700">{sec_str}</text>'
            )
        else:
            time_el = (
                f'<text x="144" y="164" text-anchor="middle" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="74" font-weight="700">{hm}</text>'
            )
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            '<rect x="14" y="14" width="260" height="260" rx="26" fill="#10141E"/>'
            f'<text x="144" y="64" text-anchor="middle" fill="#38BDF8" font-family="DejaVu Sans,sans-serif" font-size="22" font-weight="700" letter-spacing="2">{day_str}</text>'
            + time_el
            + '<rect x="40" y="232" width="208" height="8" rx="4" fill="#1E2638"/>'
            + f'<rect x="40" y="232" width="{bar_w}" height="8" rx="4" fill="#38BDF8"/>'
            + '</svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _refresh_widget_clock(self, force=False):
        with self._agy_lock:
            ctxs = list(self._wclock_contexts)
            show_sec = self._wclock_show_sec
            prev = self._wclock_last_svg
        if not ctxs:
            return
        uri = self._render_widget_clock_svg(show_sec)
        if not force and uri == prev:
            return
        with self._agy_lock:
            self._wclock_last_svg = uri
        for ctx in ctxs:
            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})

    def _render_widget_weather_svg(self, temp_str, cond_str, city_str):
        cl = (cond_str or "").lower()
        if any(w in cl for w in ("thunder", "storm")):
            ico = (
                '<path d="M98 112 C84 112 74 102 74 90 C74 78 84 68 96 68 C100 54 114 44 130 44 C150 44 166 60 166 78 C178 80 186 90 186 102 C186 112 178 112 166 112 Z" fill="#94A3B8"/>'
                '<polygon points="134,116 118,144 134,144 126,166 154,132 138,132" fill="#FBBF24"/>'
            )
            acc = "#FBBF24"
        elif any(w in cl for w in ("rain", "drizzle", "shower")):
            ico = (
                '<path d="M96 106 C82 106 72 96 72 84 C72 72 82 62 94 62 C98 48 112 38 128 38 C148 38 164 54 164 72 C176 74 184 84 184 96 C184 106 176 106 164 106 Z" fill="#94A3B8"/>'
                '<g stroke="#38BDF8" stroke-width="7" stroke-linecap="round">'
                '<line x1="102" y1="120" x2="94" y2="138"/><line x1="130" y1="120" x2="122" y2="138"/><line x1="158" y1="120" x2="150" y2="138"/>'
                '</g>'
            )
            acc = "#38BDF8"
        elif any(w in cl for w in ("snow", "sleet", "ice")):
            ico = (
                '<path d="M96 106 C82 106 72 96 72 84 C72 72 82 62 94 62 C98 48 112 38 128 38 C148 38 164 54 164 72 C176 74 184 84 184 96 C184 106 176 106 164 106 Z" fill="#CBD5E1"/>'
                '<circle cx="102" cy="128" r="5" fill="#E0F2FE"/><circle cx="130" cy="134" r="5" fill="#E0F2FE"/><circle cx="158" cy="128" r="5" fill="#E0F2FE"/>'
            )
            acc = "#E0F2FE"
        elif any(w in cl for w in ("sun", "clear")):
            ico = (
                '<circle cx="144" cy="86" r="26" fill="#FBBF24"/>'
                '<g stroke="#FBBF24" stroke-width="7" stroke-linecap="round">'
                '<line x1="144" y1="38" x2="144" y2="50"/><line x1="144" y1="122" x2="144" y2="134"/>'
                '<line x1="96" y1="86" x2="108" y2="86"/><line x1="180" y1="86" x2="192" y2="86"/>'
                '<line x1="110" y1="52" x2="119" y2="61"/><line x1="169" y1="111" x2="178" y2="120"/>'
                '<line x1="178" y1="52" x2="169" y2="61"/><line x1="119" y1="111" x2="110" y2="120"/>'
                '</g>'
            )
            acc = "#FBBF24"
        else:
            ico = (
                '<circle cx="164" cy="68" r="20" fill="#FBBF24"/>'
                '<path d="M98 116 C84 116 74 106 74 94 C74 82 84 72 96 72 C100 58 114 48 130 48 C150 48 166 64 166 82 C178 84 186 94 186 106 C186 116 178 116 166 116 Z" fill="#CBD5E1"/>'
            )
            acc = "#94A3B8"
        def _esc(s):
            return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        c_short = _esc((cond_str or "WEATHER")[:14].upper())
        city_short = _esc((city_str or "")[:16])
        t_clean = _esc((temp_str or "--°C").replace("+", ""))
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            '<rect x="14" y="14" width="260" height="260" rx="26" fill="#10141E"/>'
            + ico
            + f'<text x="144" y="200" text-anchor="middle" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="54" font-weight="700">{t_clean}</text>'
            + f'<text x="144" y="232" text-anchor="middle" fill="{acc}" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700" letter-spacing="1">{c_short}</text>'
            + f'<text x="144" y="256" text-anchor="middle" fill="#64748B" font-family="DejaVu Sans,sans-serif" font-size="15" font-weight="700">{city_short}</text>'
            + '</svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _refresh_widget_weather(self, force=False):
        now = time.time()
        with self._agy_lock:
            ctxs = list(self._wweather_contexts)
            if not ctxs:
                return
            if self._wweather_fetching:
                return
            if not force and self._wweather_last_svg and (now - self._wweather_ts) < 900.0:
                return
            self._wweather_fetching = True
        try:
            import urllib.request
            req = urllib.request.Request("https://wttr.in/?format=%C|%t|%l", headers={"User-Agent": "curl/8.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8", "ignore").strip()
            parts = raw.split("|")
            cond = parts[0].strip() if len(parts) > 0 else "Cloudy"
            temp = parts[1].strip() if len(parts) > 1 else "--°C"
            city = (parts[2].split(",")[0].strip()) if len(parts) > 2 else ""
            uri = self._render_widget_weather_svg(temp, cond, city)
            with self._agy_lock:
                self._wweather_last_svg = uri
                self._wweather_ts = time.time()
                ctxs = list(self._wweather_contexts)
            for ctx in ctxs:
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass
        finally:
            with self._agy_lock:
                self._wweather_fetching = False

    def _render_widget_perf_svg(self, w, mode=0):
        def _num(s):
            m = "".join(c for c in str(s or "") if c.isdigit())
            return min(100, int(m)) if m else 0
        def _col(pct):
            if pct < 60:
                return "#34D399"
            if pct < 82:
                return "#FBBF24"
            return "#F87171"
        if mode == 1:
            net_val = str(w.get("net") or "0 Mb/s")[:11]
            info_lines = str(w.get("net_info") or "").splitlines()
            down_s = info_lines[0].replace("Down ", "↓ ") if len(info_lines) > 0 else "↓ --"
            up_s = info_lines[1].replace("Up ", "↑ ") if len(info_lines) > 1 else "↑ --"
            ping_s = info_lines[2].replace("Ping ", "") if len(info_lines) > 2 else "-- ms"
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
                '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
                '<rect x="14" y="14" width="260" height="260" rx="26" fill="#10141E"/>'
                '<text x="144" y="54" text-anchor="middle" fill="#38BDF8" font-family="DejaVu Sans,sans-serif" font-size="20" font-weight="700" letter-spacing="2">NETWORK</text>'
                f'<text x="144" y="122" text-anchor="middle" fill="#34D399" font-family="DejaVu Sans,sans-serif" font-size="44" font-weight="700">{ping_s}</text>'
                '<text x="144" y="150" text-anchor="middle" fill="#64748B" font-family="DejaVu Sans,sans-serif" font-size="16" font-weight="700">PING</text>'
                f'<text x="144" y="200" text-anchor="middle" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="22" font-weight="700">{down_s}</text>'
                f'<text x="144" y="236" text-anchor="middle" fill="#94A3B8" font-family="DejaVu Sans,sans-serif" font-size="20" font-weight="700">{up_s}</text>'
                '</svg>'
            )
            return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

        cpu_p = _num(w.get("cpu"))
        gpu_p = _num(w.get("gpu_usage"))
        ram_p = _num(w.get("ram"))
        cpu_t = str(w.get("cpu_temp") or "")
        gpu_t = str(w.get("gpu_temp") or "")
        ram_g = str(w.get("ram_gb") or f"{ram_p}%")

        def _bar(y, lbl, sub, pct):
            bw = max(8, int(round(220.0 * pct / 100.0)))
            return (
                f'<text x="34" y="{y}" fill="#94A3B8" font-family="DejaVu Sans,sans-serif" font-size="19" font-weight="700">{lbl}</text>'
                f'<text x="254" y="{y}" text-anchor="end" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="19" font-weight="700">{pct}%  {sub}</text>'
                f'<rect x="34" y="{y + 12}" width="220" height="14" rx="7" fill="#1E2638"/>'
                f'<rect x="34" y="{y + 12}" width="{bw}" height="14" rx="7" fill="{_col(pct)}"/>'
            )

        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            '<rect x="14" y="14" width="260" height="260" rx="26" fill="#10141E"/>'
            '<text x="144" y="48" text-anchor="middle" fill="#E2E8F0" font-family="DejaVu Sans,sans-serif" font-size="19" font-weight="700" letter-spacing="2">SYSTEM</text>'
            + _bar(86, "CPU", cpu_t, cpu_p)
            + _bar(154, "GPU", gpu_t, gpu_p)
            + _bar(222, "RAM", ram_g.split("/")[0] + "G" if "/" in ram_g else "", ram_p)
            + '</svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _refresh_widget_perf(self, force=False):
        with self._agy_lock:
            ctxs = list(self._wperf_contexts)
            mode = self._wperf_mode
            prev = self._wperf_last_svg
        if not ctxs:
            return
        try:
            st = http_get_json("/api/state", timeout=2)
            w = (st.get("widgets") or {}) if isinstance(st, dict) else {}
            uri = self._render_widget_perf_svg(w, mode)
            if not force and uri == prev:
                return
            with self._agy_lock:
                self._wperf_last_svg = uri
            for ctx in ctxs:
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass

    def _home_widgets_loop(self):
        tick = 0
        while self.running:
            time.sleep(1.0)
            if not self.running:
                break
            tick += 1
            with self._agy_lock:
                has_c = bool(self._wclock_contexts)
                sec_c = self._wclock_show_sec
                has_w = bool(self._wweather_contexts)
                has_p = bool(self._wperf_contexts)
                sh_items = list(self._sh_contexts.items())
            if has_c and (sec_c or tick % 5 == 0):
                self._refresh_widget_clock()
            if has_p and (tick % 3 == 0):
                self._refresh_widget_perf()
            if has_w and (tick % 60 == 0):
                self._refresh_widget_weather()
            if sh_items and (tick % 2 == 0):
                for sctx, sst in sh_items:
                    self._fire_smarthome_toggle(sctx, sst, toggle=False, force=False)

    def _render_smarthome_svg(self, name, active, mode="toggle"):
        def _esc(s):
            return (s or "LED").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        label = _esc((name or "LED")[:14])
        if active:
            border = '<rect x="6" y="6" width="276" height="276" rx="34" fill="none" stroke="#38BDF8" stroke-width="6"/>'
            bulb_col = "#38BDF8"
            glow = '<circle cx="144" cy="112" r="46" fill="#0C4A6E" opacity="0.55"/>'
            pill_bg = "#0C4A6E"
            pill_fg = "#38BDF8"
            pill_txt = "BLUE" if mode == "govee_scene" else "ON"
            dot = '<circle cx="102" cy="242" r="7" fill="#38BDF8"/>'
            txt_x = "152"
        else:
            border = ""
            bulb_col = "#64748B"
            glow = ""
            pill_bg = "#161B26"
            pill_fg = "#64748B"
            pill_txt = "AMBI" if mode == "govee_scene" else "OFF"
            dot = ""
            txt_x = "144"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            + border
            + glow
            + f'<path d="M144 62 C116 62 96 82 96 108 C96 126 106 138 116 150 L118 164 H170 L172 150 C182 138 192 126 192 108 C192 82 172 62 144 62 Z" fill="none" stroke="{bulb_col}" stroke-width="11" stroke-linejoin="round"/>'
            + f'<line x1="122" y1="180" x2="166" y2="180" stroke="{bulb_col}" stroke-width="10" stroke-linecap="round"/>'
            + f'<text x="144" y="212" text-anchor="middle" fill="#E2E8F0" font-family="DejaVu Sans,sans-serif" font-size="20" font-weight="700">{label}</text>'
            + f'<rect x="74" y="226" width="140" height="32" rx="16" fill="{pill_bg}"/>'
            + dot
            + f'<text x="{txt_x}" y="249" text-anchor="middle" fill="{pill_fg}" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700" letter-spacing="1.5">{pill_txt}</text>'
            + '</svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _fire_smarthome_toggle(self, ctx, settings, toggle=False, force=False):
        st = settings or {}
        dev_id = st.get("deviceId") or "__ALL_BOOT__"
        dev_name = st.get("deviceName") or "LEDs"
        mode = st.get("mode") or "toggle"
        try:
            action = "toggle" if toggle else "status"
            res = http_post_json("/api/smarthome/quick_toggle", {"deviceId": dev_id, "mode": mode, "action": action}, timeout=6)
            active = bool(res.get("active")) if isinstance(res, dict) else False
            if isinstance(res, dict) and res.get("name"):
                dev_name = res["name"]
            uri = self._render_smarthome_svg(dev_name, active, mode)
            with self._agy_lock:
                prev = self._sh_last_svg.get(ctx)
                self._sh_states[ctx] = active
                self._sh_last_svg[ctx] = uri
            if ctx and (force or toggle or uri != prev):
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass

    def _find_agy_bin(self):
        p = shutil.which("agy")
        if p:
            return p
        for cand in (
            os.path.expanduser("~/.local/bin/agy"),
            "/usr/local/bin/agy",
            "/usr/bin/agy",
        ):
            if os.path.isfile(cand):
                return cand
        return None

    def _fmt_reset_delta(self, iso_str):
        if not iso_str:
            return "--"
        try:
            import datetime
            dt = datetime.datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
            now = datetime.datetime.now(datetime.timezone.utc)
            sec = int((dt - now).total_seconds())
            if sec <= 0:
                return "now"
            mins = sec // 60
            if mins < 60:
                return f"{max(1, mins)}m"
            hrs = mins // 60
            rem_m = mins % 60
            if hrs < 24:
                return f"{hrs}h{rem_m:02d}" if rem_m else f"{hrs}h"
            days = hrs // 24
            rem_h = hrs % 24
            return f"{days}d{rem_h}h" if rem_h else f"{days}d"
        except Exception:
            return "--"

    def _render_agy_quota_svg(self, g5, gw, c5, cw, err_txt=None, resets=None):
        resets = resets or {}
        def _col(pct):
            if pct is None:
                return "#64748B"
            if pct >= 50:
                return "#34D399"
            if pct >= 20:
                return "#FBBF24"
            return "#F87171"

        def _row(y, tag, tag_col, p5, pw, r5, rw):
            w5 = 0 if p5 is None else max(10, int(round(122.0 * max(0, min(100, p5)) / 100.0)))
            ww = 0 if pw is None else max(10, int(round(122.0 * max(0, min(100, pw)) / 100.0)))
            t5 = "--" if p5 is None else f"{int(p5)}%"
            tw = "--" if pw is None else f"{int(pw)}%"
            rst_txt = f"5h:{r5 or '--'}  7d:{rw or '--'}"
            return (
                f'<rect x="16" y="{y}" width="256" height="106" rx="22" fill="#121722"/>'
                f'<text x="28" y="{y + 29}" fill="{tag_col}" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700">{tag}</text>'
                f'<text x="262" y="{y + 28}" text-anchor="end" fill="#8B97B0" font-family="DejaVu Sans,sans-serif" font-size="13.5" font-weight="700">{rst_txt}</text>'
                f'<text x="30" y="{y + 62}" fill="#8B97B0" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700">5h</text>'
                f'<rect x="64" y="{y + 48}" width="122" height="14" rx="7" fill="#1E2638"/>'
                f'<rect x="64" y="{y + 48}" width="{w5}" height="14" rx="7" fill="{_col(p5)}"/>'
                f'<text x="262" y="{y + 62}" text-anchor="end" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700">{t5}</text>'
                f'<text x="30" y="{y + 92}" fill="#8B97B0" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700">7d</text>'
                f'<rect x="64" y="{y + 78}" width="122" height="14" rx="7" fill="#1E2638"/>'
                f'<rect x="64" y="{y + 78}" width="{ww}" height="14" rx="7" fill="{_col(pw)}"/>'
                f'<text x="262" y="{y + 92}" text-anchor="end" fill="#F8FAFC" font-family="DejaVu Sans,sans-serif" font-size="18" font-weight="700">{tw}</text>'
            )

        if err_txt:
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
                '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
                '<text x="144" y="110" text-anchor="middle" fill="#38BDF8" font-family="DejaVu Sans,sans-serif" font-size="24" font-weight="700">QUOTAS</text>'
                f'<text x="144" y="170" text-anchor="middle" fill="#94A3B8" font-family="DejaVu Sans,sans-serif" font-size="22">{err_txt}</text>'
                '</svg>'
            )
        else:
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
                '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
                '<text x="144" y="42" text-anchor="middle" fill="#E2E8F0" font-family="DejaVu Sans,sans-serif" font-size="22" font-weight="700" letter-spacing="2">QUOTAS</text>'
                + _row(56, "GEMINI", "#38BDF8", g5, gw, resets.get("g5"), resets.get("gw"))
                + _row(170, "CLAUDE", "#A78BFA", c5, cw, resets.get("c5"), resets.get("cw"))
                + '</svg>'
            )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _refresh_agy_quota(self):
        with self._agy_lock:
            if self._agy_fetching or not self._agy_contexts:
                return
            self._agy_fetching = True
        try:
            agy_bin = self._find_agy_bin()
            if not agy_bin:
                uri = self._render_agy_quota_svg(None, None, None, None, "agy not found")
            else:
                out = subprocess.check_output(
                    [agy_bin, "usage", "--json"],
                    stderr=subprocess.DEVNULL,
                    timeout=12,
                ).decode("utf-8", "ignore")
                data = json.loads(out)
                groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
                g5 = gw = c5 = cw = None
                resets = {}
                for grp in groups:
                    gname = (grp.get("name") or "").lower()
                    is_gem = ("gemini" in gname)
                    for b in (grp.get("buckets") or []):
                        win = (b.get("window") or "").lower()
                        frac = b.get("remaining_fraction")
                        if frac is None:
                            continue
                        pct = int(round(float(frac) * 100.0))
                        r_str = self._fmt_reset_delta(b.get("reset_time"))
                        if is_gem:
                            if win == "5h":
                                g5 = pct
                                resets["g5"] = r_str
                            elif win == "weekly":
                                gw = pct
                                resets["gw"] = r_str
                        else:
                            if win == "5h":
                                c5 = pct
                                resets["c5"] = r_str
                            elif win == "weekly":
                                cw = pct
                                resets["cw"] = r_str
                uri = self._render_agy_quota_svg(g5, gw, c5, cw, resets=resets)
            with self._agy_lock:
                self._agy_last_svg = uri
                ctxs = list(self._agy_contexts)
            for ctx in ctxs:
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass
        finally:
            with self._agy_lock:
                self._agy_fetching = False

    def _render_agysess_svg(self, active_cnt, total_cnt):
        col = "#34D399" if active_cnt > 0 else "#94A3B8"
        ring = "#10B981" if active_cnt > 0 else "#334155"
        pill_bg = "#0C2D22" if active_cnt > 0 else "#151B28"
        sub = "ACTIVE" if active_cnt > 0 else "IDLE"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="288" height="288" viewBox="0 0 288 288">'
            '<rect width="288" height="288" rx="36" fill="#0A0B0E"/>'
            '<text x="144" y="44" text-anchor="middle" fill="#E2E8F0" font-family="DejaVu Sans,sans-serif" font-size="22" font-weight="700" letter-spacing="2">SESSIONS</text>'
            f'<circle cx="144" cy="138" r="64" fill="#121722" stroke="{ring}" stroke-width="7"/>'
            f'<text x="144" y="162" text-anchor="middle" fill="{col}" font-family="DejaVu Sans,sans-serif" font-size="72" font-weight="700">{active_cnt}</text>'
            f'<rect x="52" y="220" width="184" height="44" rx="22" fill="{pill_bg}"/>'
            f'<text x="144" y="249" text-anchor="middle" fill="{col}" font-family="DejaVu Sans,sans-serif" font-size="21" font-weight="700">{sub} · {total_cnt}</text>'
            '</svg>'
        )
        return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

    def _refresh_agy_sessions_badge(self):
        with self._agy_lock:
            if self._agysess_fetching or not self._agysess_contexts:
                return
            self._agysess_fetching = True
        try:
            agy_bin = self._find_agy_bin()
            active_cnt = 0
            total_cnt = 0
            if agy_bin:
                out = subprocess.check_output(
                    [agy_bin, "conversations", "list"],
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                ).decode("utf-8", "ignore")
                for line in out.splitlines():
                    parts = line.split()
                    if len(parts) >= 6 and len(parts[0]) == 36 and "-" in parts[0]:
                        total_cnt += 1
                        if "active" in parts[4:6]:
                            active_cnt += 1
            uri = self._render_agysess_svg(active_cnt, total_cnt)
            with self._agy_lock:
                self._agysess_last_svg = uri
                ctxs = list(self._agysess_contexts)
            for ctx in ctxs:
                self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": uri, "target": 0}})
        except Exception:
            pass
        finally:
            with self._agy_lock:
                self._agysess_fetching = False

    def _agy_quota_loop(self):
        tick = 0
        while self.running:
            time.sleep(15.0)
            if not self.running:
                break
            tick += 1
            with self._agy_lock:
                has_q = bool(self._agy_contexts)
                has_s = bool(self._agysess_contexts)
            if has_s:
                self._refresh_agy_sessions_badge()
            if has_q and (tick % 4 == 0):
                self._refresh_agy_quota()

    def send_ws(self, obj):
        if self.ws and not self.ws.closed:
            self.ws.send_text(json.dumps(obj))

    def register_device(self, name=None, rows=None, columns=None):
        if name:
            self.device_name = name
        if rows:
            self.rows = max(1, min(8, int(rows)))
        if columns:
            self.columns = max(1, min(10, int(columns)))
        if self.registered:
            self.send_ws({"event": "deregisterDevice", "payload": self.device_id})
            time.sleep(0.15)
        self.send_ws({
            "event": "registerDevice",
            "payload": {
                "id": self.device_id,
                "name": self.device_name,
                "rows": self.rows,
                "columns": self.columns,
                "encoders": 0,
                "touchpoints": 0,
                "infobars": 0,
                "type": 0,
            },
        })
        self.registered = True
        time.sleep(0.15)
        self.send_ws({
            "event": "switchProfile",
            "device": self.device_id,
            "profile": "Default",
        })
        time.sleep(0.08)
        self.send_ws({"event": "rerenderImages", "payload": self.device_id})

    def _queue_bridge_event(self, msg):
        ev = msg.get("event")
        with self._ev_cond:
            if ev == "setImage":
                pos = msg.get("position")
                img = msg.get("image")
                if pos is None and img is None:
                    self._pending_images.clear()
                    self._pending_clear = True
                elif pos is not None:
                    self._pending_images[pos] = msg
            elif ev == "setBrightness":
                self._pending_brightness = msg
            self._ev_cond.notify()

    def _event_sender_loop(self):
        client = KeepAliveHTTP(SERVER_HOST, SERVER_PORT, timeout=5)
        try:
            while self.running:
                batch = []
                with self._ev_cond:
                    while self.running and not self._pending_clear and not self._pending_images and self._pending_brightness is None:
                        self._ev_cond.wait(timeout=1.0)
                    if not self.running:
                        break
                # Coalesce rapid scene-switch bursts into 1 atomic HTTP batch!
                if self._pending_clear or self._pending_images:
                    time.sleep(0.008)
                with self._ev_cond:
                    if self._pending_clear:
                        batch.append({"event": "setImage", "position": None, "image": None})
                        self._pending_clear = False
                    if self._pending_brightness is not None:
                        batch.append(self._pending_brightness)
                        self._pending_brightness = None
                    if self._pending_images:
                        batch.extend(self._pending_images.values())
                        self._pending_images.clear()
                if not batch:
                    continue
                payload = batch[0] if len(batch) == 1 else batch
                for attempt in range(2):
                    try:
                        client.request_json("POST", "/api/opendeck/event", payload)
                        break
                    except Exception:
                        if attempt == 0:
                            time.sleep(0.05)
        finally:
            client.close()

    def poll_ipad_server_loop(self):
        client = KeepAliveHTTP(SERVER_HOST, SERVER_PORT, timeout=20)
        try:
            while self.running:
                try:
                    res = client.request_json("GET", "/api/opendeck/poll?device=" + self.device_id)
                    if not res:
                        continue
                    desired = res.get("device")
                    if desired:
                        n_name = desired.get("name", self.device_name)
                        n_rows = int(desired.get("rows", self.rows))
                        n_cols = int(desired.get("columns", self.columns))
                        if (not self.registered) or n_name != self.device_name or n_rows != self.rows or n_cols != self.columns:
                            self.register_device(n_name, n_rows, n_cols)

                    for ev in res.get("events", []):
                        etype = ev.get("event")
                        if etype in ("keyDown", "keyUp"):
                            self.send_ws({
                                "event": etype,
                                "payload": {
                                    "device": self.device_id,
                                    "position": int(ev.get("position", 0)),
                                },
                            })
                        elif etype == "rerenderImages":
                            self.send_ws({"event": "rerenderImages", "payload": self.device_id})
                        elif etype == "switchProfile":
                            prof = ev.get("profile") or "Default"
                            self.send_ws({
                                "event": "switchProfile",
                                "device": self.device_id,
                                "profile": prof,
                            })
                        elif etype == "refreshObsProfile":
                            # Force obs-tools willAppear on all OBS keys once OBS WebSocket comes online
                            try:
                                if sys.platform == "win32":
                                    pf = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "opendeck", "profiles", "ip-ipad1.json")
                                else:
                                    pf = os.path.expanduser("~/.config/opendeck/profiles/ip-ipad1.json")
                                cur = json.load(open(pf, "r", encoding="utf-8")).get("selected_profile", "")
                                if cur.lower() == "obs":
                                    self.send_ws({"event": "switchProfile", "device": self.device_id, "profile": "Default"})
                                    time.sleep(0.15)
                                    self.send_ws({"event": "switchProfile", "device": self.device_id, "profile": cur})
                            except Exception:
                                self.send_ws({"event": "rerenderImages", "payload": self.device_id})
                        elif etype == "resize":
                            self.register_device(
                                ev.get("name", self.device_name),
                                ev.get("rows", self.rows),
                                ev.get("columns", self.columns),
                            )
                except Exception:
                    client.close()
                    time.sleep(1.0)
        finally:
            client.close()

    def run(self):
        self.ws = SimpleWSClient("127.0.0.1", self.port)
        self.ws.connect()
        self.send_ws({"event": self.register_event, "uuid": self.plugin_uuid})

        # Try fetching initial config from ipad_streamdeck.py, fallback to defaults
        try:
            st = http_get_json("/api/opendeck/status", timeout=2)
            dev = st.get("device", {})
            self.register_device(dev.get("name", self.device_name), dev.get("rows", 3), dev.get("columns", 5))
        except Exception:
            self.register_device()

        # Notify server we're connected
        try:
            http_post_json("/api/opendeck/event", {
                "event": "bridgeConnected",
                "device": self.device_id,
                "rows": self.rows,
                "columns": self.columns,
                "name": self.device_name,
            }, timeout=2)
        except Exception:
            pass

        threading.Thread(target=self.poll_ipad_server_loop, daemon=True).start()
        threading.Thread(target=self._event_sender_loop, daemon=True).start()
        threading.Thread(target=self._agy_quota_loop, daemon=True).start()
        threading.Thread(target=self._home_widgets_loop, daemon=True).start()

        try:
            while self.running:
                raw = self.ws.recv_text()
                if raw is None:
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                ev = msg.get("event")
                if ev in ("setImage", "setBrightness"):
                    self._queue_bridge_event(msg)
                elif ev == "willAppear":
                    act_a = msg.get("action")
                    ctx = msg.get("context")
                    if act_a == "com.ipad.streamdeck.agyquota" and ctx:
                        with self._agy_lock:
                            self._agy_contexts.add(ctx)
                            cached_svg = self._agy_last_svg
                        if cached_svg:
                            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": cached_svg, "target": 0}})
                        threading.Thread(target=self._refresh_agy_quota, daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.agysessions" and ctx:
                        with self._agy_lock:
                            self._agysess_contexts.add(ctx)
                            cached_svg = self._agysess_last_svg
                        if cached_svg:
                            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": cached_svg, "target": 0}})
                        threading.Thread(target=self._refresh_agy_sessions_badge, daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.keepawake" and ctx:
                        with self._agy_lock:
                            self._keepawake_contexts.add(ctx)
                            cached_svg = self._keepawake_last_svg
                        if cached_svg:
                            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": cached_svg, "target": 0}})
                        threading.Thread(target=self._sync_keepawake_badge, args=(False,), daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.sunshine" and ctx:
                        with self._agy_lock:
                            self._sunshine_contexts.add(ctx)
                            cached_svg = self._sunshine_last_svg
                        if cached_svg:
                            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": cached_svg, "target": 0}})
                        threading.Thread(target=self._sync_sunshine_badge, args=(False,), daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.widget_clock" and ctx:
                        with self._agy_lock:
                            self._wclock_contexts.add(ctx)
                        threading.Thread(target=self._refresh_widget_clock, args=(True,), daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.widget_weather" and ctx:
                        with self._agy_lock:
                            self._wweather_contexts.add(ctx)
                            cached_svg = self._wweather_last_svg
                        if cached_svg:
                            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": cached_svg, "target": 0}})
                        threading.Thread(target=self._refresh_widget_weather, args=(False,), daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.widget_perf" and ctx:
                        with self._agy_lock:
                            self._wperf_contexts.add(ctx)
                            cached_svg = self._wperf_last_svg
                        if cached_svg:
                            self.send_ws({"event": "setImage", "context": ctx, "payload": {"image": cached_svg, "target": 0}})
                        threading.Thread(target=self._refresh_widget_perf, args=(True,), daemon=True).start()
                    elif act_a == "com.ipad.streamdeck.smarthome_toggle" and ctx:
                        st = ((msg.get("payload") or {}).get("settings") or {})
                        with self._agy_lock:
                            self._sh_contexts[ctx] = st
                        threading.Thread(target=self._fire_smarthome_toggle, args=(ctx, st, False, True), daemon=True).start()
                elif ev == "didReceiveSettings":
                    if msg.get("action") == "com.ipad.streamdeck.smarthome_toggle" and msg.get("context"):
                        st = ((msg.get("payload") or {}).get("settings") or {})
                        with self._agy_lock:
                            self._sh_contexts[msg.get("context")] = st
                        threading.Thread(target=self._fire_smarthome_toggle, args=(msg.get("context"), st, False, True), daemon=True).start()
                elif ev == "willDisappear":
                    act_d = msg.get("action")
                    ctx = msg.get("context")
                    if act_d == "com.ipad.streamdeck.agyquota" and ctx:
                        with self._agy_lock:
                            self._agy_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.agysessions" and ctx:
                        with self._agy_lock:
                            self._agysess_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.keepawake" and ctx:
                        with self._agy_lock:
                            self._keepawake_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.sunshine" and ctx:
                        with self._agy_lock:
                            self._sunshine_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.widget_clock" and ctx:
                        with self._agy_lock:
                            self._wclock_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.widget_weather" and ctx:
                        with self._agy_lock:
                            self._wweather_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.widget_perf" and ctx:
                        with self._agy_lock:
                            self._wperf_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.smarthome_toggle" and ctx:
                        with self._agy_lock:
                            self._sh_contexts.pop(ctx, None)
                elif ev == "keyDown":
                    act = msg.get("action", "")
                    if act == "com.ipad.streamdeck.widget_clock":
                        with self._agy_lock:
                            self._wclock_show_sec = not self._wclock_show_sec
                        threading.Thread(target=self._refresh_widget_clock, args=(True,), daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.widget_weather":
                        threading.Thread(target=self._refresh_widget_weather, args=(True,), daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.widget_perf":
                        with self._agy_lock:
                            self._wperf_mode = 1 - self._wperf_mode
                        threading.Thread(target=self._refresh_widget_perf, args=(True,), daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.keepawake":
                        ctx = msg.get("context")
                        if ctx:
                            with self._agy_lock:
                                self._keepawake_contexts.add(ctx)
                        threading.Thread(target=self._sync_keepawake_badge, args=(True,), daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.sunshine":
                        ctx = msg.get("context")
                        if ctx:
                            with self._agy_lock:
                                self._sunshine_contexts.add(ctx)
                        threading.Thread(target=self._sync_sunshine_badge, args=(True,), daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.agyquota":
                        ctx = msg.get("context")
                        if ctx:
                            with self._agy_lock:
                                self._agy_contexts.add(ctx)
                        threading.Thread(target=self._refresh_agy_quota, daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.screenpreview":
                        st = ((msg.get("payload") or {}).get("settings") or {})
                        scr = st.get("screen") or "DP-1"
                        def _open_scr(s=scr):
                            try:
                                http_post_json("/api/ipad/open_screen_preview", {"screen": s}, timeout=2)
                            except Exception:
                                pass
                        threading.Thread(target=_open_scr, daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.smarthome_toggle":
                        ctx = msg.get("context")
                        st = ((msg.get("payload") or {}).get("settings") or {})
                        threading.Thread(target=self._fire_smarthome_toggle, args=(ctx, st, True), daemon=True).start()
                        continue
                    if act == "com.ipad.streamdeck.screenshot":
                        st = ((msg.get("payload") or {}).get("settings") or {})
                        mode = st.get("mode") or "region"
                        def _do_ss(m=mode):
                            try:
                                http_post_json("/api/system/screenshot", {"mode": m}, timeout=2)
                            except Exception:
                                pass
                        threading.Thread(target=_do_ss, daemon=True).start()
                        continue
                    ep = {
                        "com.ipad.streamdeck.terminal": "/api/ipad/open_terminal",
                        "com.ipad.streamdeck.clipboard": "/api/ipad/open_clipboard",
                        "com.ipad.streamdeck.agysessions": "/api/ipad/open_agy_sessions",
                        "com.ipad.streamdeck.ciderqueue": "/api/cider/queue_open",
                        "com.ipad.streamdeck.power": "/api/system/shutdown_prompt",
                        "com.ipad.streamdeck.lock": "/api/system/lock",
                        "com.ipad.streamdeck.screens_off": "/api/system/screens_off",
                    }.get(act)
                    if ep:
                        def _fire(path=ep):
                            try:
                                http_post_json(path, {}, timeout=2)
                            except Exception:
                                pass
                        threading.Thread(target=_fire, daemon=True).start()
        finally:
            self.running = False
            with self._ev_cond:
                self._ev_cond.notify_all()
            try:
                http_post_json("/api/opendeck/event", {"event": "bridgeDisconnected", "device": self.device_id}, timeout=1)
            except Exception:
                pass
            self.ws.close()


def main():
    args = parse_args(sys.argv)
    port = args.get("port")
    uuid = args.get("pluginUUID", "com.ipad.streamdeck")
    reg_ev = args.get("registerEvent", "registerPlugin")
    if not port:
        print("Usage: bridge.py -port <PORT> -pluginUUID <UUID> -registerEvent registerPlugin -info <JSON>", file=sys.stderr)
        sys.exit(1)
    bridge = OpenDeckBridge(port, uuid, reg_ev)
    bridge.run()


if __name__ == "__main__":
    main()
