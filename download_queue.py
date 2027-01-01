"""Serial download scheduling and stable media matching, independent of the GUI."""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from m3u8_core import (
    DownloadRecord, EventCallback, VideoCandidate, classify_error, javrate_stream_identity,
    legacy_hls_playlist_url, media_identity_url, redact_sensitive_text, redact_url, sanitize_file_name,
)


HISTORY_RETRY_STATES = frozenset({"queued", "failed", "stopped", "interrupted", "subtitle_pending"})
_SIGNED_FIELDS = frozenset({
    "token", "access_token", "auth", "signature", "sig", "sign", "expires", "expiry", "exp",
    "policy", "key-pair-id", "hmac", "hdnts", "hdnea", "x-amz-signature", "x-goog-signature",
})
_ACCESS_RESTRICTED = re.compile(
    r"登录|登入|登錄|会员|权限|验证|提取码|禁止|无权|会话|订阅|付费|"
    r"\b(?:log[ -]?in|sign[ -]?in|session|authentication|unauthorized|captcha|drm|cloudflare|"
    r"account|cookie|password|license|"
    r"members[ -]only|subscription|permission denied|access ?denied|not allowed|disallowed)\b",
    re.I,
)
_EXPIRED = re.compile(
    r"(?:签名|链接|地址|令牌|token|url)(?:已经|已)?(?:过期|失效)|"
    r"\b(?:(?:url|link|token|signature|request)(?: (?:is|has))?[ _-]?expired|"
    r"expired[ _-]?(?:token|signature|link|url))\b", re.I,
)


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
    """Never infer a generic direct or HLS resource from a title or a lossy old key. @codex-comment"""

    if record.media_key:
        exact = [index for index, candidate in enumerate(candidates) if _candidate_media_key(candidate) == record.media_key]
        if len(exact) == 1:
            match = candidates[exact[0]]
            if record.source_type in {"direct", "hls"} and (
                match.source_type != record.source_type or _history_source_url(match) != record.source_url
            ):
                return None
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

    if record.source_type in {"direct", "hls"}:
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


@dataclass
class _EventCandidate(VideoCandidate):
    """Carry the original history key without exposing signed URLs to queue listeners."""

    media_key: str = ""


def _candidate_media_key(candidate: VideoCandidate) -> str:
    """Hash a credential-free stable provider ID or media URL for duplicate detection. @codex-comment"""

    if isinstance(candidate, _EventCandidate):
        return candidate.media_key
    source_type = candidate.source_type.strip().lower() or "unknown"
    if source_type == "hls":
        route = javrate_stream_identity(candidate.source_url, candidate.url)
        if route:
            return hashlib.sha256(f"hls|route|{route}".encode("utf-8")).hexdigest()
    if source_type in {"direct", "hls"}:
        # A legacy bare URL may also represent a version selector discarded by the old parser.
        # Version every generic identity, including bare URLs. Keep provider IDs on their own path.
        url = media_identity_url(candidate.url or candidate.source_url)
        identity = repr(("generic-v2", source_type, url, candidate.media_id.strip(), candidate.playlist_index))
    elif candidate.media_id:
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
        key=lambda record: (record.queue_rank or float("inf"), record.queued_at or record.updated_at, record.batch_index),
    )


@dataclass(frozen=True)
class WorkItem:
    candidate: VideoCandidate
    output: Path
    record: DownloadRecord | None = None
    access_code: str = field(default="", repr=False)


def _web_url(url: str) -> bool:
    """Only revisit intact HTTP(S) locations without embedded credentials. @codex-comment"""
    try:
        parsed = urlparse(url)
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None
                    and parsed.port != 0 and "/REDACTED" not in parsed.path and "\\" not in url
                    and not any(c.isspace() for c in url))
    except ValueError:
        return False


def _can_refresh(work: WorkItem) -> bool:
    """Only use a distinct source page, and never override a missing or changed saved identity. @codex-comment"""
    candidate = work.candidate
    if (not _web_url(candidate.source_url) or not _web_url(candidate.url)
            or candidate.source_url == candidate.url):
        return False
    record = work.record
    return not record or (record.source_url == candidate.source_url and record.source_type == candidate.source_type
                          and record.media_key == _candidate_media_key(candidate))


def _expiry_error(candidate: VideoCandidate, error: object, reason: str) -> bool:
    """Recognize explicit expiry or rejection of a URL with known signing fields. @codex-comment"""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if not status:
        match = re.search(r"\b(?:HTTP(?: Error)?|status(?: code)?)\s*[:=]?\s*(\d{3})\b"
                          r"|\b(401|403|410) (?:Client Error|Unauthorized|Forbidden|Gone)\b", reason, re.I)
        if match:
            status = int(match[1] or match[2])
    if status not in {None, 403, 404, 410}:
        return False
    if _EXPIRED.search(reason):
        return True
    if status not in {403, 410} and not re.fullmatch(r"expired[.。]?", reason.strip(), re.I):
        return False
    if not _web_url(candidate.url):
        return False
    query = parse_qs(urlparse(candidate.url).query)
    return any(key.lower() in _SIGNED_FIELDS for key in query)


def _rediscover(discover: Callable, work: WorkItem) -> WorkItem | None:
    """Match a changed link strictly; never use title fallback or send a share code. @codex-comment"""
    old = work.candidate
    source = old.source_url
    key = _candidate_media_key(old)
    matches = [candidate for candidate in discover(source) if _candidate_media_key(candidate) == key]
    if len(matches) != 1:
        return None
    fresh = matches[0]
    if (fresh.source_type != old.source_type or fresh.source_url != source or not _web_url(fresh.url)
            or fresh.url.partition("#")[0] == old.url.partition("#")[0]):
        return None
    return replace(work, candidate=fresh)


class RecoveryIssue(Exception):
    """An item that needs human input or was deliberately skipped."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(repr=False)
class _Discovery:
    lock: threading.Lock = field(default_factory=threading.Lock)
    candidates: list[VideoCandidate] = field(default_factory=list)
    by_key: dict[str, list[int]] = field(default_factory=dict)
    access_code: str = ""
    ready: bool = False
    issue: RecoveryIssue | None = None


class RecoveryResolver:
    """Share discovery per source, without blocking unrelated media behind a slow page."""

    def __init__(self, discover: Callable, codes, completed: set[str]):
        self.discover = discover
        self.codes = codes
        self.completed = completed
        self._lock = threading.Lock()
        self._sources: OrderedDict[str, _Discovery] = OrderedDict()

    def _load(self, source: str, page: _Discovery) -> None:
        try:
            page.access_code = self.codes.read(source)
            page.candidates = self.discover(source, access_code=page.access_code)
            for index, candidate in enumerate(page.candidates):
                page.by_key.setdefault(_candidate_media_key(candidate), []).append(index)
        except Exception as exc:
            error = classify_error(exc)
            if page.access_code and error.code in {"pikpak_code_invalid", "baidupan_code_invalid"}:
                self.codes.forget(source, only_if=page.access_code)
            page.issue = RecoveryIssue(error.code, error.title + "。" + error.action, retryable=error.retryable)
        page.ready = True

    def _page(self, source: str) -> _Discovery:
        with self._lock:
            page = self._sources.setdefault(source, _Discovery())
            self._sources.move_to_end(source)
            if len(self._sources) > 8:
                oldest = next((key for key, item in self._sources.items() if item.ready and key != source), None)
                if oldest:
                    del self._sources[oldest]
        with page.lock:
            if not page.ready:
                self._load(source, page)
            if page.issue:
                if page.issue.retryable:
                    with self._lock:
                        if self._sources.get(source) is page:
                            del self._sources[source]
                raise RecoveryIssue(page.issue.code, str(page.issue), retryable=page.issue.retryable)
            return page

    def mark_completed(self, key: str):
        with self._lock:
            self.completed.add(key)

    def resolve(self, record: DownloadRecord) -> WorkItem:
        with self._lock:
            already_completed = record.media_key in self.completed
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
        elif record.media_key and already_completed:
            raise RecoveryIssue("skipped", "此视频已有已完成的本地文件。")
        if not _history_retry_source_available(record) or "/REDACTED" in record.source_url:
            raise RecoveryIssue("missing_source", "原链接需要更新，请单独继续此任务。")
        page = self._page(record.source_url)
        matches = page.by_key.get(record.media_key, [])
        if len(matches) == 1:
            index = matches[0]
        else:
            index = _history_retry_candidate_index(record, page.candidates)
        if index is None:
            raise RecoveryIssue("no_match", "无法确认原视频，缓存已保留。请单独继续并核对来源。")
        return WorkItem(page.candidates[index], output, record, page.access_code)


class SerialQueue:
    """Drive new and restored work with the same retry, cancellation and event contract."""

    def __init__(self, stop: threading.Event, emit: EventCallback, attempts: int, backoff: float,
                 *, discover: Callable | None = None):
        self.stop = stop
        self.emit = emit
        self.attempts = max(1, attempts)
        self.backoff = backoff
        self.discover = discover

    def _retry(self, position: dict, number: int, detail: dict) -> bool:
        """Use a longer interruptible backoff for a throttled source."""
        slow = detail.get("code") in {"rate_limited", "server_error"}
        delay = min(30.0 if slow else 5.0, self.backoff * (2 ** min(number, 6) if slow else number))
        self.emit("queue_item_retry", {
            **position, **detail, "attempt": number + 1, "max_attempts": self.attempts, "delay": delay,
        })
        return not self.stop.wait(delay)

    def _resolve(self, resolver: RecoveryResolver, item: DownloadRecord, position: dict) -> WorkItem:
        """Keep initial recovery retries separate; reject unrelated pages before starting a job. @codex-comment"""
        number = 1
        while True:
            try:
                work = resolver.resolve(item)
                if (self.discover is not None and item.source_type in {"direct", "hls"}
                        and item.source_url != work.candidate.source_url):
                    raise RecoveryIssue("no_match", "原视频来源不一致，请重新核对链接。")
                return work
            except RecoveryIssue as issue:
                if not issue.retryable or number >= self.attempts or self.stop.is_set():
                    raise
                if not self._retry(position, number, {"message": str(issue), "code": issue.code}):
                    raise
                number += 1

    def _run_item(self, work: WorkItem, attempt: Callable[[WorkItem], tuple[str, dict]],
                  position: dict) -> tuple[str, dict]:
        """Share the attempt budget across transfer and discovery, replacing a URL at most once. @codex-comment"""
        candidate = work.candidate
        discover = self.discover if candidate.source_type in {"direct", "hls"} else None
        if discover is not None:
            candidate = _EventCandidate(
                redact_sensitive_text(candidate.title), redact_url(candidate.url), _history_source_url(candidate),
                source_type=candidate.source_type, media_key=_candidate_media_key(candidate),
            )
        self.emit("queue_item_started", {**position, "candidate": candidate, "output": str(work.output)})
        refresh_pending = refreshed = False
        for number in range(1, self.attempts + 1):
            if self.stop.is_set():
                return "stopped", {}
            if refresh_pending and discover is not None:
                try:
                    fresh = _rediscover(discover, work)
                except Exception as exc:
                    if self.stop.is_set():
                        return "stopped", {}
                    error = classify_error(exc)
                    transient = isinstance(exc, (TimeoutError, ConnectionError)) or error.code in {
                        "network_timeout", "network_unreachable", "server_error", "rate_limited",
                    }
                    if not transient or number == self.attempts or _ACCESS_RESTRICTED.search(error.detail):
                        return "failed", {"error": "刷新媒体链接失败。" + error.title}
                    if not self._retry(position, number, {"code": error.code, "message": "刷新链接时网络异常，正在重新解析原来源。"}):
                        return "stopped", {}
                    continue
                if self.stop.is_set():
                    return "stopped", {}
                if fresh is None:
                    return "failed", {"error": "无法唯一确认原视频的新链接，请重新解析并核对来源。"}
                work = fresh
                refreshed, refresh_pending = True, False
            try:
                state, detail = attempt(work)
            except Exception as exc:
                state, detail = "failed", {"error": exc}
            if state != "failed":
                return state, detail
            if self.stop.is_set():
                return "stopped", {}
            failure = detail.get("error") or detail.get("message") or "媒体下载未完成"
            error = classify_error(failure)
            retry = detail
            if discover is not None:
                reason = re.sub(r"https?://\S+", "", error.detail, flags=re.I)
                safe_error = error.detail or error.message
                if isinstance(work.access_code, str) and work.access_code:
                    safe_error = safe_error.replace(work.access_code, "[已隐藏]")
                detail = {"error": safe_error}
                if _ACCESS_RESTRICTED.search(reason):
                    break
                captions = work.record and work.record.status == "subtitle_pending"
                if not captions and _expiry_error(work.candidate, failure, reason):
                    if refreshed or not _can_refresh(work):
                        break
                    refresh_pending = True
                    retry = {"message": "临时媒体链接已失效，正在从原页面重新解析。"}
                else:
                    retry = {"message": error.message}
            if number == self.attempts or not (error.retryable or refresh_pending):
                break
            if not self._retry(position, number, {**retry, "code": error.code}):
                return "stopped", {}
        return "failed", detail

    def run(self, items: list[WorkItem] | list[DownloadRecord],
            attempt: Callable[[WorkItem], tuple[str, dict]], resolver: RecoveryResolver | None = None) -> None:
        """Resolve and run one item at a time; account only terminal states once per item. @codex-comment"""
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
            state, detail = self._run_item(work, attempt, position)
            if (state == "failed" and work.record and work.record.status == "subtitle_pending"
                    and classify_error(detail["error"]).code != "media_integrity"):
                state = "subtitle_pending"
                detail = {"output": str(work.output), "pending_subtitles": work.record.pending_subtitles}
            self.emit(f"queue_item_{state}", {**position, **detail})
            if state == "stopped":
                stopped = True
                break
            if resolver and work.record and state in {"completed", "subtitle_pending"} and work.record.media_key:
                resolver.mark_completed(work.record.media_key)
            totals[state] = totals.get(state, 0) + 1
        self.emit("queue_finished", {**totals, "total": total, "stopped": stopped or self.stop.is_set()})
