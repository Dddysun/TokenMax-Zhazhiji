#!/usr/bin/env python3
"""Reproducible native build; no package installation or privileged actions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import struct

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    print("+", " ".join(map(str, args)), flush=True)
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


def bundle_websockets(resources):
    """Pinned Python-only UDS client. An offline build can supply the same wheel."""
    import io
    import urllib.request
    import zipfile
    url = "https://files.pythonhosted.org/packages/eb/27/9db924cb0dbf22eade78d98fbae77790f9bf6bc729e6ab29aef9d68e4156/websockets-17.4-py3-none-any.whl"
    path = os.environ.get("TOKENMAX_WEBSOCKETS_WHEEL")
    if path:
        data = Path(path).read_bytes()
    else:
        with urllib.request.urlopen(url, timeout=35) as response:
            data = response.read(2_000_000)
    if hashlib.sha256(data).hexdigest() != "c6bd2c9781915592b209160d0f017d4c7c82ad53075e6b0c24d2a89299e7f9e9":
        raise ValueError("unexpected websockets wheel")
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        for name in wheel.namelist():
            if name.startswith("websockets/") and name.endswith(".py"):
                wheel.extract(name, resources / "backend")
        (resources / "third-party/WEBSOCKETS-LICENSE").write_bytes(
            wheel.read("websockets-17.4.dist-info/licenses/LICENSE"))


def runtime(source, target):
    source = Path(source).resolve()
    info = subprocess.check_output([str(source / "bin/python3"), "-B", "-I", "-c",
        "import sys,json;print(json.dumps({'version':sys.version_info[:2]}))"], text=True)
    version = ".".join(map(str, json.loads(info)["version"]))
    (target / "bin").mkdir(parents=True)
    shutil.copy2((source / "bin/python3").resolve(), target / "bin" / ("python" + version))
    (target / "bin/python3").symlink_to("python" + version)
    excluded = {"site-packages", "__pycache__", "test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "config-" + version + "-darwin"}
    def ignore(path, names):
        return [n for n in names if n in excluded or n.endswith((".pyc", ".pem")) or n.startswith("_tkinter.")]
    shutil.copytree(source / "lib" / ("python" + version), target / "lib" / ("python" + version), ignore=ignore)
    for library in (source / "lib").glob("*.dylib"):
        if library.is_symlink():
            (target / "lib" / library.name).symlink_to(os.readlink(library))
        else: shutil.copy2(library, target / "lib" / library.name)
    for name in ("licenses", "LICENSE", "LICENSE.txt"):
        path = source / name
        if path.is_dir(): shutil.copytree(path, target / name)
        elif path.is_file(): shutil.copy2(path, target / name)
    # Retain no host-specific search paths/site customizations. The embedded
    # interpreter is relocatable; only standard library modules are required.
    for name in ("sitecustomize.py", "usercustomize.py"):
        (target / "lib" / ("python" + version) / name).unlink(missing_ok=True)
    return version


def build(args):
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit("VERSION must contain a semantic release version")
    number = os.environ.get("GITHUB_RUN_NUMBER", "1")
    build_number = number if number.isdigit() else "1"
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    app = output / "TokenMax.app"
    if app.exists():
        if args.replace:
            shutil.rmtree(app)
        else:
            raise SystemExit("Output app already exists. Use --replace for this generated build, or choose a new output directory.")
    contents = app / "Contents"
    resources = contents / "Resources"
    for name in ("MacOS", "Resources", "Library/HelperTools", "Library/LaunchDaemons"):
        (contents / name).mkdir(parents=True, exist_ok=True)
    scratch = output / "build-work"
    scratch.mkdir(exist_ok=True)
    team = os.environ.get("MISSION_TEAM_ID", "")
    identity = os.environ.get("MISSION_SIGN_IDENTITY", "-")
    if bool(team) != (identity != "-"):
        raise SystemExit("Supply both MISSION_TEAM_ID and MISSION_SIGN_IDENTITY, or neither for local preview")
    shared = (ROOT / "native/Shared.swift").read_text().replace("__TEAM_ID__", team, 1)
    shared = re.sub(r'static let version = "[^"]+"', 'static let version = "' + version + '"', shared, count=1)
    shared_path = scratch / "Shared.swift"
    shared_path.write_text(shared)
    module_cache = scratch / "module-cache"
    sdk = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    common = ["swiftc", "-swift-version", "5", "-O", "-target", "arm64-apple-macos14.0", "-sdk", sdk,
              "-module-cache-path", module_cache, "-parse-as-library", shared_path]
    run(common + [ROOT / "native/Localization.swift", ROOT / "native/NativeState.swift", ROOT / "native/JuicerMotionData.swift", ROOT / "native/JuicerMotion.swift", ROOT / "native/JuicerLogo.swift", ROOT / "native/JuicerPreview.swift", ROOT / "native/NativeViews.swift", ROOT / "native/NativeSettings.swift", ROOT / "native/MenuPanel.swift", ROOT / "native/App.swift", "-o", contents / "MacOS/CodexMissionManager"])
    run(common + [ROOT / "native/PowerHelper.swift", "-o", contents / "Library/HelperTools/PowerHelper"])
    icon = scratch / "draw-icon"
    run(["swiftc", "-module-cache-path", module_cache, ROOT / "scripts/Icon.swift", "-o", icon])
    iconset = scratch / "AppIcon.iconset"
    run([icon, iconset])
    icon_path = resources / "AppIcon.icns"
    converted = subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icon_path)], capture_output=True)
    if converted.returncode:
        # Standard ICNS PNG chunks, usable even when ImageIO's iconutil service
        # is unavailable in a headless build environment.
        chunks = []
        for kind, name in [(b"icp4", "icon_16x16.png"), (b"icp5", "icon_32x32.png"),
                           (b"icp6", "icon_32x32@2x.png"), (b"ic07", "icon_128x128.png"),
                           (b"ic08", "icon_256x256.png"), (b"ic09", "icon_512x512.png"),
                           (b"ic10", "icon_512x512@2x.png")]:
            data = (iconset / name).read_bytes()
            chunks.append(kind + struct.pack(">I", len(data) + 8) + data)
        data = b"".join(chunks)
        icon_path.write_bytes(b"icns" + struct.pack(">I", len(data) + 8) + data)
    info = plistlib.loads((ROOT / "packaging/Info.plist").read_bytes())
    info.update(CFBundleShortVersionString=version, CFBundleVersion=build_number)
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    for localized in (ROOT / "packaging").glob("*.lproj"):
        shutil.copytree(localized, resources / localized.name)
    shutil.copyfile(ROOT / "packaging/com.dddysun.CodexMissionManager.PowerHelper.plist",
                    contents / "Library/LaunchDaemons/com.dddysun.CodexMissionManager.PowerHelper.plist")
    backend = resources / "backend"
    backend.mkdir()
    for path in (ROOT / "backend").iterdir():
        if path.suffix == ".py" or path.name == "config.example.json": shutil.copyfile(path, backend / path.name)
    pyversion = runtime(args.python_runtime, resources / "python")
    shutil.copytree(ROOT / "third-party", resources / "third-party")
    bundle_websockets(resources)
    shutil.copyfile(ROOT / "docs/USER_GUIDE.md", resources / "USER_GUIDE.md")
    shutil.copyfile(ROOT / "VERSION", resources / "VERSION")
    run([resources / "python/bin/python3", "-B", "-I", backend / "app_host.py", "--self-test"])
    run([contents / "MacOS/CodexMissionManager", "--self-test"])
    run([contents / "Library/HelperTools/PowerHelper", "--self-test"])
    # Remove only build metadata that invalidates a code seal. Never remove
    # quarantine or alter Gatekeeper policy.
    for attribute in ("com.apple.FinderInfo", "com.apple.ResourceFork"):
        subprocess.run(["xattr", "-r", "-d", attribute, str(app)], capture_output=True)
    # Sign every nested Mach-O before signing the app, including CPython modules.
    binaries = []
    for path in resources.rglob("*"):
        if path.is_file() and not path.is_symlink() and (path.suffix in (".so", ".dylib") or path.name.startswith("python3.")):
            binaries.append(path)
    binaries += [contents / "Library/HelperTools/PowerHelper", contents / "MacOS/CodexMissionManager"]
    for path in binaries:
        command = ["codesign", "--force", "--sign", identity]
        if path.name == "PowerHelper": command += ["--identifier", "com.dddysun.CodexMissionManager.PowerHelper"]
        if identity != "-": command += ["--options", "runtime", "--timestamp"]
        run(command + [path])
    command = ["codesign", "--force", "--sign", identity]
    if identity != "-": command += ["--options", "runtime", "--timestamp"]
    run(command + [app])
    run(["codesign", "--verify", "--deep", "--strict", app])
    defaults = json.loads((ROOT / "backend/config.example.json").read_text(encoding="utf-8"))
    default_rules = {key: defaults[key] for key in ("pause_remaining", "resume_remaining", "poll_seconds", "near_limit_poll_seconds", "recovery_confirm_seconds", "ui_poll_seconds")}
    manifest = {"product_name": "TokenMax", "localized_name": "TOKEN榨汁机", "version": version, "preview": "preview." + build_number, "build_number": build_number,
        "source_commit": os.environ.get("GITHUB_SHA"), "architecture": "arm64", "minimum_macos": "14.0",
        "python": pyversion, "signing": "developer-id" if team else "ad-hoc-local-preview",
        "notarized": False, "privileged_helper_enabled": bool(team), "live_closed_lid_verified": False,
        "brand_identity_version": "1.3.0", "ui": "SwiftUI-AppKit", "webview": False, "private_runtime_data_included": False,
        "configurable_rules": True, "default_rules": default_rules,
        "theme_accents": ["green", "blue", "purple", "yellow"], "chat_sources": ["codex"],
        "external_dependency": "Compatible installed Codex desktop client"}
    (output / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("APP_READY", app)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--python-runtime", required=True, help="Relocatable CPython root; no site-packages included")
    parser.add_argument("--output", required=True)
    build(parser.parse_args())
