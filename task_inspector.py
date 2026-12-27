"""Selected-task details. All file access runs outside the Tk event loop."""

import threading
import tkinter as tk
from pathlib import Path
from tkinter import font, ttk

from desktop_services import task_guidance
from desktop_ui import LINE, ellipsis
from media_integrity import MediaReport, inspect_media


def _inspect(buffer, token, path, size):
    try:
        target = path.resolve(strict=True)
        if target != path:
            raise ValueError
        report = inspect_media(target, expected_size=size, probe=True)
    except (OSError, ValueError, RuntimeError):
        report = MediaReport(False, "无法检查文件", "请确认文件仍在原位置且不是链接。", 0)
    buffer.put("media_inspected", {"token": token, "report": report})


class TaskInspector(ttk.Frame):
    """Bind an asynchronous result to one selection and one output revision. @codex-comment"""

    def __init__(self, parent, theme, buffer, preview):
        super().__init__(parent, width=274, height=320)
        self.grid_propagate(False)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self.buffer = buffer
        self.active = False
        self._key = self._pending = None
        self._worker = None
        self._face = font.Font(root=self, font=theme.face(16, True))
        tk.Frame(self, width=1, bg=LINE).grid(row=0, column=0, sticky="ns")
        body = ttk.Frame(self, padding=(18, 12))
        body.grid(row=0, column=1, sticky="nsew")
        header = ttk.Frame(body)
        header.pack(fill="x")
        ttk.Label(header, text="任务详情", style="Muted.TLabel").pack(side="left")
        ttk.Button(header, style="Icon.TButton", image=theme.icon("x"), command=self.close).pack(side="right")
        self.title = ttk.Label(body, style="Section.TLabel")
        self.title.pack(fill="x", pady=(10, 4))
        self.origin = ttk.Label(body, style="Muted.TLabel")
        self.origin.pack(fill="x")
        self.state = ttk.Label(body, style="Body.TLabel")
        self.state.pack(fill="x", pady=(20, 6))
        self.bar = ttk.Progressbar(body, maximum=100)
        self.bar.pack(fill="x")
        self.meta = ttk.Label(body, style="Muted.TLabel")
        self.meta.pack(fill="x", pady=(6, 14))
        self.actions = ttk.Frame(body)
        self.check = ttk.Button(self.actions, text="检查文件", command=self._start, image=theme.icon("circle-check"))
        self.check.pack(side="left")
        ttk.Button(self.actions, text="预览", image=theme.icon("play"), command=preview).pack(side="right")
        self.note = ttk.Label(body, style="Body.TLabel", wraplength=232, justify="left")
        self.note.pack(fill="x", pady=(10, 0))

    def close(self):
        self.active = False
        self._key = self._pending = None
        self.grid_remove()

    def display(self, record, status, kind, size, playable):
        key = (record.record_id, record.output_path, record.updated_at, record.status, record.bytes_done)
        if self._key != key:
            self._key, self._pending = key, None
            self.note.configure(text=task_guidance(record) if playable or record.status != "completed" else "")
            if playable:
                self.actions.pack(fill="x", before=self.note)
            else:
                self.actions.pack_forget()
        self.check.configure(state="disabled" if self._worker or not playable else "normal")
        self.title.configure(text=ellipsis(" ".join(record.title.split()), self._face, 232))
        self.origin.configure(text=ellipsis(f"{kind}  ·  {record.source_host}", self._face, 232))
        value = 100 if record.status in {"completed", "subtitle_pending"} else record.progress
        self.state.configure(text=f"{status}  ·  {value:.0f}%")
        self.bar.configure(value=value)
        self.meta.configure(text=f"已保存 {size}" + (f"  ·  第 {record.batch_index + 1} 项" if record.batch_id else ""))
        self.active = True
        self.grid(row=1, column=2, sticky="nsew")

    def _start(self):
        if not self.active or self._worker or self.check.instate(["disabled"]):
            return
        self._pending = self._worker = object()
        self.note.configure(text="正在检查文件…")
        self.check.configure(state="disabled")
        _, path, _, _, size = self._key
        threading.Thread(target=_inspect, args=(self.buffer, self._worker, Path(path), size), daemon=True).start()

    def finish(self, payload):
        if payload["token"] is not self._worker:
            return
        self._worker = None
        self.check.configure(state="normal")
        if self.active and payload["token"] is self._pending:
            self._pending = None
            report = payload["report"]
            self.note.configure(text=report.message + "\n" + report.detail)
