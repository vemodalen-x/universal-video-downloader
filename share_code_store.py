from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from browser_companion import _dpapi_protect, _dpapi_unprotect
from m3u8_core import _looks_like_baidupan_share_url, _looks_like_pikpak_share_url


_MAGIC = b"UVDS1"
_MAX_BLOB_BYTES = 8192


def _share_key(url: str) -> bytes:
    """Key a credential by provider and share ID, not by media, query or output path."""
    try:
        parsed = urlsplit(url.strip())
        if parsed.netloc.lower() != parsed.hostname:
            return b""
        if _looks_like_baidupan_share_url(url):
            provider = "baidupan"
        elif _looks_like_pikpak_share_url(url):
            provider = "pikpak"
        else:
            return b""
    except ValueError:
        return b""
    share_id = [part for part in parsed.path.split("/") if part][1]
    return hashlib.sha256(f"uvd-share-code-v1:{provider}:{share_id}".encode("ascii")).digest()


class ShareCodeStore:
    """Local, current-user DPAPI storage with no plaintext or cross-platform fallback."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @staticmethod
    def supports(url: str) -> bool:
        return os.name == "nt" and bool(_share_key(url))

    def read(self, url: str) -> str:
        key = _share_key(url) if os.name == "nt" else b""
        return self._read(key) if key else ""

    def _read(self, key: bytes) -> str:
        try:
            with (self.root / f"{key.hex()}.bin").open("rb") as file:
                blob = file.read(_MAX_BLOB_BYTES + 1)
            if len(blob) > _MAX_BLOB_BYTES or not blob.startswith(_MAGIC):
                return ""
            data = _dpapi_unprotect(blob[len(_MAGIC):])
            if data.startswith(key):
                code = data[len(key):].decode("utf-8")
                return code if 0 < len(code) <= 128 else ""
        except (OSError, ValueError):
            pass
        return ""

    def remember(self, url: str, code: str) -> bool:
        key = _share_key(url) if os.name == "nt" else b""
        if not key or not 0 < len(code) <= 128:
            return False
        if self._read(key) == code:
            return True
        temporary = None
        try:
            encrypted = _MAGIC + _dpapi_protect(key + code.encode("utf-8"))
            if len(encrypted) > _MAX_BLOB_BYTES:
                return False
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.root, suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(encrypted)
            temporary.replace(self.root / f"{key.hex()}.bin")
            return True
        except (OSError, ValueError):
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def forget(self, url: str, *, only_if: str | None = None) -> bool:
        key = _share_key(url) if os.name == "nt" else b""
        if not key:
            return False
        try:
            if only_if is None or self._read(key) == only_if:
                (self.root / f"{key.hex()}.bin").unlink(missing_ok=True)
            return True
        except OSError:
            return False
