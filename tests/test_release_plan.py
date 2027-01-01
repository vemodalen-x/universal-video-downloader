"""Exercise the publish policy with synthetic, non-distributable fixtures."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from tools.release_plan import matrix, release_tag, write_checksums


ROOT = Path(__file__).resolve().parents[1]
TAG = "v2.0.0"
DEVELOPMENT_TAG = "v2.5.0"
PACKAGES = (
    f"UniversalVideoDownloader-{TAG}-windows-x64-setup.exe",
    f"UniversalVideoDownloader-{TAG}-windows-x64.zip",
    f"UniversalVideoDownloader-{TAG}-linux-amd64.deb",
)


def test_previews_and_tags_use_same_builders(monkeypatch):
    monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
    output = subprocess.check_output([sys.executable, str(ROOT / "tools/release_plan.py")], text=True)
    key, _, data = output.strip().partition("=")
    version = json.loads((ROOT / "browser_extension/manifest.json").read_text(encoding="utf-8"))["version"]
    assert key == "matrix" and json.loads(data) == matrix(release_tag(version, DEVELOPMENT_TAG))
    for tag in ("v1.4.0", "v1.4.1", "v1.4.2", TAG):
        assert matrix(tag) == [{"runner": "windows-2022", "platform": "windows-x64"},
                               {"runner": "ubuntu-22.04", "platform": "linux-amd64"}]


@pytest.mark.parametrize("asset", ["version_info.txt", "bridge_version_info.txt"])
def test_windows_versions_match_tag(asset):
    metadata = (ROOT / "assets" / asset).read_text(encoding="utf-8")
    version = DEVELOPMENT_TAG[1:]
    parts = tuple(map(int, version.split("."))) + (0,)
    for field in ("filevers", "prodvers"):
        assert f"{field}={parts}" in metadata
    assert f"StringStruct(u'FileVersion', u'{version}.0')" in metadata
    assert f"StringStruct(u'ProductVersion', u'{version}')" in metadata


@pytest.mark.parametrize("version,ref", [(TAG[1:], "v1.4.2"), (TAG[1:], TAG + "-rc1"), ("1.4.2", TAG), ("../bad", None)])
def test_wrong_tag_cannot_dispatch(version, ref):
    with pytest.raises(ValueError):
        release_tag(version, ref)


@pytest.mark.parametrize("tag", ["v1.3.0", "v1.4.3", "v1.4.20", "v1.5.0", "v2.0.1", "v2.0.00", "v2.1.0"])
def test_other_versions_still_require_both_mac_packages(tmp_path, tag):
    assert matrix(tag)[2:] == [{"runner": "macos-15", "platform": "macos-arm64"},
                              {"runner": "macos-15-intel", "platform": "macos-x86_64"}]
    for name in PACKAGES:
        (tmp_path / name.replace(TAG, tag)).write_bytes(b"fixture")
    for arch in ("arm64", "x86_64"):
        with pytest.raises(ValueError):
            write_checksums(tmp_path, tag)
        (tmp_path / f"UniversalVideoDownloader-{tag}-macos-{arch}.dmg").write_bytes(b"fixture")
    write_checksums(tmp_path, tag)
    assert len((tmp_path / f"SHA256SUMS-{tag}.txt").read_text().splitlines()) == 5


@pytest.mark.parametrize("case", ["missing", "renamed", "wrong_case", "extra", "empty", "directory", "valid"])
def test_exact_inventory_and_linked_hashes(tmp_path, case):
    for name in PACKAGES:
        (tmp_path / name).write_bytes(name.encode())
    first = tmp_path / PACKAGES[0]
    if case in {"missing", "renamed", "wrong_case", "directory"}:
        first.unlink()
    if case == "wrong_case":
        first.with_suffix(".EXE").write_bytes(b"fixture")
    if case in {"renamed", "extra"}:
        (tmp_path / "capture.png").write_bytes(b"fixture")
    if case == "empty":
        first.write_bytes(b"")
    if case == "directory":
        first.mkdir()
    sums = tmp_path / f"SHA256SUMS-{TAG}.txt"
    if case != "valid":
        with pytest.raises(ValueError):
            write_checksums(tmp_path, TAG)
        assert not sums.exists()
        return
    write_checksums(tmp_path, TAG)
    assert sums.read_bytes() == "".join(
        f"{hashlib.sha256(name.encode()).hexdigest()}  {name}\n" for name in PACKAGES
    ).encode()


def test_download_links_and_notes_match_release():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    notes = (ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
    assert notes.startswith(f"# Universal Video Downloader {DEVELOPMENT_TAG}\n")
    assert f"\n# Universal Video Downloader {TAG}\n" in notes
    assert "候选版" not in readme + notes
    assert "/releases/download/v1.4.2/" not in readme
    assert f"/releases/tag/{TAG}\n" in readme
    for name in (*PACKAGES, f"SHA256SUMS-{TAG}.txt"):
        assert f"/releases/download/{TAG}/{name}" in readme and name in notes


def test_packaged_version_without_windows_companion(monkeypatch, tmp_path):
    import desktop_preferences

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "bin" / "downloader"))
    monkeypatch.setattr(desktop_preferences, "__file__", str(tmp_path / "desktop_preferences.py"))
    assert desktop_preferences._current_version() is None
    folder = tmp_path / "browser-extension"
    folder.mkdir()
    (folder / "manifest.json").write_bytes((ROOT / "browser_extension" / "manifest.json").read_bytes())
    assert desktop_preferences._current_version() == DEVELOPMENT_TAG[1:]


def test_source_exports_exclude_local_governance_ledger():
    if not (ROOT / ".git").exists():
        assert not (ROOT / ".vemo/judge.jsonl").exists()
        return
    archive = subprocess.check_output(
        ["git", "archive", "--worktree-attributes", "--format=zip", "HEAD", ".vemo", "README.md"], cwd=ROOT,
    )
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert bundle.namelist() == ["README.md"]
