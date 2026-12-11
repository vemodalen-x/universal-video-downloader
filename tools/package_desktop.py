"""Build and inspect Debian and macOS packages on their native OS."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from verify_release_package import scan_native_bundle, scan_source_tree


ROOT = Path(__file__).resolve().parents[1]
NAME = "UniversalVideoDownloader"
PRODUCT = "Universal Video Downloader"
SLUG = "universal-video-downloader"
DOCS = ("LICENSE", "THIRD_PARTY_NOTICES.md", "README.md", "RELEASE_NOTES.md")


def run(*args: str | Path, timeout: int = 300) -> None:
    subprocess.run(args, cwd=ROOT, check=True, timeout=timeout)


def version() -> str:
    data = (ROOT / "assets/version_info.txt").read_text(encoding="utf-8")
    match = re.search(r"ProductVersion', u'(\d+\.\d+\.\d+)'", data)
    if not match:
        raise ValueError("Invalid release version")
    return match[1]


def build_icon() -> None:
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as directory:
        icons = Path(directory) / "uvd.iconset"
        icons.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                pixels = str(size * scale)
                suffix = "@2x" if scale == 2 else ""
                run("sips", "-z", pixels, pixels, ROOT / "assets/app_brand_v2.png",
                    "--out", icons / f"icon_{size}x{size}{suffix}.png")
        run("iconutil", "-c", "icns", icons, "-o", ROOT / "build/uvd.icns")


def package_deb(dist: Path, tag: str, work: Path) -> None:
    bundle = dist / NAME
    scan_native_bundle(bundle)
    run("xvfb-run", "-a", bundle / NAME, "--smoke-test")
    stage = work / "deb"
    app = stage / "opt" / SLUG
    shutil.copytree(bundle, app, symlinks=True)
    folders = ("DEBIAN", "usr/bin", "usr/share/applications", "usr/share/pixmaps", f"usr/share/doc/{SLUG}")
    for folder in folders:
        (stage / folder).mkdir(parents=True)
    (stage / "usr/bin" / SLUG).symlink_to(f"../../opt/{SLUG}/{NAME}")
    shutil.copyfile(ROOT / f"packaging/{SLUG}.desktop", stage / "usr/share/applications" / f"{SLUG}.desktop")
    shutil.copyfile(ROOT / "assets/app_icon_v2_64.png", stage / "usr/share/pixmaps" / f"{SLUG}.png")
    for doc in DOCS:
        shutil.copyfile(ROOT / doc, stage / "usr/share/doc" / SLUG / ("copyright" if doc == "LICENSE" else doc))
    (stage / "DEBIAN/control").write_text(
        f"Package: {SLUG}\nVersion: {tag.removeprefix('v')}\n"
        "Section: video\nPriority: optional\nArchitecture: amd64\n"
        "Maintainer: Universal Video Downloader Contributors\n"
        "Depends: libc6 (>= 2.35), libx11-6, libexpat1, libxext6, libxrender1, libxft2, libfontconfig1, xdg-utils, fonts-noto-cjk\n"
        "Description: Desktop downloader for authorized video and research workflows\n",
        encoding="ascii",
    )
    artifact = dist / f"{NAME}-{tag}-linux-amd64.deb"
    run("dpkg-deb", "--root-owner-group", "--build", stage, artifact)
    extracted = work / "deb-check"
    run("dpkg-deb", "--raw-extract", artifact, extracted)
    scan_native_bundle(extracted)


def package_dmg(dist: Path, tag: str, work: Path) -> None:
    app = dist / f"{PRODUCT}.app"
    scan_native_bundle(app)
    run("codesign", "--verify", "--deep", "--strict", app)
    payload = work / "dmg"
    payload.mkdir()
    run("ditto", app, payload / app.name)
    (payload / "Applications").symlink_to("/Applications")
    for doc in DOCS:
        shutil.copyfile(ROOT / doc, payload / doc)
    dmg = dist / f"{NAME}-{tag}-macos-{platform.machine()}.dmg"
    run("hdiutil", "create", "-volname", PRODUCT, "-srcfolder", payload, "-format", "UDZO", dmg)

    if identity := os.environ.get("UVD_MAC_SIGN_IDENTITY"):
        run("codesign", "--force", "--timestamp", "--sign", identity, dmg)
        run("xcrun", "notarytool", "submit", dmg, "--keychain", os.environ["UVD_MAC_KEYCHAIN"],
            "--keychain-profile", "uvd-notary", "--wait", timeout=1800)
        run("xcrun", "stapler", "staple", dmg)
        run("xcrun", "stapler", "validate", dmg)
        run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature", dmg)
    mount = work / "mounted"
    mount.mkdir()
    run("hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg)
    try:
        scan_native_bundle(mount, allow_applications_link=True)
        installed = work / app.name
        run("ditto", mount / app.name, installed)
        run("codesign", "--verify", "--deep", "--strict", installed)
        run(installed / "Contents/MacOS" / NAME, "--smoke-test", timeout=60)
    finally:
        run("hdiutil", "detach", mount)


def main() -> None:
    scan_source_tree(ROOT)
    current = version()
    expected = os.environ.get("GITHUB_REF_NAME") if os.environ.get("GITHUB_REF_TYPE") == "tag" else None
    if expected and expected != f"v{current}":
        raise SystemExit("Version metadata differs from release tag")
    if sys.platform not in {"darwin", "linux"}:
        raise SystemExit("Use build.ps1 on Windows")
    if sys.platform == "linux" and platform.machine() != "x86_64":
        raise SystemExit("Only Linux amd64 is configured")
    if sys.platform == "darwin" and expected and not os.environ.get("UVD_MAC_SIGN_IDENTITY"):
        raise SystemExit("A tagged macOS build requires Developer ID signing")
    (ROOT / "build").mkdir(exist_ok=True)
    if sys.platform == "darwin":
        build_icon()
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "UniversalVideoDownloader.spec")
    with tempfile.TemporaryDirectory(dir=ROOT / "build", prefix="package-") as directory:
        package = package_dmg if sys.platform == "darwin" else package_deb
        package(ROOT / "dist", f"v{current}", Path(directory))


if __name__ == "__main__":
    main()
