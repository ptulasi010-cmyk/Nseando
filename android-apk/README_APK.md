# Android APK Build Guide

Package `app/frontend` as an Android `.apk` with **Capacitor**, in one of two modes.

| Mode | `CAPACITOR_SERVER_URL` | What the WebView loads | Needs the server? |
|---|---|---|---|
| **Standalone** (default) | unset | the dashboard bundled inside the APK | for data only — the UI opens instantly |
| **Server** | `http://192.168.x.x:8000` or an HTTPS URL | that URL; the bundled assets are ignored | for everything |

Standalone is the default because a blank screen when the server is down is worse than a dashboard whose data calls fail. It needs `CORS_ALLOW_ORIGINS` on the server to accept `capacitor://localhost`, which `app/main.py` now sends by default.

## 1. Build locally

```bash
cd android-apk

# Standalone: dashboard bundled, API expected at http://127.0.0.1:8000
./build_apk.sh debug

# Server mode: point the WebView at a LAN address or an HTTPS tunnel
CAPACITOR_SERVER_URL="http://192.168.1.5:8000" ./build_apk.sh debug
```

Output: `android-apk/android/app/build/outputs/apk/debug/app-debug.apk`

Requirements: Node 20+, JDK 21, and the Android SDK (`npx cap add android` writes a Gradle project that needs it). Capacitor 7 targets Java 21.

## 2. Build in the cloud, no Android Studio

Push the repository to GitHub and run **Actions → Build Android APK → Run workflow**:

* leave `server_url` **blank** for standalone;
* set it to your backend URL for server mode.

Download the `nifty200-paper-v<version>-debug-apk` artifact straight onto the phone.

## 3. Where the API is expected

`app/frontend/index.html` resolves the API base in `apiBase()`:

1. `window.__NODE709_API_BASE`, if set;
2. else `localStorage['node709_api_base']`, if set;
3. else `''` when the page was served *by* the API (relative paths just work);
4. else `http://127.0.0.1:8000` for a bundled app (`capacitor://localhost`, `file://`, `localhost`).

To point a standalone build at a different machine without rebuilding, set the base once from the
WebView console (`adb logcat`, or Chrome `chrome://inspect`):

```js
localStorage.setItem('node709_api_base', 'http://192.168.1.5:8000')
```

## 4. Run the backend so the phone can reach it

```bash
# Same device (Termux): 127.0.0.1 is correct because the server is on the phone
cd app && uvicorn main:app --host 127.0.0.1 --port 8000

# Another machine on your network: 0.0.0.0, and build with that LAN address
uvicorn main:app --host 0.0.0.0 --port 8000
```

Set `PAPER_ADMIN_TOKEN` and `PAPER_WEBHOOK_SECRET` in `app/.env` first. The app prompts for the
admin token on first use and keeps it in memory only, so expect the prompt on each launch.

If you serve the UI from an origin other than `capacitor://localhost`, list it:

```bash
CORS_ALLOW_ORIGINS="https://desk.example.com,http://192.168.1.5:8000"
```

## 5. Install and launch

1. Copy `app-debug.apk` to the device and install (allow installs from unknown sources).
2. Launch **Nifty200 Paper**.
3. Enter the admin token when prompted.

## Notes

* The `appId` (`in.nifty200.papertrader`) and `appName` cannot be changed after installing without
  uninstalling — set them before your first install if you ever intend to publish.
* A release build needs a signing key; `build_apk.sh release` produces an unsigned APK that you must
  sign with `apksigner` before installing.
* You do not need an APK at all: the frontend is a PWA. Open the dashboard in Chrome and choose
  **Add to Home screen** — same icon, same full-screen behaviour, no build step.
