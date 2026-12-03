#!/usr/bin/env python3
"""Build the Hive Remote APK from android/ with the plain Android SDK tools.

No Gradle, no third-party libraries: aapt2 for resources, javac + d8 for the
code, zipalign and apksigner to finish. Needs a JDK and the Android SDK with
one build-tools and one platform installed (ANDROID_HOME, or ~/Android/Sdk).

Usage:
    python3 tools/build_apk.py            # -> dist/hive-remote.apk

The signing key is made once and kept outside the repo, in
~/.config/hive/hive-remote.keystore (password in the .pass file next to it,
mode 600). Keep it: Android only installs an update signed by the same key.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "android"
BUILD = ROOT / "build" / "android"
DIST = ROOT / "dist"
KEY_DIR = Path("~/.config/hive").expanduser()
KEYSTORE = KEY_DIR / "hive-remote.keystore"
KEYPASS = KEY_DIR / "hive-remote.keystore.pass"


def sdk_root() -> Path:
    for candidate in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), "~/Android/Sdk"):
        if candidate and Path(candidate).expanduser().is_dir():
            return Path(candidate).expanduser()
    raise SystemExit("Android SDK not found: set ANDROID_HOME")


def newest(directory: Path) -> Path:
    def key(path: Path):
        return [int(part) if part.isdigit() else 0 for part in re.split(r"[.-]", path.name)]

    found = sorted((p for p in directory.iterdir() if p.is_dir()), key=key)
    if not found:
        raise SystemExit(f"nothing installed in {directory}")
    return found[-1]


def run(*args: object) -> None:
    command = [str(a) for a in args]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        sys.stderr.write(result.stdout + result.stderr)
        raise SystemExit(f"failed: {Path(command[0]).name}")


def keystore() -> str:
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    if KEYSTORE.exists() and KEYPASS.exists():
        return KEYPASS.read_text().strip()
    password = secrets.token_urlsafe(24)
    run(
        "keytool", "-genkeypair", "-keystore", KEYSTORE, "-storepass", password,
        "-alias", "hive-remote", "-keypass", password, "-keyalg", "RSA", "-keysize", "3072",
        "-validity", "10000", "-dname", "CN=Hive Remote",
    )
    KEYPASS.write_text(password + "\n")
    os.chmod(KEYPASS, 0o600)
    os.chmod(KEYSTORE, 0o600)
    print(f"made a signing key: {KEYSTORE} (keep it to install updates)")
    return password


def main() -> int:
    sdk = sdk_root()
    tools = newest(sdk / "build-tools")
    platform = newest(sdk / "platforms")
    android_jar = platform / "android.jar"
    if BUILD.exists():
        shutil.rmtree(BUILD)
    (BUILD / "gen").mkdir(parents=True)
    (BUILD / "classes").mkdir()
    (BUILD / "dex").mkdir()
    DIST.mkdir(exist_ok=True)

    # Resources and manifest.
    run(tools / "aapt2", "compile", "--dir", APP / "res", "-o", BUILD / "res.zip")
    run(
        tools / "aapt2", "link", "-o", BUILD / "base.apk", "-I", android_jar,
        "--manifest", APP / "AndroidManifest.xml", "--java", BUILD / "gen", BUILD / "res.zip",
    )

    # Code.
    sources = sorted(str(p) for p in (APP / "src").rglob("*.java")) + sorted(
        str(p) for p in (BUILD / "gen").rglob("*.java")
    )
    run("javac", "--release", "11", "-nowarn", "-encoding", "UTF-8", "-classpath", android_jar, "-d", BUILD / "classes", *sources)
    classes = sorted(str(p) for p in (BUILD / "classes").rglob("*.class"))
    run(tools / "d8", "--release", "--min-api", "26", "--lib", android_jar, "--output", BUILD / "dex", *classes)

    # Package, align, sign.
    unsigned = BUILD / "unsigned.apk"
    shutil.copy(BUILD / "base.apk", unsigned)
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as apk:
        apk.write(BUILD / "dex" / "classes.dex", "classes.dex")
    aligned = BUILD / "aligned.apk"
    run(tools / "zipalign", "-p", "-f", "4", unsigned, aligned)
    password = keystore()
    out = DIST / "hive-remote.apk"
    run(
        tools / "apksigner", "sign", "--ks", KEYSTORE, "--ks-pass", f"pass:{password}",
        "--ks-key-alias", "hive-remote", "--out", out, aligned,
    )
    run(tools / "apksigner", "verify", out)
    size = out.stat().st_size / 1024
    print(f"built {out.relative_to(ROOT)} ({size:.0f} KB) with build-tools {tools.name}, {platform.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
