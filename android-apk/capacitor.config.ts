import type { CapacitorConfig } from '@capacitor/core';

// Two modes, chosen at build time by CAPACITOR_SERVER_URL:
//
//   unset  -> STANDALONE. The dashboard ships inside the APK (webDir) and calls the API at
//             http://127.0.0.1:8000 by default (see apiBase() in app/frontend/index.html).
//             The UI opens instantly and keeps working when the server is down; only data
//             calls fail. This needs CORS on the server, which main.py now sends.
//   set    -> SERVER MODE. The WebView loads that URL directly and webDir is ignored. The
//             dashboard is always the server's copy, and nothing works without the server.
const serverUrl = (process.env.CAPACITOR_SERVER_URL || '').trim();
const isHttps = serverUrl.startsWith('https://');

const config: CapacitorConfig = {
  appId: 'in.nifty200.papertrader',
  appName: 'Nifty200 Paper',
  webDir: '../app/frontend',
  ...(serverUrl
    ? {
        server: {
          url: serverUrl,
          cleartext: !isHttps,
          androidScheme: isHttps ? 'https' : 'http',
        },
      }
    : {}),
  android: {
    allowMixedContent: !isHttps,
    captureInput: true,
    webContentsDebuggingEnabled: false,
  },
};

export default config;
