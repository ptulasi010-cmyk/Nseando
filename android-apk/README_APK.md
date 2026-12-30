# Android APK Build Guide

Package `app/frontend` as an Android `.apk` with **Capacitor**, in one of two modes.

| Mode | `CAPACITOR_SERVER_URL` | What the WebView loads | Needs the server? |
|---|---|---|---|
| **Standalone** (default) | unset | the dashboard bundled inside the APK (`http://localhost`) | for data only — the UI opens instantly |
| **Server** | `http://192.168.x.x:8000` or an HTTPS URL | that URL; the bundled assets are ignored | for everything |

Standalone is the default because a blank screen when the server is down is worse than a dashboard whose data calls fail. It uses `http://localhost` with cleartext traffic permitted so the app can talk to Termux (`http://127.0.0.1:8000`), Android Emulator host (`http://10.0.2.2:8000`), a LAN server (`http://192.168.x.x:8000`), or an HTTPS tunnel without Android cleartext or mixed-content blocks. `app/main.py` allows `capacitor://localhost`, `http://localhost`, and `https://localhost` via CORS by default.

## 1. Build locally (Debug or Signed Release)

```bash
cd android-apk

# Standalone debug APK (sideload-ready):
./build_apk.sh debug

# Server-mode debug APK (point WebView directly at a LAN or HTTPS backend):
CAPACITOR_SERVER_URL="http://192.168.1.5:8000" ./build_apk.sh debug

# Signed standalone release APK (auto-generates a gitignored local PKCS12 keystore on first run):
AUTO_GENERATE_KEYSTORE=true ./build_apk.sh release

# Signed release APK using your own production keystore:
ANDROID_KEYSTORE_PATH="/secure/path/release.jks" \
ANDROID_KEYSTORE_PASSWORD="your-store-password" \
ANDROID_KEY_ALIAS="nifty200paper" \
ANDROID_KEY_PASSWORD="your-key-password" \
./build_apk.sh release
```

Outputs:
* Debug: `android-apk/android/app/build/outputs/apk/debug/app-debug.apk` (and versioned copy in `android-apk/dist/`)
* Signed Release: `android-apk/dist/nifty200-paper-*-release-signed.apk` (verified with `apksigner` v1/v2/v3 signatures)

`build_apk.sh` automatically runs `sync_android_resources.py` to sync `versionName`/`versionCode` from `app/version.py`, generate adaptive & round launcher icons from `app/frontend/icon-512.png`, apply `#0F172A` dark status/navigation bars, and wire Gradle release signing.

Requirements: Node 20+, Python 3, JDK 21, and the Android SDK.

## 2. Build in the cloud, no Android Studio

Push the repository to GitHub and run **Actions → Build Android APK → Run workflow**:

* leave `server_url` **blank** for standalone, or set it to your backend URL for server mode;
* choose `debug` or `release` (`release` signs automatically when `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, and `ANDROID_KEY_PASSWORD` repository secrets are configured).

Download the resulting APK artifact straight onto your phone.

## 3. Configure API URL and Admin Token in the app

Open **Android / Server Connection Settings** inside the app (or tap **Connect** on the bottom mobile navigation bar):

1. **API Server URL**: tap **Termux (`127.0.0.1`)**, **Emulator (`10.0.2.2`)**, **Auto URL**, or type your LAN/Tailscale address (for example `http://192.168.1.5:8000`) and tap **Save & Test**.
2. **Admin Token**: enter `PAPER_ADMIN_TOKEN`. By default it stays in session memory only; check **Remember token on this device** if you want the app to persist it across launches.

`app/frontend/index.html` resolves the API base in `apiBase()` in this order:
1. `window.__NODE709_API_BASE`, if set;
2. else `localStorage['node709_api_base']`, if saved in Connection Settings;
3. else `''` when served directly by FastAPI on the same origin;
4. else `http://127.0.0.1:8000` for bundled Capacitor builds.

## 4. Run the backend so the phone can reach it

```bash
# Same device (Termux):
cd app && uvicorn main:app --host 127.0.0.1 --port 8000

# Another machine on your Wi-Fi / LAN:
cd app && uvicorn main:app --host 0.0.0.0 --port 8000
```

Set strong `PAPER_ADMIN_TOKEN` and `PAPER_WEBHOOK_SECRET` values (>= 24 characters) in `app/.env` first. If you serve the UI from a custom web origin, list it in `CORS_ALLOW_ORIGINS`.

## Notes

* The `appId` (`in.nifty200.papertrader`) and signing key cannot be changed across upgrades without uninstalling the previous APK first. Back up `android-apk/keystore/` safely if you use `AUTO_GENERATE_KEYSTORE=true` across releases.
* Never commit `.jks` / `.keystore` files or passwords to version control (`.gitignore` excludes `android-apk/keystore/` and `*.jks`).
* You can also install the dashboard directly as a browser PWA (**Add to Home screen**) without building an APK.
