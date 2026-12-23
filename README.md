# Old iPad (iPad 1 — iOS 5.1.1) → Native 60 FPS Stream Deck + OpenDeck

Transforme un vieil **iPad 1 jailbreaké (iOS 5.1.1, ARMv7)** en véritable **Stream Deck natif 60 FPS** sous **Linux** et **Windows 10/11**, compatible **OpenDeck**, fonctionnant en **USB 2.0 (`usbmuxd`)** et en **Wi-Fi**.

## Fonctionnalités
- **App native iOS 5.1.1 (Objective-C / UIKit / CoreGraphics)** optimisée pour l'Apple A4 (60 FPS, décodage d'images thread-safe hors main thread).
- **Mode hybride USB 2.0 + Wi-Fi** : fonctionne branché au PC en USB (<1 ms) **ou** en Wi-Fi (branché sur un chargeur secteur 10W).
- **Plugin natif OpenDeck** (`com.ipad.streamdeck.sdPlugin`) : l'iPad apparaît comme un vrai Stream Deck 5×3 dans OpenDeck (Linux & Windows).
- **Onglet Monitoring** : 8 tuiles temps réel avec graphiques Sparkline (CPU %/Temp/GHz, RAM %/Go, SSD NVMe %/Mo/s/Temp, Réseau Down/Up, GPU %/Temp/Watts/GHz, VRAM, Encodage/Décodage).
- **Onglet Mixeur Audio** : volume par application (PipeWire sur Linux / WASAPI `pycaw` sur Windows) avec icônes + volume/mute par participant d'un salon vocal Discord avec photo de profil.
- **Terminal PC interactif (`>_`)** : vrai émulateur VT100 `38×140` 60 FPS avec couleurs 256/TrueColor et Nerd Fonts (`bash`/`fish` sur Linux, `PowerShell`/`CMD` ConPTY sur Windows).
- **Sortie Audio PC sur l'iPad 1** : sélectionne `iPad 1 (Haut-parleur)` dans Contrôle pour streamer le son du PC en direct sur les haut-parleurs de l'iPad (PipeWire sur Linux / WASAPI Loopback sur Windows).
- **Barre inférieure** : bouton **Horloge OLED** (avec pochette et contrôles Cider 4), **slider Volume PC global**, sélecteur d'onglets plat, panneau **Contrôle** (luminosité écrans DDC/CI, luminosité iPad, source écran, sortie audio PC), et modal de confirmation **Redémarrer / Éteindre le PC**.
- **Veille & Réveil automatiques** : quitte l'app et met l'iPad en veille proprement (`GSEventLockDevice`) après 10s de déconnexion ou à l'arrêt du PC, et le réveille au démarrage/rebranchement.

## Prérequis
- **Sur l'iPad 1 (iOS 5.1.1)** : Jailbreak + **OpenSSH** installé depuis Cydia (+ MobileSubstrate si tu veux le réveil/veille auto).
- **Sur le PC Linux** : `python3`, `usbmuxd`, `openssh`, `pactl` (PipeWire/PulseAudio), **OpenDeck** (optionnel : `python3-pillow`, `ddcutil`).

## Installation en 1 commande

```bash
git clone git@github.com:Louka2b/old_ipad_to_streamdeck.git
cd old_ipad_to_streamdeck
chmod +x install.sh
./install.sh
```

Le script `install.sh` :
1. Installe le plugin OpenDeck (`com.ipad.streamdeck.sdPlugin`).
2. Déploie directement `dist/iPadStreamDeck.ipa` sur l'iPad (détection auto en USB via `usbmuxd` ou par IP Wi-Fi).
3. Installe (en option) le tweak de veille/réveil automatique (`dist/iPadDeckPower.dylib` + `dist/deckpower`).
4. Configure et active les services `systemd --user` (`ipad-streamdeck.service` + `ipad-power-sync.service`).

## Installation sur Windows 10/11 en 1 commande

Prérequis : **Python 3** (avec *Add Python to PATH*), **OpenDeck** (et *iTunes* ou *Apple Devices* si tu veux la connexion USB en plus du Wi-Fi ; *LibreHardwareMonitor* en option pour les températures CPU/GPU sur AMD/Intel).

Dans **PowerShell** :
```powershell
git clone https://github.com/Louka2b/old_ipad_to_streamdeck.git
cd old_ipad_to_streamdeck
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
```

Le script `install_windows.ps1` installe automatiquement les dépendances Python (`requirements-windows.txt`), le plugin OpenDeck Windows, configure le démarrage automatique silencieux et lance le serveur.

## Recompiler l'app iOS 5.1.1 (optionnel)
Les binaires précompilés sont déjà dans `dist/` (`iPadStreamDeck.ipa`, `iPadStreamDeck.deb`, `iPadDeckPower.dylib`, `deckpower`).
Pour recompiler depuis `ios_app/main.m` :
```bash
./ios_app/build.sh
```
