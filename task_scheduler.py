"""Bounded file scheduling shared by the desktop's projects. No Tk calls on workers."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
import threading
import time
from typing import Callable

from desktop_services import ProjectClaims
from m3u8_core import BandwidthBudget, DownloadRecord


MAX_DOWNLOADS = 6


@dataclass(eq=False, repr=False)
class Transfer:
    """One immutable admission identity, independent of the currently visible row."""

    record: DownloadRecord
    index: int
    cancel: threading.Event = field(default_factory=threading.Event)
    job: object | None = None
    held: bool = False
    state: str = "waiting"
    claim: DownloadRecord = field(init=False)

    @property
    def key(self):
        return self.record.record_id

    def stop(self):
        self.cancel.set()
        job = self.job
        if job is not None:
            job.stop()


class TaskScheduler:
    """Global FIFO admission; a batch coordinator waits instead of parking a thread per file."""

    def __init__(self, limit=3, per_source=0):
        self._changed = threading.Condition()
        self._pending: list[Transfer] = []
        self._active: set[Transfer] = set()
        self._exports: set[Transfer] = set()
        self._suspended = False
        self.budget = BandwidthBudget()
        self._pressure: dict[str, tuple[int, float]] = {}
        self.resize(limit, per_source)

    def resize(self, limit: int, per_source: int | None = None):
        if type(limit) is not int or not 1 <= limit <= MAX_DOWNLOADS:
            raise ValueError("Invalid concurrent download limit")
        if per_source is not None and (type(per_source) is not int or not 0 <= per_source <= MAX_DOWNLOADS):
            raise ValueError("Invalid source limit")
        with self._changed:
            self.limit = limit
            if per_source is not None:
                self.per_source = per_source
            self._changed.notify_all()

    def feedback(self, task: Transfer, code: str):
        """Reduce only future admissions on the affected host. Never preempt its active jobs."""
        host = task.record.source_host
        if not host:
            return
        with self._changed:
            now = time.monotonic()
            maximum = min(self.limit, self.per_source or self.limit)
            ceiling = self.source_limit(host)
            until = self._pressure.get(host, (maximum, 0))[1]
            if code in {"rate_limited", "server_error", "network_timeout", "network_unreachable"}:
                ceiling = 1 if code == "rate_limited" else max(1, ceiling // 2)
                self._pressure[host] = (ceiling, now + 10)
                if len(self._pressure) > 256:
                    del self._pressure[min(self._pressure, key=lambda h: self._pressure[h][1])]
            elif code == "completed" and host in self._pressure and now >= until:
                if ceiling + 1 >= maximum:
                    del self._pressure[host]
                else:
                    self._pressure[host] = (ceiling + 1, now + 2)
            else:
                return
            self._changed.notify_all()

    def source_limit(self, host: str) -> int:
        with self._changed:
            limit = min(self.limit, self.per_source or self.limit)
            if host in self._pressure:
                cap, until = self._pressure[host]
                if time.monotonic() < until + 60:
                    return min(limit, cap)
                del self._pressure[host]
            return limit

    def snapshot(self):
        with self._changed:
            return tuple(self._pending), tuple(self._active), self._suspended

    def suspend(self, enabled: bool):
        with self._changed:
            self._suspended = enabled
            self._changed.notify_all()

    def begin_export(self, task: Transfer, job: object) -> bool:
        """Pin the output family until the exporter finishes, even if the download stops."""
        with self._changed:
            if task not in self._active or task.job is not job or task.cancel.is_set() or task in self._exports:
                return False
            self._exports.add(task)
            return True

    def end_export(self, task: Transfer):
        with self._changed:
            self._exports.discard(task)
            self._changed.notify_all()

    def hold(self, task: Transfer, enabled: bool):
        with self._changed:
            if task.state != "waiting":
                return False
            task.held = enabled
            self._changed.notify_all()
            return True

    def prioritize(self, tasks: list[Transfer], before: Transfer | None = None, *, after=False):
        """Reorder pending entries only; stale UI actions never preempt running jobs."""
        with self._changed:
            chosen = set(tasks)
            moving = [t for t in self._pending if t in chosen]
            rest = [t for t in self._pending if t not in chosen]
            if not moving or before is not None and before not in rest:
                return False
            index = rest.index(before) + int(after) if before else 0
            self._pending = rest[:index] + moving + rest[index:]
            self._changed.notify_all()
            return True

    def _next(self) -> Transfer | None:
        if self._suspended or not self._pending or len(self._active) >= self.limit:
            return None
        claims = ProjectClaims([t.claim for t in self._active | self._exports], resolved=True)
        counts = Counter(t.record.source_host for t in self._active)
        connector_busy = any(t.record.source_type == "baidupan" for t in self._active)
        for task in self._pending:
            row = task.claim
            if task.held or task.cancel.is_set() or connector_busy and row.source_type == "baidupan":
                continue
            if row.source_host and counts[row.source_host] >= self.source_limit(row.source_host):
                continue
            if not claims.conflicts(row.media_key, Path(row.output_path), row.source_type, task.key):
                return task
        return None

    def run(self, tasks: list[Transfer], execute: Callable[[Transfer], str],
            stop: threading.Event, failed: Callable[[Transfer, Exception], None],
            *, on_cancel: Callable[[Transfer], None] | None = None) -> dict:
        """Block the batch coordinator until all its running jobs acknowledge completion."""
        remaining = set(tasks)
        totals = Counter(completed=0, failed=0)
        # Canonicalize once per batch off the GUI thread, never while holding the shared lock.
        parents: dict[Path, Path] = {}
        for task in tasks:
            row = task.record
            task.claim = row
            if row.output_path and not stop.is_set() and not task.cancel.is_set():
                try:
                    path = Path(row.output_path).expanduser()
                    # Most fresh downloads share a folder. Existing files can themselves be links.
                    if path.name not in {"", ".."} and not path.exists() and not path.is_symlink():
                        if path.parent not in parents:
                            parents[path.parent] = ProjectClaims._target(path.parent)
                        target = parents[path.parent] / path.name
                    else:
                        target = ProjectClaims._target(path)
                    task.claim = replace(row, output_path=str(target))
                except (ValueError, RuntimeError, OSError) as exc:
                    remaining.remove(task)
                    task.state = "failed"
                    totals["failed"] += 1
                    failed(task, exc)

        def finish(task, state):
            with self._changed:
                task.state = state
                self._active.remove(task)
                remaining.remove(task)
                totals[state] += 1
                self._changed.notify_all()

        def perform(task):
            # submit() can enqueue work before failing to start a thread. Wait for its
            # result under the admission lock so a later worker cannot run a rejected item.
            with self._changed:
                if task not in self._active:
                    return
            state = "failed"
            try:
                if task.cancel.is_set() or stop.is_set():
                    state = "stopped"
                    if on_cancel:
                        on_cancel(task)
                else:
                    row = task.record
                    if row.output_path and ProjectClaims._target(Path(row.output_path)) != Path(task.claim.output_path):
                        raise OSError("等待时保存位置已变化，请检查目标路径。")
                    state = execute(task)
                    if state == "completed":
                        self.feedback(task, state)
            except Exception as exc:
                failed(task, exc)
            finally:
                finish(task, state)

        with ThreadPoolExecutor(max_workers=MAX_DOWNLOADS, thread_name_prefix="media") as workers:
            with self._changed:
                self._pending.extend(task for task in tasks if task in remaining)
                self._changed.notify_all()
                while remaining:
                    cancelled = {t for t in remaining if t.state == "waiting" and
                                 (stop.is_set() or t.cancel.is_set())}
                    if cancelled:
                        remaining.difference_update(cancelled)
                        self._pending = [t for t in self._pending if t not in cancelled]
                        for task in cancelled:
                            task.state = "stopped"
                            if on_cancel:
                                on_cancel(task)
                        totals["stopped"] += len(cancelled)
                        self._changed.notify_all()
                        continue
                    task = self._next()
                    if task not in remaining:
                        self._changed.wait(0.2)
                        continue
                    self._pending.remove(task)
                    task.state = "active"
                    self._active.add(task)
                    try:
                        workers.submit(perform, task)
                    except (OSError, RuntimeError) as exc:
                        finish(task, "failed")
                        failed(task, exc)
                    self._changed.notify_all()
        return {**totals, "total": len(tasks), "stopped": stop.is_set(), "cancelled": totals["stopped"]}
