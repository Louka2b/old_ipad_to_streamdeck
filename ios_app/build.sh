#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DIST_DIR="$ROOT_DIR/dist"
BUILD_DIR="$SCRIPT_DIR/build"
APP_DIR="$BUILD_DIR/iPadStreamDeck.app"

TC="$HOME/.local/share/ios-toolchain/toolchain"
SDK="$HOME/.local/share/ios-toolchain/iPhoneOS10.3.sdk"
COMPAT="$HOME/.local/share/ios-toolchain/compat"

rm -rf "$BUILD_DIR"
mkdir -p "$APP_DIR" "$DIST_DIR"

echo "[1/4] Compilation Objective-C ARMv7 (iOS 5.1.1)..."
LD_LIBRARY_PATH="$COMPAT" "$TC/bin/clang" \
  -target armv7-apple-ios5.1 \
  -isysroot "$SDK" \
  -B"$TC/bin" \
  -fno-objc-arc -Os -fno-optimize-sibling-calls \
  -nostartfiles -Wl,-e,_start \
  -framework UIKit -framework Foundation -framework CoreGraphics -framework QuartzCore -framework AudioToolbox -lSystem \
  "$SCRIPT_DIR/main.m" \
  -o "$APP_DIR/iPadStreamDeck"

echo "[2/4] Signature ldid (jailbreak)..."
"$TC/bin/ldid" -S "$APP_DIR/iPadStreamDeck"
cp "$SCRIPT_DIR/Info.plist" "$APP_DIR/Info.plist"
for fnt in JetBrainsMonoNLNFM-Regular.ttf NotoSansSymbols2-Regular.ttf; do
  if [ -f "$SCRIPT_DIR/$fnt" ]; then
    cp "$SCRIPT_DIR/$fnt" "$APP_DIR/$fnt"
  fi
done

# Generate crisp iPad icons (72x72 and 57x57) from OpenDeck plugin icon
python3 -c "
from PIL import Image
im = Image.open('$ROOT_DIR/opendeck_plugin/com.ipad.streamdeck.sdPlugin/icon.png')
im.resize((72, 72), Image.LANCZOS).save('$APP_DIR/Icon-72.png')
im.resize((57, 57), Image.LANCZOS).save('$APP_DIR/Icon.png')
"

echo "[3/4] Creation de l'IPA (AppSync / Sideloadly / 3uTools)..."
mkdir -p "$BUILD_DIR/ipa/Payload"
cp -r "$APP_DIR" "$BUILD_DIR/ipa/Payload/"
(cd "$BUILD_DIR/ipa" && zip -qr "$DIST_DIR/iPadStreamDeck.ipa" Payload)

echo "[4/4] Creation du paquet Cydia .deb (iFile / Filza / SSH dpkg -i)..."
DEB_ROOT="$BUILD_DIR/deb"
mkdir -p "$DEB_ROOT/DEBIAN" "$DEB_ROOT/Applications"
cp -r "$APP_DIR" "$DEB_ROOT/Applications/"
chmod 755 "$DEB_ROOT/Applications/iPadStreamDeck.app/iPadStreamDeck"

cat << 'EOF' > "$DEB_ROOT/DEBIAN/control"
Package: com.ipad.streamdeck.native
Name: iPad StreamDeck USB
Version: 2.0.0
Architecture: iphoneos-arm
Description: Native 60 FPS Stream Deck & OpenDeck USB client for iPad 1 (iOS 5.1.1)
Maintainer: iPad-StreamDeck
Author: iPad-StreamDeck
Section: Utilities
EOF

cat << 'EOF' > "$DEB_ROOT/DEBIAN/postinst"
#!/bin/sh
su mobile -c uicache >/dev/null 2>&1 || true
exit 0
EOF
chmod 755 "$DEB_ROOT/DEBIAN/postinst"

# Build standard Debian .deb (ar archive: debian-binary, control.tar.gz, data.tar.gz)
(
  cd "$DEB_ROOT"
  echo "2.0" > "$BUILD_DIR/debian-binary"
  tar -czf "$BUILD_DIR/control.tar.gz" -C "$DEB_ROOT/DEBIAN" .
  tar -czf "$BUILD_DIR/data.tar.gz" --exclude=./DEBIAN .
  rm -f "$DIST_DIR/iPadStreamDeck.deb"
  ar rcs "$DIST_DIR/iPadStreamDeck.deb" "$BUILD_DIR/debian-binary" "$BUILD_DIR/control.tar.gz" "$BUILD_DIR/data.tar.gz"
)

echo "========================================="
echo "  BUILD REUSSI !"
echo "  -> DEB : $DIST_DIR/iPadStreamDeck.deb"
echo "  -> IPA : $DIST_DIR/iPadStreamDeck.ipa"
echo "========================================="
