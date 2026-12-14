#!/usr/bin/env bash
set -euo pipefail

HUB_URL="${1:-http://127.0.0.1:8780}"
HOST_ID="${2:-MAC}"
INSTALL_DIR="${HOME}/.local/share/aihub"
PLIST="${HOME}/Library/LaunchAgents/com.aihub.host-daemon.plist"
NODE_BIN="$(command -v node || echo /opt/homebrew/bin/node)"

if [ ! -x "$NODE_BIN" ]; then
  echo "ERROR: node binary not found at $NODE_BIN" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR" "${HOME}/Library/LaunchAgents"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cp "$SCRIPT_DIR/host-daemon.mjs" "$INSTALL_DIR/"
cp "$SCRIPT_DIR/new-chat.mjs" "$INSTALL_DIR/"
cp "$SCRIPT_DIR/mcp-bridge.mjs" "$INSTALL_DIR/"
cp "$SCRIPT_DIR/hub-cli.mjs" "$INSTALL_DIR/"
if [ -f "$SCRIPT_DIR/../config.local.json" ]; then
  cp "$SCRIPT_DIR/../config.local.json" "$INSTALL_DIR/config.local.json"
fi
chmod +x "$INSTALL_DIR"/*.mjs

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.aihub.host-daemon</string>
  <key>ProgramArguments</key>
  <array>
    <string>${NODE_BIN}</string>
    <string>--no-warnings</string>
    <string>${INSTALL_DIR}/host-daemon.mjs</string>
    <string>--hub</string>
    <string>${HUB_URL}</string>
    <string>--host</string>
    <string>${HOST_ID}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${HOME}/.local/bin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${INSTALL_DIR}/mac-daemon.log</string>
  <key>StandardErrorPath</key>
  <string>${INSTALL_DIR}/mac-daemon.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
sleep 1
echo "OK: AIHUB Mac Host Daemon installed & loaded -> ${HUB_URL}"
