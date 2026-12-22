# Old iPad (iPad 1 — iOS 5.1.1) → Native 60 FPS Stream Deck + OpenDeck

Transforme un vieil **iPad 1 jailbreaké (iOS 5.1.1, ARMv7)** en véritable **Stream Deck natif 60 FPS** sous **Linux**, compatible **OpenDeck**, fonctionnant en **USB 2.0 (`usbmuxd`)** et en **Wi-Fi**.

## Fonctionnalités
- **App native iOS 5.1.1 (Objective-C / UIKit / CoreGraphics)** optimisée pour l'Apple A4 (60 FPS, décodage d'images thread-safe hors main thread).
- **Mode hybride USB 2.0 + Wi-Fi** : fonctionne branché au PC en USB (<1 ms) **ou** en Wi-Fi (branché sur un chargeur secteur 10W).
- **Plugin natif OpenDeck** (`com.ipad.streamdeck.sdPlugin`) : l'iPad apparaît comme un vrai Stream Deck 5×3 dans OpenDeck.
- **Onglet Monitoring** : 8 tuiles temps réel avec graphiques Sparkline (CPU + Temp, RAM + Go, Temp CPU, Réseau, GPU + Temp/Watts, VRAM, Encodage/Décodage).
- **Onglet Mixeur Audio** : volume par application PipeWire avec icônes + volume/mute par participant d'un salon vocal Discord.
- **Barre inférieure** : bouton **Horloge OLED** (avec pochette et contrôles Cider 4 / MPRIS), **slider Volume PC global**, sélecteur d'onglets plat, et panneau **Contrôle** (luminosité écrans DDC/CI, luminosité iPad, source écran, sortie audio PC).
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

## Recompiler l'app iOS 5.1.1 (optionnel)
Les binaires précompilés sont déjà dans `dist/` (`iPadStreamDeck.ipa`, `iPadStreamDeck.deb`, `iPadDeckPower.dylib`, `deckpower`).
Pour recompiler depuis `ios_app/main.m` :
```bash
./ios_app/build.sh
```
