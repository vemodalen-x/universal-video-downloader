"""Verify a portable Universal Video Downloader release ZIP before publishing."""

from __future__ import annotations

import argparse
import hashlib
import io
import posixpath
import re
import stat
import struct
import subprocess
import sys
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath
from typing import Iterable
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZIP_STORED, ZipFile


PACKAGE_PATTERN = re.compile(r"^UniversalVideoDownloader-(v\d+\.\d+\.\d+)-windows-x64\.zip$")
REQUIRED_ENTRIES = frozenset(
    {
        "UniversalVideoDownloader.exe",
        "UniversalVideoDownloaderBridge.exe",
        "BaiduPCS-Go.exe",
        "BaiduPCS-Go-LICENSE.txt",
        "browser-extension/manifest.json",
        "install_browser_companion.ps1",
        "README.md",
        "RELEASE_NOTES.md",
        "CHANGELOG.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
    }
)
PINNED_VENDOR_BINARY_SHA256 = {
    "BaiduPCS-Go.exe": "e44769b49156fa3f094431da87231021e6874b6519ea82da4b8af0637662576d",
}
TEXT_ENTRY_SUFFIXES = frozenset(
    {
        ".bak",
        ".cfg",
        ".conf",
        ".css",
        ".html",
        ".ini",
        ".js",
        ".json",
        ".md",
        ".ps1",
        ".py",
        ".spec",
        ".toml",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
)
MAX_TEXT_ENTRY_SIZE = 1024 * 1024
FORBIDDEN_ENTRY = re.compile(
    r"(?i)(?:^|/)(?:\.vemo(?:/|$)|tasks(?:/|$)|logs?(?:/|$)|"
    r"photo_archive(?:[_.-]|/|$)|vemo_photo(?:/|$)|"
    r"(?:default|profile \d+|guest profile|system profile)(?:/|$)|"
    r"(?:login data|web data|secure preferences|visited links|network action predictor|top sites|favicons|shortcuts)"
    r"(?:(?:-(?:journal|wal|shm))|(?:\.(?:sqlite|json)(?:-(?:journal|wal|shm))?))?$|"
    r"(?:places|formhistory|permissions)\.sqlite(?:-(?:journal|wal|shm))?$|logins\.json$|key[0-9]\.db$|"
    r"(?:cookies?|history|local state)(?:(?:-(?:journal|wal|shm))|(?:\.(?:sqlite|txt|json)(?:-(?:journal|wal|shm))?))?$|"
    r"cookies?(?:\.(?:sqlite|txt|json)(?:[.-].*)?|$)|"
    r"history(?:\.(?:sqlite3?|json)(?:[.-].*)?|$)|local state$|"
    r"history\.queue-lock(?:[.-][^/]*)?(?:/|$)|desktop_preferences\.json(?:[.-].*)?$|"
    r"download_history(?:/|$)|.*\.(?:part|log)$)"
)
SECRET_MARKER = re.compile(
    r"(?i)(?:gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|xox[baprs]-[a-z0-9-]{20,}|"
    r"akia[0-9a-z]{16}|xsec_token\s*=\s*[a-z0-9_=-]{16,}|"
    r"authorization\s*[:=]\s*(?:bearer\s+)?[a-z0-9._~+/=-]{16,}|"
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret[_-]?key)\s*[:=]\s*['\"]?[a-z0-9._~+/=-]{16,})"
)
LOCAL_PATH_MARKER = re.compile(
    r"(?i)(?:(?:file:/+)?[a-z]:[\\/]+(?:users|documents|desktop|downloads|appdata|temp|private)[\\/]"
    r"[^\r\n\x00]+|/(?:users|home|var/folders)/[^\r\n\x00]+)"
)
WORKSPACE_PATH_MARKER = re.compile(
    r"(?i)(?:(?:file:/+)?[a-z]:[\\/]+(?:dev|projects?|repos?|src|workspaces?)[\\/][^\r\n\x00]+|"
    r"/(?:mnt|dev|projects?|repos?|src|workspaces?)/[^\r\n\x00]+)"
)
ABSOLUTE_TEXT_PATH_MARKER = re.compile(
    r"(?i)(?:(?:file:/+)?(?<![a-z0-9])[a-z]:[\\/][^\r\n\x00]+|"
    r"(?<![:a-z0-9])/(?:users|home|private|tmp|var/folders|volumes|mnt|workspaces?|repos?|src)/"
    r"[^\r\n\x00]+)"
)
VENDOR_PATH_TEMPLATE = re.compile(
    r"(?i)(?:[a-z]:[\\/]+users[\\/]+|/(?:users|home)/)"
    r"(?:<[^>\r\n]+>|%[a-z0-9_]+%|\$\{[a-z0-9_]+\})"
)
# Only public GitHub runner/compiler provenance; never a general "runner home" exemption.
PUBLIC_NATIVE_BUILD_PATH = re.compile(
    r"(?<![a-zA-Z0-9_:/\\])/(?:(?:home|Users)/runner/work/_temp/SourceCode|"
    r"Users/runner/hostedtoolcache/Python/3\.\d+\.\d+/(?:arm64|x64)|"
    r"(?:home|Users)/runner/work/universal-video-downloader/universal-video-downloader|"
    # Literal build prefix embedded in the official CPython 3.11.9 macOS installer.
    r"Users/sysadmin/build/v3\.11\.9)(?:/[\w.+-]+)*/?(?=\x00|\Z)",
    flags=re.ASCII,
)
PUBLIC_OPENSSL_HEADER = "/" "Users/sysadmin/build/v3.11.9/Modules/_ssl/../_ssl.h"
PUBLIC_CPYTHON_TEMP = re.compile(
    r"(?<![a-zA-Z0-9_:/\\])[/]tmp[/](?:lto\.o|_py/libraries/usr/local/include/openssl/err\.h)(?=\x00|\Z)"
)
CPYTHON_ZIPIMPORT_HELP = (
    "'/" "tmp/myimport.zip', or '/" "tmp/myimport.zip/mydirectory', if mydirectory is a"
)
CPYTHON_NATIVE_ENTRY = re.compile(
    r"(?:^|/)(?:libpython3\.11\.so\.1\.0|Python\.framework/Versions/3\.11/Python|"
    r"python3(?:\.|__dot__)11/lib-dynload/[a-zA-Z0-9_]+\.cpython-311-[a-zA-Z0-9_-]+\.so)$"
)
NATIVE_WORKSPACE_PATH = re.compile(
    r"(?i)(?:(?:-[ILFB]|-isystem|-iquote|-idirafter)|(?<![\w/]))"
    r"/(?:mnt|private|projects?|repos?|src|tmp|volumes|workspaces?)/[^\r\n\x00]+|"
    r"[a-z]:[\\/]+(?:dev|projects?|repos?|src|workspaces?)[\\/][^\r\n\x00]+"
)
FILE_URI = re.compile(r"""(?i)\bfile:[^\x00-\x20"'<>]+""")
RUNTIME_DEVICE_PATH = re.compile(r"(?<![\w/])[/]dev[/](?!null(?=\x00|\Z|', etc\.\)))[^\r\n\x00]+")
PUBLIC_YTDLP_METADATA = "yt_dlp-2026.7.4.dist-info/METADATA"
PUBLIC_YTDLP_METADATA_SHA256 = "2440052f5fb52e7b1d955ef52aa99120e0c63ebb605f53ef4e1424e4ac4c1daa"
SCREEN_CAPTURE_NAME = re.compile(r"(?i)(?:^|[/_.-])(?:screen(?:shot|capture)|capture)(?:[/_.-]|$)")
IMAGE_SUFFIXES = frozenset(
    {".avif", ".bmp", ".gif", ".heic", ".heif", ".ico", ".jpeg", ".jpg", ".jxl", ".png", ".svg", ".tif", ".tiff", ".webp"}
)
PACKAGE_APPROVED_IMAGES = frozenset(
    {
        "browser-extension/icon.png",
        "_internal/assets/app_brand_v2_40.png",
        "_internal/assets/desktop_ui.png",
        "_internal/assets/app_icon_v2.ico",
        "_internal/assets/app_icon_v2_64.png",
    }
)
SOURCE_APPROVED_IMAGES = frozenset(
    {
        "assets/app_brand_v2.png",
        "assets/app_brand_v2_40.png",
        "assets/desktop_ui.png",
        "assets/app_brand_v2_source.png",
        "assets/app_icon.ico",
        "assets/app_icon.png",
        "assets/app_icon_64.png",
        "assets/app_icon_v2.ico",
        "assets/app_icon_v2_64.png",
        "browser_extension/icon.png",
    }
)
SOURCE_PATH_FIXTURE_PREFIXES = (".vemo/", "enforcement/", "eval/", "tasks/", "tests/")
WINDOWS_UNSAFE_PATH_CHARACTERS = re.compile(r'[<>:"|?*\x00-\x1f]')
WINDOWS_RESERVED_DEVICE_NAME = re.compile(
    r"(?i)^(?:aux|clock\$|com[1-9\u00b9\u00b2\u00b3]|con|conin\$|conout\$|lpt[1-9\u00b9\u00b2\u00b3]|nul|prn)$"
)


class PackageScanError(ValueError):
    """Raised when a release archive fails a required safety or integrity check."""


@dataclass(frozen=True)
class PackageScanResult:
    archive: Path
    entry_count: int
    sha256: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checksum_path(archive: Path) -> Path:
    match = PACKAGE_PATTERN.fullmatch(archive.name)
    if not match:
        raise PackageScanError(f"Unsupported release archive name: {archive.name}")
    return archive.with_name(f"SHA256SUMS-{match.group(1)}.txt")


def _expected_checksum(checksum_path: Path, archive_name: str) -> str:
    if not checksum_path.is_file():
        raise PackageScanError(f"Missing checksum file: {checksum_path.name}")
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == archive_name:
            digest = parts[0].lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    raise PackageScanError(f"Checksum file does not declare {archive_name}")


def _normalized_entry_name(name: str) -> str:
    return name.replace("\\", "/")


def _is_unsafe_entry_name(name: str) -> bool:
    if name.startswith("/") or re.match(r"^[a-zA-Z]:", name):
        return True
    for part in name.split("/"):
        device_name = part.rstrip(" .").split(".", maxsplit=1)[0]
        if (
            part in {".", ".."}
            or part.rstrip(" .") != part
            or WINDOWS_UNSAFE_PATH_CHARACTERS.search(part)
            or WINDOWS_RESERVED_DEVICE_NAME.fullmatch(device_name)
        ):
            return True
    return False


def _windows_extraction_key(name: str) -> str:
    """Return the case-insensitive path key Windows extraction would use."""
    return str(PurePosixPath(name)).casefold()


def _should_scan_text(name: str) -> bool:
    suffix = Path(name).suffix.lower()
    return suffix in TEXT_ENTRY_SUFFIXES or not suffix


def _text_candidates(payload: bytes) -> list[str]:
    text_candidates = [payload.decode("utf-8", errors="ignore")]
    if payload.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        text_candidates.append(payload.decode("utf-32", errors="ignore"))
    elif payload.startswith((b"\xff\xfe", b"\xfe\xff")):
        text_candidates.append(payload.decode("utf-16", errors="ignore"))
    elif b"\x00" in payload:
        text_candidates.extend(
            [
                payload.decode("utf-32-le", errors="ignore"),
                payload.decode("utf-32-be", errors="ignore"),
                payload.decode("utf-16-le", errors="ignore"),
                payload.decode("utf-16-be", errors="ignore"),
            ]
        )
    return text_candidates


def _contains_secret_marker(payload: bytes) -> bool:
    return any(SECRET_MARKER.search(text) for text in _text_candidates(payload))


def _is_macho(payload: bytes) -> bool:
    byte_order = {b"\xcf\xfa\xed\xfe": "<", b"\xfe\xed\xfa\xcf": ">"}.get(payload[:4])
    if not byte_order or len(payload) < 32:
        return False
    cpu, _, file_type, count, length = struct.unpack_from(byte_order + "5I", payload, 4)
    if cpu not in {0x01000007, 0x0100000C} or file_type not in {2, 6, 8}:
        return False
    end = 32 + length
    if not count or not 0 < length <= len(payload) - 32 or count > length // 8:
        return False
    cursor = 32
    segment = False
    for _ in range(count):
        if cursor + 8 > end:
            return False
        command, size = struct.unpack_from(byte_order + "2I", payload, cursor)
        if size < 8 or size % 8 or cursor + size > end:
            return False
        if command == 0x19:
            if size < 72:
                return False
            offset, file_size = struct.unpack_from(byte_order + "2Q", payload, cursor + 40)
            section_count = struct.unpack_from(byte_order + "I", payload, cursor + 64)[0]
            if size != 72 + section_count * 80 or offset + file_size > len(payload):
                return False
            segment |= file_size > 0
        cursor += size
    return segment and cursor == end


def _is_native_executable(payload: bytes) -> bool:
    """Recognize the 64-bit native executable, library and bundle layouts we ship."""
    if payload.startswith(b"\x7fELF\x02\x01\x01") and len(payload) >= 64:
        kind, machine, version, _, offset = struct.unpack_from("<HHIQQ", payload, 16)
        header, entry, count = struct.unpack_from("<HHH", payload, 52)
        if not (
            kind in {2, 3} and machine == 62 and version == 1 and header == 64
            and entry == 56 and count > 0 and 64 <= offset <= len(payload) - entry * count
        ):
            return False
        for index in range(count):
            segment_type, _, start, _, _, file_size, memory_size = struct.unpack_from(
                "<II5Q", payload, offset + index * entry
            )
            if segment_type == 1 and 0 < file_size <= memory_size and start + file_size <= len(payload):
                return True
        return False
    if payload[:4] in {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"} and len(payload) >= 8:
        wide = payload[3] == 0xBF
        count = struct.unpack_from(">I", payload, 4)[0]
        size = 32 if wide else 20
        table_end = 8 + count * size
        if not 0 < count <= 16 or table_end > len(payload):
            return False
        for index in range(count):
            offset, length = struct.unpack_from(">QQ" if wide else ">II", payload, 16 + index * size)
            if offset < table_end or length < 32 or offset + length > len(payload):
                return False
            if not _is_macho(payload[offset:offset + length]):
                return False
        return True
    return _is_macho(payload)


def _contains_local_path_marker(
    payload: bytes,
    *,
    scan_all_text_paths: bool = False,
    scan_workspace_paths: bool = True,
    allow_path_templates: bool = False,
    native_binary_provenance: bool = False,
    cpython_runtime: bool = False,
) -> bool:
    markers = [LOCAL_PATH_MARKER]
    if scan_all_text_paths:
        markers.append(ABSOLUTE_TEXT_PATH_MARKER)
    elif scan_workspace_paths:
        markers.append(NATIVE_WORKSPACE_PATH if native_binary_provenance else WORKSPACE_PATH_MARKER)
    for text in _text_candidates(payload):
        candidate = VENDOR_PATH_TEMPLATE.sub("/vendor-placeholder", text) if allow_path_templates else text
        if native_binary_provenance:
            candidate = PUBLIC_NATIVE_BUILD_PATH.sub(
                lambda match: (
                    match[0]
                    if match[0] != PUBLIC_OPENSSL_HEADER and {"..", "."}.intersection(match[0].split("/"))
                    else "/public-build-provenance"
                ),
                candidate,
            )
            if cpython_runtime:
                candidate = PUBLIC_CPYTHON_TEMP.sub("/public-build-provenance", candidate)
                candidate = candidate.replace(CPYTHON_ZIPIMPORT_HELP, "/public-python-help")
        if any(marker.search(candidate) for marker in markers):
            return True
    return False


def _has_runtime_archive_marker(payload: bytes) -> bool:
    path_markers = (LOCAL_PATH_MARKER, NATIVE_WORKSPACE_PATH, RUNTIME_DEVICE_PATH)
    for text in _text_candidates(payload):
        if SECRET_MARKER.search(text) or any(marker.search(text) for marker in path_markers):
            return True
        for match in FILE_URI.finditer(text):
            try:
                path = unquote(urlsplit(match[0]).path).replace("\\", "/")
            except ValueError:
                continue
            if any(marker.search(path) for marker in path_markers):
                return True
            if path.startswith("/"):
                path = posixpath.normpath("/" + path.lstrip("/"))
                if any(marker.search(path) for marker in path_markers):
                    return True
    return False


def _is_clean_base_library(payload: bytes) -> bool:
    # PyInstaller writes a simple stored ZIP. A round trip verifies the local
    # headers and rejects hidden bytes before, between, or after the members.
    limit = 8 * 1024 * 1024
    if len(payload) > limit or _has_runtime_archive_marker(payload):
        return False
    try:
        canonical = io.BytesIO()
        with ZipFile(io.BytesIO(payload)) as archive, ZipFile(canonical, "w") as checked:
            entries = archive.infolist()
            if not entries or archive.comment or sum(entry.file_size for entry in entries) > limit:
                return False
            names: set[str] = set()
            for entry in entries:
                name = entry.filename
                if (
                    not re.fullmatch(r"(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.pyc", name)
                    or name.casefold() in names
                    or FORBIDDEN_ENTRY.search(name)
                    or SCREEN_CAPTURE_NAME.search(name)
                    or entry.extra or entry.comment
                    or name != entry.orig_filename
                    or entry.compress_type != ZIP_STORED
                    or entry.compress_size != entry.file_size
                    or stat.S_IFMT(entry.external_attr >> 16) not in {0, stat.S_IFREG}
                    or entry.external_attr & 0x10
                ):
                    return False
                names.add(name.casefold())
                data = archive.read(entry)
                if len(data) != entry.file_size or _has_runtime_archive_marker(data):
                    return False
                checked.writestr(copy(entry), data)
        return canonical.getvalue() == payload
    except (BadZipFile, OSError, RuntimeError):
        return False


def _is_approved_package_image(name: str) -> bool:
    return name in PACKAGE_APPROVED_IMAGES or name.startswith("_internal/_tk_data/images/")


def _is_unapproved_image(name: str, approved: frozenset[str]) -> bool:
    return Path(name).suffix.lower() in IMAGE_SUFFIXES and name not in approved


def _scan_entries(archive: ZipFile) -> list[str]:
    names: list[str] = []
    forbidden: list[str] = []
    markers: list[str] = []
    unsafe: list[str] = []
    seen_windows_names: set[str] = set()
    for entry in archive.infolist():
        name = _normalized_entry_name(entry.filename)
        if not name:
            continue
        windows_key = _windows_extraction_key(name)
        if windows_key in seen_windows_names:
            unsafe.append(f"duplicate-windows-path:{name}")
        seen_windows_names.add(windows_key)
        if entry.flag_bits & 0x1:
            unsafe.append(f"encrypted:{name}")
        mode = entry.external_attr >> 16
        if entry.create_system == 3 and stat.S_IFMT(mode) == stat.S_IFLNK:
            unsafe.append(f"symlink:{name}")
        if _is_unsafe_entry_name(name) or FORBIDDEN_ENTRY.search(name):
            forbidden.append(name)
        if SCREEN_CAPTURE_NAME.search(name):
            forbidden.append(name)
        if Path(name).suffix.lower() in IMAGE_SUFFIXES and not _is_approved_package_image(name):
            forbidden.append(name)
        if name.endswith("/"):
            continue
        names.append(name)
        payload = archive.read(entry)
        expected_vendor_digest = PINNED_VENDOR_BINARY_SHA256.get(name)
        if expected_vendor_digest:
            actual_vendor_digest = hashlib.sha256(payload).hexdigest()
            if actual_vendor_digest != expected_vendor_digest:
                unsafe.append(f"vendor-checksum:{name}")
            continue
        is_text = _should_scan_text(name)
        if is_text:
            if entry.file_size > MAX_TEXT_ENTRY_SIZE:
                unsafe.append(f"oversized-text:{name}")
        if _contains_secret_marker(payload):
            markers.append(name)
        is_internal_runtime = name.startswith("_internal/")
        if _contains_local_path_marker(
            payload,
            scan_all_text_paths=is_text and not is_internal_runtime,
            scan_workspace_paths=not is_internal_runtime,
            allow_path_templates=is_internal_runtime,
        ):
            unsafe.append(f"local-path:{name}")
    if forbidden:
        raise PackageScanError(f"Archive contains forbidden local data: {', '.join(sorted(forbidden))}")
    if markers:
        raise PackageScanError(f"Archive contains credential-like text: {', '.join(sorted(markers))}")
    if unsafe:
        raise PackageScanError(f"Archive contains unsafe ZIP entries: {', '.join(sorted(unsafe))}")
    return names


def _git_tracked_files(root: Path) -> list[str]:
    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise PackageScanError(f"Unable to enumerate tracked source files: {detail or 'git ls-files failed'}")
    return [item.decode("utf-8", errors="surrogateescape") for item in completed.stdout.split(b"\0") if item]


def scan_source_tree(root: Path, tracked_files: Iterable[str] | None = None) -> int:
    root = root.resolve()
    paths = list(tracked_files) if tracked_files is not None else _git_tracked_files(root)
    local_paths: list[str] = []
    markers: list[str] = []
    unapproved_images: list[str] = []
    for relative_name in paths:
        normalized = _normalized_entry_name(relative_name)
        path = root / relative_name
        if not path.is_file():
            continue
        if re.fullmatch(r"(?:history\.(?:sqlite3?|json|queue-lock)|desktop_preferences\.json)(?:[.-].*)?", path.name, re.I):
            raise PackageScanError(f"Source contains local task history: {normalized}")
        if _is_unapproved_image(normalized, SOURCE_APPROVED_IMAGES):
            unapproved_images.append(normalized)
        payload = path.read_bytes()
        if _contains_secret_marker(payload):
            markers.append(normalized)
        if not normalized.startswith(SOURCE_PATH_FIXTURE_PREFIXES) and _contains_local_path_marker(
            payload,
            scan_all_text_paths=_should_scan_text(normalized),
        ):
            local_paths.append(normalized)
    if unapproved_images:
        raise PackageScanError(f"Source contains unapproved images or captures: {', '.join(sorted(unapproved_images))}")
    if markers:
        raise PackageScanError(f"Source contains credential-like text: {', '.join(sorted(markers))}")
    if local_paths:
        raise PackageScanError(f"Source contains absolute local user paths: {', '.join(sorted(local_paths))}")
    return len(paths)


def scan_native_bundle(root: Path, *, allow_applications_link: bool = False) -> None:
    """Scan a fresh non-Windows payload before wrapping it in an installer."""
    root = root.resolve(strict=True)
    violations = []
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if FORBIDDEN_ENTRY.search(name) or SCREEN_CAPTURE_NAME.search(name) or any(
            part in {"share_codes", ".m3u8_resume", ".direct_resume", "browser_inbox.bin", ".DS_Store"}
            for part in path.relative_to(root).parts
        ):
            violations.append(name)
        if path.is_symlink():
            applications_link = allow_applications_link and name == "Applications" and path.readlink() == Path("/Applications")
            if not applications_link and not path.resolve().is_relative_to(root):
                violations.append(name)
            continue
        if Path(name).suffix.lower() in IMAGE_SUFFIXES:
            ui_sheet = ("/" + name).endswith(("/_internal/assets/desktop_ui.png", "/Contents/Resources/assets/desktop_ui.png"))
            if not ui_sheet and path.name not in {"universal-video-downloader.png", "app_icon_v2.ico", "app_brand_v2_40.png", "app_icon_v2_64.png"} and not any(
                segment in name for segment in ("/_tk_data/images/", "/tk8.6/images/", "/Tk.framework/")
            ):
                violations.append(name)
        if path.is_file():
            payload = path.read_bytes()
            if ("/" + name).endswith(("/_internal/base_library.zip", "/Contents/Resources/base_library.zip")):
                if not _is_clean_base_library(payload):
                    violations.append(name)
                continue
            public_vendor_docs = (
                name.endswith("/" + PUBLIC_YTDLP_METADATA)
                and hashlib.sha256(payload).hexdigest() == PUBLIC_YTDLP_METADATA_SHA256
            )
            native_binary = Path(name).suffix.lower() not in TEXT_ENTRY_SUFFIXES and _is_native_executable(payload)
            if _contains_secret_marker(payload) or _contains_local_path_marker(
                payload, scan_all_text_paths=_should_scan_text(name) and not (native_binary or public_vendor_docs),
                scan_workspace_paths=not public_vendor_docs,
                allow_path_templates=public_vendor_docs,
                native_binary_provenance=native_binary,
                cpython_runtime=bool(CPYTHON_NATIVE_ENTRY.search(name)),
            ):
                violations.append(name)
    if violations:
        raise PackageScanError(f"Native bundle contains forbidden data: {', '.join(sorted(set(violations)))}")


def scan_package(archive: Path) -> PackageScanResult:
    archive = archive.resolve()
    if not archive.is_file():
        raise PackageScanError(f"Release archive not found: {archive}")

    expected_checksum = _expected_checksum(_checksum_path(archive), archive.name)
    actual_checksum = _sha256(archive)
    if actual_checksum != expected_checksum:
        raise PackageScanError(f"Checksum mismatch for {archive.name}")

    with ZipFile(archive) as zip_file:
        if _contains_secret_marker(zip_file.comment) or _contains_local_path_marker(zip_file.comment):
            raise PackageScanError("Archive comment contains private or credential-like text")
        names = _scan_entries(zip_file)
    missing = sorted(REQUIRED_ENTRIES.difference(names))
    if missing:
        raise PackageScanError(f"Archive is missing required entries: {', '.join(missing)}")
    return PackageScanResult(archive=archive, entry_count=len(names), sha256=actual_checksum)


def find_latest_package(dist_dir: Path) -> Path:
    packages = [path for path in dist_dir.glob("UniversalVideoDownloader-v*-windows-x64.zip") if path.is_file()]
    if not packages:
        raise PackageScanError(f"No portable release archive found in: {dist_dir}")
    return max(packages, key=lambda path: (path.stat().st_mtime_ns, path.name))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", dest="archive", type=Path, help="Portable release ZIP to validate")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"), help="Directory to search when --zip is omitted")
    parser.add_argument("--source-root", type=Path, help="Git worktree to scan for private paths, credentials, and captures")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    try:
        tracked_count = scan_source_tree(args.source_root) if args.source_root else None
        archive = args.archive or find_latest_package(args.dist_dir)
        result = scan_package(archive)
    except PackageScanError as error:
        print(f"package-scan: FAIL: {error}", file=sys.stderr)
        return 1
    source_summary = f" tracked={tracked_count}" if tracked_count is not None else ""
    print(
        f"package-scan: PASS: archive={result.archive.name} entries={result.entry_count}"
        f" sha256={result.sha256}{source_summary}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
