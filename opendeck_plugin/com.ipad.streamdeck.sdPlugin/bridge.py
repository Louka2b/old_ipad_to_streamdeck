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

    def _render_agy_quota_svg(self, g5, gw, c5, cw, err_txt=None):
        def _col(pct):
            if pct is None:
                return "#64748B"
            if pct >= 50:
                return "#34D399"
            if pct >= 20:
                return "#FBBF24"
            return "#F87171"

        def _bar(y, lbl, pct):
            fill_w = 0 if pct is None else max(4, int(round(68.0 * max(0, min(100, pct)) / 100.0)))
            ptxt = "--" if pct is None else f"{int(pct)}%"
            c = _col(pct)
            return (
                f'<text x="12" y="{y + 9}" fill="#7C8BA1" font-family="sans-serif" font-size="10" font-weight="700">{lbl}</text>'
                f'<rect x="31" y="{y + 1}" width="68" height="8" rx="4" fill="#182030"/>'
                f'<rect x="31" y="{y + 1}" width="{fill_w}" height="8" rx="4" fill="{c}"/>'
                f'<text x="133" y="{y + 9}" text-anchor="end" fill="#F8FAFC" font-family="sans-serif" font-size="10.5" font-weight="800">{ptxt}</text>'
            )

        if err_txt:
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" viewBox="0 0 144 144">'
                '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
                '<stop offset="0%" stop-color="#111623"/><stop offset="100%" stop-color="#090B10"/></linearGradient></defs>'
                '<rect width="144" height="144" rx="20" fill="url(#bg)"/>'
                '<rect x="1.5" y="1.5" width="141" height="141" rx="19" fill="none" stroke="#1E293B" stroke-width="1.5"/>'
                '<text x="72" y="46" text-anchor="middle" fill="#38BDF8" font-family="sans-serif" font-size="11" font-weight="800">ANTIGRAVITY</text>'
                f'<text x="72" y="86" text-anchor="middle" fill="#94A3B8" font-family="sans-serif" font-size="12" font-weight="600">{err_txt}</text>'
                '</svg>'
            )
        else:
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" viewBox="0 0 144 144">'
                '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
                '<stop offset="0%" stop-color="#121827"/><stop offset="100%" stop-color="#080A0F"/></linearGradient></defs>'
                '<rect width="144" height="144" rx="20" fill="url(#bg)"/>'
                '<rect x="1.5" y="1.5" width="141" height="141" rx="19" fill="none" stroke="#1E293B" stroke-width="1.5"/>'
                '<path d="M22 12 L24 17 L29 19 L24 21 L22 26 L20 21 L15 19 L20 17 Z" fill="#38BDF8"/>'
                '<text x="35" y="23" fill="#E2E8F0" font-family="sans-serif" font-size="10.5" font-weight="800" letter-spacing="0.8">QUOTAS</text>'
                '<rect x="8" y="31" width="128" height="48" rx="10" fill="#0D121D" stroke="#1A2233" stroke-width="1"/>'
                '<text x="14" y="44" fill="#38BDF8" font-family="sans-serif" font-size="9.5" font-weight="800" letter-spacing="0.6">GEMINI</text>'
                + _bar(48, "5h", g5)
                + _bar(64, "7d", gw)
                + '<rect x="8" y="85" width="128" height="48" rx="10" fill="#0D121D" stroke="#1A2233" stroke-width="1"/>'
                '<text x="14" y="98" fill="#A78BFA" font-family="sans-serif" font-size="9.5" font-weight="800" letter-spacing="0.6">CLAUDE / GPT</text>'
                + _bar(102, "5h", c5)
                + _bar(118, "7d", cw)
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
                for grp in groups:
                    gname = (grp.get("name") or "").lower()
                    is_gem = ("gemini" in gname)
                    for b in (grp.get("buckets") or []):
                        win = (b.get("window") or "").lower()
                        frac = b.get("remaining_fraction")
                        if frac is None:
                            continue
                        pct = int(round(float(frac) * 100.0))
                        if is_gem:
                            if win == "5h":
                                g5 = pct
                            elif win == "weekly":
                                gw = pct
                        else:
                            if win == "5h":
                                c5 = pct
                            elif win == "weekly":
                                cw = pct
                uri = self._render_agy_quota_svg(g5, gw, c5, cw)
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
        col = "#34D399" if active_cnt > 0 else "#64748B"
        ring = "#10B981" if active_cnt > 0 else "#334155"
        pill_bg = "#0C2D22" if active_cnt > 0 else "#151B28"
        sub = f"{active_cnt} ACTIVE" if active_cnt > 0 else "IDLE"
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" viewBox="0 0 144 144">'
            '<defs><linearGradient id="sbg" x1="0" y1="0" x2="1" y2="1">'
            '<stop offset="0%" stop-color="#121827"/><stop offset="100%" stop-color="#080A0F"/></linearGradient></defs>'
            '<rect width="144" height="144" rx="20" fill="url(#sbg)"/>'
            '<rect x="1.5" y="1.5" width="141" height="141" rx="19" fill="none" stroke="#1E293B" stroke-width="1.5"/>'
            '<path d="M22 14 L24 19 L29 21 L24 23 L22 28 L20 23 L15 21 L20 19 Z" fill="#38BDF8"/>'
            '<text x="34" y="25" fill="#E2E8F0" font-family="sans-serif" font-size="10.5" font-weight="800" letter-spacing="0.8">SESSIONS</text>'
            f'<circle cx="72" cy="70" r="30" fill="#0D121D" stroke="{ring}" stroke-width="3"/>'
            f'<text x="72" y="81" text-anchor="middle" fill="{col}" font-family="sans-serif" font-size="34" font-weight="800">{active_cnt}</text>'
            f'<rect x="26" y="109" width="92" height="22" rx="11" fill="{pill_bg}" stroke="{ring}" stroke-width="1"/>'
            f'<text x="72" y="124" text-anchor="middle" fill="{col}" font-family="sans-serif" font-size="10.5" font-weight="800">{sub} · {total_cnt}</text>'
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
                elif ev == "willDisappear":
                    act_d = msg.get("action")
                    ctx = msg.get("context")
                    if act_d == "com.ipad.streamdeck.agyquota" and ctx:
                        with self._agy_lock:
                            self._agy_contexts.discard(ctx)
                    elif act_d == "com.ipad.streamdeck.agysessions" and ctx:
                        with self._agy_lock:
                            self._agysess_contexts.discard(ctx)
                elif ev == "keyDown":
                    act = msg.get("action", "")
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
