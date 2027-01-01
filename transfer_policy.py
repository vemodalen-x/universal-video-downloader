"""Ordering and archive destinations for newly selected downloads."""

from __future__ import annotations

import re
import stat
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from m3u8_core import VideoCandidate


_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])", re.IGNORECASE)
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _reserved(name: str) -> bool:
    """Windows device names remain reserved before a space or extension. @codex-comment"""
    return bool(_DEVICE.fullmatch(name.partition(".")[0].rstrip()))


def _host_folder(candidate: VideoCandidate) -> str:
    """Use one bounded hostname component, never URL credentials, paths or queries. @codex-comment"""
    for url in (candidate.source_url, candidate.url):
        try:
            host = urlsplit(url).hostname
        except ValueError:
            continue
        if host:
            name = re.sub(r"[^\w.-]+", "_", host)[:64].strip(".")
            if name:
                return "_" + name if _reserved(name) else name
    return "unknown"


def _check_path(path: Path, *, directory: bool) -> None:
    """Inspect existing components without following links, including Windows junctions. @codex-comment"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError:
        raise ValueError("无法检查归档路径，请另选保存位置。") from None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("归档路径不能包含符号链接或重解析点。")
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("归档路径类型冲突，请另选保存位置。")


def _archive_path(output: Path, folder: str, checked: set[Path]) -> Path:
    """Validate one new level below the selected parent without creating or renaming files. @codex-comment"""
    name = output.name
    if not name or _INVALID.search(name) or name.endswith((" ", ".")) or _reserved(name):
        raise ValueError("归档文件名或路径无效，请检查保存位置。")
    target = output.parent / folder / name
    if ".." in target.parts or target.parent.parent != output.parent or target.parent.name != folder:
        raise ValueError("归档路径超出保存位置。")
    for parent in reversed(target.absolute().parents):
        if parent not in checked:
            _check_path(parent, directory=True)
            checked.add(parent)
    _check_path(target, directory=False)
    return target


def recheck_destination(path: Path) -> None:
    """Check again at dispatch: a scheduled folder might have been replaced. @codex-comment"""
    for parent in reversed(path.absolute().parents):
        _check_path(parent, directory=True)
    _check_path(path, directory=False)


def plan_queue(
    queue: list[tuple[VideoCandidate, Path]], *, order: str = "source", archive: str = "none"
) -> list[tuple[VideoCandidate, Path]]:
    """Plan fresh work before duplicate filtering; leave provider-managed Baidu slots intact. @codex-comment"""
    if order not in {"source", "title", "shortest"} or archive not in {"none", "host", "date", "host_date", "type"}:
        raise ValueError("无效的队列顺序或归档方式。")
    if order == "source" and archive == "none":
        return list(queue)

    planned = [entry for entry in queue if entry[0].source_type != "baidupan"]
    if order == "title":
        planned.sort(key=lambda item: item[0].title.casefold())
    elif order == "shortest":
        planned.sort(key=lambda item: item[0].duration if item[0].duration > 0 else float("inf"))

    if archive != "none":
        day = date.today().isoformat()

        def folder(candidate):
            if archive == "date":
                return day
            if archive == "type":
                return {"hls": "HLS", "direct": "HTTP", "pikpak": "PikPak", "youtube": "YouTube",
                        "ytdlp": "yt-dlp"}.get(candidate.source_type, "Other")
            host = _host_folder(candidate)
            return f"{day}_{host}" if archive == "host_date" else host

        checked: set[Path] = set()
        planned = [(candidate, _archive_path(path, folder(candidate), checked))
                   for candidate, path in planned]

    if len(planned) == len(queue):
        return planned
    remaining = iter(planned)
    return [entry if entry[0].source_type == "baidupan" else next(remaining) for entry in queue]
