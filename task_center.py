"""Recovery and preview policies shared by desktop projects."""

from __future__ import annotations

import shutil
import threading
import tkinter as tk
from collections import Counter
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import ttk
from urllib.parse import urlsplit

from desktop_services import ProjectClaims, _deduplicate_candidates, _duplicate_queue_indices
from download_queue import _candidate_media_key
from m3u8_core import DownloadRecord, HlsError, redact_url


ISSUES = {
    "网络异常": {"network_timeout", "network_unreachable", "server_error", "rate_limited"},
    "存储问题": {"disk_full", "drive_missing", "no_space", "permission_denied", "missing_path", "output_unwritable"},
    "链接待更新": {"access_denied", "no_match", "missing_source", "expired_url", "source_expired"},
    "文件待核对": {"conflict", "output_conflict", "media_integrity", "changed_video", "missing_video"},
    "需提取码": {"pikpak_code_required", "pikpak_code_invalid", "baidupan_code_required", "baidupan_code_invalid"},
}


def attention(record: DownloadRecord) -> str:
    if record.status == "subtitle_pending":
        return "待补字幕"
    if record.manual_hold or record.status not in {"failed", "interrupted"}:
        return ""
    return next((label for label, codes in ISSUES.items() if record.error_code in codes),
                "已中断" if record.status == "interrupted" else "需重试")


def same_source(record: DownloadRecord, link: str) -> bool:
    """Refresh transport parameters, never silently change the persisted media identity."""
    try:
        parsed = urlsplit(link)
        return bool(record.media_key and parsed.scheme in {"http", "https"} and parsed.hostname
                    and parsed.username is None and not any(char.isspace() for char in link)
                    and redact_url(link) == record.source_url)
    except ValueError:
        return False


def check_storage(path: Path) -> None:
    """Check the nearest existing local volume off the UI thread, without creating directories."""
    path = path.expanduser().absolute()
    if path.drive.startswith("\\\\"):
        return
    parent = next((p for p in path.parents if p.is_dir()), None)
    if parent is None:
        raise HlsError("目标磁盘未连接")
    if shutil.disk_usage(parent).free < 16 * 1024 * 1024:
        raise HlsError("磁盘空间不足，剩余空间不足 16 MiB")


def preview_rows(plan, selected, history, reserved):
    candidates, repeated = _deduplicate_candidates(selected)
    queue = plan(candidates)
    duplicates = _duplicate_queue_indices(queue, history)
    claims = ProjectClaims([r for r in history if r.record_id in reserved])
    rows = []
    for i, (candidate, path) in enumerate(queue):
        state = "待下载"
        if i in duplicates:
            state = "已存在"
        elif claims.conflicts(_candidate_media_key(candidate), path, candidate.source_type):
            state = "其他项目占用"
        rows.append((state, path.name if candidate.source_type != "baidupan" else "网盘目录",
                     str(path.parent if candidate.source_type != "baidupan" else path)))
    counts = Counter(row[0] for row in rows)
    return rows, (f"待下载 {counts['待下载']}    已存在 {counts['已存在']}    "
                  f"项目占用 {counts['其他项目占用']}    合并重复 {repeated}")


class _PlanWindow(tk.Toplevel):
    """Own the Tk timer; a recursive closure would keep Tcl objects alive until cyclic GC."""
    _poll_id = None

    def watch(self, result, status, table, location):
        self._poll_id = self.after(60, self._populate, result, status, table, location)

    def _populate(self, result, status, table, location):
        self._poll_id = None
        try:
            rows, summary = result.get_nowait()
        except Empty:
            self.watch(result, status, table, location)
            return
        status.configure(text=summary)
        for values in rows:
            table.insert("", "end", values=values)
        if rows:
            location.set(rows[0][2])

    def destroy(self):
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        super().destroy()


def show_plan(parent, *snapshot):
    """Inspect a fixed selection off Tk. The real launch always rechecks paths and reservations."""
    window = _PlanWindow(parent)
    window.transient(parent)
    window.title("下载计划")
    window.geometry("730x390")
    window.minsize(500, 260)
    window.columnconfigure(0, weight=1)
    window.rowconfigure(1, weight=1)
    status = ttk.Label(window, text="正在核对保存位置…", style="Body.TLabel")
    status.grid(row=0, column=0, padx=20, pady=16, sticky="w")
    table = ttk.Treeview(window, show="headings", columns=("state", "name", "dir"), selectmode="browse")
    for key, label, width in (("state", "处理", 112), ("name", "文件", 220), ("dir", "保存到", 320)):
        table.heading(key, text=label, anchor="w")
        table.column(key, width=width, stretch=key != "state")
    table.grid(row=1, column=0, padx=(18, 0), sticky="nsew")
    scroll = ttk.Scrollbar(window, orient="vertical", command=table.yview)
    scroll.grid(row=1, column=1, padx=(0, 18), sticky="ns")
    table.configure(yscrollcommand=scroll.set)
    location = tk.StringVar(window)
    table.bind("<<TreeviewSelect>>", lambda _: location.set(table.set(table.focus(), "dir")) if table.focus() else None)
    ttk.Entry(window, textvariable=location, state="readonly").grid(row=2, column=0, sticky="ew", padx=18, pady=12)
    window.bind("<Escape>", lambda _: window.destroy())
    result = SimpleQueue()

    def compute():
        try:
            result.put(preview_rows(*snapshot))
        except (OSError, ValueError, RuntimeError):
            result.put(([], "无法核对目录，请检查归档设置和保存位置。"))

    threading.Thread(target=compute, daemon=True).start()
    window.watch(result, status, table, location)
    return window
