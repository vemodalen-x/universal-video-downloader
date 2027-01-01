"""Offline discovery metadata and opt-in, single-frame previews for the native desktop."""

from __future__ import annotations

import http.client
import ipaddress
import os
import re
import operator
import socket
import ssl
import stat
import subprocess
import threading
import time
import tkinter as tk
from collections import Counter
from contextlib import closing, suppress
from pathlib import Path
from queue import Empty, Queue
from tkinter import ttk
from typing import Iterable
from urllib.parse import urlsplit

from desktop_ui import RAIL
from m3u8_core import DIRECT_VIDEO_EXTENSIONS, VideoCandidate, ffmpeg_capability


_SOURCES = {
    "youtube": "YouTube",
    "ytdlp": "网页媒体",
    "direct": "视频直链",
    "pikpak": "PikPak 分享",
    "baidupan": "百度网盘分享",
    "hls": "HLS",
}
_FORMATS = {s[1:] for s in DIRECT_VIDEO_EXTENSIONS} | {
    "m3u8", "ts", "m2ts", "mpg", "mpeg", "mp3", "m4a", "aac", "opus", "flac", "ogg", "wav",
}
_HEIGHTS = {"4k": 2160, "uhd": 2160, "8k": 4320, "fhd": 1080, "hd": 720}
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
_SENSITIVE = re.compile(
    r"(?i)https?[:_]|[?@=\\]|%[0-9a-f]{2}|://|(?:^|[^a-z])(?:token|auth|authorization|cookie|bearer|sig|signature|"
    r"password|passcode|pass_code|pwd|s_code|secret|api[_-]?key)(?:[^a-z]|$)|[a-z0-9_-]{32,}"
)


def _host(url: str) -> str:
    """Only a validated HTTP hostname may cross from an address into discovery text. @codex-comment"""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (parts.scheme in ("http", "https") and len(host) <= 253
                and _HOST.fullmatch(host) and not _SENSITIVE.search(host)):
            return host
    except ValueError:
        pass
    return ""


def _quality(resolution: str, height: int = 0) -> str:
    """Normalize dimensions and height-only labels without echoing arbitrary extractor text. @codex-comment"""
    value = resolution.strip().casefold()
    match = re.fullmatch(r"(?:[0-9]{1,5}\s*[x×]\s*)?([0-9]{1,5})(?:[pi][0-9]{0,3})?", value)
    if match:
        height = int(match[1])
    elif value in _HEIGHTS:
        height = _HEIGHTS[value]
    if not isinstance(height, int) or not 0 < height < 100000:
        return ""
    return f"{height}p"


def _format(value: str) -> str:
    ext = value.lower().lstrip(".")
    return ext.upper() if ext in _FORMATS else ""


def _container(candidate: VideoCandidate) -> str:
    if candidate.source_type == "baidupan":
        return "目录"
    if ext := _format(candidate.container):
        return ext
    if candidate.source_type == "hls":
        return "M3U8"
    if _host(candidate.url):
        return _format(Path(urlsplit(candidate.url).path).suffix)
    return ""


def _language(language: str) -> str:
    # Accept language codes, never extractor names, subtitle URLs or opaque track IDs.
    return language if re.fullmatch(r"[A-Za-z]{2,3}(?:[-_](?:[A-Za-z]{2,4}|[0-9]{3})){0,3}", language) else ""


def _search_fields(candidate: VideoCandidate) -> dict[str, str]:
    """Index public metadata, including alternative formats, but no address paths or query data. @codex-comment"""
    kind = candidate.source_type
    source = f"{kind} {_SOURCES[kind]}" if kind in _SOURCES else ""
    if kind == "ytdlp":
        source += " yt-dlp"
    if not _SENSITIVE.search(candidate.extractor):
        source += " " + candidate.extractor
    title = candidate.title.split(" / ", 1)[0]
    quality = {_quality(candidate.resolution)}
    formats = {_container(candidate)}
    for item in candidate.formats:
        quality.add(_quality(item.resolution, item.height))
        formats.add(_format(item.ext))
    if re.fullmatch(r"[0-9]{1,5}\s*[xX×]\s*[0-9]{1,5}", candidate.resolution):
        quality.add(candidate.resolution)
    languages = {_language(track.language) for track in candidate.subtitles}
    captions = ""
    if candidate.subtitles:
        captions = "字幕 有字幕 cc caption captions subtitle subtitles " + " ".join(languages)
        if any(track.automatic for track in candidate.subtitles):
            captions += " 自动字幕"
    return {
        "title": "" if _SENSITIVE.search(title) else title.casefold(),
        "source": source.casefold(),
        "host": f"{_host(candidate.source_url)} {_host(candidate.url)}",
        "quality": " ".join(quality).casefold(),
        "format": " ".join(formats).casefold(),
        "subtitle": captions.casefold(),
    }


_COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "=": operator.eq}


def _numeric_test(field, value):
    match = re.fullmatch(r"(<=|>=|<|>|=)?([0-9]{1,7})([smhp]?)", value)
    if not match or field not in {"duration", "height"}:
        return None
    symbol, size, unit = match.groups()
    if (field == "height" and unit not in {"", "p"}) or (field == "duration" and unit == "p"):
        return None
    limit = int(size) * {"m": 60, "h": 3600}.get(unit, 1)
    compare = _COMPARE[symbol or "="]

    def test(candidate, fields):
        actual = candidate.duration
        if field == "height":
            actual = max((int(p) for p in re.findall(r"\b([0-9]{1,5})p\b", fields["quality"])), default=0)
        return actual > 0 and compare(actual, limit)

    return test


def filter_candidates(candidates: Iterable[VideoCandidate], query: str) -> list[int]:
    """Return original indices matching all terms; a field: prefix narrows an individual term. @codex-comment"""
    terms = []
    for word in query.casefold().split():
        negative = word.startswith("-") and len(word) > 1
        if negative:
            word = word[1:]
        field, sep, value = word.partition(":")
        if not sep:
            field, value = "", word
        if not field and (value in _HEIGHTS or re.fullmatch(r"[0-9]{2,5}p", value)):
            field = "quality"
        if not field and value in {"字幕", "有字幕", "无字幕", "自动字幕", "cc", "caption", "captions", "subtitle", "subtitles"}:
            field = "subtitle"
        if value in _HEIGHTS and field == "quality":
            value = f"{_HEIGHTS[value]}p"
        terms.append((field, value, negative, _numeric_test(field, value)))

    def matches(fields: dict[str, str], field: str, value: str) -> bool:
        if not field:
            return any(value in text for text in fields.values())
        if field == "subtitle" and value == "无字幕":
            return not fields[field]
        if field == "quality" and value.endswith("p"):
            return value in fields[field].split()
        return bool(value) and value in fields.get(field, "")

    result = []
    for index, candidate in enumerate(candidates):
        if terms:
            fields = _search_fields(candidate)
            if any((test(candidate, fields) if test else matches(fields, field, value)) == negative
                   for field, value, negative, test in terms):
                continue
        result.append(index)
    return result


_MAX_BYTES = 8 * 1024 * 1024
_FETCH_SECONDS = 6
_DECODE_SECONDS = 6
_WIDTH, _HEIGHT = 448, 252
_VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".flv", ".ts", ".m2ts"}
_WORKERS = threading.BoundedSemaphore(2)


def _anonymous_video(url: str) -> bool:
    """Only anonymous direct video files. No signed URLs, explicit ports or userinfo. @codex-comment"""
    if len(url) > 2048:
        return False
    host = _host(url)
    if "." not in host or host.endswith((".local", ".internal", ".localhost")):
        return False
    parts = urlsplit(url)
    if url != f"{parts.scheme}://{host}{parts.path}" or not re.fullmatch(r"/[a-zA-Z0-9._~/-]+", parts.path):
        return False
    if "//" in parts.path or ".." in parts.path or _SENSITIVE.search(parts.path):
        return False
    return Path(parts.path).suffix.lower() in _VIDEO_SUFFIXES


def _direct_url(candidate: VideoCandidate) -> str:
    if candidate.source_type != "direct" or candidate.encrypted or not _anonymous_video(candidate.url):
        return ""
    return candidate.url


def _public_address(host: str) -> str:
    """Pin a single public IPv4 destination; never resolve the hostname again during connect. @codex-comment"""
    try:
        addresses = [ipaddress.IPv4Address(host)]
    except ValueError:
        records = socket.getaddrinfo(host + ".", None, socket.AF_INET, socket.SOCK_STREAM)
        addresses = [ipaddress.IPv4Address(record[4][0]) for record in records]
    for ip in addresses:
        # Also exclude the Azure platform IP and special-use ranges on older Python versions.
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or str(ip) == "168.63.129.16"
                or str(ip).startswith(("192.0.0.", "192.88.99."))):
            raise ValueError
    if not addresses:
        raise ValueError
    return str(addresses[0])


def _shutdown(sock: socket.socket) -> None:
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _fetch(url: str, cancelled: threading.Event) -> bytes:
    """One range request, no redirects, proxies, cookies or decompression. Bound slow streams too. @codex-comment"""
    if not _anonymous_video(url):
        raise ValueError
    deadline = time.monotonic() + _FETCH_SECONDS

    def remaining():
        seconds = deadline - time.monotonic()
        if cancelled.is_set() or seconds <= 0:
            raise TimeoutError
        return seconds

    parts = urlsplit(url)
    host = parts.hostname
    address = _public_address(host)
    secure = parts.scheme == "https"
    port = 443 if secure else 80
    with closing(http.client.HTTPConnection(address, port, timeout=remaining())) as connection:
        connection.connect()
        if secure:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs()
            connection.sock.settimeout(remaining())
            connection.sock = context.wrap_socket(connection.sock, server_hostname=host)
        # A socket timeout alone resets with each byte in a slow response.
        watchdog = threading.Timer(remaining(), _shutdown, args=(connection.sock,))
        watchdog.start()
        try:
            connection.request("GET", parts.path, headers={
                "Host": host, "Connection": "close", "Range": f"bytes=0-{_MAX_BYTES - 1}",
            })
            with connection.getresponse() as response:
                if (response.status not in (200, 206)
                        or response.getheader("Content-Encoding", "identity") != "identity"):
                    raise ValueError
                return response.read(_MAX_BYTES)
        finally:
            watchdog.cancel()


def _local_video(path: Path) -> bool:
    if os.name == "nt" and (os.path.isreserved(path) if hasattr(os.path, "isreserved") else path.is_reserved()):
        return False
    return (
        path.is_absolute() and not path.anchor.startswith(("\\\\", "//"))
        and path.suffix.lower() in _VIDEO_SUFFIXES
        and all(":" not in part and part != ".." for part in path.parts[1:])
    )


def _read_local(path: Path) -> bytes:
    """Read a bounded prefix of a regular local file, excluding links, reparse points and devices. @codex-comment"""
    if not _local_video(path):
        raise ValueError
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError
    if not stat.S_ISREG(info.st_mode):
        raise ValueError
    with path.open("rb") as stream:
        return stream.read(_MAX_BYTES)


def _demuxer(data: bytes) -> str:
    """Force a known binary container rather than probing arbitrary text or manifests. @codex-comment"""
    if data[4:8] == b"ftyp" and 8 <= int.from_bytes(data[:4], "big") <= len(data):
        return "mov"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if data.startswith(b"RIFF") and data[8:12] == b"AVI ":
        return "avi"
    if data.startswith(b"FLV\x01"):
        return "flv"
    if data[:377:188] == b"GGG" or data[4:389:192] == b"GGG":
        return "mpegts"
    raise ValueError


def _decode(executable: str, data: bytes) -> bytes:
    """Return exactly one fixed RGB raster, not an untrusted image file, to Tk. @codex-comment"""
    demuxer = _demuxer(data)
    command = [
        executable, "-nostdin", "-hide_banner", "-loglevel", "error", "-max_alloc", "67108864",
        "-protocol_whitelist", "pipe", "-f", demuxer, "-threads", "1", "-filter_threads", "1",
        "-max_pixels", "10000000", "-probesize", str(_MAX_BYTES), "-analyzeduration", "2000000",
        "-i", "pipe:0", "-map", "0:V:0", "-an", "-sn", "-dn", "-frames:v", "1",
        "-vf", f"scale={_WIDTH}:{_HEIGHT}:force_original_aspect_ratio=decrease,pad={_WIDTH}:{_HEIGHT}:(ow-iw)/2:(oh-ih)/2",
        "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ},
    ) as process:
        # On Windows communicate() can block writing stdin before it starts waiting with a timeout.
        watchdog = threading.Timer(_DECODE_SECONDS, process.kill)
        try:
            watchdog.start()
            pixels, _ = process.communicate(data, timeout=_DECODE_SECONDS)
        finally:
            watchdog.cancel()
            if process.poll() is None:
                process.kill()
    if process.returncode or len(pixels) != _WIDTH * _HEIGHT * 3:
        raise ValueError
    return f"P6\n{_WIDTH} {_HEIGHT}\n255\n".encode("ascii") + pixels


def _load_frame(source: Path | str, cancelled: threading.Event, results: Queue) -> None:
    """Worker boundary: never pass exceptions, Tk references or untrusted status text back. @codex-comment"""
    try:
        binary = Path(ffmpeg_capability().path)
        if not binary.is_absolute() or binary.name.lower() != ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"):
            results.put("未找到 FFmpeg，无法提取画面")
            return
        if cancelled.is_set():
            return
        data = _read_local(source) if isinstance(source, Path) else _fetch(source, cancelled)
        if not cancelled.is_set():
            results.put(_decode(str(binary), data))
    except Exception:
        results.put("无法提取画面，文件可能不可用或不支持预览")
    finally:
        _WORKERS.release()


def _duration(seconds: float) -> str:
    if not isinstance(seconds, (float, int)) or not 0 < seconds < 100000000:
        return "未知"
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _details(candidate: VideoCandidate) -> list[tuple[str, str]]:
    """Use only structured fields; omit free text, file names, IDs and playlist titles. @codex-comment"""
    index, count = candidate.playlist_index, candidate.playlist_count
    playlist = "单项"
    if isinstance(count, int) and 0 < count < 10000000:
        playlist = f"共 {count} 项"
        if isinstance(index, int) and 0 < index <= count:
            playlist = f"第 {index} 项，{playlist}"

    types = {(True, True): "音视频", (True, False): "视频", (False, True): "音频"}
    tracks = []
    for item in candidate.formats:
        kind = types.get((item.has_video, item.has_audio), "媒体")
        description = "  ·  ".join(filter(None, (_format(item.ext), _quality(item.resolution, item.height))))
        tracks.append((kind, description or "未知格式"))
    counts = Counter(kind for kind, _ in tracks)
    summary = "  ·  ".join(f"{kind} {number}" for kind, number in counts.items())
    languages = list(dict.fromkeys(
        (_language(item.language) or "未知") + (" (自动)" if item.automatic else "") for item in candidate.subtitles
    ))
    rows = [
        ("播放列表", playlist),
        ("可用轨道", summary or "未提供轨道详情"),
        ("字幕语言", "、".join(languages[:2]) or "未提供"),
    ]
    rows.extend(("", "、".join(languages[i:i + 2])) for i in range(2, len(languages), 2))
    return rows + tracks


class _Preview(tk.Toplevel):
    """The UI owns polling and image lifetime; workers operate only on values. @codex-comment"""

    def __init__(self, parent, candidate: VideoCandidate | None, path: Path | None):
        super().__init__(parent)
        self.withdraw()
        self.transient(parent.winfo_toplevel())
        self.title("媒体预览")
        self.resizable(False, False)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Destroy>", self._closed)
        self.poll_id = None
        self.cancelled = threading.Event()
        panel = ttk.Frame(self, padding=(22, 18), style="Surface.TFrame")
        panel.pack(fill="both", expand=True)
        header = ttk.Frame(panel)
        header.pack(fill="x", pady=(0, 14))
        if candidate is not None:
            kind = candidate.source_type
            title = _SOURCES.get(kind, "媒体")
            origin = _host(candidate.url) or _host(candidate.source_url) or "未知来源"
            self.source = _direct_url(candidate)
        else:
            kind = "direct"
            title = "本地视频"
            self.source = path if path and _local_video(path) else None
            origin = _format(path.suffix) if self.source else "不支持此文件类型"
        theme = getattr(parent, "theme", None)
        if theme:
            ttk.Label(header, image=theme.tile(kind)).pack(side="left", padx=(0, 12))
        ttk.Label(header, text=title, style="Section.TLabel").pack(anchor="w")
        ttk.Label(header, text=origin, style="Muted.TLabel", wraplength=_WIDTH - 58).pack(anchor="w")

        if self.source:
            background = ttk.Style(self).lookup("Rail.TFrame", "background") or RAIL
            stage = tk.Frame(panel, width=_WIDTH, height=_HEIGHT, bg=background)
            stage.pack(pady=(0, 12))
            self.picture = tk.Label(stage, bg=background, borderwidth=0, highlightthickness=0)
            self.picture.place(relwidth=1, relheight=1)
            self.status = ttk.Label(stage, background=background, style="Muted.TLabel")
            self.status.place(relx=0.5, rely=0.38, anchor="center")
            self.load = ttk.Button(stage, text="加载预览帧", style="Primary.TButton", command=self._start)
            self.load.place(relx=0.5, rely=0.5, anchor="center")
        elif candidate is not None:
            ttk.Label(panel, text="此来源仅提供媒体信息", style="Muted.TLabel").pack(anchor="w", pady=(0, 12))

        if candidate is not None:
            self._metadata(panel, candidate)
        close = ttk.Button(panel, text="关闭", command=self.destroy)
        close.pack(anchor="e", pady=(14, 0))
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        close.focus_set()
        if path and self.source:
            self._start()

    def _metadata(self, panel, candidate):
        metrics = ttk.Frame(panel)
        metrics.pack(fill="x", pady=(0, 12))
        for col, (name, value) in enumerate((
            ("画质", _quality(candidate.resolution) or "自动"),
            ("格式", _container(candidate) or "自动"),
            ("时长", _duration(candidate.duration)),
        )):
            metrics.columnconfigure(col, weight=1, uniform="metric")
            ttk.Label(metrics, text=name, style="Muted.TLabel").grid(row=0, column=col, sticky="w")
            ttk.Label(metrics, text=value, style="Section.TLabel").grid(row=1, column=col, sticky="w")
        ttk.Separator(panel).pack(fill="x")
        body = ttk.Frame(panel)
        body.pack(fill="x", pady=(6, 0))
        table = ttk.Treeview(body, columns=("label", "value"), show="", height=3, selectmode="none")
        table.column("label", width=92, stretch=False)
        table.column("value", width=_WIDTH - 114)
        rows = _details(candidate)
        for row in rows:
            table.insert("", "end", values=row)
        if len(rows) > 3:
            scroll = ttk.Scrollbar(body, command=table.yview)
            scroll.pack(side="right", fill="y")
            table.configure(yscrollcommand=scroll.set)
        table.pack(side="left", fill="x", expand=True)
        ttk.Separator(panel).pack(fill="x")

    def _start(self):
        if self.poll_id is not None:
            return
        if not _WORKERS.acquire(blocking=False):
            self._failure("其他预览正在加载，请稍后重试")
            return
        self.load.place_forget()
        self.status.configure(text="正在提取画面…")
        self.status.place_configure(rely=0.5)
        self.cancelled = threading.Event()
        self.results = Queue()
        self.deadline = time.monotonic() + _FETCH_SECONDS + _DECODE_SECONDS + 2
        try:
            threading.Thread(target=_load_frame, args=(self.source, self.cancelled, self.results), daemon=True).start()
        except RuntimeError:
            _WORKERS.release()
            self._failure("无法启动预览")
            return
        self.poll_id = self.after(50, self._poll)

    def _poll(self):
        self.poll_id = None
        try:
            result = self.results.get_nowait()
        except Empty:
            if time.monotonic() >= self.deadline:
                self.cancelled.set()
                self._failure("预览超时")
            else:
                self.poll_id = self.after(50, self._poll)
            return
        if isinstance(result, str):
            self._failure(result)
            return
        try:
            self.frame_image = tk.PhotoImage(master=self, data=result, format="PPM")
            self.picture.configure(image=self.frame_image)
            self.status.place_forget()
        except tk.TclError:
            self._failure("无法显示画面")

    def _failure(self, text):
        self.status.configure(text=text)
        self.status.place_configure(rely=0.38)
        self.load.configure(text="重试")
        self.load.place(relx=0.5, rely=0.58, anchor="center")

    def _closed(self, event):
        if event.widget is self:
            self.cancelled.set()
            self.frame_image = None
            self.source = None
            if self.poll_id:
                self.after_cancel(self.poll_id)
                self.poll_id = None


def show_preview(parent, candidate: VideoCandidate) -> tk.Toplevel:
    """Show discovery metadata now; only a separate button press may fetch a frame. @codex-comment"""
    return _Preview(parent, candidate, None)


def show_local_preview(parent, path: Path) -> tk.Toplevel:
    """Preview a completed video asynchronously without invoking a file association. @codex-comment"""
    return _Preview(parent, None, path)
