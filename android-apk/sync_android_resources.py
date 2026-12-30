#!/usr/bin/env python3
"""Synchronise Android Gradle project metadata, launcher icons, dark theme, and release signing.

Run automatically by `build_apk.sh` after `npx cap sync android`. Uses Pillow when available and
falls back purely to the Python standard library on minimal CI runners.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_DIR = SCRIPT_DIR.parent
ANDROID_DIR = SCRIPT_DIR / "android"
APP_DIR = ANDROID_DIR / "app"
MAIN_DIR = APP_DIR / "src" / "main"
RES_DIR = MAIN_DIR / "res"

MIPMAP_SIZES: dict[str, tuple[int, int]] = {
    "mipmap-mdpi": (48, 108),
    "mipmap-hdpi": (72, 162),
    "mipmap-xhdpi": (96, 216),
    "mipmap-xxhdpi": (144, 324),
    "mipmap-xxxhdpi": (192, 432),
}


def read_app_version() -> tuple[str, int]:
    version_file = REPO_DIR / "app" / "version.py"
    raw = "7.2.0"
    if version_file.exists():
        m = re.search(r'APP_VERSION\s*=\s*["\']v?(\d+\.\d+\.\d+)["\']', version_file.read_text(encoding="utf-8"))
        if m:
            raw = m.group(1)
    parts = [int(p) for p in raw.split(".")[:3]]
    while len(parts) < 3:
        parts.append(0)
    version_code = parts[0] * 10000 + parts[1] * 100 + parts[2]
    return raw, max(1, version_code)


def sync_icons() -> None:
    src_512 = REPO_DIR / "app" / "frontend" / "icon-512.png"
    src_192 = REPO_DIR / "app" / "frontend" / "icon-192.png"
    src = src_512 if src_512.exists() else src_192
    if not src.exists() or not RES_DIR.exists():
        return

    # Remove default Capacitor vector foreground so mipmap-anydpi-v26 picks up our mipmap PNGs.
    for vec_dir in ("drawable", "drawable-v24"):
        vec = RES_DIR / vec_dir / "ic_launcher_foreground.xml"
        if vec.exists():
            vec.unlink()

    try:
        from PIL import Image, ImageDraw

        base_img = Image.open(src).convert("RGBA")
        for folder, (icon_px, fg_px) in MIPMAP_SIZES.items():
            target_dir = RES_DIR / folder
            target_dir.mkdir(parents=True, exist_ok=True)

            # Standard square/rounded-corner launcher icon
            resized = base_img.resize((icon_px, icon_px), Image.Resampling.LANCZOS)
            resized.save(target_dir / "ic_launcher.png", format="PNG")

            # Circular masked round launcher icon
            mask = Image.new("L", (icon_px, icon_px), 0)
            draw = ImageDraw.Draw(mask)
            draw.ellipse((0, 0, icon_px - 1, icon_px - 1), fill=255)
            round_img = Image.new("RGBA", (icon_px, icon_px), (15, 23, 42, 0))
            round_img.paste(resized, (0, 0), mask)
            round_img.save(target_dir / "ic_launcher_round.png", format="PNG")

            # Adaptive icon foreground (108dp canvas with ~66% safe zone centered)
            fg_canvas = Image.new("RGBA", (fg_px, fg_px), (0, 0, 0, 0))
            inner_px = max(1, int(round(fg_px * 0.64)))
            inner_icon = base_img.resize((inner_px, inner_px), Image.Resampling.LANCZOS)
            offset = (fg_px - inner_px) // 2
            fg_canvas.paste(inner_icon, (offset, offset), inner_icon)
            fg_canvas.save(target_dir / "ic_launcher_foreground.png", format="PNG")
    except Exception:
        # Pure stdlib fallback on minimal runners without Pillow
        fallback = src_192 if src_192.exists() else src
        for folder in MIPMAP_SIZES:
            target_dir = RES_DIR / folder
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in ("ic_launcher.png", "ic_launcher_round.png", "ic_launcher_foreground.png"):
                shutil.copyfile(fallback, target_dir / name)

    values_dir = RES_DIR / "values"
    values_dir.mkdir(parents=True, exist_ok=True)
    bg_xml = values_dir / "ic_launcher_background.xml"
    bg_xml.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<resources>\n"
        '    <color name="ic_launcher_background">#0F172A</color>\n'
        "</resources>\n",
        encoding="utf-8",
    )


def sync_dark_system_bars() -> None:
    values_dir = RES_DIR / "values"
    if not values_dir.exists():
        return
    colors_xml = values_dir / "colors.xml"
    colors_xml.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<resources>\n"
        '    <color name="colorPrimary">#0F172A</color>\n'
        '    <color name="colorPrimaryDark">#0F172A</color>\n'
        '    <color name="colorAccent">#38BDF8</color>\n'
        "</resources>\n",
        encoding="utf-8",
    )
    styles_xml = values_dir / "styles.xml"
    if styles_xml.exists():
        text = styles_xml.read_text(encoding="utf-8")
        if "android:statusBarColor" not in text:
            inject = (
                '        <item name="android:statusBarColor">#0F172A</item>\n'
                '        <item name="android:navigationBarColor">#0F172A</item>\n'
                '        <item name="android:windowBackground">#0F172A</item>\n'
                '        <item name="android:windowLightStatusBar">false</item>\n'
            )
            text = text.replace(
                '<style name="AppTheme.NoActionBar" parent="Theme.AppCompat.DayNight.NoActionBar">\n',
                '<style name="AppTheme.NoActionBar" parent="Theme.AppCompat.DayNight.NoActionBar">\n' + inject,
            )
            styles_xml.write_text(text, encoding="utf-8")


def sync_manifest_cleartext() -> None:
    manifest = MAIN_DIR / "AndroidManifest.xml"
    if not manifest.exists():
        return
    server_url = os.environ.get("CAPACITOR_SERVER_URL", "").strip()
    allow_cleartext = not server_url.startswith("https://")
    text = manifest.read_text(encoding="utf-8")
    desired = "true" if allow_cleartext else "false"
    if "android:usesCleartextTraffic=" in text:
        text = re.sub(r'android:usesCleartextTraffic="(?:true|false)"', f'android:usesCleartextTraffic="{desired}"', text)
    else:
        text = text.replace("<application", f'<application\n        android:usesCleartextTraffic="{desired}"', 1)
    manifest.write_text(text, encoding="utf-8")


def sync_gradle_version_and_signing(version_name: str, version_code: int) -> None:
    gradle_file = APP_DIR / "build.gradle"
    if not gradle_file.exists():
        return
    text = gradle_file.read_text(encoding="utf-8")

    # Sync versionCode and versionName
    text = re.sub(r"\bversionCode\s+\d+", f"versionCode {version_code}", text, count=1)
    text = re.sub(r'\bversionName\s+"[^"]*"', f'versionName "{version_name}"', text, count=1)

    # Inject environment-driven release signingConfig idempotently
    marker = "// NODE709_RELEASE_SIGNING"
    if marker not in text:
        signing_block = (
            f"    {marker}\n"
            "    def ksPath = System.getenv('ANDROID_KEYSTORE_PATH')\n"
            "    def ksPass = System.getenv('ANDROID_KEYSTORE_PASSWORD')\n"
            "    def kAlias = System.getenv('ANDROID_KEY_ALIAS')\n"
            "    def kPass = System.getenv('ANDROID_KEY_PASSWORD') ?: ksPass\n"
            "    def hasReleaseKey = ksPath && file(ksPath).exists() && ksPass && kAlias\n"
            "    signingConfigs {\n"
            "        if (hasReleaseKey) {\n"
            "            release {\n"
            "                storeFile file(ksPath)\n"
            "                storePassword ksPass\n"
            "                keyAlias kAlias\n"
            "                keyPassword kPass\n"
            "                enableV1Signing true\n"
            "                enableV2Signing true\n"
            "                enableV3Signing true\n"
            "            }\n"
            "        }\n"
            "    }\n"
        )
        text = text.replace("    buildTypes {", signing_block + "    buildTypes {", 1)
        text = re.sub(
            r"(buildTypes\s*\{\s*release\s*\{)",
            r"\1\n            if (hasReleaseKey) { signingConfig signingConfigs.release }",
            text,
            count=1,
        )

    gradle_file.write_text(text, encoding="utf-8")


def main() -> None:
    if not ANDROID_DIR.exists():
        print("[sync_android_resources] android/ folder not initialized yet; skipping.")
        return
    version_name, version_code = read_app_version()
    sync_icons()
    sync_dark_system_bars()
    sync_manifest_cleartext()
    sync_gradle_version_and_signing(version_name, version_code)
    print(
        f"[sync_android_resources] Synced versionName={version_name} (versionCode={version_code}), "
        "launcher icons, dark system bars, manifest cleartext, and Gradle release signing config."
    )


if __name__ == "__main__":
    main()
