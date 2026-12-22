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
import json
import os
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.request

SERVER_URL = os.environ.get("IPAD_DECK_SERVER", "http://127.0.0.1:8765").rstrip("/")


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


def http_post_json(path, payload, timeout=5):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        SERVER_URL + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_get_json(path, timeout=25):
    req = urllib.request.Request(SERVER_URL + path, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
        self.send_ws({"event": "rerenderImages", "payload": self.device_id})

    def poll_ipad_server_loop(self):
        while self.running:
            try:
                res = http_get_json("/api/opendeck/poll?device=" + self.device_id, timeout=20)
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
                    elif etype == "resize":
                        self.register_device(
                            ev.get("name", self.device_name),
                            ev.get("rows", self.rows),
                            ev.get("columns", self.columns),
                        )
            except Exception:
                time.sleep(1.5)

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

        t = threading.Thread(target=self.poll_ipad_server_loop, daemon=True)
        t.start()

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
                    for attempt in range(2):
                        try:
                            http_post_json("/api/opendeck/event", msg, timeout=4)
                            break
                        except Exception:
                            if attempt == 0:
                                time.sleep(0.08)
        finally:
            self.running = False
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
