#!/usr/bin/env bash
set -euo pipefail

# Builds a debug or release Android APK for Nifty 200 Paper Trader.
# Usage:
#   ./build_apk.sh debug                                  # standalone (UI bundled)
#   CAPACITOR_SERVER_URL="http://192.168.1.5:8000" ./build_apk.sh debug    # server mode
#   CAPACITOR_SERVER_URL="https://your-node.ts.net" ./build_apk.sh release # server mode, TLS

MODE="${1:-debug}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export CAPACITOR_SERVER_URL="${CAPACITOR_SERVER_URL:-}"
if [ -n "$CAPACITOR_SERVER_URL" ]; then
  echo "[1/4] Server mode: WebView will load $CAPACITOR_SERVER_URL"
else
  echo "[1/4] Standalone mode: dashboard bundled, API expected at http://127.0.0.1:8000"
fi

npm install --no-audit --no-fund

if [ ! -d "android" ]; then
  echo "[2/4] Initializing Capacitor Android platform..."
  npx cap add android
fi

echo "[3/4] Syncing PWA frontend assets into Android project..."
npx cap sync android

cd android
chmod +x gradlew

if [ "$MODE" = "release" ]; then
  echo "[4/4] Building Release APK..."
  ./gradlew assembleRelease
  echo "APK output: $SCRIPT_DIR/android/app/build/outputs/apk/release/"
else
  echo "[4/4] Building Debug APK (sideload-ready)..."
  ./gradlew assembleDebug
  echo "APK output: $SCRIPT_DIR/android/app/build/outputs/apk/debug/app-debug.apk"
fi
