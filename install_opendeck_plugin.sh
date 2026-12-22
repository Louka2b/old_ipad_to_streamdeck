#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLUGIN_SRC="$SCRIPT_DIR/opendeck_plugin/com.ipad.streamdeck.sdPlugin"
PLUGIN_NAME="com.ipad.streamdeck.sdPlugin"

chmod +x "$PLUGIN_SRC/run.sh" "$PLUGIN_SRC/bridge.py"

TARGETS=()
if [ -d "$HOME/.config/opendeck" ] || command -v opendeck >/dev/null 2>&1; then
  TARGETS+=("$HOME/.config/opendeck/plugins")
fi
if [ -d "$HOME/.var/app/me.amankhanna.opendeck/config/opendeck" ] || flatpak info me.amankhanna.opendeck >/dev/null 2>&1; then
  TARGETS+=("$HOME/.var/app/me.amankhanna.opendeck/config/opendeck/plugins")
fi

# Fallback: install into standard XDG OpenDeck plugins folder
if [ ${#TARGETS[@]} -eq 0 ]; then
  TARGETS+=("$HOME/.config/opendeck/plugins")
fi

for DIR in "${TARGETS[@]}"; do
  mkdir -p "$DIR"
  rm -rf "$DIR/$PLUGIN_NAME"
  cp -r "$PLUGIN_SRC" "$DIR/$PLUGIN_NAME"
  chmod +x "$DIR/$PLUGIN_NAME/run.sh" "$DIR/$PLUGIN_NAME/bridge.py"
  echo "[OK] Plugin OpenDeck installe dans : $DIR/$PLUGIN_NAME"
done

echo ""
echo "Redemarre OpenDeck puis lance : python3 ipad_streamdeck.py"
echo "Ton iPad apparaitra comme peripherique 'iPad Stream Deck' dans OpenDeck !"
