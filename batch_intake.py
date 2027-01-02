"""Public-link import and saved batch projections. No Tk or live project references."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, replace
from queue import SimpleQueue
from urllib.parse import urlsplit

from download_queue import HISTORY_RETRY_STATES
from m3u8_core import (
    DownloadRecord, VideoCandidate, _looks_like_baidupan_share_url, _looks_like_pikpak_share_url,
    candidate_score, classify_error, redact_sensitive_text,
)


def parse_links(text: str) -> list[str]:
    """Validate the entire paste before discovery, preserving signed queries in memory only."""
    links = {}
    for line, raw in enumerate(text.splitlines(), 1):
        url = raw.strip()
        if not url:
            continue
        try:
            parsed = urlsplit(url)
            valid = (parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None
                     and parsed.port != 0 and "\\" not in url
                     and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url))
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"第 {line} 行不是有效的 HTTP(S) 链接")
        links[url] = None
    if not links:
        raise ValueError("请先输入链接")
    return list(links)


@dataclass(frozen=True)
class Result:
    index: int
    host: str
    items: tuple[VideoCandidate, ...] = ()
    error: str = ""

    def recommended(self) -> int:
        return max(range(len(self.items)), key=lambda i: candidate_score(self.items[i]))


def _inspect(index, url, discover):
    host = urlsplit(url).hostname
    try:
        if _looks_like_baidupan_share_url(url) or _looks_like_pikpak_share_url(url):
            return Result(index, host, error="网盘分享请使用单条下载")
        items = []
        for item in discover(url):
            if item.source_type in {"baidupan", "pikpak"}:
                return Result(index, host, error="网盘分享请使用单条下载")
            title = item.title.strip()
            if "://" in title or "?" in title:
                title = host
            items.append(replace(item, title=redact_sensitive_text(title) or host))
        return Result(index, host, tuple(items), "" if items else "未找到媒体")
    except Exception as exc:
        return Result(index, host, error=classify_error(exc).title)


class Scan:
    """Share a small worker budget across windows and superseded scans."""

    _lock = threading.Lock()
    _waiting = deque()
    _workers = 0
    limit = 3

    def __init__(self, indexed_links, discover):
        self.cancelled = threading.Event()
        self.results = SimpleQueue()
        self._links = deque(indexed_links)
        self._discover = discover
        if not self._links:
            return
        pool = type(self)
        with self._lock:
            self._waiting.append(self)
            # A running worker can be busy even when no other link is waiting.
            for _ in range(min(len(self._links), self.limit - pool._workers)):
                try:
                    threading.Thread(target=self._run, daemon=True).start()
                except RuntimeError:
                    if not pool._workers:
                        self._waiting.remove(self)
                        for index, link in self._links:
                            self.results.put(Result(index, urlsplit(link).hostname, error="解析线程未启动"))
                        self._links.clear()
                    break
                pool._workers += 1

    @classmethod
    def _run(cls):
        """Take one URL per turn per import, leaving the pool lock free during network calls."""
        while True:
            with cls._lock:
                if not cls._waiting:
                    cls._workers -= 1
                    return
                scan = cls._waiting.popleft()
                index, link = scan._links.popleft()
                if scan._links:
                    cls._waiting.append(scan)
            if not scan.cancelled.is_set():
                result = _inspect(index, link, scan._discover)
                with cls._lock:
                    if not scan.cancelled.is_set():
                        scan.results.put(result)

    def cancel(self):
        with self._lock:
            self.cancelled.set()
            if self._links:
                self._waiting.remove(self)
                self._links.clear()


@dataclass(frozen=True)
class Batch:
    name: str
    rows: tuple[DownloadRecord, ...]
    ready: tuple[DownloadRecord, ...]
    finished: int
    held: int
    started: float


def saved_batches(records, reserved, query="") -> dict[str, Batch]:
    """Match whole batches, excluding occupied and explicitly paused rows from recovery."""
    groups = {}
    for row in records:
        if row.batch_id:
            groups.setdefault(row.batch_id, []).append(row)
    batches = {}
    needle = query.strip().casefold()
    for key, group in groups.items():
        rows = tuple(sorted(group, key=lambda r: r.batch_index))
        name = rows[0].batch_name or rows[0].title or rows[0].source_host
        if needle and needle not in name.casefold() and not any(
            needle in r.title.casefold() or needle in r.source_host.casefold() for r in rows
        ):
            continue
        pending = [r for r in rows if r.status in HISTORY_RETRY_STATES and r.record_id not in reserved]
        ready = tuple(r for r in pending if not r.manual_hold)
        batches[key] = Batch(name, rows, ready, sum(r.status == "completed" for r in rows),
                             len(pending) - len(ready), rows[0].queued_at or rows[0].updated_at)
    return dict(sorted(batches.items(), key=lambda pair: pair[1].started, reverse=True))
