"""The Android packaging path: CORS, the API base, release signing, and version stamps.

The APK is a Capacitor WebView. In standalone mode it loads the dashboard bundled inside the APK
(`http://localhost` or `capacitor://localhost`), so every `/api/...` call is cross-origin and the
server must answer a preflight. In server mode it loads the dashboard from the server directly.

The version stamps in `android-apk/`, `app/frontend/manifest.json`, and `app/frontend/sw.js` must
stay locked to `app/version.py`.
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "ci_test_webhook_secret_key_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_admin_token_0123456789abcdef")

APP_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = APP_DIR.parent


class CorsTests(unittest.TestCase):
    def setUp(self) -> None:
        import importlib

        import main as app_main

        self.main = importlib.reload(app_main)
        self.client = __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(self.main.app)

    def test_preflight_from_a_bundled_webview_is_allowed(self) -> None:
        for origin in ("capacitor://localhost", "http://localhost", "https://localhost"):
            with self.subTest(origin=origin):
                response = self.client.options(
                    "/api/v5/strategies",
                    headers={
                        "Origin": origin,
                        "Access-Control-Request-Method": "GET",
                        "Access-Control-Request-Headers": "X-Admin-Token",
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers.get("access-control-allow-origin"), origin)
                allowed = response.headers.get("access-control-allow-headers", "").lower()
                self.assertIn("x-admin-token", allowed)

    def test_unknown_origin_is_not_granted(self) -> None:
        response = self.client.options(
            "/api/v5/strategies",
            headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"},
        )
        self.assertNotEqual(response.headers.get("access-control-allow-origin"), "https://evil.example.com")

    def test_origins_can_be_overridden(self) -> None:
        from unittest import mock

        with mock.patch.dict(os.environ, {"CORS_ALLOW_ORIGINS": "https://desk.example.com"}):
            self.assertEqual(self.main._cors_origins(), ["https://desk.example.com"])


class FrontendApiBaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.html = (APP_DIR / "frontend" / "index.html").read_text(encoding="utf-8")

    def test_api_base_resolution_exists(self) -> None:
        self.assertIn("function apiBase()", self.html)
        self.assertIn("node709_api_base", self.html)

    def test_requests_go_through_the_resolved_base(self) -> None:
        # Every fetch must use the resolved target, including the retry after a 401.
        self.assertIn("const target = /^https?:/i.test(url) ? url : apiBase() + url;", self.html)
        self.assertEqual(self.html.count("fetch(target, o)"), 2)

    def test_bundled_origins_are_recognised(self) -> None:
        for marker in ("capacitor:", "file:", "'localhost'", "'127.0.0.1'", "window.Capacitor"):
            self.assertIn(marker, self.html)

    def test_mobile_ux_and_token_persistence_opt_in_exist(self) -> None:
        for marker in (
            'id="cfg-remember-token"',
            "node709_remember_token",
            'class="mobile-bottom-nav"',
            "env(safe-area-inset-top",
            "env(safe-area-inset-bottom",
            "http://10.0.2.2:8000",
        ):
            self.assertIn(marker, self.html)


class VersionStampTests(unittest.TestCase):
    def test_android_stamps_match_the_application_version(self) -> None:
        from version import APP_VERSION

        version = APP_VERSION.lstrip("v")
        package = json.loads((REPO_DIR / "android-apk" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["version"], version, "android-apk/package.json is stale")
        self.assertIn(version, package["description"])
        self.assertIn("typescript", package.get("devDependencies", {}), "typescript missing from devDependencies")

        manifest = json.loads((APP_DIR / "frontend" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn(APP_VERSION, manifest["name"], "manifest.json is stale")

        sw_js = (APP_DIR / "frontend" / "sw.js").read_text(encoding="utf-8")
        self.assertIn(APP_VERSION, sw_js, "sw.js cache version is stale")

        workflow = (REPO_DIR / ".github" / "workflows" / "build-android-apk.yml").read_text(encoding="utf-8")
        self.assertIn(APP_VERSION, workflow, "the APK workflow is stale")
        self.assertIn(f"nifty200-paper-v{version}-debug-apk", workflow)

        guide = (REPO_DIR / "android-apk" / "README_APK.md").read_text(encoding="utf-8")
        self.assertNotRegex(guide, r"v\d+\.\d+\.\d+", "the APK guide should not pin a version by hand")

    def test_old_version_is_gone_from_the_android_path(self) -> None:
        ignored_dirs = {"node_modules", "android", "dist", "keystore"}
        for path in (REPO_DIR / "android-apk", REPO_DIR / ".github" / "workflows"):
            for file in path.rglob("*"):
                rel_parts = set(file.relative_to(REPO_DIR).parts)
                if rel_parts & ignored_dirs:
                    continue
                if file.is_file() and file.suffix in {".json", ".md", ".yml", ".ts", ".sh", ".py"}:
                    text = file.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn("7.0.9", text, f"{file} still pins v7.0.9")


class CapacitorConfigTests(unittest.TestCase):
    def test_server_block_is_opt_in_and_standalone_allows_cleartext(self) -> None:
        config = (REPO_DIR / "android-apk" / "capacitor.config.ts").read_text(encoding="utf-8")
        # Standalone must be the default: no unconditional server.url, and cleartext HTTP enabled for local/LAN APIs.
        self.assertIn("CAPACITOR_SERVER_URL", config)
        self.assertIn("...(serverUrl", config)
        self.assertNotRegex(config, r"server:\s*\{\s*url:\s*serverUrl\s*,\s*cleartext:\s*true")
        self.assertIn("cleartext: true", config)
        self.assertIn("androidScheme: 'http'", config)

    def test_build_script_defaults_to_standalone_and_supports_release_signing(self) -> None:
        script = (REPO_DIR / "android-apk" / "build_apk.sh").read_text(encoding="utf-8")
        self.assertIn('CAPACITOR_SERVER_URL="${CAPACITOR_SERVER_URL:-}"', script)
        self.assertIn("sync_android_resources.py", script)
        self.assertIn("apksigner", script)
        self.assertIn("ANDROID_KEYSTORE_PATH", script)


if __name__ == "__main__":
    unittest.main()
