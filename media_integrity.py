"""Bounded, read-only checks for completed media. No probing during downloads."""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from m3u8_core import _looks_like_media_document


@dataclass(frozen=True)
class MediaReport:
    ok: bool
    message: str
    detail: str
    size: int


class MediaIntegrityError(ValueError):
    """A completed output failed verification; preserve it for manual inspection."""


def _error_response(head: bytes) -> bool:
    """Recognize common error documents without decoding or displaying their contents. @codex-comment"""
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    return (
        _looks_like_media_document(text)
        or text.startswith((b"<head", b"<body", b"<title", b"<error", b"<script", b"ffconcat version"))
        or (text.startswith(b"<!--") and b"<html" in text)
        or bool(re.match(rb'[\[{]\s*[{"]', text))
        or bool(re.match(rb"http/\d(?:\.\d)?\s+[45]\d\d\b", text))
        or bool(re.match(
            rb"(?:[45]\d\d\s+)?(?:access ?denied|forbidden|unauthorized|not found|bad gateway|"
            rb"service unavailable|internal server error|gateway timeout|error\b)",
            text,
        ))
    )


def _truncated(head: bytes, size: int) -> bool:
    """Trust declared container boundaries, not filename extensions or a minimum byte count. @codex-comment"""
    if head[:4] == b"RIFF" and head[8:12] in {b"AVI ", b"WAVE"}:
        return int.from_bytes(head[4:8], "little") + 8 > size
    if head[4:8] in {b"ftyp", b"styp", b"mdat", b"moov", b"moof", b"wide"}:
        # Walk only complete ISO BMFF headers within the sample, never scan the payload.
        offset = 0
        while offset + 8 <= len(head):
            length = int.from_bytes(head[offset:offset + 4], "big")
            if length == 0:  # The box extends to EOF.
                break
            if length == 1:
                if offset + 16 > len(head):
                    return offset + 16 > size
                length = int.from_bytes(head[offset + 8:offset + 16], "big")
                if length < 16:
                    return True
            if length < 8 or offset + length > size:
                return True
            offset += length
    # Require multiple packet sync bytes before treating a file as MPEG-TS.
    return size % 188 != 0 and head[:377:188] == b"\x47" * 3


def _probe(path: Path, size: int) -> MediaReport:
    """Ask a local ffprobe for stream metadata only, with network protocols disabled. @codex-comment"""
    try:
        executable = shutil.which("ffprobe")
        if not executable:
            return MediaReport(True, "基础检查通过", "未找到 ffprobe，未检查音视频流。", size)
        result = subprocess.run(
            [executable, "-v", "error", "-protocol_whitelist", "file",
             "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mpegts,avi,mpeg,flv,asf,aac,mp3,ogg,wav,flac",
             "-show_entries", "stream=codec_type,width,height", "-of", "json", "-i", str(path.absolute())],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            shell=False, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(result.stdout) if result.returncode == 0 else None
    except subprocess.TimeoutExpired:
        return MediaReport(False, "媒体检查超时", "基础检查通过，但未能及时读取音视频流。", size)
    except (OSError, TypeError, ValueError, RecursionError):
        return MediaReport(False, "媒体检查未完成", "无法运行 ffprobe 或读取检查结果。", size)
    streams = data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list):
        return MediaReport(False, "媒体检查未完成", "ffprobe 无法识别文件或返回结果异常。", size)
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    if video:
        width, height = video.get("width"), video.get("height")
        detail = "检测到视频流。"
        if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
            detail = f"视频分辨率：{width} × {height}。"
        return MediaReport(True, "媒体检查通过", detail, size)
    if any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams):
        return MediaReport(True, "媒体检查通过", "检测到音频流，未发现视频流。", size)
    return MediaReport(False, "未发现音视频流", "请检查文件是否完整或重新选择媒体。", size)


def inspect_media(path: Path, *, expected_size: int = 0, probe: bool = False) -> MediaReport:
    """Inspect at most 4 KiB locally; positive sizes are exact bytes, probing is opt-in. @codex-comment"""
    size = 0
    try:
        if str(path).startswith(("\\\\", "//")):
            return MediaReport(False, "不是本地媒体文件", "请选择本机上的普通文件。", size)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            return MediaReport(False, "不是本地媒体文件", "请选择本机上的普通文件。", size)
        size = info.st_size
        if not size:
            return MediaReport(False, "文件为空", "没有下载到媒体内容。", size)
        if expected_size > 0 and size != expected_size:
            return MediaReport(False, "文件大小不符", f"预期 {expected_size} 字节，实际 {size} 字节。", size)
        with path.open("rb") as stream:
            head = stream.read(4096)
    except (OSError, ValueError):
        return MediaReport(False, "文件无法读取", "请确认文件存在并有读取权限。", size)
    if _error_response(head):
        return MediaReport(False, "不是媒体文件", "文件内容是网页、播放列表或错误响应。", size)
    if len(head) < min(size, 4096) or _truncated(head, size):
        return MediaReport(False, "媒体文件可能被截断", "文件长度与媒体结构不符，请检查下载是否完整。", size)
    if probe:
        return _probe(path, size)
    return MediaReport(True, "基础检查通过", "文件非空，未发现明显的内容或长度异常。", size)


def verify_download(path: Path, *, expected_size: int = 0) -> MediaReport:
    """Verify a completed file, never probing, deleting, or retrying a rejected output. @codex-comment"""
    report = inspect_media(path, expected_size=expected_size)
    if not report.ok:
        raise MediaIntegrityError(f"媒体文件校验失败：{report.message}。{report.detail}")
    return report
