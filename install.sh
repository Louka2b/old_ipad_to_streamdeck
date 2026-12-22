#!/usr/bin/env bash
# ==============================================================================
#  iPad 1 (iOS 5.1.1) -> Native 60 FPS Stream Deck + OpenDeck Installer (Linux)
#  - Installs OpenDeck virtual device plugin
#  - Deploys dist/iPadStreamDeck.ipa directly onto a jailbroken iPad (USB or Wi-Fi)
#  - Optionally installs auto wake/sleep tweak (iPadDeckPower.dylib + deckpower)
#  - Configures systemd user services (auto-start + auto wake/sleep)
# ==============================================================================
set -e

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
IPA_PATH="$ROOT_DIR/dist/iPadStreamDeck.ipa"
DYLIB_PATH="$ROOT_DIR/dist/iPadDeckPower.dylib"
PLIST_PATH="$ROOT_DIR/ios_app/iPadDeckPower.plist"
DECKPOWER_PATH="$ROOT_DIR/dist/deckpower"
KEY_PATH="$HOME/.ssh/id_ipad_deck"
CONF_DIR="$HOME/.config/ipad-streamdeck"
WIFI_IP_FILE="$CONF_DIR/wifi_ip"

echo "=============================================================="
echo "  iPad StreamDeck Native (iOS 5.1.1) — Installation complete"
echo "=============================================================="

if [ ! -f "$IPA_PATH" ]; then
    echo "[ERREUR] Fichier introuvable : $IPA_PATH"
    exit 1
fi

mkdir -p "$CONF_DIR"

# 1. Install OpenDeck virtual device plugin
echo ""
echo "[1/4] Installation du plugin OpenDeck (com.ipad.streamdeck.sdPlugin)..."
bash "$ROOT_DIR/install_opendeck_plugin.sh"

# 2. Generate dedicated SSH key for passwordless iPad access (if missing)
if [ ! -f "$KEY_PATH" ]; then
    echo ""
    echo "[2/4] Creation de la cle SSH dediee ($KEY_PATH)..."
    mkdir -p "$HOME/.ssh"
    chmod 700 "$HOME/.ssh"
    ssh-keygen -t rsa -b 2048 -N "" -f "$KEY_PATH" -C "ipad-streamdeck" >/dev/null
fi

# 3. Deploy IPA + optional power tweak directly to the jailbroken iPad (USB or Wi-Fi)
echo ""
echo "[3/4] Deploiement direct de l'IPA sur l'iPad (OpenSSH requis sur l'iPad)..."
echo "      Astuce : branche l'iPad en USB OU assure-toi qu'il est sur le meme Wi-Fi."

read -r -p "Installer l'app sur l'iPad maintenant ? [O/n] " DO_IPAD
DO_IPAD="${DO_IPAD:-O}"

if [[ "$DO_IPAD" =~ ^[OoYy]$ ]]; then
    read -r -p "Installer aussi le tweak de veille/reveil auto (MobileSubstrate) ? [O/n] " DO_TWEAK
    DO_TWEAK="${DO_TWEAK:-O}"

    python3 - "$ROOT_DIR" "$IPA_PATH" "$DYLIB_PATH" "$PLIST_PATH" "$DECKPOWER_PATH" "$KEY_PATH" "$WIFI_IP_FILE" "$DO_TWEAK" <<'PYEOF'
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
    prompt = f"  -> Aucun iPad USB detecte. IP Wi-Fi de l'iPad [{default_ip or 'ex: 192.168.1.77'}]: "
    host = input(prompt).strip() or default_ip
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
PYEOF
fi

# 4. Install and enable systemd user services
echo ""
echo "[4/4] Configuration des services systemd utilisateur (demarrage auto)..."
SYS_DIR="$HOME/.config/systemd/user"
mkdir -p "$SYS_DIR"

cat <<EOF > "$SYS_DIR/ipad-streamdeck.service"
[Unit]
Description=iPad Stream Deck Native Bridge (USB + Wi-Fi + OpenDeck)
After=network.target graphical-session.target

[Service]
Type=simple
WorkingDirectory=$ROOT_DIR
ExecStart=/usr/bin/python3 $ROOT_DIR/ipad_streamdeck.py
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
EOF

cat <<EOF > "$SYS_DIR/ipad-power-sync.service"
[Unit]
Description=Auto Wake/Sleep iPad StreamDeck with PC session
After=ipad-streamdeck.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=-/usr/bin/python3 $ROOT_DIR/ipad_power.py wake
ExecStop=-/usr/bin/python3 $ROOT_DIR/ipad_power.py sleep

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now ipad-streamdeck.service
systemctl --user enable ipad-power-sync.service

echo ""
echo "=============================================================="
echo "  INSTALLATION TERMINEE !"
echo "  - Service actif  : systemctl --user status ipad-streamdeck"
echo "  - Studio Web PC  : http://127.0.0.1:8765/studio"
echo "  - Redemarre OpenDeck si besoin pour voir l'iPad apparaitre."
echo "=============================================================="
