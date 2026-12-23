import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

root_dir, ipa_path, dylib_path, plist_path, deckpower_path, key_path, wifi_ip_file, do_tweak = sys.argv[1:9]
sys.path.insert(0, root_dir)
import usb_bridge

env = os.environ.copy()
env["OPENSSL_ENABLE_SHA1_SIGNATURES"] = "1"

legacy_opts = [
    "-o", "ConnectTimeout=6",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "KexAlgorithms=+diffie-hellman-group14-sha1,diffie-hellman-group1-sha1",
    "-o", "HostKeyAlgorithms=+ssh-rsa",
    "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
    "-o", "MACs=+hmac-sha2-256,hmac-sha1",
]

# Detect USB iPad first; otherwise ask for Wi-Fi IP
devs = []
try:
    devs = usb_bridge.usbmux_list_devices()
except Exception:
    pass

host = None
port = 22
srv = None
stop_flag = [False]

if devs:
    did = devs[0].get("DeviceID") or devs[0]["Properties"]["DeviceID"]
    print(f"  -> iPad detecte en USB (DeviceID={did}) ! Tunnel SSH usbmuxd...")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(4)
    host = "127.0.0.1"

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
            for s in (a, b):
                try:
                    s.close()
                except Exception:
                    pass

    def _accept():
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

    threading.Thread(target=_accept, daemon=True).start()
else:
    default_ip = ""
    if os.path.isfile(wifi_ip_file):
        default_ip = open(wifi_ip_file, "r", encoding="utf-8").read().strip()
    if sys.platform == "win32":
        try:
            socket.create_connection(("127.0.0.1", 27015), timeout=1).close()
            print("  -> Service Apple OK mais aucun iPad en USB : debranche/rebranche, deverrouille l'iPad et appuie sur 'Se fier' si demande.")
        except Exception:
            print("  -> Service 'Apple Mobile Device' injoignable : installe iTunes (bureau) ou Apple Devices pour l'USB.")
    print("  -> Aucun iPad USB detecte. Recherche d'iPad compatibles sur le Wi-Fi (SSH port 22)...")
    found = []
    try:
        from concurrent.futures import ThreadPoolExecutor
        s0 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s0.connect(("8.8.8.8", 80)); me = s0.getsockname()[0]; s0.close()
        base = ".".join(me.split(".")[:3])
        def probe(i):
            ip = f"{base}.{i}"
            if ip == me:
                return None
            try:
                c = socket.create_connection((ip, 22), timeout=0.6)
                c.settimeout(1.0)
                banner = c.recv(100).decode(errors="ignore").strip()
                c.close()
                return (ip, banner)
            except Exception:
                return None
        with ThreadPoolExecutor(64) as ex:
            found = [r for r in ex.map(probe, range(1, 255)) if r]
    except Exception:
        pass
    # iPad 1 jailbreake = vieux OpenSSH (banner OpenSSH_4/5)
    likely = [f for f in found if "OpenSSH_4" in f[1] or "OpenSSH_5" in f[1]] or found
    if likely:
        print("  -> Appareils SSH trouves (iPad probables) :")
        for n, (ip, b) in enumerate(likely, 1):
            print(f"     [{n}] {ip}  {b}")
        ch = input("  Numero a utiliser, ou tape une IP a la main : ").strip()
        if ch.isdigit() and 1 <= int(ch) <= len(likely):
            host = likely[int(ch) - 1][0]
        else:
            host = ch or default_ip
    else:
        host = input(f"  -> Aucun iPad trouve. IP Wi-Fi de l'iPad [{default_ip or 'ex: 192.168.1.77'}]: ").strip() or default_ip
    if not host:
        print("[ERREUR] Adresse IP requise.")
        sys.exit(1)

# Check if passwordless key already works; if not, install public key once (will ask root password)
key_opts = ["-i", key_path, "-o", "BatchMode=yes"] + legacy_opts
test = subprocess.run(["ssh", "-p", str(port)] + key_opts + [f"root@{host}", "echo ok"],
                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if test.returncode != 0:
    print("  -> Installation de la cle SSH sur l'iPad (mot de passe root iPad requis, par defaut 'alpine') :")
    pub = open(key_path + ".pub", "r", encoding="utf-8").read().strip()
    subprocess.run(
        ["ssh", "-p", str(port)] + legacy_opts + [
            f"root@{host}",
            f"mkdir -p /var/root/.ssh && chmod 700 /var/root/.ssh && grep -qxF '{pub}' /var/root/.ssh/authorized_keys 2>/dev/null || echo '{pub}' >> /var/root/.ssh/authorized_keys && chmod 600 /var/root/.ssh/authorized_keys"
        ],
        env=env, check=True
    )

ssh_cmd = ["ssh", "-p", str(port)] + key_opts + [f"root@{host}"]
scp_cmd = ["scp", "-O", "-P", str(port)] + key_opts

# Extract Payload/iPadStreamDeck.app from the .ipa
tmp = tempfile.mkdtemp(prefix="ipad_ipa_")
try:
    with zipfile.ZipFile(ipa_path, "r") as zf:
        zf.extractall(tmp)
    app_src = os.path.join(tmp, "Payload", "iPadStreamDeck.app")
    if not os.path.isdir(app_src):
        raise RuntimeError("Payload/iPadStreamDeck.app introuvable dans l'IPA")

    print("  -> Copie de iPadStreamDeck.app dans /Applications/ sur l'iPad...")
    # Remove old binary inode first (prevents XNU iOS 5.1.1 CS_BLOB Killed: 9!)
    subprocess.run(ssh_cmd + [
        "killall iPadStreamDeck 2>/dev/null; sleep 0.3; rm -rf /Applications/iPadStreamDeck.app"
    ], env=env, check=True)
    subprocess.run(scp_cmd + ["-r", app_src, f"root@{host}:/Applications/iPadStreamDeck.app"], env=env, check=True)
    subprocess.run(ssh_cmd + [
        "chown -R root:wheel /Applications/iPadStreamDeck.app && chmod 755 /Applications/iPadStreamDeck.app/iPadStreamDeck && su mobile -c uicache >/dev/null 2>&1 || true"
    ], env=env, check=True)
    print("  -> App iPadStreamDeck installee avec succes !")

    # Optional: Install MobileSubstrate power tweak + deckpower CLI
    if do_tweak.lower() in ("o", "y") and os.path.isfile(dylib_path) and os.path.isfile(deckpower_path):
        print("  -> Installation du tweak de veille/reveil auto (iPadDeckPower.dylib + deckpower)...")
        subprocess.run(ssh_cmd + [
            "mkdir -p /Library/MobileSubstrate/DynamicLibraries && rm -f /Library/MobileSubstrate/DynamicLibraries/iPadDeckPower.dylib /usr/bin/deckpower"
        ], env=env, check=True)
        subprocess.run(scp_cmd + [dylib_path, f"root@{host}:/Library/MobileSubstrate/DynamicLibraries/iPadDeckPower.dylib"], env=env, check=True)
        subprocess.run(scp_cmd + [plist_path, f"root@{host}:/Library/MobileSubstrate/DynamicLibraries/iPadDeckPower.plist"], env=env, check=True)
        subprocess.run(scp_cmd + [deckpower_path, f"root@{host}:/usr/bin/deckpower"], env=env, check=True)
        subprocess.run(ssh_cmd + [
            "chown root:wheel /Library/MobileSubstrate/DynamicLibraries/iPadDeckPower.* /usr/bin/deckpower && chmod 755 /Library/MobileSubstrate/DynamicLibraries/iPadDeckPower.dylib /usr/bin/deckpower && chmod 644 /Library/MobileSubstrate/DynamicLibraries/iPadDeckPower.plist"
        ], env=env, check=True)

    # Auto-detect and save iPad Wi-Fi IP for hybrid USB + Wi-Fi mode
    try:
        ip_out = subprocess.check_output(ssh_cmd + ["ipconfig getifaddr en0 2>/dev/null || true"], env=env).decode().strip()
        if ip_out and "." in ip_out:
            with open(wifi_ip_file, "w", encoding="utf-8") as wf:
                wf.write(ip_out + "\n")
            print(f"  -> IP Wi-Fi de l'iPad enregistree ({ip_out}) dans {wifi_ip_file}")
    except Exception:
        pass

    if do_tweak.lower() in ("o", "y") and os.path.isfile(dylib_path):
        print("  -> Respring SpringBoard pour activer l'icone et le tweak...")
        subprocess.run(ssh_cmd + ["killall -9 SpringBoard"], env=env, check=False)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    stop_flag[0] = True
    if srv:
        srv.close()
