from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

import tools.verify_release_package as release_verifier
from tools.verify_release_package import (
    REQUIRED_ENTRIES,
    PackageScanError,
    find_latest_package,
    scan_native_bundle,
    scan_package,
    scan_source_tree,
)


@pytest.fixture(autouse=True)
def _accept_synthetic_vendor_binary(monkeypatch) -> None:
    monkeypatch.setitem(
        release_verifier.PINNED_VENDOR_BINARY_SHA256,
        "BaiduPCS-Go.exe",
        hashlib.sha256(b"public release content").hexdigest(),
    )


def _credential_text() -> str:
    return f"{'xsec_' + 'token'}=redactedtoken12345"


def _local_user_path() -> str:
    return "C:\\" + "Users\\Example\\Downloads\\private.mp4"


def _bearer_credential() -> str:
    return "Authorization: " + "Bearer syntheticcredentialvalue123456"


def _write_package(tmp_path: Path, version: str = "v9.9.9", extra_entries: dict[str, bytes] | None = None) -> Path:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(exist_ok=True)
    archive = dist_dir / f"UniversalVideoDownloader-{version}-windows-x64.zip"
    entries = {name: b"public release content" for name in REQUIRED_ENTRIES}
    entries.update(extra_entries or {})
    with ZipFile(archive, "w") as zip_file:
        for name, content in entries.items():
            zip_file.writestr(name, content)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (dist_dir / f"SHA256SUMS-{version}.txt").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return archive


def _rewrite_checksum(archive: Path) -> None:
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    version = archive.name.removeprefix("UniversalVideoDownloader-").removesuffix("-windows-x64.zip")
    archive.with_name(f"SHA256SUMS-{version}.txt").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")


def test_scan_package_accepts_valid_archive(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)

    result = scan_package(archive)

    assert result.archive == archive.resolve()
    assert result.entry_count == len(REQUIRED_ENTRIES)
    assert len(result.sha256) == 64


@pytest.mark.parametrize("name, payload", [
    ("share_codes/cache.bin", b"synthetic"),
    ("user-screenshot.png", b"synthetic"),
    ("private/desktop_ui.png", b"synthetic"),
    ("history.json", b"{}"),
    ("desktop_preferences.json", b"{}"),
    ("history.sqlite3", b"synthetic"),
    ("history.sqlite3-shm", b"synthetic"),
    ("history.sqlite3-wal", b"synthetic"),
    ("history.queue-lock", b"synthetic"),
    ("nested/HISTORY.QUEUE-LOCK-journal", b"synthetic"),
    ("settings.txt", _bearer_credential().encode()),
    ("settings.txt", _local_user_path().encode()),
    ("settings.txt", ("/" + "tmp/fixture-user/source.txt").encode()),
    ("usr/share/doc/uvd/settings.txt", ("/" + "tmp/fixture-user/source.txt").encode()),
])
def test_native_bundle_rejects_private_payloads(tmp_path, name, payload):
    file = tmp_path / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(payload)
    with pytest.raises(PackageScanError, match="forbidden data"):
        scan_native_bundle(tmp_path)


def test_queue_lock_rule_does_not_block_benign_documentation(tmp_path):
    name = "docs/history.queue-locking.md"
    data = b"Public documentation"
    scan_package(_write_package(tmp_path, extra_entries={name: data}))
    root = tmp_path / "package"
    doc = root / name
    doc.parent.mkdir(parents=True)
    doc.write_bytes(data)
    scan_native_bundle(root)
    assert scan_source_tree(root, [name]) == 1


def test_task_ui_assets_are_scoped_and_history_is_private(tmp_path):
    source = Path(__file__).resolve().parents[1]
    image = "assets/desktop_ui.png"
    license_file = "assets/LUCIDE-LICENSE.txt"
    assert scan_source_tree(source, [image, license_file]) == 2
    data = (source / image).read_bytes()
    archive = _write_package(tmp_path, extra_entries={"_internal/" + image: data})
    scan_package(archive)
    root = tmp_path / "package"
    for parent in ("opt/downloader/_internal", "App.app/Contents/Resources"):
        sheet = root / parent / image
        sheet.parent.mkdir(parents=True)
        sheet.write_bytes(data)
    scan_native_bundle(root)
    for name in ("history.sqlite3-wal", "history.queue-lock", "HISTORY.QUEUE-LOCK-journal", "desktop_preferences.json"):
        history = root / name
        history.write_bytes(b"test")
        with pytest.raises(PackageScanError, match="local task history"):
            scan_source_tree(root, [history.name])


def test_native_bundle_accepts_public_assets_and_rejects_external_symlink(tmp_path):
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "app_icon_v2_64.png").write_bytes(b"public icon")
    (root / "README.md").write_text("Public instructions", encoding="utf-8")
    scan_native_bundle(root)
    try:
        (root / "external").symlink_to(tmp_path)
    except OSError:
        pytest.skip("Symlinks not permitted")
    with pytest.raises(PackageScanError, match="external"):
        scan_native_bundle(root)


@pytest.mark.parametrize("message", [
    _bearer_credential().encode(),
    _local_user_path().encode(),
    b"/tmp/local/private",
    b"/dev/shm/private",
    b"file:///dev/shm/private",
    b"file://localhost/dev/shm/private",
    b"file://localhost/%64ev/shm/private",
    b"FILE:///run/../d%65v/shm/private",
    b"file:///%64ev/shm/../../public",
])
def test_native_bundle_scans_python_runtime_members(tmp_path, message):
    base = tmp_path / "_internal/base_library.zip"
    base.parent.mkdir()
    with ZipFile(base, "w") as archive:
        archive.writestr("encodings/utf_8.pyc", b"stock example: /dev/null\x00https://python.org/dev/peps/\x00")
    scan_native_bundle(tmp_path)
    with ZipFile(base, "a") as archive:
        archive.writestr("bad.pyc", message)
    with pytest.raises(PackageScanError, match="base_library.zip"):
        scan_native_bundle(tmp_path)


@pytest.mark.parametrize("unexpected", ["compressed", "symlink", "trailer"])
def test_native_bundle_requires_canonical_python_zip(tmp_path, unexpected):
    base = tmp_path / "_internal/base_library.zip"
    base.parent.mkdir()
    with ZipFile(base, "w") as archive:
        entry = ZipInfo("module.pyc")
        if unexpected == "compressed":
            entry.compress_type = ZIP_DEFLATED
        elif unexpected == "symlink":
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(entry, b"nonprivate example")
    if unexpected == "trailer":
        with base.open("ab") as stream:
            stream.write(b"unexpected trailing bytes")
    with pytest.raises(PackageScanError, match="base_library.zip"):
        scan_native_bundle(tmp_path)


@pytest.mark.parametrize("name", ["../outside.pyc", "media.mp4", "download_history/private.pyc", "module.pyc"])
def test_native_bundle_rejects_unexpected_python_zip_members_or_metadata(tmp_path, name):
    base = tmp_path / "Contents/Resources/base_library.zip"
    base.parent.mkdir(parents=True)
    with ZipFile(base, "w") as archive:
        entry = ZipInfo(name)
        if name == "module.pyc":
            entry.comment = b"unexpected metadata"
        archive.writestr(entry, b"nonprivate example")
    with pytest.raises(PackageScanError, match="base_library.zip"):
        scan_native_bundle(tmp_path)


def _elf64(payload: bytes) -> bytes:
    ident = b"\x7fELF\x02\x01\x01" + bytes(9)
    header = struct.pack("<HHIQQQI6H", 3, 62, 1, 0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    size = 120 + len(payload)
    segment = struct.pack("<II6Q", 1, 5, 0, 0, 0, size, size, 4096)
    return ident + header + segment + payload


def _macho64(payload: bytes) -> bytes:
    header = struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 6, 1, 72, 0, 0)
    size = 104 + len(payload)
    segment = struct.pack("<II16s4Q4I", 0x19, 72, b"__TEXT", 0, size, 0, size, 5, 5, 0, 0)
    return header + segment + payload


@pytest.mark.parametrize("name, builder", [
    ("fixture.so", _elf64),
    ("Contents/MacOS/UniversalVideoDownloader", _macho64),
    ("Contents/Frameworks/Python.framework/Versions/3.11/Python", _macho64),
])
def test_native_bundle_accepts_public_compiler_provenance_only_in_native_binaries(tmp_path, name, builder):
    binary = tmp_path / name
    binary.parent.mkdir(parents=True, exist_ok=True)
    path = b"/home/runner/work/_temp/SourceCode/Modules/example.c"
    binary.write_bytes(builder(path + b"\x00"))
    scan_native_bundle(tmp_path)
    (tmp_path / "guide.md").write_bytes(path)
    with pytest.raises(PackageScanError, match="guide.md"):
        scan_native_bundle(tmp_path)


@pytest.mark.parametrize("data", [
    b"/Users/local-person/private/one",
    b"/home/runner/work/_temp/SourceCode/../../../local-person/private",
    b"/home/runner/work/_temp/SourceCode//../../../local-person/private",
    b"/home/runner/work/_temp/SourceCode/name,with-punctuation/../../../private",
    b"/home/runner/work/_temp/SourceCode/name with spaces/../../../private",
    b"/home/runner/work/_temp/SourceCodeOther/private",
    b"C:" + b"/Users/sysadmin/build/v3.11.9/Modules/private",
    b"/mnt/example-volume/private",
    b"-I/mnt/example-volume/private",
    b"-isystem/projects/author/private",
    b"/Users/sysadmin/build/v3.11.9/Modules/_ssl/../other.h",
    _bearer_credential().encode(),
])
def test_public_provenance_does_not_mask_a_second_sensitive_item(tmp_path, data):
    binary = tmp_path / "fixture.so"
    binary.write_bytes(_macho64(
        b"/Users/runner/hostedtoolcache/Python/3.11.9/arm64/include\x00" + data + b"\x00"
    ))
    with pytest.raises(PackageScanError, match="fixture.so"):
        scan_native_bundle(tmp_path)


def test_public_provenance_does_not_apply_to_unloadable_binary_headers(tmp_path):
    path = b"/home/runner/work/_temp/SourceCode/one\x00"
    elf = _elf64(path)
    macho = _macho64(path)
    for fixture in (
        b"\xca\xfe\xba\xbe\x00\x00\x00=" + path,
        b"\xcf\xfa\xed\xfe" + path,
        b"\x7fELF" + path,
        elf[:64] + bytes(4) + elf[68:],
        macho[:80] + bytes(8) + macho[88:],
    ):
        (tmp_path / "fixture").write_bytes(fixture)
        with pytest.raises(PackageScanError, match="fixture"):
            scan_native_bundle(tmp_path)


def test_native_bundle_accepts_exact_upstream_openssl_header_path(tmp_path):
    path = release_verifier.PUBLIC_OPENSSL_HEADER.encode()
    (tmp_path / "_ssl.so").write_bytes(_macho64(path + b"\x00"))
    scan_native_bundle(tmp_path)


@pytest.mark.parametrize("path", [b"/private/local/one", b"/tmp/local/one", b"/Volumes/local/one"])
def test_extensionless_launcher_rejects_local_paths(tmp_path, path):
    exe = tmp_path / "UniversalVideoDownloader"
    exe.write_bytes(_macho64(path + b"\x00"))
    with pytest.raises(PackageScanError, match="UniversalVideoDownloader"):
        scan_native_bundle(tmp_path)


def test_only_cpython_runtime_can_contain_known_upstream_temp_strings(tmp_path):
    module = tmp_path / "python3__dot__11/lib-dynload/_ssl.cpython-311-darwin.so"
    module.parent.mkdir(parents=True)
    payload = b"/tmp/lto.o\x00" + release_verifier.CPYTHON_ZIPIMPORT_HELP.encode() + b"\x00"
    module.write_bytes(_macho64(payload))
    scan_native_bundle(tmp_path)
    module.write_bytes(_macho64(payload + b"/tmp/lto.o/../private\x00"))
    with pytest.raises(PackageScanError, match="_ssl"):
        scan_native_bundle(tmp_path)
    module.unlink()
    (tmp_path / "UniversalVideoDownloader").write_bytes(_macho64(payload))
    with pytest.raises(PackageScanError, match="UniversalVideoDownloader"):
        scan_native_bundle(tmp_path)


def test_upstream_documentation_exemption_requires_exact_hash(tmp_path, monkeypatch):
    docs = tmp_path / "_internal" / release_verifier.PUBLIC_YTDLP_METADATA
    docs.parent.mkdir(parents=True)
    example = b"Public usage: " + b"C:" + b"/MyVideos"
    monkeypatch.setattr(release_verifier, "PUBLIC_YTDLP_METADATA_SHA256", hashlib.sha256(example).hexdigest())
    docs.write_bytes(example)
    scan_native_bundle(tmp_path)
    docs.write_bytes(example + b"\nchanged")
    with pytest.raises(PackageScanError, match="METADATA"):
        scan_native_bundle(tmp_path)


def test_scan_package_rejects_missing_required_entry(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr("README.md", b"incomplete")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = archive.with_name("SHA256SUMS-v9.9.9.txt")
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")

    with pytest.raises(PackageScanError, match="missing required entries"):
        scan_package(archive)


def test_scan_package_rejects_checksum_mismatch(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    archive.with_name("SHA256SUMS-v9.9.9.txt").write_text(f"{'0' * 64}  {archive.name}\n", encoding="utf-8")

    with pytest.raises(PackageScanError, match="Checksum mismatch"):
        scan_package(archive)


def test_scan_package_rejects_missing_sibling_checksum(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    archive.with_name("SHA256SUMS-v9.9.9.txt").unlink()

    with pytest.raises(PackageScanError, match="Missing checksum file"):
        scan_package(archive)


@pytest.mark.parametrize(
    "entry",
    [
        "tasks/private.md",
        "CON.txt",
        "folder/LPT1.md",
        "Default/Cookies",
        "Default/Cookies ",
        "Default/Network/Cookies",
        "Default/History",
        "Default/History.",
        "Default/Local State",
        "Default/Login Data",
        "Profile 1/Web Data",
        "Default/Secure Preferences",
        "places.sqlite",
        "logins.json",
        "Local State",
        "logs/release.txt",
        "photo_archive/export.json",
        "photo_archive_app.py",
        "vemo_photo/core.py",
        "../outside.txt",
        "browser-extension/./private.txt",
        "browser-extension/manifest.json:backup",
        "download.part",
        "_internal/history.queue-lock",
        "_internal/desktop_preferences.json",
        "HISTORY.QUEUE-LOCK-journal",
    ],
)
def test_scan_package_rejects_private_or_transient_entries(tmp_path: Path, entry: str) -> None:
    archive = _write_package(tmp_path, extra_entries={entry: b"private"})

    with pytest.raises(PackageScanError, match="forbidden local data"):
        scan_package(archive)


def test_scan_package_rejects_credential_like_text(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"README.md": _credential_text().encode()})

    with pytest.raises(PackageScanError, match="credential-like text"):
        scan_package(archive)


def test_scan_package_rejects_modified_baidupcs_connector(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"BaiduPCS-Go.exe": b"modified connector"})

    with pytest.raises(PackageScanError, match="vendor-checksum"):
        scan_package(archive)


def test_scan_package_rejects_generic_bearer_credentials(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"runtime.bin": _bearer_credential().encode()})

    with pytest.raises(PackageScanError, match="credential-like text"):
        scan_package(archive)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le"])
def test_scan_package_rejects_embedded_local_user_paths(tmp_path: Path, encoding: str) -> None:
    archive = _write_package(tmp_path, extra_entries={"runtime.bin": _local_user_path().encode(encoding)})

    with pytest.raises(PackageScanError, match="local-path"):
        scan_package(archive)


def test_scan_package_rejects_private_drive_paths(tmp_path: Path) -> None:
    private_path = "D:\\" + "private\\release\\history.json"
    archive = _write_package(tmp_path, extra_entries={"runtime.bin": private_path.encode()})

    with pytest.raises(PackageScanError, match="local-path"):
        scan_package(archive)


def test_scan_package_rejects_workspace_paths_in_binary_payloads(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"runtime.bin": b"C:\\src\\release\\private.txt"})

    with pytest.raises(PackageScanError, match="local-path"):
        scan_package(archive)


@pytest.mark.parametrize(
    ("entry", "payload"),
    [
        ("_internal/python-runtime.dll", b"C:\\src\\cpython\\python.c"),
        ("_internal/vendor.dist-info/METADATA", br"C:\Users\<user name> and ${APPDATA}"),
    ],
)
def test_scan_package_allows_generic_upstream_build_paths_in_internal_runtime(
    tmp_path: Path,
    entry: str,
    payload: bytes,
) -> None:
    archive = _write_package(
        tmp_path,
        extra_entries={entry: payload},
    )

    assert scan_package(archive).archive == archive.resolve()


def test_scan_package_rejects_user_paths_in_internal_runtime_metadata(tmp_path: Path) -> None:
    archive = _write_package(
        tmp_path,
        extra_entries={"_internal/vendor.dist-info/METADATA": _local_user_path().encode()},
    )

    with pytest.raises(PackageScanError, match="local-path"):
        scan_package(archive)


def test_scan_package_rejects_arbitrary_absolute_paths_in_text(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"runtime.json": b'{"cache": "C:\\\\src\\\\private.txt"}'})

    with pytest.raises(PackageScanError, match="local-path"):
        scan_package(archive)


@pytest.mark.parametrize("entry", ["screenshot.png", "docs/screen-capture.jpg", "capture.webp"])
def test_scan_package_rejects_unapproved_captures(tmp_path: Path, entry: str) -> None:
    archive = _write_package(tmp_path, extra_entries={entry: b"not public release artwork"})

    with pytest.raises(PackageScanError, match="forbidden local data"):
        scan_package(archive)


def test_scan_package_rejects_oversized_text_entries(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"config": b"x" * (1024 * 1024 + 1)})

    with pytest.raises(PackageScanError, match="unsafe ZIP entries"):
        scan_package(archive)


@pytest.mark.parametrize("entry", ["config", ".env", "settings.bak"])
def test_scan_package_rejects_credential_like_extensionless_text(tmp_path: Path, entry: str) -> None:
    archive = _write_package(tmp_path, extra_entries={entry: _credential_text().encode()})

    with pytest.raises(PackageScanError, match="credential-like text"):
        scan_package(archive)


def test_scan_package_rejects_utf16_credential_like_text(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"config": _credential_text().encode("utf-16")})

    with pytest.raises(PackageScanError, match="credential-like text"):
        scan_package(archive)


def test_scan_package_rejects_utf32_credential_like_text(tmp_path: Path) -> None:
    archive = _write_package(tmp_path, extra_entries={"config": _credential_text().encode("utf-32")})

    with pytest.raises(PackageScanError, match="credential-like text"):
        scan_package(archive)


@pytest.mark.parametrize("encoding", ["utf-32-le", "utf-32-be"])
def test_scan_package_rejects_bomless_utf32_credential_like_text(tmp_path: Path, encoding: str) -> None:
    archive = _write_package(tmp_path, extra_entries={"config": _credential_text().encode(encoding)})

    with pytest.raises(PackageScanError, match="credential-like text"):
        scan_package(archive)


def test_scan_package_rejects_unsafe_directory_entries(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    with ZipFile(archive, "a") as zip_file:
        zip_file.writestr("../", b"")
    _rewrite_checksum(archive)

    with pytest.raises(PackageScanError, match="forbidden local data"):
        scan_package(archive)


def test_scan_package_rejects_private_archive_comments(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    with ZipFile(archive, "a") as zip_file:
        zip_file.comment = _bearer_credential().encode()
    _rewrite_checksum(archive)

    with pytest.raises(PackageScanError, match="Archive comment"):
        scan_package(archive)


def test_scan_package_rejects_duplicate_entries(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    with pytest.warns(UserWarning, match="Duplicate name"):
        with ZipFile(archive, "a") as zip_file:
            zip_file.writestr("README.md", b"duplicate")
    _rewrite_checksum(archive)

    with pytest.raises(PackageScanError, match="unsafe ZIP entries"):
        scan_package(archive)


@pytest.mark.parametrize(
    "alias",
    ["readme.md", "browser-extension//manifest.json", r"browser-extension\manifest.json"],
)
def test_scan_package_rejects_windows_path_collisions(tmp_path: Path, alias: str) -> None:
    archive = _write_package(tmp_path)
    with ZipFile(archive, "a") as zip_file:
        if "\\" in alias:
            entry = ZipInfo(alias)
            entry.filename = alias
            zip_file.writestr(entry, b"colliding content")
        else:
            zip_file.writestr(alias, b"colliding content")
    _rewrite_checksum(archive)

    with pytest.raises(PackageScanError, match="unsafe ZIP entries"):
        scan_package(archive)


def test_scan_package_rejects_symbolic_links(tmp_path: Path) -> None:
    archive = _write_package(tmp_path)
    link = ZipInfo("release-link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with ZipFile(archive, "a") as zip_file:
        zip_file.writestr(link, b"target")
    _rewrite_checksum(archive)

    with pytest.raises(PackageScanError, match="unsafe ZIP entries"):
        scan_package(archive)


def test_find_latest_package_uses_most_recent_archive(tmp_path: Path) -> None:
    older = _write_package(tmp_path, version="v1.0.0")
    time.sleep(0.001)
    newer = _write_package(tmp_path, version="v2.0.0")
    os.utime(older, (older.stat().st_atime, older.stat().st_mtime - 1))

    assert find_latest_package(tmp_path / "dist") == newer


def test_scan_source_tree_accepts_only_approved_product_images(tmp_path: Path) -> None:
    icon = tmp_path / "browser_extension" / "icon.png"
    icon.parent.mkdir()
    icon.write_bytes(b"public icon")
    readme = tmp_path / "README.md"
    readme.write_text("public documentation", encoding="utf-8")

    assert scan_source_tree(tmp_path, ["browser_extension/icon.png", "README.md"]) == 2

    capture = tmp_path / "release-screenshot.png"
    capture.write_bytes(b"private screenshot")
    with pytest.raises(PackageScanError, match="unapproved images"):
        scan_source_tree(tmp_path, ["browser_extension/icon.png", "release-screenshot.png"])


def test_scan_source_tree_rejects_absolute_user_paths(tmp_path: Path) -> None:
    config = tmp_path / "settings.json"
    config.write_text(_local_user_path(), encoding="utf-8")

    with pytest.raises(PackageScanError, match="absolute local user paths"):
        scan_source_tree(tmp_path, ["settings.json"])


def test_scan_source_tree_rejects_arbitrary_absolute_paths_in_text(tmp_path: Path) -> None:
    config = tmp_path / "settings.json"
    config.write_text(r"D:\src\release\private.txt", encoding="utf-8")

    with pytest.raises(PackageScanError, match="absolute local user paths"):
        scan_source_tree(tmp_path, ["settings.json"])


def test_release_metadata_is_consistent() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "browser_extension" / "manifest.json").read_text(encoding="utf-8"))
    version_info = (root / "assets" / "version_info.txt").read_text(encoding="utf-8")
    bridge_version_info = (root / "assets" / "bridge_version_info.txt").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    release_notes = (root / "RELEASE_NOTES.md").read_text(encoding="utf-8")
    build_script = (root / "build.ps1").read_text(encoding="utf-8")
    app_spec = (root / "UniversalVideoDownloader.spec").read_text(encoding="utf-8")
    release_workflow = (root / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")

    version = manifest["version"]
    assert f"ProductVersion', u'{version}'" in version_info
    assert f"FileVersion', u'{version}.0'" in version_info
    assert f"ProductVersion', u'{version}'" in bridge_version_info
    assert f"FileVersion', u'{version}.0'" in bridge_version_info
    assert "UniversalVideoDownloaderBridge.exe" in bridge_version_info
    assert f"v{version}" in readme
    assert f"## v{version}" in changelog
    assert f"# Universal Video Downloader v{version}" in release_notes
    assert "requirements-release.txt" in build_script
    assert "BaiduPCS-Go-v$connectorVersion-windows-x64.zip" in build_script
    assert "ce72b3155a710b7c4a2b15611c3aebd11a057d7cccf0529e7703bdde04f0aa30" in build_script
    assert "e44769b49156fa3f094431da87231021e6874b6519ea82da4b8af0637662576d" in build_script
    assert "--source-root" in build_script
    assert "EXCLUDED_DATA_SUFFIXES" in app_spec
    assert ".dist-info/delvewheel" in app_spec
    assert "for entry in a.datas" in app_spec
    bridge_spec = (root / "UniversalVideoDownloaderBridge.spec").read_text(encoding="utf-8")
    assert "bridge_version_info.txt" in bridge_spec
    assert "--require-hashes" in build_script
    release_requirements = (root / "requirements-release.txt").read_text(encoding="utf-8")
    assert release_requirements.count("--hash=sha256:") >= 24
    assert "curl-cffi==0.15.0" in release_requirements
    assert "rich==15.0.0" in release_requirements
    assert "markdown-it-py==4.2.0" in release_requirements
    assert "mdurl==0.1.2" in release_requirements
    assert "cffi==2.0.0" in release_requirements
    assert "pycparser==2.23" in release_requirements
    assert "('yt_dlp', 'curl_cffi')" in app_spec
    runtime_requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    third_party_notices = (root / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "curl-cffi==0.15.0" in runtime_requirements
    assert "curl_cffi / curl-impersonate" in third_party_notices
    assert "| BaiduPCS-Go v4.0.2 | Apache-2.0 |" in third_party_notices
    assert "| Rich | MIT |" in third_party_notices
    assert "| markdown-it-py | MIT |" in third_party_notices
    assert "| mdurl | MIT |" in third_party_notices
    assert "pytest==9.1.1" in release_requirements
    assert "ruff==0.15.22" in release_requirements
    assert 'test "$(git rev-parse FETCH_HEAD)" = "$GITHUB_SHA"' in release_workflow
    assert 'python3 tools/release_plan.py >> "$GITHUB_OUTPUT"' in release_workflow
    assert "fromJSON(needs.plan.outputs.matrix)" in release_workflow
    assert "python3 tools/release_plan.py --verify release" in release_workflow
    assert "Sign, notarize, and test macOS release" in release_workflow
    assert "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8" in release_workflow
    assert "subject-path: release/*" in release_workflow
    assert release_workflow.count("python -m pip install --require-hashes") == 2
    assert "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02" in release_workflow
    assert "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093" in release_workflow
    assert "needs: native-build" in release_workflow
    assert '$fileVersion = "$version.0"' in release_workflow
    assert '$binary.VersionInfo.ProductVersion -ne $version' in release_workflow
