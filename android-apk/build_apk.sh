#!/usr/bin/env bash
set -euo pipefail

# Builds a debug or signed release Android APK for Nifty 200 Paper Trader.
# Usage:
#   ./build_apk.sh debug                                                     # standalone debug APK
#   CAPACITOR_SERVER_URL="http://192.168.1.5:8000" ./build_apk.sh debug      # server-mode debug APK
#   AUTO_GENERATE_KEYSTORE=true ./build_apk.sh release                       # local self-signed release APK
#   ANDROID_KEYSTORE_PATH=/path/to/key.jks ANDROID_KEYSTORE_PASSWORD=... \
#     ANDROID_KEY_ALIAS=nifty200 ./build_apk.sh release                      # production-signed release APK

MODE="${1:-debug}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export CAPACITOR_SERVER_URL="${CAPACITOR_SERVER_URL:-}"
if [ -n "$CAPACITOR_SERVER_URL" ]; then
  echo "[1/5] Server mode: WebView will load $CAPACITOR_SERVER_URL"
else
  echo "[1/5] Standalone mode: dashboard bundled (http://localhost), default API http://127.0.0.1:8000"
fi

# Locate Android SDK build-tools (zipalign / apksigner) if ANDROID_HOME or /opt/android-sdk exists
SDK_ROOT="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/android-sdk}}"
if [ -d "$SDK_ROOT/build-tools" ]; then
  export ANDROID_HOME="$SDK_ROOT"
  LATEST_BT="$(ls -1 "$SDK_ROOT/build-tools" | sort -V | tail -n 1)"
  BT_BIN="$SDK_ROOT/build-tools/$LATEST_BT"
else
  BT_BIN=""
fi

# Decode base64 keystore (e.g. from CI secrets) or optionally auto-generate a local gitignored keystore
TEMP_KEYSTORE=""
cleanup() {
  if [ -n "$TEMP_KEYSTORE" ] && [ -f "$TEMP_KEYSTORE" ]; then
    rm -f "$TEMP_KEYSTORE"
  fi
}
trap cleanup EXIT

if [ "$MODE" = "release" ]; then
  if [ -z "${ANDROID_KEYSTORE_PATH:-}" ] && [ -n "${ANDROID_KEYSTORE_BASE64:-}" ]; then
    mkdir -p "$SCRIPT_DIR/keystore"
    TEMP_KEYSTORE="$SCRIPT_DIR/keystore/.ci-release.jks"
    printf '%s' "$ANDROID_KEYSTORE_BASE64" | base64 -d > "$TEMP_KEYSTORE"
    chmod 600 "$TEMP_KEYSTORE"
    export ANDROID_KEYSTORE_PATH="$TEMP_KEYSTORE"
  elif [ -z "${ANDROID_KEYSTORE_PATH:-}" ] && [ "${AUTO_GENERATE_KEYSTORE:-false}" = "true" ]; then
    mkdir -p "$SCRIPT_DIR/keystore"
    LOCAL_KS="$SCRIPT_DIR/keystore/nifty200-release.jks"
    PASS_FILE="$SCRIPT_DIR/keystore/nifty200-release.pass"
    if [ ! -f "$PASS_FILE" ]; then
      python3 -c "import secrets; print(secrets.token_urlsafe(24))" > "$PASS_FILE"
      chmod 600 "$PASS_FILE"
    fi
    KS_SECRET="${ANDROID_KEYSTORE_PASSWORD:-$(cat "$PASS_FILE")}"
    KS_ALIAS="${ANDROID_KEY_ALIAS:-nifty200paper}"
    if [ ! -f "$LOCAL_KS" ]; then
      echo "[Keystore] Generating local PKCS12 release keystore at $LOCAL_KS ..."
      keytool -genkeypair -v \
        -storetype PKCS12 \
        -keystore "$LOCAL_KS" \
        -alias "$KS_ALIAS" \
        -keyalg RSA \
        -keysize 2048 \
        -validity 10000 \
        -storepass "$KS_SECRET" \
        -keypass "$KS_SECRET" \
        -dname "CN=Nifty200 Paper Trader, OU=PaperDesk, O=Node709, L=Mumbai, ST=MH, C=IN" >/dev/null 2>&1
      chmod 600 "$LOCAL_KS"
    fi
    export ANDROID_KEYSTORE_PATH="$LOCAL_KS"
    export ANDROID_KEYSTORE_PASSWORD="$KS_SECRET"
    export ANDROID_KEY_ALIAS="$KS_ALIAS"
    export ANDROID_KEY_PASSWORD="${ANDROID_KEY_PASSWORD:-$KS_SECRET}"
  fi

  if [ -n "${ANDROID_KEYSTORE_PATH:-}" ]; then
    export ANDROID_KEYSTORE_PATH="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$ANDROID_KEYSTORE_PATH")"
    export ANDROID_KEY_PASSWORD="${ANDROID_KEY_PASSWORD:-${ANDROID_KEYSTORE_PASSWORD:-}}"
  fi
fi

npm install --no-audit --no-fund

if [ ! -d "android" ]; then
  echo "[2/5] Initializing Capacitor Android platform..."
  npx cap add android
fi

echo "[3/5] Syncing PWA frontend assets into Android project..."
npx cap sync android

echo "[4/5] Syncing launcher icons, version metadata, dark bars, and signing config..."
python3 "$SCRIPT_DIR/sync_android_resources.py"

APP_VER="$(python3 -c 'import re,pathlib; t=(pathlib.Path("..")/"app"/"version.py").read_text(); m=re.search(r"APP_VERSION\s*=\s*[\"\x27]v?([^\"\x27]+)",t); print(m.group(1) if m else "7.2.0")')"
mkdir -p "$SCRIPT_DIR/dist"

cd android
chmod +x gradlew

if [ "$MODE" = "release" ]; then
  echo "[5/5] Building Release APK..."
  ./gradlew assembleRelease --no-daemon

  REL_DIR="$SCRIPT_DIR/android/app/build/outputs/apk/release"
  SIGNED_GRADLE_APK="$REL_DIR/app-release.apk"
  UNSIGNED_GRADLE_APK="$REL_DIR/app-release-unsigned.apk"
  DIST_SIGNED="$SCRIPT_DIR/dist/nifty200-paper-v${APP_VER}-release-signed.apk"
  DIST_UNSIGNED="$SCRIPT_DIR/dist/nifty200-paper-v${APP_VER}-release-unsigned.apk"

  if [ -f "$SIGNED_GRADLE_APK" ]; then
    cp -f "$SIGNED_GRADLE_APK" "$DIST_SIGNED"
    if [ -n "$BT_BIN" ] && [ -x "$BT_BIN/apksigner" ]; then
      "$BT_BIN/apksigner" verify --print-certs "$DIST_SIGNED" | head -n 4
    fi
    echo "Signed Release APK ready: $DIST_SIGNED"
  elif [ -f "$UNSIGNED_GRADLE_APK" ] && [ -n "${ANDROID_KEYSTORE_PATH:-}" ] && [ -n "$BT_BIN" ] && [ -x "$BT_BIN/apksigner" ]; then
    ALIGNED_APK="$REL_DIR/app-release-aligned.apk"
    "$BT_BIN/zipalign" -p -f 4 "$UNSIGNED_GRADLE_APK" "$ALIGNED_APK"
    "$BT_BIN/apksigner" sign \
      --ks "$ANDROID_KEYSTORE_PATH" \
      --ks-key-alias "$ANDROID_KEY_ALIAS" \
      --ks-pass env:ANDROID_KEYSTORE_PASSWORD \
      --key-pass env:ANDROID_KEY_PASSWORD \
      --out "$SIGNED_GRADLE_APK" \
      "$ALIGNED_APK"
    "$BT_BIN/apksigner" verify --print-certs "$SIGNED_GRADLE_APK" | head -n 4
    cp -f "$SIGNED_GRADLE_APK" "$DIST_SIGNED"
    echo "Signed Release APK ready: $DIST_SIGNED"
  elif [ -f "$UNSIGNED_GRADLE_APK" ]; then
    cp -f "$UNSIGNED_GRADLE_APK" "$DIST_UNSIGNED"
    echo "Unsigned Release APK output: $DIST_UNSIGNED (set ANDROID_KEYSTORE_* or AUTO_GENERATE_KEYSTORE=true to sign)"
  fi
else
  echo "[5/5] Building Debug APK (sideload-ready)..."
  ./gradlew assembleDebug --no-daemon
  DBG_APK="$SCRIPT_DIR/android/app/build/outputs/apk/debug/app-debug.apk"
  DIST_DBG="$SCRIPT_DIR/dist/nifty200-paper-v${APP_VER}-debug.apk"
  cp -f "$DBG_APK" "$DIST_DBG"
  if [ -n "$BT_BIN" ] && [ -x "$BT_BIN/apksigner" ]; then
    "$BT_BIN/apksigner" verify "$DIST_DBG"
  fi
  echo "APK output: $DBG_APK"
  echo "Versioned copy: $DIST_DBG"
fi
