"""Planning, preflight and terminal checks shared by new and recovered transfers."""

from __future__ import annotations

import time
from pathlib import Path

from download_queue import _candidate_media_key
from m3u8_core import DIRECT_VIDEO_EXTENSIONS, DownloadRecord, HlsError, VideoCandidate, sanitize_file_name
from media_integrity import inspect_media


def checked_result(candidate: VideoCandidate, output: Path, result: tuple[str, dict], *,
                   expected_size: int = 0) -> tuple[str, dict]:
    """Validate a backend's final file before counting it. Never remove a suspect output."""
    state, detail = result
    if state not in {"completed", "subtitle_pending"} or candidate.source_type == "baidupan":
        return result
    actual = Path(detail.get("output") or output)
    report = inspect_media(actual, expected_size=expected_size)
    if not report.ok:
        return "failed", {"error": HlsError("媒体文件校验失败：" + report.message)}
    return result


def task_guidance(record: DownloadRecord) -> str:
    """Use the saved error category, without rendering raw provider messages or addresses."""
    code = record.error_code
    if record.status == "subtitle_pending":
        return "视频已保存。继续时只补下载缺失的字幕。"
    if record.status == "completed":
        return "可检查文件大小、容器和媒体轨道。"
    if code in {"access_denied", "no_match", "missing_source", "expired_url", "source_expired"}:
        return "重新打开原页面确认可播放，再更新链接。原有缓存会保留。"
    if code in {"disk_full", "drive_missing", "no_space", "permission_denied", "missing_path", "output_unwritable"}:
        return "检查可用空间、磁盘连接和目录写入权限。"
    if code in {"conflict", "output_conflict", "media_integrity", "changed_video"}:
        return "检查保存目录中的原文件。必要时更换文件名后重新下载。"
    if code in {"network_timeout", "network_unreachable", "server_error", "rate_limited"}:
        return "网络恢复后可继续。若频繁中断，尝试降低并发连接数。"
    if code.endswith(("code_required", "code_invalid")):
        return "单独继续此项，输入有效的分享提取码。"
    if record.status in {"interrupted", "stopped", "failed"}:
        return "继续时会重新核对来源并尝试复用续传缓存。"
    return ""


def _default_suffix_for_candidate(candidate: VideoCandidate) -> str:
    if candidate.source_type == "baidupan":
        return ""
    if candidate.source_type in {"youtube", "ytdlp"}:
        return ".mp4"
    if candidate.source_type in {"direct", "pikpak"}:
        if candidate.container:
            return "." + candidate.container.lstrip(".").lower()
        suffix = Path(candidate.url.split("?", 1)[0]).suffix.lower()
        return suffix if suffix else ".mp4"
    return ".ts"


def _deduplicate_candidates(candidates: list[VideoCandidate]) -> tuple[list[VideoCandidate], int]:
    """Keep the first occurrence of each stable media identity. @codex-comment"""

    unique: list[VideoCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        media_key = _candidate_media_key(candidate)
        if media_key in seen:
            continue
        seen.add(media_key)
        unique.append(candidate)
    return unique, len(candidates) - len(unique)


def _completed_media_keys(records: list[DownloadRecord]) -> set[str]:
    keys = set()
    for record in records:
        if record.status not in {"completed", "subtitle_pending"} or not record.media_key or not record.output_path:
            continue
        try:
            path = Path(record.output_path).expanduser()
            if record.source_type == "baidupan":
                if path.is_dir():
                    keys.add(record.media_key)
            elif path.is_file() and path.stat().st_size >= max(1, record.bytes_done):
                keys.add(record.media_key)
        except (OSError, RuntimeError):
            continue
    return keys


def _duplicate_queue_indices(
    queue: list[tuple[VideoCandidate, Path]],
    history_records: list[DownloadRecord],
) -> set[int]:
    """Find queue items backed by an existing target or an available completed-history output. @codex-comment"""

    completed_media = _completed_media_keys(history_records)
    duplicates: set[int] = set()
    for index, (candidate, output_path) in enumerate(queue):
        target_exists = candidate.source_type != "baidupan" and output_path.exists()
        if target_exists or _candidate_media_key(candidate) in completed_media:
            duplicates.add(index)
    return duplicates


class ProjectClaims:
    """Snapshot other projects' reservations on the Tk thread before dispatch. @codex-comment"""

    # Both backends derive more names from the stem, including <stem>.<language>.vtt
    # and <stem>.partial.ts. Recovery may not know all language codes until discovery.
    _templated = {"hls", "youtube", "ytdlp"}

    def __init__(self, records: list[DownloadRecord], *, resolved=False):
        self._resolved = resolved
        self.ids = {r.record_id for r in records}
        self.media = {r.media_key for r in records if r.media_key}
        self.paths: set[Path] = set()
        self.parents: set[Path] = set()
        self.templates: set[Path] = set()
        self.prefixes: set[Path] = set()
        for row in records:
            if row.output_path:
                path = Path(row.output_path) if resolved else self._target(Path(row.output_path))
                if row.source_type in self._templated and path.name:
                    self.templates.add(path.with_suffix(""))
                self.paths.add(path)
                self.parents.update(path.parents)
        for path in self.paths | self.parents:
            self.prefixes.update(self._prefixes(path))

    @staticmethod
    def _prefixes(path: Path):
        for i, char in enumerate(path.name):
            if char == "." and path.name[:i].strip("."):
                yield path.with_name(path.name[:i])

    @staticmethod
    def _target(path: Path) -> Path:
        try:
            return path.expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return path.absolute()

    def conflicts(self, media_key: str, output: Path, source_type: str, record_id: str = "") -> bool:
        if not self.ids:
            return False
        if record_id in self.ids or media_key and media_key in self.media:
            return True
        path = output if self._resolved else self._target(output)
        if path in self.paths or path in self.parents or not self.paths.isdisjoint(path.parents):
            return True
        if source_type in self._templated and path.name:
            stem = path.with_suffix("")
            if stem in self.templates or stem in self.prefixes:
                return True
        return bool(self.templates) and any(
            not self.templates.isdisjoint(self._prefixes(part)) for part in (path, *path.parents)
        )


def _filter_duplicate_queue(
    queue: list[tuple[VideoCandidate, Path]],
    history_records: list[DownloadRecord],
) -> tuple[list[tuple[VideoCandidate, Path]], int]:
    """Remove existing or already completed media while preserving queue order. @codex-comment"""

    duplicate_indices = _duplicate_queue_indices(queue, history_records)
    return (
        [item for index, item in enumerate(queue) if index not in duplicate_indices],
        len(duplicate_indices),
    )


def _available_output_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{path.stem}-{int(time.time())}{path.suffix}")


def _plan_output_paths(
    candidates: list[VideoCandidate],
    output_dir: Path,
    requested_file_name: str | None,
    avoid_existing: bool = True,
) -> list[tuple[VideoCandidate, Path]]:
    """Reserve unique file paths while mapping provider-managed directory jobs to their root. @codex-comment"""

    reserved: set[Path] = set()
    reserved_stems: set[Path] = set()
    templated_stems: set[Path] = set()
    next_suffix: dict[Path, int] = {}
    result: list[tuple[VideoCandidate, Path]] = []

    def taken(target, templated):
        stem = target.with_suffix("")
        return (target in reserved or stem in templated_stems or (templated and stem in reserved_stems)
                or (avoid_existing and target.exists()))

    for candidate in candidates:
        if candidate.source_type == "baidupan":
            result.append((candidate, output_dir))
            continue
        if len(candidates) == 1 and requested_file_name is not None:
            file_name = sanitize_file_name(requested_file_name, "video")
        else:
            file_name = sanitize_file_name(candidate.title.split(" / ", 1)[0], "video")
        if requested_file_name is None:
            # A remote title may contain a period without ending in a media extension.
            if Path(file_name).suffix.lower() not in DIRECT_VIDEO_EXTENSIONS | {".ts"}:
                suffix = _default_suffix_for_candidate(candidate)
                file_name += suffix if suffix in DIRECT_VIDEO_EXTENSIONS | {".ts"} else ".mp4"
        elif not Path(file_name).suffix:
            file_name += _default_suffix_for_candidate(candidate)
        path = output_dir / file_name
        # Distinct media extensions can still share a subtitle or remux target.
        templated = candidate.source_type in ProjectClaims._templated
        if taken(path, templated):
            for index in range(next_suffix.get(path, 1), len(reserved) + 1001):
                alternative = path.with_name(f"{path.stem} ({index}){path.suffix}")
                if not taken(alternative, templated):
                    next_suffix[path] = index + 1
                    path = alternative
                    break
            else:
                raise ValueError("同名文件过多，请更换目录。")
        reserved.add(path)
        reserved_stems.add(path.with_suffix(""))
        if templated:
            templated_stems.add(path.with_suffix(""))
        result.append((candidate, path))
    return result
