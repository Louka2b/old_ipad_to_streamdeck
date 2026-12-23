#!/usr/bin/env python3
"""
Wake or sleep the USB-connected jailbroken iPad 1 over usbmuxd + passwordless SSH.
Usage:
  python3 ipad_power.py wake   -> wakes screen, unlocks, launches iPadStreamDeck
  python3 ipad_power.py sleep  -> locks screen & puts iPad to sleep
"""

import os
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import usb_bridge

KEY_PATH = os.path.expanduser("~/.ssh/id_ipad_deck")
SSH_OPTS = [
    "-i", KEY_PATH,
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "KexAlgorithms=+diffie-hellman-group14-sha1,diffie-hellman-group1-sha1",
    "-o", "HostKeyAlgorithms=+ssh-rsa",
    "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
    "-o", "MACs=+hmac-sha2-256,hmac-sha1",
]


def _pipe(a, b):
    try:
        while True:
            d = a.recv(16384)
            if not d:
                break
            b.sendall(d)
    except Exception:
        pass
    finally:
        try:
            a.close()
        except Exception:
            pass
        try:
            b.close()
        except Exception:
            pass


def _ssh_wifi(action):
    wifi_ip = usb_bridge.get_ipad_wifi_ip()
    if not wifi_ip:
        return None
    try:
        s = socket.create_connection((wifi_ip, 22), timeout=1.5)
        s.close()
    except Exception:
        return None
    env = os.environ.copy()
    env["OPENSSL_ENABLE_SHA1_SIGNATURES"] = "1"
    cmd = ["ssh", "-p", "22"] + SSH_OPTS + [f"root@{wifi_ip}", f"/usr/bin/deckpower {action}"]
    try:
        r = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
        return r.returncode
    except Exception:
        return None


def send_power_cmd(action):
    # Quick check for USB iPad first; fallback immediately to Wi-Fi!
    did = None
    try:
        devs = usb_bridge.usbmux_list_devices()
        if devs:
            did = devs[0].get("DeviceID") or devs[0]["Properties"]["DeviceID"]
    except Exception:
        pass

    if did is None:
        rc = _ssh_wifi(action)
        if rc is not None:
            return rc
        # If neither USB nor Wi-Fi ready yet on boot, retry briefly
        max_wait = 10 if action == "wake" else 2
        for _ in range(max_wait):
            time.sleep(1.0)
            try:
                devs = usb_bridge.usbmux_list_devices()
                if devs:
                    did = devs[0].get("DeviceID") or devs[0]["Properties"]["DeviceID"]
                    break
            except Exception:
                pass
            rc = _ssh_wifi(action)
            if rc is not None:
                return rc

    if did is None:
        print("[ipad_power] Aucun iPad USB ou Wi-Fi detecte.", file=sys.stderr)
        return 1

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    local_port = srv.getsockname()[1]
    srv.listen(4)

    stop_flag = [False]

    def accept_loop():
        while not stop_flag[0]:
            try:
                srv.settimeout(0.5)
                c, _ = srv.accept()
                u = usb_bridge.usbmux_connect(did, 22)
                threading.Thread(target=_pipe, args=(c, u), daemon=True).start()
                threading.Thread(target=_pipe, args=(u, c), daemon=True).start()
            except socket.timeout:
                continue
            except Exception:
                break

    t = threading.Thread(target=accept_loop, daemon=True)
    t.start()

    env = os.environ.copy()
    env["OPENSSL_ENABLE_SHA1_SIGNATURES"] = "1"
    cmd = ["ssh", "-p", str(local_port)] + SSH_OPTS + ["root@127.0.0.1", f"/usr/bin/deckpower {action}"]
    rc = 255
    try:
        r = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        rc = r.returncode
        if rc != 0:
            err = r.stderr.decode("utf-8", "replace").strip()
            if err:
                print(f"[ipad_power] USB SSH rc={rc}: {err}", file=sys.stderr)
    except Exception as e:
        print(f"[ipad_power] USB SSH exception: {e}", file=sys.stderr)
    finally:
        stop_flag[0] = True
        try:
            srv.close()
        except Exception:
            pass

    if rc != 0:
        wrc = _ssh_wifi(action)
        if wrc is not None:
            return wrc
    return rc


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("wake", "sleep"):
        print("Usage: ipad_power.py <wake|sleep>", file=sys.stderr)
        sys.exit(1)
    sys.exit(send_power_cmd(sys.argv[1]))


if __name__ == "__main__":
    main()
