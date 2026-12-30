import type { CapacitorConfig } from '@capacitor/core';

// Two modes, chosen at build time by CAPACITOR_SERVER_URL:
//
//   unset  -> STANDALONE. The dashboard ships inside the APK (webDir) on http://localhost
//             with cleartext HTTP permitted so it can reach http://127.0.0.1:8000 (Termux),
//             http://10.0.2.2:8000 (Emulator), LAN http://192.168.x.x:8000, or HTTPS tunnels
//             without Android 9+ ERR_CLEARTEXT_NOT_PERMITTED or mixed-content blocks.
//   set    -> SERVER MODE. The WebView loads that URL directly and webDir is ignored.
const serverUrl = (process.env.CAPACITOR_SERVER_URL || '').trim();
const isHttps = serverUrl.startsWith('https://');
const webDebug = process.env.CAPACITOR_WEB_DEBUG === 'true';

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
    : {
        server: {
          cleartext: true,
          androidScheme: 'http',
        },
      }),
  android: {
    allowMixedContent: !isHttps,
    captureInput: true,
    backgroundColor: '#0f172a',
    webContentsDebuggingEnabled: webDebug,
  },
};

export default config;
