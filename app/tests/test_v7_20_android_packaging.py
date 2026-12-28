"""The Android packaging path: CORS, the API base, and version stamps that cannot drift.

The APK is a Capacitor WebView. In standalone mode it loads the dashboard from
`capacitor://localhost`, so every `/api/...` call is cross-origin and the server must answer a
preflight. In server mode it loads the dashboard from the server and needs nothing.

The version stamps in `android-apk/` and `app/frontend/manifest.json` used to sit at v7.0.9 while
the application was several releases ahead; the test below fails if they drift again.
"""
from __future__ import annotations

import json
import os
import re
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
        response = self.client.options(
            "/api/v5/strategies",
            headers={
                "Origin": "capacitor://localhost",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Admin-Token",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "capacitor://localhost")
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
        for marker in ("capacitor:", "file:", "'localhost'", "'127.0.0.1'"):
            self.assertIn(marker, self.html)


class VersionStampTests(unittest.TestCase):
    def test_android_stamps_match_the_application_version(self) -> None:
        from version import APP_VERSION

        version = APP_VERSION.lstrip("v")
        package = json.loads((REPO_DIR / "android-apk" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["version"], version, "android-apk/package.json is stale")
        self.assertIn(version, package["description"])

        manifest = json.loads((APP_DIR / "frontend" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn(APP_VERSION, manifest["name"], "manifest.json is stale")

        workflow = (REPO_DIR / ".github" / "workflows" / "build-android-apk.yml").read_text(encoding="utf-8")
        self.assertIn(APP_VERSION, workflow, "the APK workflow is stale")
        self.assertIn(f"nifty200-paper-v{version}-debug-apk", workflow)

        guide = (REPO_DIR / "android-apk" / "README_APK.md").read_text(encoding="utf-8")
        self.assertNotRegex(guide, r"v\d+\.\d+\.\d+", "the APK guide should not pin a version by hand")

    def test_old_version_is_gone_from_the_android_path(self) -> None:
        for path in (REPO_DIR / "android-apk", REPO_DIR / ".github" / "workflows"):
            for file in path.rglob("*"):
                if file.is_file() and file.suffix in {".json", ".md", ".yml", ".ts", ".sh"}:
                    text = file.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn("7.0.9", text, f"{file} still pins v7.0.9")


class CapacitorConfigTests(unittest.TestCase):
    def test_server_block_is_opt_in(self) -> None:
        config = (REPO_DIR / "android-apk" / "capacitor.config.ts").read_text(encoding="utf-8")
        # Standalone must be the default: no unconditional server.url.
        self.assertIn("CAPACITOR_SERVER_URL", config)
        self.assertIn("...(serverUrl", config)
        self.assertNotRegex(config, r"server:\s*\{\s*url:\s*serverUrl\s*,\s*cleartext:\s*true")

    def test_build_script_defaults_to_standalone(self) -> None:
        script = (REPO_DIR / "android-apk" / "build_apk.sh").read_text(encoding="utf-8")
        self.assertIn('CAPACITOR_SERVER_URL="${CAPACITOR_SERVER_URL:-}"', script)


if __name__ == "__main__":
    unittest.main()
