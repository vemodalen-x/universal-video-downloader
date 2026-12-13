"""Serial download scheduling and stable media matching, independent of the GUI."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from m3u8_core import (
    DownloadRecord, EventCallback, VideoCandidate, classify_error, javrate_stream_identity,
    legacy_hls_playlist_url, media_identity_url, redact_url, sanitize_file_name,
)


HISTORY_RETRY_STATES = frozenset({"queued", "failed", "stopped", "interrupted", "subtitle_pending"})


def _history_source_url(candidate: VideoCandidate) -> str:
    """Return a query-free retry source, using a canonical YouTube ID path when available. @codex-comment"""

    media_id = candidate.media_id.strip()
    safe_media_id = bool(media_id) and len(media_id) <= 128 and all(character.isalnum() or character in "_-" for character in media_id)
    if candidate.source_type == "youtube" and safe_media_id:
        return f"https://youtu.be/{media_id}"
    return redact_url(candidate.source_url or candidate.url)


def _history_retry_source_available(record: DownloadRecord) -> bool:
    """Reject legacy retry sources whose essential query identity was removed. @codex-comment"""

    parsed = urlparse(record.source_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if record.source_type == "youtube":
        if host == "youtu.be":
            return bool(parsed.path.strip("/"))
        if host.endswith("youtube.com") and parsed.path.rstrip("/") == "/watch":
            return bool(parse_qs(parsed.query).get("v"))
    return True


def _history_retry_candidate_index(record: DownloadRecord, candidates: list[VideoCandidate]) -> int | None:
    """Match exact media identity first, then one unambiguous title/type fallback. @codex-comment"""

    if record.media_key:
        exact = [index for index, candidate in enumerate(candidates) if _candidate_media_key(candidate) == record.media_key]
        if len(exact) == 1:
            return exact[0]
        routes = [
            (index, javrate_stream_identity(candidate.source_url, candidate.url))
            for index, candidate in enumerate(candidates)
            if candidate.source_type == record.source_type == "hls"
            and _history_source_url(candidate) == record.source_url
        ]
        if any(identity for _, identity in routes) and record.output_path:
            old = legacy_hls_playlist_url(Path(record.output_path).expanduser(), record.media_key)
            identity = javrate_stream_identity(record.source_url, old)
            if identity:
                matches = [index for index, route in routes if route == identity]
                if len(matches) == 1:
                    return matches[0]
        return None

    title_matches = [
        index
        for index, candidate in enumerate(candidates)
        if candidate.source_type == record.source_type
        and sanitize_file_name(candidate.title.split(" / ", 1)[0], "video").casefold() == record.title.casefold()
    ]
    if len(title_matches) == 1:
        return title_matches[0]
    return None


def _candidate_media_key(candidate: VideoCandidate) -> str:
    """Hash a credential-free stable provider ID or media URL for duplicate detection. @codex-comment"""

    source_type = candidate.source_type.strip().lower() or "unknown"
    if source_type == "hls":
        route = javrate_stream_identity(candidate.source_url, candidate.url)
        if route:
            return hashlib.sha256(f"hls|route|{route}".encode("utf-8")).hexdigest()
    if candidate.media_id:
        identity = f"{source_type}|id|{candidate.media_id.strip()}"
    else:
        raw_url = candidate.source_url if source_type == "baidupan" else (candidate.url or candidate.source_url)
        normalized_url = media_identity_url(raw_url)
        identity = f"{source_type}|url|{normalized_url}"
        source_url = redact_url(candidate.source_url)
        if candidate.playlist_index and normalized_url == source_url:
            identity += f"|playlist-index|{candidate.playlist_index}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def recovery_plan(records: list[DownloadRecord]) -> list[DownloadRecord]:
    """Preserve enqueue order even after progress writes change the history sort order."""
    return sorted(
        (record for record in records if record.status in HISTORY_RETRY_STATES),
        key=lambda record: (record.queued_at or record.updated_at, record.batch_index),
    )


@dataclass(frozen=True)
class WorkItem:
    candidate: VideoCandidate
    output: Path
    record: DownloadRecord | None = None
    access_code: str = field(default="", repr=False)


class RecoveryIssue(Exception):
    """An item that needs human input or was deliberately skipped."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class RecoveryResolver:
    """Re-discover one source at a time and match only unambiguous saved identities."""

    def __init__(self, discover: Callable, codes, completed: set[str]):
        self.discover = discover
        self.codes = codes
        self.completed = completed
        self.source = ""
        self.candidates: list[VideoCandidate] = []
        self.by_key: dict[str, list[int]] = {}
        self.access_code = ""
        self.issue: RecoveryIssue | None = None

    def _load(self, source: str) -> None:
        self.source = source
        self.issue = None
        self.access_code = ""
        self.by_key.clear()
        self.candidates = []
        try:
            self.access_code = self.codes.read(source)
            self.candidates = self.discover(source, access_code=self.access_code)
            for index, candidate in enumerate(self.candidates):
                self.by_key.setdefault(_candidate_media_key(candidate), []).append(index)
        except Exception as exc:
            error = classify_error(exc)
            if self.access_code and error.code in {"pikpak_code_invalid", "baidupan_code_invalid"}:
                self.codes.forget(source, only_if=self.access_code)
            self.issue = RecoveryIssue(error.code, error.title + "。" + error.action, retryable=error.retryable)
            if error.retryable:
                # A transient discovery failure must not invalidate every item in this share.
                self.source = ""

    def resolve(self, record: DownloadRecord) -> WorkItem:
        if not record.output_path:
            raise RecoveryIssue("missing_path", "没有保存位置，请重新选择目录。")
        output = Path(record.output_path).expanduser()
        if record.status == "subtitle_pending":
            if not record.pending_subtitles:
                raise RecoveryIssue("missing_language", "缺少原字幕语言记录，请检查原任务。")
            if record.source_type != "hls" or not output.is_file() or not output.stat().st_size:
                raise RecoveryIssue("missing_video", "未找到已保存的视频，请检查原文件位置。")
            if record.bytes_done and output.stat().st_size != record.bytes_done:
                raise RecoveryIssue("changed_video", "视频大小已变化，已保留现有文件，请确认后再补字幕。")
        elif record.source_type != "baidupan" and output.exists():
            if not output.is_file() or not output.stat().st_size or output.stat().st_size < record.bytes_done:
                raise RecoveryIssue("conflict", "同名文件可能不完整，未覆盖。请检查文件或另选保存位置。")
            raise RecoveryIssue("skipped", "保存目录已有同名文件，未覆盖。")
        elif record.media_key and record.media_key in self.completed:
            raise RecoveryIssue("skipped", "此视频已有已完成的本地文件。")
        if not _history_retry_source_available(record) or "/REDACTED" in record.source_url:
            raise RecoveryIssue("missing_source", "原链接需要更新，请单独继续此任务。")
        if self.source != record.source_url:
            self._load(record.source_url)
        if self.issue:
            raise RecoveryIssue(self.issue.code, str(self.issue), retryable=self.issue.retryable)
        matches = self.by_key.get(record.media_key, [])
        if len(matches) == 1:
            index = matches[0]
        else:
            index = _history_retry_candidate_index(record, self.candidates)
        if index is None:
            raise RecoveryIssue("no_match", "无法确认原视频，缓存已保留。请单独继续并核对来源。")
        return WorkItem(self.candidates[index], output, record, self.access_code)


class SerialQueue:
    """Drive new and restored work with the same retry, cancellation and event contract."""

    def __init__(self, stop: threading.Event, emit: EventCallback, attempts: int, backoff: float):
        self.stop = stop
        self.emit = emit
        self.attempts = max(1, attempts)
        self.backoff = backoff

    def _resolve(self, resolver: RecoveryResolver, item: DownloadRecord, position: dict) -> WorkItem:
        number = 1
        while True:
            try:
                return resolver.resolve(item)
            except RecoveryIssue as issue:
                if not issue.retryable or number >= self.attempts or self.stop.is_set():
                    raise
                self.emit("queue_item_retry", {
                    **position, "message": str(issue), "attempt": number + 1, "max_attempts": self.attempts,
                })
                if self.stop.wait(min(5.0, self.backoff * number)):
                    raise
                number += 1

    def run(self, items: list[WorkItem] | list[DownloadRecord],
            attempt: Callable[[WorkItem], tuple[str, dict]], resolver: RecoveryResolver | None = None) -> None:
        total = len(items)
        totals = {"completed": 0, "failed": 0}
        stopped = False
        for index, item in enumerate(items, start=1):
            if self.stop.is_set():
                stopped = True
                break
            position = {"index": index, "total": total}
            if isinstance(item, DownloadRecord):
                assert resolver is not None
                position["record_id"] = item.record_id
                self.emit("queue_resolving", {**position, "title": item.title})
                try:
                    work = self._resolve(resolver, item, position)
                except Exception as exc:
                    if self.stop.is_set():
                        stopped = True
                        break
                    issue = exc if isinstance(exc, RecoveryIssue) else RecoveryIssue("unavailable", "无法读取原位置或重新解析来源。")
                    state = "skipped" if issue.code == "skipped" else "failed"
                    if item.status == "subtitle_pending":
                        state = "subtitle_pending"
                    self.emit("queue_unresolved", {**position, "code": issue.code, "message": str(issue)})
                    totals[state] = totals.get(state, 0) + 1
                    continue
                if self.stop.is_set():
                    stopped = True
                    break
            else:
                work = item
            self.emit("queue_item_started", {**position, "candidate": work.candidate, "output": str(work.output)})
            for number in range(1, self.attempts + 1):
                try:
                    state, detail = attempt(work)
                except Exception as exc:
                    state, detail = "failed", {"error": exc}
                if state != "failed":
                    break
                if self.stop.is_set():
                    state, detail = "stopped", {}
                    break
                if number == self.attempts or not classify_error(detail["error"]).retryable:
                    break
                self.emit("queue_item_retry", {
                    **position, **detail, "attempt": number + 1, "max_attempts": self.attempts,
                })
                if self.stop.wait(min(5.0, self.backoff * number)):
                    state, detail = "stopped", {}
                    break
            if state == "failed" and work.record and work.record.status == "subtitle_pending":
                state = "subtitle_pending"
                detail = {"output": str(work.output), "pending_subtitles": work.record.pending_subtitles}
            self.emit(f"queue_item_{state}", {**position, **detail})
            if state == "stopped":
                stopped = True
                break
            if resolver and work.record and state in {"completed", "subtitle_pending"} and work.record.media_key:
                resolver.completed.add(work.record.media_key)
            totals[state] = totals.get(state, 0) + 1
        self.emit("queue_finished", {**totals, "total": total, "stopped": stopped or self.stop.is_set()})
