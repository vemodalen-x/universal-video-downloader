from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from functools import partial
from math import ceil
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from tkinter.scrolledtext import ScrolledText
import tkinter as tk
from tkinter import ttk
from urllib.parse import parse_qs, urlparse

from batch_workspace import BatchWorkspace
from browser_companion import DEFAULT_TTL_SECONDS, BrowserCandidate, BrowserCompanionError, BrowserInbox
import desktop_preferences
from download_queue import (
    HISTORY_RETRY_STATES, RecoveryResolver, SerialQueue, WorkItem, recovery_plan,
    _candidate_media_key, _history_retry_candidate_index, _history_retry_source_available, _history_source_url,
)
from download_store import TaskStore
from desktop_tray import TrayIcon
from task_center import ISSUES, attention, check_storage, same_source, show_plan
from task_scheduler import TaskScheduler, Transfer
from desktop_services import (
    ProjectClaims,
    _completed_media_keys, _deduplicate_candidates, _default_suffix_for_candidate,
    _filter_duplicate_queue, _plan_output_paths, checked_result,
)
from desktop_preferences import DesktopPreferences, load_preferences, save_preferences, show_preferences
from media_preview import filter_candidates, show_local_preview, show_preview
from task_inspector import TaskInspector
from transfer_policy import plan_queue, recheck_destination
from desktop_ui import (
    ACTIVE, BLUE, FILTERS, INK, LINE, MUTED, RAIL, PageStack, TaskList, Theme,
    bind_context, bind_entry_menu, tooltip,
)
from share_code_store import ShareCodeStore
from m3u8_core import (
    DIRECT_VIDEO_EXTENSIONS,
    BaiduPanDownloadJob,
    BandwidthBudget,
    CoalescingEventBuffer,
    DirectDownloadJob,
    DownloadJob,
    DownloadPreferences,
    DownloadRecord,
    EventCallback,
    HlsError,
    SubtitleTrack,
    UserFacingError,
    VideoCandidate,
    YouTubeDownloadJob,
    candidate_score,
    classify_error,
    default_history_path,
    discover_candidates,
    ffmpeg_capability,
    find_baidupcs_executable,
    javrate_stream_identity,
    load_best_media_playlist,
    make_headers,
    redact_url,
    redact_sensitive_text,
    refresh_pikpak_candidate,
    sanitize_file_name,
    save_hls_subtitles,
    subtitle_limiter,
)


APP_NAME = "Universal Video Downloader"
APP_TITLE = "通用视频下载器"
UI_REFRESH_INTERVAL_MS = 100
BROWSER_INBOX_INTERVAL_MS = 1000
MAX_SEGMENT_BLOCKS = 160
MAX_LOG_LINES = 2000
PLAYABLE_EXTENSIONS = DIRECT_VIDEO_EXTENSIONS | {
    ".ts", ".m2ts", ".mpeg", ".mpg", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav",
}
BATCH_ITEM_MAX_ATTEMPTS = 3
BATCH_ITEM_RETRY_BACKOFF_SECONDS = 1.5
INVALID_SHARE_CODE_ERRORS = frozenset({"pikpak_code_invalid", "baidupan_code_invalid"})
SHARE_CODE_ERRORS = INVALID_SHARE_CODE_ERRORS | {"pikpak_code_required", "baidupan_code_required"}


_BackendJob = BaiduPanDownloadJob | DirectDownloadJob | DownloadJob | YouTubeDownloadJob


@dataclass(eq=False, repr=False)
class _LiveTask(Transfer):
    """The Tk thread owns these display fields; the scheduler owns admission and cancellation."""
    candidate: VideoCandidate | None = None
    ready: _BackendJob | None = None
    token: threading.Event | None = None
    paused: bool = False
    paused_by_all: bool = False
    appended: bool = False
    remember: bool = False
    finished: bool = False
    percent: float = 0
    received: int = 0
    speed: float = 0
    eta: float = 0
    sampled: float = 0
    saved_at: float = 0
    segments: int = 0
    retry_until: float = 0
    retry_number: int = 0

    def sample(self, payload):
        now = time.monotonic()
        delta = max(0.05, now - self.sampled)
        total, done = payload.get("total", 0), payload.get("done", 0)
        received = max(self.received, payload.get("bytes_done", 0))
        percent = min(100, done * 100 / total) if total else 0
        if received > self.received:
            speed = (received - self.received) / delta
            self.speed = self.speed * 0.7 + speed * 0.3 if self.speed else speed
        if percent > self.percent:
            self.eta = (100 - percent) * delta / (percent - self.percent)
        self.percent, self.received, self.sampled = percent, received, now


@dataclass(frozen=True, repr=False)
class _QueueJobFactory:
    """Build a fresh backend for each attempt using the settings captured when the queue started."""

    concurrency: int
    keep_cache: bool
    preferences: DownloadPreferences
    referer_override: str
    share_source_url: str
    share_access_code: str
    overwrite_existing: bool
    bandwidth_limit: int = 0
    transfer: _LiveTask | None = None
    budget: BandwidthBudget | None = None

    def create(self, candidate: VideoCandidate, output: Path, callback: EventCallback) -> _BackendJob:
        if candidate.source_type == "baidupan":
            return BaiduPanDownloadJob(candidate.source_url, output, access_code=self.share_access_code, callback=callback)

        rate = {"bandwidth_limit": self.bandwidth_limit} if self.bandwidth_limit else {}
        referer = self.referer_override or candidate.referer or candidate.source_url
        if candidate.source_type in {"youtube", "ytdlp"}:
            return YouTubeDownloadJob(
                candidate.url, output, concurrency=self.concurrency, referer=referer, callback=callback,
                preferences=self.preferences, overwrite_existing=self.overwrite_existing, **rate,
            )

        if self.bandwidth_limit and self.budget:
            rate["bandwidth_budget"] = self.budget
        headers = make_headers(referer)
        if candidate.source_type in {"direct", "pikpak"}:
            refresh = None
            if candidate.source_type == "pikpak" and candidate.media_id:
                refresh = partial(self._refresh_pikpak_url, candidate, callback)
            return DirectDownloadJob(
                candidate.url, output, headers=headers, callback=callback, url_refresher=refresh,
                resume_key=candidate.media_id or _candidate_media_key(candidate), **rate,
            )

        languages = self.preferences.subtitle_languages
        tracks = tuple(
            track for track in candidate.subtitles
            if track.url and ("all" in languages or track.language in languages)
        )
        if "all" not in languages:
            available = {track.language for track in tracks}
            tracks += tuple(SubtitleTrack(lang) for lang in languages if lang not in available)
        return DownloadJob(
            playlist=load_best_media_playlist(candidate.url, headers=headers), output_path=output,
            headers=headers, concurrency=self.concurrency, keep_cache=self.keep_cache, callback=callback,
            resume_key=_candidate_media_key(candidate), source_page=candidate.source_url, subtitles=tracks,
            overwrite_existing=self.overwrite_existing, **rate,
        )

    def _refresh_pikpak_url(self, candidate: VideoCandidate, callback: EventCallback) -> str:
        refreshed = refresh_pikpak_candidate(
            candidate, self.share_source_url or candidate.source_url,
            access_code=self.share_access_code, callback=callback,
        )
        if refreshed.source_type != "pikpak" or refreshed.media_id != candidate.media_id:
            raise HlsError("媒体类型或文件标识已变化，请重新解析分享后继续下载。")
        return refreshed.url


class _DownloadProject:
    """One queue and one editor per window; projects share the Tk thread and journal."""

    _closing = False

    def __init__(self, *, data_dir: Path | None = None, owner=None) -> None:
        if owner is None:
            super().__init__()
            self._project_root = self
            self._projects = []
            self._next_project = 1
        else:
            self._project_root = owner._project_root
            super().__init__(self._project_root)
            self._projects = owner._projects
        self._project_number = self._project_root._next_project
        self._project_root._next_project += 1
        self.title(APP_NAME)
        self.geometry("1180x780")
        self.minsize(1040, 720)
        self._apply_window_icon()

        self.event_buffer = CoalescingEventBuffer()
        self.browser_inbox = (
            (BrowserInbox() if data_dir is None else BrowserInbox(data_dir / "browser_inbox.bin"))
            if sys.platform == "win32" and owner is None else None
        )
        self.candidates: list[VideoCandidate] = []
        self.current_job: _BackendJob | None = None
        self._ready_job = None
        self._queue_token = object()
        self._queue_index = 0
        self._defer_request: threading.Event | None = None
        self.current_candidate: VideoCandidate | None = None
        self.current_record_id = ""
        self.pending_history_retry: DownloadRecord | None = None
        self.download_thread: threading.Thread | None = None
        self._scheduled_timer = None
        self._scheduled_at = 0.0
        self._queue_rate = 0
        self.partial_export_job: DownloadJob | None = None
        self._finishing_export = False
        self.queue_stop_event = threading.Event()
        self.queue_total = 0
        self.queue_completed = 0
        self.queue_failed = 0
        self.subtitle_choices: dict[str, tuple[str, bool]] = {}
        self.is_downloading = False
        self.is_analyzing = False
        self.advanced_visible = False
        self._input_url = ""
        self._analysis_url = ""
        self._analysis_share_code = ""
        self.analyzed_url = ""
        self._selection_ids: tuple[str, ...] = ()
        self._candidate_ids: tuple[str, ...] = ()
        self._filter_after_id = None
        self._motion_after_id = None
        self._progress_target = 0.0
        self._progress_busy = False
        self._progress_paused = False
        self._queue_entries: list[tuple[VideoCandidate, Path, str]] = []
        self._running_history_ids: set[str] = set()
        self._recent_batch_ids: tuple[str, ...] = ()
        self._batch_view: tuple[str, ...] = ()
        self._queue_source = ""
        self._queue_requires_code = False

        self._recovering = False
        if owner:
            self.history_store = owner.history_store
            self.preferences_path = owner.preferences_path
            self.settings = owner.settings
            self.share_code_store = owner.share_code_store
            self.history_records = owner.history_records
        else:
            self.history_store = TaskStore(default_history_path() if data_dir is None else data_dir / "history.json")
            self.preferences_path = self.history_store.path.parent / "desktop_preferences.json"
            self.settings = load_preferences(self.preferences_path)
            self.share_code_store = ShareCodeStore(self.history_store.path.parent / "share_codes")
            self.history_records = self._load_history()
        self.dispatcher = owner.dispatcher if owner else TaskScheduler(self.settings.simultaneous, self.settings.per_source)
        self._transfers: dict[str, _LiveTask] = {}
        self._foreground: _LiveTask | None = None
        self._center_snapshot = None
        self._submit_to = None
        self._submit_token = None
        self.last_history_write = 0.0
        self.current_progress_value = 0.0
        self.current_bytes_done = 0

        self.segment_total = 0
        self.segment_block_count = 0
        self.segment_items: dict[int, int] = {}
        self.segment_status: dict[int, str] = {}
        self._dirty_segment_blocks: set[int] = set()

        self.last_progress_bytes = 0
        self.last_progress_done = 0
        self.last_progress_time = time.monotonic()
        self.smoothed_speed = 0.0
        self.smoothed_unit_rate = 0.0

        default_dir = Path.home() / "Downloads" / "Video Downloader"
        self.url_var = tk.StringVar()
        self.referer_var = tk.StringVar()
        self.access_code_var = tk.StringVar()
        self.remember_share_code_var = tk.BooleanVar(value=False)
        self.output_dir_var = tk.StringVar(value=owner.output_dir_var.get() if owner else str(default_dir))
        self.file_name_var = tk.StringVar(value="video.mp4")
        self.concurrency_var = tk.StringVar(value="8")
        self.keep_cache_var = tk.BooleanVar(value=True)
        self.quality_var = tk.StringVar(value="最佳质量")
        self.subtitle_var = tk.StringVar(value="不下载字幕")
        self.subtitle_format_var = tk.StringVar(value="srt")
        self.auto_subtitle_var = tk.BooleanVar(value=False)
        self.embed_subtitle_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="准备就绪")
        self.selection_var = tk.StringVar(value="输入链接并解析后，这里会显示可下载媒体")
        self.progress_detail_var = tk.StringVar(value="尚未开始任务")
        self.candidate_count_var = tk.StringVar(value="等待解析")
        self.history_query_var = tk.StringVar()
        self.history_filter_var = tk.StringVar(value="全部状态")
        self.history_summary_var = tk.StringVar(value="0 个任务")
        self.history_detail_var = tk.StringVar(value="请选择任务查看状态")
        self.candidate_query_var = tk.StringVar()
        self.candidate_sort_var = tk.StringVar(value="原始顺序")
        self.reduce_motion_var = tk.BooleanVar(value=self.settings.reduce_motion)

        if owner:
            self.theme = owner.theme
        else:
            self._configure_style()
        self._build_ui()
        if self.settings.dark:
            self.theme.set_dark(True)
        self.url_var.trace_add("write", self._on_source_changed)
        self.candidate_query_var.trace_add("write", self._schedule_candidate_filter)
        self._sync_input_controls()
        self._refresh_history()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Control-l>", self._focus_url)
        self.bind("<Control-Return>", self._shortcut_analyze)
        self._projects.append(self)
        self._update_project_labels()
        self._events_timer = self.after(UI_REFRESH_INTERVAL_MS, self._poll_download_events)
        self._inbox_timer = None
        if self.browser_inbox is not None:
            self._inbox_timer = self.after(BROWSER_INBOX_INTERVAL_MS, self._poll_browser_inbox)

    def _load_history(self) -> list[DownloadRecord]:
        return self.history_store.interrupted()

    def _reserved_ids(self, *, others_only=False):
        """Reserve whole batches, including scheduled rows and retries not resolved yet. @codex-comment"""
        ids = set()
        for view in self.__dict__.get("_projects", [self]):
            if others_only and view is self:
                continue
            ids.update(view._running_history_ids)
            if view.pending_history_retry:
                ids.add(view.pending_history_retry.record_id)
        return ids

    def _other_claims(self):
        reserved = self._reserved_ids(others_only=True)
        if not reserved:
            return ProjectClaims([])
        return ProjectClaims([r for r in self.history_records if r.record_id in reserved])

    def _live_ids(self):
        # Recovery reserves a whole batch, but untouched rows still have pre-crash states on disk.
        return self._reserved_ids().intersection(r.record_id for r in self.history_records if r.status in ACTIVE)

    def _release_idle_queue(self):
        if not any(view.is_downloading for view in self.__dict__.get("_projects", [self])):
            self.history_store.release_queue()

    def _project_conflict(self):
        self._show_notice("warning", "其他项目正在使用此媒体或保存位置",
                          "请查看进行中的项目。不同视频使用同名文件时，请更改文件名。")

    def _update_project_labels(self):
        """Keep the window list local and never put a source URL in the window title. @codex-comment"""
        for view in self._projects:
            if len(self._projects) > 1:
                label = f"项目 {view._project_number}"
                view.title(f"{label} · {APP_NAME}")
                view.project_button.configure(text=f"{label} · 切换项目")
            else:
                view.title(APP_NAME)
                view.project_button.configure(text="新建项目窗口")

    def _raise_project(self):
        if self not in self._projects or self._closing:
            return
        self.deiconify()
        self.lift()
        self.focus_set()

    def _project_summary(self):
        label = f"项目 {self._project_number}"
        if self._closing:
            return f"{label} · 正在关闭"
        if self._finishing_export:
            return f"{label} · 正在导出"
        if self._scheduled_at:
            return f"{label} · 定时等待 · {self.queue_total} 项"
        if self.is_downloading and self._queue_index:
            state = "已暂停" if self._progress_paused else "正在停止" if self.queue_stop_event.is_set() else "下载中"
            return f"{label} · {state} {self._queue_index}/{self.queue_total} · {self.current_progress_value:.0f}%"
        return f"{label} · {self.status_var.get()}"

    def _show_projects(self):
        if len(self._projects) == 1:
            self._open_project()
            return
        menu = self.project_menu
        menu.delete(0, tk.END)
        for view in self._projects:
            menu.add_command(label=view._project_summary(), command=view._raise_project,
                             state=tk.DISABLED if view is self or view._closing else tk.NORMAL)
        menu.add_separator()
        menu.add_command(label="新建项目", command=self._open_project)
        button = self.project_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _open_project(self):
        """All sibling windows belong to the root, never to a disposable project. @codex-comment"""
        view = _ProjectWindow(owner=self)
        view.geometry(f"{self.winfo_width()}x{self.winfo_height()}")
        view._raise_project()
        view._focus_url()
        return view

    def _apply_window_icon(self) -> None:
        icon_path = _resource_path("assets/app_icon_v2.ico")
        if icon_path.exists():
            try:
                self.iconbitmap(str(icon_path))
            except tk.TclError:
                pass

    def _configure_style(self) -> None:
        self.configure(bg="white")
        self.theme = Theme(self, _resource_path("assets/desktop_ui.png"))

    def _build_ui(self) -> None:
        """Mount persistent navigation, the three work views and shared transfer controls. @codex-comment"""
        self.columnconfigure(2, weight=1)
        self.rowconfigure(0, weight=1)
        rail = ttk.Frame(self, style="Rail.TFrame", width=204)
        rail.grid(row=0, column=0, sticky="nsew")
        rail.grid_propagate(False)
        rail.columnconfigure(0, weight=1)
        rail.rowconfigure(3, weight=1)
        tk.Frame(self, width=1, bg=LINE).grid(row=0, column=1, sticky="ns")
        self.body = ttk.Frame(self)
        self.body.grid(row=0, column=2, sticky="nsew")
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(0, weight=1)
        self._pending_browser = None
        self._offer_timer = None
        self.incoming = ttk.Frame(self.body, padding=(24, 6, 24, 10))
        self.incoming.columnconfigure(0, weight=1)
        ttk.Label(self.incoming, text="浏览器发来一个媒体链接", style="Body.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(self.incoming, text="在新项目解析", style="Link.TButton",
                   command=lambda: self._take_browser(True)).grid(row=0, column=1)
        ttk.Button(self.incoming, text="忽略", style="Compact.TButton",
                   command=lambda: self._take_browser(False)).grid(row=0, column=2, padx=(6, 0))
        self.main_notebook = PageStack(self.body, self.reduce_motion_var, self._page_changed)
        self.main_notebook.grid(row=0, column=0, sticky="nsew")
        self.download_tab = ttk.Frame(self.main_notebook, padding=(24, 22, 24, 18))
        self.history_tab = ttk.Frame(self.main_notebook)
        self.log_tab = ttk.Frame(self.main_notebook, padding=24)
        self.logo_image = tk.PhotoImage(file=str(_resource_path("assets/app_brand_v2_40.png")))
        tk.Label(rail, text="  下载中心", image=self.logo_image, compound="left", anchor="w",
                 font=self.theme.face(18, True), bg=RAIL, fg=INK).grid(row=0, column=0, sticky="ew", padx=18, pady=(20, 16))
        tk.Label(rail, text="资料库", bg=RAIL, fg=MUTED, font=self.theme.face(12, True)).grid(
            row=1, column=0, sticky="w", padx=23, pady=(0, 7))
        navigation = ttk.Frame(rail, style="Rail.TFrame")
        navigation.grid(row=2, column=0, sticky="ew", padx=11)
        self.nav = {}
        for key, title, icon in FILTERS:
            command = partial(self._show_tasks, key)
            btn = ttk.Button(navigation, text=title, style="Rail.TButton", image=self.theme.icon(icon), command=command)
            btn.pack(fill="x", pady=1)
            count = tk.Label(btn, bg=RAIL, fg=MUTED, font=self.theme.face(12), borderwidth=0, padx=2)
            count.place(relx=1, x=-12, rely=0.5, anchor="e")
            count.bind("<Button-1>", lambda _, fn=command: fn())
            self.nav[key] = (btn, count, icon)
        self.bulk_button = ttk.Button(navigation, text="批量下载", style="Rail.TButton",
                                      image=self.theme.icon("list-checks"), command=self._open_batch)
        self.bulk_button.pack(fill="x", pady=1)
        self.project_button = ttk.Button(rail, style="Rail.TButton", image=self.theme.icon("layers"),
                                         command=self._show_projects)
        self.project_button.grid(row=3, column=0, sticky="new", padx=11, pady=4)
        self.project_menu = tk.Menu(self.project_button, tearoff=False)
        tools = ttk.Frame(rail, style="Rail.TFrame")
        tools.grid(row=4, column=0, sticky="ew", padx=11, pady=(6, 12))
        self.log_button = ttk.Button(tools, text="活动日志", image=self.theme.icon("scroll-text"),
                                     style="Rail.TButton", command=lambda: self.main_notebook.select(self.log_tab))
        self.log_button.pack(fill="x", pady=2)
        ttk.Button(tools, text="下载目录", image=self.theme.icon("folder"), style="Rail.TButton",
                   command=self._open_output_dir).pack(fill="x", pady=2)
        ttk.Button(tools, text="连接与缓存", image=self.theme.icon("settings-2"), style="Rail.TButton",
                   command=self._toggle_advanced).pack(fill="x", pady=2)
        self.preferences_button = ttk.Button(tools, text="偏好设置", image=self.theme.icon("sliders-horizontal"),
                                             style="Rail.TButton", command=self._preferences)
        self.preferences_button.pack(fill="x", pady=2)
        tk.Frame(tools, bg="#E0E3E8", height=1).pack(fill="x", padx=10, pady=12)
        ready = bool(shutil.which("ffmpeg"))
        tk.Label(tools, text=" FFmpeg 已就绪" if ready else " FFmpeg 未检测到", font=self.theme.face(12),
                 image=self.theme.icon("circle-check" if ready else "circle-alert", "green" if ready else "amber"),
                 compound="left", bg=RAIL, fg=MUTED).pack(anchor="w", padx=9)
        self._build_download_tab()
        self._build_history_tab()
        self.batch_workspace = BatchWorkspace(self.main_notebook, self)
        for entry in (self.url_entry, self.history_search):
            entry.bind("<<Paste>>", self._route_batch_paste)
        for entry in (*self._input_controls, self.file_name_entry, self.candidate_search,
                      self.history_search, self.location_entry):
            if isinstance(entry, ttk.Entry):
                bind_entry_menu(entry)
        self.main_notebook.select(self.history_tab)
        self.bind("<Control-f>", self._focus_search)
        self.bind("<Control-n>", self._focus_url)
        self.bind("<Control-Shift-N>", self._new_project_shortcut)
        if sys.platform == "darwin":
            self.bind("<Command-f>", self._focus_search)
            self.bind("<Command-n>", self._focus_url)

    def _page_changed(self, page):
        if page != self.download_tab and self.advanced_visible:
            self._set_advanced_visible(False)
        self._update_navigation()
        if page == self.history_tab:
            self.history_tree.focus_set()
        elif page == self.log_tab:
            self.log_text.focus_set()
        elif page == self.batch_workspace:
            self.batch_workspace.activate()

    def _update_navigation(self):
        view = self.main_notebook.select()
        state = (view, self.history_filter_var.get(), bool(self._batch_view), self.theme.dark)
        if getattr(self, "_nav_style_state", None) == state:
            return
        self._nav_style_state = state
        for key, (btn, badge, icon) in self.nav.items():
            active = view == self.history_tab and not self._batch_view and self.history_filter_var.get() == key
            btn.configure(style="Selected.TButton" if active else "Rail.TButton",
                          image=self.theme.icon(icon, "blue" if active else "ink"))
            badge.configure(bg=self.theme.color("#DFECFF" if active else RAIL),
                            fg=self.theme.color(BLUE if active else MUTED))
        logging = view == self.log_tab
        importing = view == self.batch_workspace
        self.bulk_button.configure(style="Selected.TButton" if importing else "Rail.TButton",
                                   image=self.theme.icon("list-checks", "blue" if importing else "ink"))
        self.log_button.configure(style="Selected.TButton" if logging else "Rail.TButton",
                                  image=self.theme.icon("scroll-text", "blue" if logging else "ink"))

    def _show_tasks(self, key="全部状态", *, reset=False, batch=()):
        """Change scope without carrying a hidden selection into the next command. @codex-comment"""
        changed = self.history_filter_var.get() != key or batch != self._batch_view
        self._batch_view = batch
        self.history_filter_var.set(key)
        if reset:
            self.history_search.delete(0, tk.END)
            self._restore_history_placeholder()
        if changed or reset:
            self.history_tree.selection_set()
            self.history_tree.scroll("moveto", 0)
        self.main_notebook.select(self.history_tab)
        self._refresh_history()
        self.history_tree.focus_set()

    def _focus_search(self, _event=None):
        self.main_notebook.select(self.history_tab)
        self._clear_history_placeholder()
        self.history_search.focus_set()
        self.history_search.selection_range(0, tk.END)
        return "break"

    def _open_batch(self, text=""):
        target = self._submit_to if self._submit_to in self._projects else self
        if target is not self:
            target._raise_project()
        target.main_notebook.select(target.batch_workspace)
        if text:
            target.batch_workspace.add_text(text)

    def _route_batch_paste(self, _event=None):
        try:
            text = self.clipboard_get().strip()
        except tk.TclError:
            return
        if "\n" in text or "\r" in text:
            self._open_batch(text)
            return "break"

    def _paste_new(self):
        if self._route_batch_paste():
            return
        if self.is_downloading or self.is_analyzing:
            self._open_project()._paste_url()
        else:
            self._focus_url()
            self._paste_url()

    def _build_download_tab(self) -> None:
        tab = self.download_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)
        source = ttk.Frame(tab, style="Surface.TFrame")
        source.grid(row=0, column=0, sticky=tk.EW)
        source.columnconfigure(0, weight=1)

        title_row = ttk.Frame(source, style="Surface.TFrame")
        title_row.grid(row=0, column=0, columnspan=4, sticky=tk.EW)
        title_row.columnconfigure(0, weight=1)
        back = ttk.Button(title_row, image=self.theme.icon("chevron-left"), style="Icon.TButton",
                          command=lambda: self.main_notebook.select(self.history_tab))
        back.grid(row=0, column=0, sticky="w")
        tooltip(back, "返回任务列表")
        ttk.Label(title_row, text="新建下载", style="PageTitle.TLabel").grid(row=0, column=0, sticky="w", padx=(42, 0))
        self.companion_button = ttk.Button(
            title_row,
            text="连接浏览器", image=self.theme.icon("globe", "blue"),
            style="Link.TButton",
            command=self._start_browser_companion_setup,
        )
        self.companion_button.grid(row=0, column=1, sticky=tk.E, padx=(0, 14))
        if sys.platform != "win32":
            self.companion_button.grid_remove()
        self.advanced_button = ttk.Button(title_row, text="高级选项", image=self.theme.icon("sliders-horizontal", "blue"),
                                          style="Link.TButton", command=self._toggle_advanced)
        self.advanced_button.grid(row=0, column=2, sticky=tk.E)

        ttk.Label(source, text="媒体链接", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(19, 0))
        self.url_entry = ttk.Entry(source, textvariable=self.url_var)
        self.url_entry.grid(row=2, column=0, sticky=tk.EW, pady=(12, 0), padx=(0, 8))
        self.url_entry.bind("<Return>", lambda _event: self._start_analyze())
        self.url_entry.bind("<Escape>", lambda _event: self._clear_url())
        self.paste_button = ttk.Button(source, image=self.theme.icon("clipboard"), style="Icon.TButton", command=self._paste_url)
        self.paste_button.grid(row=2, column=1, pady=(12, 0), padx=(0, 4))
        tooltip(self.paste_button, "粘贴链接")
        self.clear_button = ttk.Button(source, image=self.theme.icon("x"), style="Icon.TButton", command=self._clear_url)
        self.clear_button.grid(row=2, column=2, pady=(12, 0), padx=(0, 12))
        tooltip(self.clear_button, "清空链接")
        self.analyze_button = ttk.Button(source, text="解析媒体", image=self.theme.icon("search", "white"),
                                         style="Primary.TButton", command=self._start_analyze)
        self.analyze_button.grid(row=2, column=3, pady=(12, 0))

        self.notice_frame = tk.Frame(self.body, bg="#E9F2FF", highlightthickness=0)
        self.notice_frame.grid(row=1, column=0, sticky=tk.EW, padx=22, pady=(0, 12))
        self.notice_frame.columnconfigure(1, weight=1)
        self.notice_title = tk.Label(self.notice_frame, text="", bg="#E9F2FF", fg="#1559A6", font=("Microsoft YaHei UI", 9, "bold"), anchor=tk.W)
        self.notice_title.grid(row=0, column=0, sticky=tk.W, padx=(12, 8), pady=6)
        self.notice_text = tk.Label(self.notice_frame, text="", bg="#E9F2FF", fg="#3E628D", font=("Microsoft YaHei UI", 9), anchor=tk.W, justify=tk.LEFT, wraplength=900)
        self.notice_text.grid(row=0, column=1, sticky=tk.EW, padx=(0, 12), pady=6)
        self.notice_text.configure(width=1)
        self.notice_frame.bind("<Configure>", lambda event: self.notice_text.configure(
            wraplength=max(180, event.width - self.notice_title.winfo_reqwidth() - 84)
        ))
        self.dismiss_notice = ttk.Button(self.notice_frame, image=self.theme.icon("x"), style="Icon.TButton",
                                         command=self._hide_notice)
        self.dismiss_notice.grid(row=0, column=2, sticky="e")
        tooltip(self.dismiss_notice, "关闭提示")
        self.notice_frame.grid_remove()

        self._build_settings()

        self.defaults = defaults = ttk.Frame(tab, padding=(0, 26))
        defaults.grid(row=1, column=0, sticky="new")
        defaults.columnconfigure(1, weight=1)
        tk.Frame(defaults, height=1, bg=LINE).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 21))
        ttk.Label(defaults, text="下载偏好", style="Section.TLabel").grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 20))
        ttk.Label(defaults, text="保存位置", style="Body.TLabel").grid(row=2, column=0, sticky="w", padx=(0, 34))
        default_path = ttk.Entry(defaults, textvariable=self.output_dir_var)
        default_path.grid(row=2, column=1, sticky="ew", pady=8)
        choose_path = ttk.Button(defaults, image=self.theme.icon("folder-open"), text="选择", command=self._choose_output_dir)
        choose_path.grid(row=2, column=2, padx=(12, 0))
        ttk.Label(defaults, text="网盘提取码", style="Body.TLabel").grid(row=3, column=0, sticky="w")
        code_row = ttk.Frame(defaults)
        code_row.grid(row=3, column=1, sticky="w", pady=10)
        code = ttk.Entry(code_row, textvariable=self.access_code_var, show="*", width=19)
        code.pack(side="left")
        code.bind("<Return>", self._shortcut_analyze)
        self.inline_remember = ttk.Checkbutton(code_row, text="记住提取码", variable=self.remember_share_code_var)
        if sys.platform == "win32":
            self.inline_remember.pack(side="left", padx=18)
        ttk.Label(defaults, text="断点续传", style="Body.TLabel").grid(row=4, column=0, sticky="w")
        cache = ttk.Checkbutton(defaults, text="保留续传缓存", variable=self.keep_cache_var)
        cache.grid(row=4, column=1, sticky="w", pady=12)

        self.workspace = workspace = ttk.Frame(tab)
        workspace.grid(row=1, column=0, sticky="nsew", pady=(18, 0))
        workspace.columnconfigure(0, weight=1)
        workspace.columnconfigure(1, minsize=296)
        workspace.rowconfigure(0, weight=1)
        workspace.grid_remove()
        candidates_frame = ttk.Frame(workspace)
        candidates_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        candidates_frame.columnconfigure(0, weight=1)
        candidates_frame.rowconfigure(3, weight=1)

        heading = ttk.Frame(candidates_frame, style="Surface.TFrame")
        heading.grid(row=0, column=0, columnspan=2, sticky=tk.EW)
        heading.columnconfigure(0, weight=1)
        ttk.Label(heading, text="可下载媒体", style="Section.TLabel").grid(row=0, column=0, sticky=tk.W)
        ttk.Label(heading, textvariable=self.candidate_count_var, style="Count.TLabel").grid(row=0, column=1, sticky=tk.E, padx=(8, 14))
        self.best_button = ttk.Button(heading, text="推荐项", width=7, style="Link.TButton", command=self._select_best_candidate, state=tk.DISABLED)
        self.best_button.grid(row=0, column=2, sticky=tk.E)
        self.select_all_button = ttk.Button(heading, text="全选", width=4, style="Link.TButton", command=self._select_all_candidates, state=tk.DISABLED)
        self.select_all_button.grid(row=0, column=3, padx=(8, 0))
        self.deselect_button = ttk.Button(heading, text="取消选择", width=8, style="Link.TButton", command=self._deselect_candidates, state=tk.DISABLED)
        self.deselect_button.grid(row=0, column=4, padx=(8, 0))
        search_row = ttk.Frame(candidates_frame, style="Surface.TFrame")
        search_row.grid(row=1, column=0, columnspan=2, sticky=tk.EW, pady=(6, 0))
        search_row.columnconfigure(1, weight=1)
        ttk.Label(search_row, text="搜索", style="Muted.TLabel").grid(row=0, column=0, padx=(0, 8))
        self.candidate_search = ttk.Entry(search_row, textvariable=self.candidate_query_var)
        self.candidate_search.grid(row=0, column=1, sticky=tk.EW)
        self.candidate_search.bind("<Escape>", lambda _event: self.candidate_query_var.set(""))
        self.candidate_sort = ttk.Combobox(search_row, textvariable=self.candidate_sort_var,
                                          values=("原始顺序", "标题升序", "标题降序"), state="readonly", width=10)
        self.candidate_sort.grid(row=0, column=2, padx=(8, 0))
        self.preview_button = ttk.Button(search_row, text="预览", image=self.theme.icon("play", "blue"),
                                         style="Link.TButton", command=self._preview_candidate, state=tk.DISABLED)
        self.preview_button.grid(row=0, column=3, padx=(6, 0))
        tooltip(self.candidate_search, "标题、画质、来源或字幕；支持 duration:>=5m、height:>=1080、-预告")
        self.media_filter = ttk.Button(search_row, style="Icon.TButton", image=self.theme.icon("list-filter"),
                                       command=self._media_filters)
        self.media_filter.grid(row=0, column=4, padx=(4, 0))
        tooltip(self.media_filter, "筛选画质、时长和字幕")
        self.media_menu = tk.Menu(self.media_filter, tearoff=False)
        self.candidate_sort.bind("<<ComboboxSelected>>", lambda _event: self._apply_candidate_filter())
        ttk.Label(candidates_frame, textvariable=self.selection_var, style="Muted.TLabel", width=1).grid(
            row=2, column=0, sticky="ew", pady=(10, 12))

        columns = ("title", "quality", "format", "duration", "origin")
        self.candidate_tree = ttk.Treeview(candidates_frame, columns=columns, show="headings", selectmode="extended", height=8)
        headings = {
            "title": ("标题", 190),
            "quality": ("画质", 90),
            "format": ("格式", 70),
            "duration": ("时长", 75),
            "origin": ("来源", 115),
        }
        for key, (label, width) in headings.items():
            self.candidate_tree.heading(key, text=label)
            self.candidate_tree.column(key, width=width, minwidth=65, stretch=(key == "title"))
        tree_scroll = ttk.Scrollbar(candidates_frame, orient=tk.VERTICAL, command=self.candidate_tree.yview)
        self.candidate_tree.configure(yscrollcommand=tree_scroll.set)
        self.candidate_tree.grid(row=3, column=0, sticky=tk.NSEW)
        self.candidate_tree.bind("<Configure>", self._fit_candidate_columns)
        tree_scroll.grid(row=3, column=1, sticky=tk.NS)
        self.candidate_empty_label = ttk.Label(
            candidates_frame,
            text="暂无媒体",
            style="Body.TLabel",
            anchor=tk.CENTER,
            justify=tk.CENTER,
        )
        self.candidate_empty_label.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
        self.candidate_tree.bind("<<TreeviewSelect>>", lambda _event: self._sync_selection())
        self.candidate_tree.bind("<Button-1>", self._candidate_click)
        self.candidate_tree.bind("<Control-a>", self._select_all_candidates)
        if sys.platform == "darwin":
            self.candidate_tree.bind("<Command-a>", self._select_all_candidates)
        self.candidate_tree.bind("<Escape>", self._deselect_candidates)
        self.candidate_context_menu = tk.Menu(self.candidate_tree, tearoff=False)
        bind_context(self.candidate_tree, self._candidate_context, self._candidate_keyboard_context)

        action = ttk.Frame(workspace, style="Surface.TFrame", padding=(16, 0, 0, 0))
        tk.Frame(workspace, bg=LINE, width=1).grid(row=0, column=1, sticky="nsw")
        action.grid(row=0, column=1, sticky=tk.NSEW)
        action.columnconfigure(0, weight=1)
        action_heading = ttk.Frame(action, style="Surface.TFrame")
        action_heading.grid(row=0, column=0, sticky=tk.EW)
        action_heading.columnconfigure(0, weight=1)
        ttk.Label(action_heading, text="下载设置", style="Section.TLabel").grid(row=0, column=0, sticky=tk.W)
        ttk.Button(action_heading, text="打开目录", style="Link.TButton", command=self._open_output_dir).grid(row=0, column=1, sticky=tk.E)

        output_row = ttk.Frame(action, style="Surface.TFrame")
        output_row.grid(row=1, column=0, sticky=tk.EW, pady=(4, 0))
        output_row.columnconfigure(1, weight=1)
        ttk.Label(output_row, text="目录", style="Muted.TLabel", width=5).grid(row=0, column=0, sticky=tk.W)
        self.output_dir_entry = ttk.Entry(output_row, textvariable=self.output_dir_var)
        self.output_dir_entry.grid(row=0, column=1, sticky=tk.EW, padx=(0, 7))
        self.output_dir_button = ttk.Button(output_row, image=self.theme.icon("folder-open"), command=self._choose_output_dir)
        tooltip(self.output_dir_button, "选择保存位置")
        self.output_dir_button.grid(row=0, column=2)

        file_row = ttk.Frame(action, style="Surface.TFrame")
        file_row.grid(row=2, column=0, sticky=tk.EW, pady=(3, 0))
        file_row.columnconfigure(1, weight=1)
        ttk.Label(file_row, text="文件", style="Muted.TLabel", width=5).grid(row=0, column=0, sticky=tk.W)
        self.file_name_entry = ttk.Entry(file_row, textvariable=self.file_name_var, state=tk.DISABLED)
        self.file_name_entry.grid(row=0, column=1, sticky=tk.EW)

        quality_row = ttk.Frame(action, style="Surface.TFrame")
        quality_row.grid(row=3, column=0, sticky=tk.EW, pady=(4, 0))
        quality_row.columnconfigure(1, weight=1)
        ttk.Label(quality_row, text="质量", style="Muted.TLabel", width=5).grid(row=0, column=0, sticky=tk.W)
        self.quality_combo = ttk.Combobox(
            quality_row,
            textvariable=self.quality_var,
            values=("最佳质量", "最高 1080p", "最高 720p", "较小文件"),
            state="readonly",
        )
        self.quality_combo.grid(row=0, column=1, sticky=tk.EW)

        subtitle_row = ttk.Frame(action, style="Surface.TFrame")
        subtitle_row.grid(row=4, column=0, sticky=tk.EW, pady=(4, 0))
        subtitle_row.columnconfigure(1, weight=1)
        ttk.Label(subtitle_row, text="字幕", style="Muted.TLabel", width=5).grid(row=0, column=0, sticky=tk.W)
        self.subtitle_combo = ttk.Combobox(subtitle_row, textvariable=self.subtitle_var, values=("不下载字幕",), state="readonly")
        self.subtitle_combo.grid(row=0, column=1, sticky=tk.EW, padx=(0, 6))
        self.subtitle_combo.bind("<<ComboboxSelected>>", lambda _event: self._on_subtitle_selected())
        self.subtitle_format_combo = ttk.Combobox(
            subtitle_row,
            textvariable=self.subtitle_format_var,
            values=("srt", "vtt", "ass"),
            state="readonly",
            width=5,
        )
        self.subtitle_format_combo.grid(row=0, column=2)

        subtitle_options = ttk.Frame(action, style="Surface.TFrame")
        subtitle_options.grid(row=5, column=0, sticky=tk.EW, pady=(2, 0))
        self.auto_subtitle_check = ttk.Checkbutton(subtitle_options, text="包含自动字幕", variable=self.auto_subtitle_var)
        self.auto_subtitle_check.pack(side=tk.LEFT)
        self.embed_subtitle_check = ttk.Checkbutton(subtitle_options, text="嵌入视频", variable=self.embed_subtitle_var)
        self.embed_subtitle_check.pack(side=tk.RIGHT)
        if not ffmpeg_capability().available:
            self.embed_subtitle_check.configure(state=tk.DISABLED)

        ttk.Separator(action).grid(row=6, column=0, sticky=tk.EW, pady=4)

        launch = ttk.Frame(action)
        launch.grid(row=7, column=0, sticky="ew")
        launch.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(launch, text="开始下载", image=self.theme.icon("download", "white"),
                                       style="Primary.TButton", command=self._start_download, state=tk.DISABLED)
        self.start_button.grid(row=0, column=0, sticky=tk.EW)
        self.schedule_button = ttk.Button(launch, image=self.theme.icon("clock-3"), style="Icon.TButton",
                                          command=self._schedule_download, state=tk.DISABLED)
        self.schedule_button.grid(row=0, column=1, padx=(6, 0))
        tooltip(self.schedule_button, "定时开始下载")
        self.plan_button = ttk.Button(launch, image=self.theme.icon("layers"), style="Icon.TButton",
                                      command=self._preview_plan, state=tk.DISABLED)
        self.plan_button.grid(row=0, column=2, padx=(4, 0))
        tooltip(self.plan_button, "预览下载顺序、保存位置和重复项")
        self.dock = ttk.Frame(self.body, padding=(24, 12, 24, 16))
        self.dock.grid(row=2, column=0, sticky="ew")
        self.dock.columnconfigure(0, weight=1)
        tk.Frame(self.dock, bg=LINE, height=1).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        dock_title = ttk.Frame(self.dock)
        dock_title.grid(row=1, column=0, sticky="ew")
        dock_title.columnconfigure(1, weight=1)
        self.status_badge = ttk.Label(dock_title, textvariable=self.status_var, style="Section.TLabel")
        self.status_badge.grid(row=0, column=0, sticky="w")
        self.active_name = ttk.Label(dock_title, style="Body.TLabel", width=1)
        self.active_name.grid(row=0, column=1, sticky="ew", padx=12)
        self.progress_detail_label = ttk.Label(self.dock, textvariable=self.progress_detail_var,
                                               style="Muted.TLabel", width=1)
        self.progress_detail_label.grid(row=2, column=0, sticky="ew", pady=(3, 0))
        self.progress_detail_label.bind("<Configure>", lambda event: self.progress_detail_label.configure(
            wraplength=max(170, event.width - 10)))
        self.progress = ttk.Progressbar(self.dock, mode="determinate", maximum=100)
        self.progress.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(13, 0))
        self.task_controls = controls = ttk.Frame(self.dock)
        controls.grid(row=1, column=1, rowspan=2, padx=(12, 0))
        self.pause_button = ttk.Button(controls, text="暂停", image=self.theme.icon("pause"),
                                       style="Compact.TButton", command=self._toggle_pause, state=tk.DISABLED)
        self.pause_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.start_now_button = ttk.Button(controls, text="立即开始", style="Compact.TButton",
                                           image=self.theme.icon("play"), command=self._start_now)
        self.start_now_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.start_now_button.grid_remove()
        self.stop_button = ttk.Button(controls, text="停止", image=self.theme.icon("square", "red"),
                                      style="CompactDanger.TButton", command=self._request_stop, state=tk.DISABLED)
        self.stop_button.grid(row=0, column=1, sticky="ew")
        self.stop_menu = tk.Menu(self.stop_button, tearoff=False)
        self.partial_button = ttk.Button(controls, text="合并部分", style="Compact.TButton",
                                         command=self._combine_partial, state=tk.DISABLED)
        self.partial_button.grid(row=0, column=2, sticky="ew", padx=(6, 0))
        self.locate_button = ttk.Button(controls, image=self.theme.icon("list-checks"), style="Icon.TButton",
                                        command=self._locate_current)
        self.locate_button.grid(row=0, column=3, padx=(5, 0))
        tooltip(self.locate_button, "定位当前任务")
        self.partial_button.grid_remove()
        self.dock.grid_remove()

        log_tab = self.log_tab
        ttk.Label(log_tab, text="活动日志", style="PageTitle.TLabel").grid(row=0, column=0, sticky="w")
        self.retry_queue_button = ttk.Button(log_tab, text="重试未完成", style="Compact.TButton",
                                             image=self.theme.icon("rotate-cw"),
                                             command=self._retry_unfinished_queue, state=tk.DISABLED)
        self.retry_queue_button.grid(row=0, column=1, sticky="e")
        self.segment_canvas = tk.Canvas(log_tab, height=34, bg="white", highlightthickness=0)
        self.segment_canvas.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(16, 8))
        self.segment_canvas.bind("<Configure>", lambda _event: self._redraw_segments())
        log_tab.columnconfigure(0, weight=1)
        log_tab.rowconfigure(2, weight=1)
        self.log_text = ScrolledText(log_tab, width=1, height=6, wrap=tk.WORD, borderwidth=0, font=("Cascadia Mono", -14))
        self.log_text.grid(row=2, column=0, columnspan=2, sticky="nsew")
        self.log_text.configure(bg="#F7F8FA", fg="#30343B", relief=tk.FLAT, padx=16, pady=14,
                                spacing3=6, highlightthickness=0, state=tk.DISABLED)

        self.format_tab = format_tab = ttk.Frame(tab)
        format_tab.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        ttk.Label(format_tab, text="格式详情", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 8))
        format_tab.grid_remove()
        format_tab.columnconfigure(0, weight=1)
        format_tab.rowconfigure(1, weight=1)
        format_columns = ("id", "resolution", "fps", "range", "video", "audio", "bitrate", "size", "protocol")
        self.format_tree = ttk.Treeview(format_tab, columns=format_columns, show="headings", height=4)
        format_headings = {
            "id": ("ID", 55),
            "resolution": ("分辨率", 90),
            "fps": ("帧率", 55),
            "range": ("动态范围", 75),
            "video": ("视频编码", 115),
            "audio": ("音频编码", 105),
            "bitrate": ("码率", 75),
            "size": ("大小", 75),
            "protocol": ("协议", 90),
        }
        for key, (label, width) in format_headings.items():
            self.format_tree.heading(key, text=label)
            self.format_tree.column(key, width=width, minwidth=45, stretch=key in {"video", "audio"})
        format_scroll = ttk.Scrollbar(format_tab, orient=tk.VERTICAL, command=self.format_tree.yview)
        self.format_tree.configure(yscrollcommand=format_scroll.set)
        self.format_tree.grid(row=1, column=0, sticky=tk.NSEW)
        format_scroll.grid(row=1, column=1, sticky=tk.NS)
        self._input_controls = (
            self.url_entry, self.paste_button, self.clear_button, self.referer_entry,
            self.access_code_entry, self.concurrency_entry, self.keep_cache_check,
            self.output_dir_entry, self.output_dir_button, default_path, choose_path, code, cache,
        )

    def _build_settings(self):
        """Group shared settings and source-specific secrets in a compact, keyboard-dismissable panel. @codex-comment"""
        self.advanced_window = tk.Toplevel(self)
        self.advanced_window.withdraw()
        self.advanced_window.title("下载设置")
        self.advanced_window.transient(self)
        self.advanced_window.resizable(False, False)
        self.advanced_window.protocol("WM_DELETE_WINDOW", self._toggle_advanced)
        self.advanced_window.bind("<Escape>", lambda _event: self._toggle_advanced())
        self.advanced_frame = panel = ttk.Frame(self.advanced_window, padding=(24, 20))
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1, minsize=190)
        for label, index in (("连接与缓存", 0), ("网盘分享", 4), ("界面", 8)):
            if index:
                tk.Frame(panel, height=1, bg=LINE).grid(row=index - 1, column=0, columnspan=3, sticky="ew", pady=16)
            ttk.Label(panel, text=label, style="Section.TLabel").grid(
                row=index, column=0, columnspan=3, sticky="w", pady=(0, 10))
        for label, index in (("并发连接", 1), ("Referer", 2), ("提取码", 5)):
            ttk.Label(panel, text=label, style="Body.TLabel").grid(row=index, column=0, sticky="w", padx=(0, 34))
        self.concurrency_entry = ttk.Spinbox(panel, from_=1, to=32, textvariable=self.concurrency_var, width=7)
        self.concurrency_entry.grid(row=1, column=1, sticky="w")
        self.keep_cache_check = ttk.Checkbutton(panel, text="保留续传缓存", variable=self.keep_cache_var)
        self.keep_cache_check.grid(row=1, column=2, sticky="w")
        self.referer_entry = ttk.Entry(panel, textvariable=self.referer_var, width=38)
        self.referer_entry.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(10, 0))
        self.access_code_entry = ttk.Entry(panel, textvariable=self.access_code_var, show="*", width=18)
        self.access_code_entry.grid(row=5, column=1, sticky="w")
        self.access_code_entry.bind("<Return>", self._shortcut_analyze)
        self.remember_share_code_check = ttk.Checkbutton(panel, text="记住提取码", variable=self.remember_share_code_var)
        self.baidupan_button = ttk.Button(panel, text="连接百度网盘", command=self._start_baidupan_login)
        self.forget_share_code_button = ttk.Button(panel, text="忘记提取码", command=self._forget_share_code)
        if sys.platform == "win32":
            self.remember_share_code_check.grid(row=5, column=2, sticky="w")
            self.baidupan_button.grid(row=6, column=1, sticky="w", pady=(10, 0))
            self.forget_share_code_button.grid(row=6, column=2, sticky="w", pady=(10, 0))
        self.reduce_motion_check = ttk.Checkbutton(
            panel, text="减少动效", variable=self.reduce_motion_var, command=self._on_motion_preference_changed,
        )
        self.reduce_motion_check.grid(row=9, column=0, columnspan=2, sticky="w")
        self.advanced_done_button = ttk.Button(panel, text="完成", style="Primary.TButton", command=self._toggle_advanced)
        self.advanced_done_button.grid(row=10, column=2, sticky="e", pady=(12, 0))
        self.advanced_error_var = tk.StringVar()
        ttk.Label(panel, textvariable=self.advanced_error_var, style="Muted.TLabel", foreground="#B4232A",
                  wraplength=276).grid(row=10, column=0, columnspan=2, sticky="w", pady=(12, 0))

    def _fit_candidate_columns(self, event):
        columns = ["title", "quality", "format", "duration"]
        if event.width >= 605:
            columns.append("origin")
        if tuple(self.candidate_tree["displaycolumns"]) != tuple(columns):
            self.candidate_tree.configure(displaycolumns=columns)

    def _build_history_tab(self) -> None:
        """Keep scope-wide controls separate from commands for the selected rows. @codex-comment"""
        tab = self.history_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)
        toolbar = ttk.Frame(tab, padding=(26, 24, 26, 10))
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.columnconfigure(0, weight=1)
        self.history_title = ttk.Label(toolbar, text="全部任务", style="PageTitle.TLabel")
        self.history_title.grid(row=0, column=0, sticky="w")
        toolbar.columnconfigure(2, minsize=116)
        search = ttk.Frame(toolbar)
        search.grid(row=0, column=1, padx=(12, 14))
        self.history_query = tk.StringVar(self)
        self.history_search = ttk.Entry(search, width=21, style="Search.TEntry", textvariable=self.history_query)
        self.history_search.pack()
        self._restore_history_placeholder()
        self.history_search.bind("<FocusIn>", self._clear_history_placeholder)
        self.history_search.bind("<FocusOut>", self._restore_history_placeholder)
        self.history_query.trace_add("write", self._search_changed)
        self.history_search.bind("<Escape>", self._reset_search)
        self.history_search.bind("<Return>", self._submit_search)
        self.new_button = ttk.Button(toolbar, text="新建下载", image=self.theme.icon("plus", "white"),
                                     style="Primary.TButton", command=self._focus_url)
        self.new_button.grid(row=0, column=2, sticky="ew")
        if sys.platform == "win32":
            self.tray_button = ttk.Button(toolbar, image=self.theme.icon("circle-arrow-down"), style="Icon.TButton",
                                          command=self._background)
            self.tray_button.grid(row=0, column=3, padx=(8, 0))
            tooltip(self.tray_button, "将此项目收起到系统托盘")
        self.transfer_strip = strip = ttk.Frame(toolbar, padding=(0, 12, 0, 0))
        strip.grid(row=1, column=0, columnspan=4, sticky="ew")
        strip.columnconfigure(3, weight=1)
        self.running_count = ttk.Button(strip, style="Link.TButton", image=self.theme.icon("circle-arrow-down", "blue"),
                                        command=lambda: self._show_tasks("下载中", reset=True))
        self.running_count.grid(row=0, column=0, sticky="w")
        self.paused_count = ttk.Button(strip, style="Link.TButton", image=self.theme.icon("pause", "blue"),
                                       command=lambda: self._show_tasks("已暂停", reset=True))
        self.paused_count.grid(row=0, column=1, padx=(6, 0))
        self.waiting_count = ttk.Button(strip, style="Link.TButton", image=self.theme.icon("clock-3", "blue"),
                                        command=lambda: self._show_tasks("排队中", reset=True))
        self.waiting_count.grid(row=0, column=2, padx=(6, 12))
        self.total_speed = ttk.Label(strip, style="Muted.TLabel", width=1)
        self.total_speed.grid(row=0, column=3, sticky="ew")
        ttk.Label(strip, text="同时下载", style="Muted.TLabel").grid(row=0, column=4, padx=8)
        self.limit_selector = ttk.Combobox(strip, width=3, values=tuple(range(1, 7)), state="readonly")
        self.limit_selector.set(str(self.settings.simultaneous))
        self.limit_selector.grid(row=0, column=5, padx=(0, 14))
        self.limit_selector.bind("<<ComboboxSelected>>", self._change_limit)
        self.suspend_button = ttk.Button(strip, style="Compact.TButton", command=self._toggle_all)
        self.suspend_button.grid(row=0, column=6)
        strip.grid_remove()
        actions = self.history_toolbar = ttk.Frame(tab, padding=(26, 0, 22, 7))
        actions.grid(row=1, column=0, sticky="ew")
        actions.columnconfigure(0, weight=1)
        self.history_summary_label = ttk.Label(actions, textvariable=self.history_summary_var, style="Count.TLabel")
        self.history_summary_label.grid(row=0, column=0, sticky="w")
        self.batch_button = ttk.Button(actions, style="Link.TButton", command=self._toggle_batch_view)
        self.batch_button.grid(row=0, column=1, padx=(6, 4))
        self.filter_button = ttk.Button(actions, image=self.theme.icon("list-filter"), style="Icon.TButton",
                                        command=self._show_status_menu)
        self.filter_button.grid(row=0, column=3, padx=(0, 6))
        tooltip(self.filter_button, "按任务状态筛选")
        self.status_menu = tk.Menu(self.filter_button, tearoff=False)
        for label in ("需要处理", *ISSUES):
            self.status_menu.add_command(label=label, command=lambda key=label: self._show_tasks(key, batch=self._batch_view))
        self.status_menu.add_separator()
        for label in ("全部状态", "排队中", "准备中", "下载中", "已暂停", "已暂缓", "已停止", "已中断", "需重试", "待补字幕", "已完成", "已跳过"):
            self.status_menu.add_command(label=label, command=lambda key=label: self._show_tasks(key, batch=self._batch_view))
        self.history_all_button = ttk.Button(actions, style="Link.TButton", image=self.theme.icon("play", "blue"),
                                             command=self._retry_visible_history, state=tk.DISABLED)
        self.history_all_button.grid(row=0, column=2, padx=(6, 10))
        self.history_clear_button = ttk.Button(actions, image=self.theme.icon("trash-2"), style="Icon.TButton",
                                               command=self._show_history_clear_menu)
        self.history_clear_button.grid(row=0, column=4)
        self.undo_button = ttk.Button(actions, text="撤销删除", style="Link.TButton", command=self._undo_history)
        self.undo_button.grid(row=0, column=5, padx=(5, 0))
        self.undo_button.grid_remove()
        self.attention_button = ttk.Button(actions, style="Link.TButton",
                                           command=lambda: self._show_tasks("需要处理", reset=True))
        self.attention_button.grid(row=1, column=0, columnspan=6, sticky="w")
        self.attention_button.grid_remove()
        tooltip(self.history_clear_button, "清理任务记录")
        self.history_clear_menu = tk.Menu(self.history_clear_button, tearoff=False)
        self.history_context_menu = tk.Menu(tab, tearoff=False)
        listing = ttk.Frame(tab)
        listing.grid(row=2, column=0, sticky="nsew")
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(1, weight=1)
        self.history_line = tk.Frame(listing, bg=LINE, height=1)
        self.history_line.grid(row=0, column=0, columnspan=3, sticky="ew")
        self.history_tree = TaskList(listing, self.theme, self._sync_history_actions, self._task_action,
                                     _history_record_label, _history_type_label, _format_size)
        self.history_tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.history_tree.scroll)
        scroll.grid(row=1, column=1, sticky="ns")
        self.history_tree.configure(yscrollcommand=scroll.set)
        self.inspector = TaskInspector(listing, self.theme, self.event_buffer, self._preview_local)
        self.history_tree.bind("<Control-i>", self._toggle_details)
        self.history_tree.bind("<Control-z>", self._undo_history)
        if sys.platform == "darwin":
            self.history_tree.bind("<Command-i>", self._toggle_details)
            self.history_tree.bind("<Command-z>", self._undo_history)

        self.empty = ttk.Frame(listing)
        self.empty_label = ttk.Label(self.empty, style="Empty.TLabel", compound="top", anchor="center")
        self.empty_label.pack()
        self.empty_action = ttk.Button(self.empty, command=self._empty_history_action, image=self.theme.icon("clipboard"))
        self.empty_action.pack(pady=(22, 0))

        self.selection_bar = inspector = ttk.Frame(tab, padding=(24, 0, 24, 14))
        inspector.grid(row=3, column=0, sticky="ew")
        inspector.columnconfigure(0, weight=1)
        tk.Frame(inspector, bg=LINE, height=1).grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 12))
        self.history_detail_label = ttk.Label(inspector, textvariable=self.history_detail_var, style="Body.TLabel",
                                              width=1, wraplength=480)
        self.history_detail_label.grid(row=1, column=0, sticky="ew", padx=(0, 14))
        self.history_detail_label.bind("<Configure>", lambda event: self.history_detail_label.configure(
            wraplength=max(180, event.width - 8)))
        self.location_var = tk.StringVar()
        location = ttk.Entry(inspector, textvariable=self.location_var, state="readonly", width=1)
        location.grid(row=2, column=0, sticky="ew", padx=(0, 14), pady=(5, 0))
        self.location_entry = location
        self.details_button = ttk.Button(inspector, text="详情", image=self.theme.icon("list-checks"),
                                         command=self._toggle_details)
        self.details_button.grid(row=1, column=1, rowspan=2, padx=(0, 8))
        self.history_open_button = ttk.Button(inspector, text="打开文件夹", image=self.theme.icon("folder-open"),
                                              command=self._open_history_output, state=tk.DISABLED)
        self.history_open_button.grid(row=1, column=2, rowspan=2, padx=(0, 8))
        self.history_retry_button = ttk.Button(inspector, text="继续下载", style="Primary.TButton",
                                               image=self.theme.icon("play", "white"), command=self._retry_history,
                                               state=tk.DISABLED)
        self.history_retry_button.grid(row=1, column=3, rowspan=2)
        self.selection_bar.grid_remove()

    def _show_status_menu(self):
        trigger = self.filter_button
        self.status_menu.tk_popup(trigger.winfo_rootx(), trigger.winfo_rooty() + trigger.winfo_height())

    def _change_limit(self, _event=None):
        try:
            self._apply_preferences(replace(self.settings, simultaneous=int(self.limit_selector.get())))
        except (ValueError, OSError):
            self.limit_selector.set(str(self.settings.simultaneous))
            self._show_notice("warning", "无法修改并发数", "请检查设置目录的权限。")

    def _file_task(self, key):
        for view in self._projects:
            task = view._transfers.get(key)
            if (view.is_downloading and not view._scheduled_at and task and not task.finished
                    and task.state in {"waiting", "active"}):
                return task
        return None

    @staticmethod
    def _controllable(task):
        return (task and task.state == "active" and task.ready is not None and task.ready is task.job
                and not task.cancel.is_set() and task.record.source_type not in {"baidupan", "youtube", "ytdlp"})

    def _resume_blocked(self):
        if not self.dispatcher.snapshot()[2]:
            return False
        self._show_notice("info", "全部任务已暂停", "请先点击“继续全部”，单独暂停的任务会保持暂停。")
        return True

    def _toggle_file(self, task, pause):
        self._toggle_files([task], pause)

    def _toggle_files(self, tasks, pause):
        if not pause and self._resume_blocked():
            return
        changed = False
        for task in tasks:
            if self._file_task(task.key) is not task or task.cancel.is_set():
                continue
            if self.dispatcher.hold(task, pause):
                changed = True
            elif self._controllable(task) and task.ready.pause_event.is_set() == pause:
                task.paused_by_all = False
                if pause:
                    task.ready.pause()
                else:
                    task.ready.resume()
        if changed:
            self._save_queue_intent()
            _publish_history(self)

    def _toggle_all(self):
        _, active, held = self.dispatcher.snapshot()
        self.dispatcher.suspend(not held)
        for task in active:
            if not self._controllable(task):
                continue
            if not held and task.ready.pause_event.is_set():
                task.paused_by_all = True
                task.ready.pause()
            elif held and task.paused_by_all:
                task.paused_by_all = False
                task.ready.resume()
        if not held and any(t.record.source_type in {"baidupan", "youtube", "ytdlp"} for t in active):
            self._show_notice("info", "已暂停调度", "不支持暂停的外部下载将继续运行。")
        _publish_history(self)

    def _stop_selected(self, tasks):
        if not messagebox.askyesno("停止所选任务", f"停止所选的 {len(tasks)} 项下载？将保留续传数据。",
                                   parent=self, default=messagebox.NO):
            return
        for task in tasks:
            if self._file_task(task.key) is task:
                task.stop()
        self._refresh_activity()

    def _move_waiting(self, tasks, target=None, after=False):
        if self.dispatcher.prioritize(tasks, target, after=after):
            self._save_queue_intent()
            _publish_history(self)

    def _save_queue_intent(self):
        pending, active, _ = self.dispatcher.snapshot()
        live = sorted(active, key=lambda t: t.index) + list(pending)
        running = set(active)
        order = {t.key: (rank, None if t in running else t.held) for rank, t in enumerate(live, 1)}
        updates = {}
        for row in self.history_records:
            if row.record_id in order:
                rank, held = order[row.record_id]
                updated = replace(row, queue_rank=rank, manual_hold=row.manual_hold if held is None else held)
                if row != updated:
                    updates[row.record_id] = updated
        if not updates:
            return
        try:
            self.history_store.save_changes(list(updates.values()))
        except OSError:
            self._show_notice("warning", "未保存队列顺序", "调整仅在本次运行中生效。")
            return
        self.history_records[:] = [updates.get(row.record_id, row) for row in self.history_records]

    def _refresh_activity(self):
        pending, active, suspended = self.dispatcher.snapshot()
        # Admission can change while a slow recovery is still resolving, before any journal write.
        if (pending, active, suspended) != self._history_admission:
            self._refresh_history()
        if not pending and not active:
            if suspended and not any(v.is_downloading for v in self._projects):
                self.dispatcher.suspend(False)
            if self._center_snapshot is not None:
                self._center_snapshot = None
                self.transfer_strip.grid_remove()
                self.history_tree.activity = {}
                self.history_tree.invalidate()
            return
        now = time.monotonic()
        details = {}
        total = 0
        for task in active:
            rate = task.speed if not task.paused and now - task.sampled < 4 else 0
            total += rate
            info = [_format_size(task.received)] if task.received else []
            if rate:
                info.append(_format_size(rate) + "/s")
                if task.eta:
                    info.append("剩余 " + _format_eta(task.eta))
            status = ("正在停止" if task.cancel.is_set() else "已暂停" if task.paused
                      else "下载中" if task.ready else "准备中")
            if task.retry_until > now and not task.cancel.is_set():
                status = f"重试 {task.retry_number} · {ceil(task.retry_until - now)}s"
            details[task.key] = (status, round(task.percent, 1), "  ·  ".join(info))
        counts = Counter(task.record.source_host for task in active)
        limited = {host for host, count in counts.items() if host and count >= self.dispatcher.source_limit(host)}
        for i, task in enumerate(pending, 1):
            status = "已暂停" if task.held or suspended else f"等待中 · {i}"
            reason = "等待同来源名额" if not suspended and not task.held and task.record.source_host in limited else ""
            details[task.key] = (status, task.record.progress, reason)
        snapshot = (details, suspended, len(active), len(pending), _format_size(total))
        if snapshot == self._center_snapshot:
            return
        self._center_snapshot = snapshot
        self.transfer_strip.grid()
        paused = sum(t.paused for t in active)
        held = sum(t.held or suspended for t in pending)
        self.running_count.configure(text=f"下载中 {len(active) - paused}")
        self.paused_count.configure(text=f"暂停 {paused + held}")
        self.waiting_count.configure(text=f"等待 {len(pending) - held}")
        self.total_speed.configure(text=f"总速度  {_format_size(total)}/s")
        self.suspend_button.configure(text="继续全部" if suspended else "全部暂停",
                                      image=self.theme.icon("play" if suspended else "pause"))
        self.history_tree.activity = details
        self.history_tree.invalidate()

    def _toggle_batch_view(self):
        self._show_tasks(reset=True, batch=() if self._batch_view else self._recent_batch_ids)

    def _original_batch(self, record: DownloadRecord) -> tuple[str, ...]:
        if not record.batch_id:
            return ()
        group = [row for row in self.history_records if row.batch_id == record.batch_id]
        return tuple(row.record_id for row in sorted(group, key=lambda row: row.batch_index))

    def _locate_current(self):
        if not self.current_record_id:
            return
        self._show_tasks(reset=True, batch=self._batch_view if self.current_record_id in self._batch_view else ())
        self.history_tree.selection_set(self.current_record_id)
        self.history_tree.see(self.current_record_id)

    def _other_owner(self, record_id):
        return next((view for view in self._projects
                     if view is not self and record_id in view._running_history_ids), None)

    def _show_project_record(self, record_id):
        """Recheck ownership after a menu or a double-click, before changing windows. @codex-comment"""
        owner = self._other_owner(record_id)
        if owner:
            owner._show_tasks(reset=True)
            owner.history_tree.selection_set(record_id)
            owner.history_tree.see(record_id)
            owner._raise_project()

    def _task_action(self, action, row=None):
        if action == "draggable":
            task = self._file_task(row)
            return bool(task and task.state == "waiting")
        if action == "move":
            key, target, after = row
            first, second = self._file_task(key), self._file_task(target)
            if first and second:
                self._move_waiting([first], second, after)
            return
        if action == "menu":
            return self._show_history_context(*row)
        if action == "delete":
            self._delete_selected_history()
            return "break"
        if action == "icon":
            task = self._file_task(row.record_id)
            if self._controllable(task):
                return ("play" if task.paused else "pause", "blue")
            if task and task.state == "waiting":
                return ("play" if task.held else "clock-3", "blue")
            if self._other_owner(row.record_id):
                return ("layers", "blue")
            if self.is_downloading and self.current_record_id == row.record_id and not self.pause_button.instate(["disabled"]):
                return ("play" if self._progress_paused else "pause", "blue")
            if not (self.is_downloading or self.is_analyzing) and row.status in HISTORY_RETRY_STATES:
                return ({"failed": "rotate-cw", "subtitle_pending": "captions"}.get(row.status, "play"), "blue")
            return ("folder-open", "ink")
        record = self._selected_history()
        if record is None:
            return
        task = self._file_task(record.record_id)
        if action == "primary" and task and len(self.history_tree.selection()) == 1:
            if task.state == "waiting" and not task.held:
                self._move_waiting([task])
            elif task.held or self._controllable(task):
                self._toggle_file(task, not (task.held or task.paused))
            else:
                self._open_history_output()
            return
        if len(self.history_tree.selection()) == 1 and self._other_owner(record.record_id):
            self._show_project_record(record.record_id)
            return
        if action == "open":
            if len(self.history_tree.selection()) == 1:
                if _has_media_output(record):
                    self._open_history_media()
                else:
                    self._open_history_output()
        elif len(self.history_tree.selection()) > 1:
            if not self.history_retry_button.instate(["disabled"]):
                self._retry_history()
        elif self._task_action("icon", record)[0] == "folder-open":
            self._open_history_output()
        elif self.is_downloading:
            self._toggle_pause()
        else:
            self._retry_history()

    def _search_changed(self, *_args):
        self.history_tree.scroll("moveto", 0)
        self._refresh_history()

    def _reset_search(self, _event=None):
        self.history_search.delete(0, tk.END)
        self.history_tree.focus_set()
        return "break"

    def _toggle_advanced(self) -> None:
        self._set_advanced_visible(not self.advanced_visible)

    def _set_advanced_visible(self, visible: bool) -> None:
        self.advanced_visible = visible
        if visible:
            self.advanced_window.update_idletasks()
            dx = max(0, (self.winfo_width() - self.advanced_window.winfo_reqwidth()) // 2)
            dy = max(0, (self.winfo_height() - self.advanced_window.winfo_reqheight()) // 2)
            self.advanced_window.geometry(f"+{max(0, self.winfo_rootx() + dx)}+{max(0, self.winfo_rooty() + dy)}")
            self.advanced_window.deiconify()
            self.advanced_window.lift()
        else:
            self.advanced_window.withdraw()
        self.advanced_button.configure(text="关闭高级选项" if visible else "高级选项")

    def _on_source_changed(self, *_args) -> None:
        """Invalidate candidates and source-specific credentials when the source changes."""

        url = self.url_var.get().strip()
        if url == self._input_url:
            return
        if self._input_url:
            self.access_code_var.set("")
            self.referer_var.set("")
        self._input_url = url
        self._analysis_share_code = ""
        self._sync_share_code_controls()
        self.advanced_error_var.set("")
        self.pending_history_retry = None
        self.analyzed_url = ""
        if self.is_analyzing or self.is_downloading:
            return
        self._clear_candidates()
        self._queue_entries = []
        self._queue_source = ""
        self._sync_queue_retry()
        self.status_var.set("待解析新链接" if url else "准备就绪")
        self.selection_var.set("尚未解析")
        self.progress_detail_var.set("尚未开始任务")
        self._set_progress_value(0, animate=False)
        self._draw_segments(0)
        self._hide_notice()

    def _sync_input_controls(self) -> None:
        busy = self.is_analyzing or self.is_downloading
        self.candidate_search.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.media_filter.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.candidate_sort.configure(state=tk.DISABLED if busy else "readonly")
        self._sync_queue_retry()
        self.candidate_tree.configure(selectmode="none" if busy else "extended")
        for control in self._input_controls:
            control.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self._sync_share_code_controls()
        for control in (self.best_button, self.select_all_button, self.deselect_button):
            control.configure(state=tk.NORMAL if self.candidates and not busy else tk.DISABLED)
        self.analyze_button.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.file_name_entry.configure(state=tk.DISABLED if busy else tk.NORMAL)
        if busy:
            self.start_button.configure(state=tk.DISABLED)
            self.schedule_button.configure(state=tk.DISABLED)
            self.plan_button.configure(state=tk.DISABLED)
            self.preview_button.configure(state=tk.DISABLED)
            for control in (self.quality_combo, self.subtitle_combo, self.subtitle_format_combo, self.auto_subtitle_check, self.embed_subtitle_check):
                control.configure(state=tk.DISABLED)
        if not busy:
            self._sync_selection()

    def _paste_url(self) -> None:
        if self.is_analyzing or self.is_downloading:
            return
        try:
            value = self.clipboard_get().strip()
        except tk.TclError:
            value = ""
        if value:
            if "\n" in value or "\r" in value:
                self._open_batch(value)
                return
            self.url_var.set(value)
            self.url_entry.focus_set()

    def _clear_url(self, _event=None) -> str:
        """Reset a completed input flow and cancel any pending history continuation. @codex-comment"""

        if self.is_analyzing or self.is_downloading:
            return "break"
        self.pending_history_retry = None
        self.url_var.set("")
        self.access_code_var.set("")
        self._clear_candidates()
        self.selection_var.set("输入链接并解析后，这里会显示可下载媒体")
        self._hide_notice()
        self.status_var.set("准备就绪")
        self.url_entry.focus_set()
        return "break"

    def _search_link(self) -> str:
        """Only a complete web URL can move from search to the editor. @codex-comment"""
        value = self.history_query.get().strip()
        if not value.lower().startswith(("https://", "http://")) or any(c.isspace() for c in value):
            return ""
        try:
            parsed = urlparse(value)
            return value if parsed.hostname and parsed.username is None else ""
        except ValueError:
            return ""

    def _submit_search(self, _event=None):
        if self._search_link():
            return self._focus_url()
        self.history_tree.focus_set()
        return "break"

    def _new_project_shortcut(self, _event=None):
        self._open_project()
        return "break"

    def _focus_url(self, _event=None) -> str:
        """Open a separate queue while busy; never replace a running project's input. @codex-comment"""
        link = self._search_link() if self.main_notebook.select() == self.history_tab else ""
        if link:
            self.history_query.set("")
            self._restore_history_placeholder()
        if self.is_downloading or self.is_analyzing:
            view = self._open_project()
            if self.is_downloading and not self._scheduled_at and not self._closing:
                view._submit_to = self
                view._submit_token = self._queue_token
                view.title("添加到下载队列")
                view.start_button.configure(text="加入队列")
        else:
            view = self
            view._hide_notice()
            view.main_notebook.select(view.download_tab)
        if link:
            view.url_var.set(link)
        view.url_entry.focus_set()
        view.url_entry.selection_range(0, tk.END)
        return "break"

    def _shortcut_analyze(self, _event=None) -> str:
        if not self.is_downloading and not self.is_analyzing and self.main_notebook.select() == self.download_tab:
            self._start_analyze()
        return "break"

    def _clear_history_placeholder(self, _event=None) -> None:
        if self.history_search.get() == "搜索任务或来源":
            self.history_search.delete(0, tk.END)
            self.history_search.configure(foreground=self.theme.color("#17191C"))

    def _restore_history_placeholder(self, _event=None) -> None:
        if not self.history_search.get().strip():
            self.history_search.delete(0, tk.END)
            self.history_search.insert(0, "搜索任务或来源")
            self.history_search.configure(foreground=self.theme.color("#98A2B3"))

    def _choose_output_dir(self) -> None:
        selected = filedialog.askdirectory(parent=self, initialdir=self.output_dir_var.get() or str(Path.home()))
        if selected:
            self.output_dir_var.set(selected)

    def _open_output_dir(self) -> None:
        try:
            path = Path(self.output_dir_var.get()).expanduser()
            if not path.exists() and self._other_claims().conflicts("", path, "direct"):
                self._project_conflict()
                return
            path.mkdir(parents=True, exist_ok=True)
            _open_folder(path)
        except OSError as exc:
            self._show_error(classify_error(exc))

    def _resolve_share_code(self, url: str) -> str:
        code = self.access_code_var.get().strip() or _share_access_code_from_url(url)
        if not code:
            code = self.share_code_store.read(url)
        if code:
            self.access_code_var.set(code)
        return code

    def _sync_share_code_controls(self) -> None:
        enabled = not (self.is_downloading or self.is_analyzing) and self.share_code_store.supports(self.url_var.get())
        state = tk.NORMAL if enabled else tk.DISABLED
        self.remember_share_code_check.configure(state=state)
        self.inline_remember.configure(state=state)
        self.forget_share_code_button.configure(state=state)

    def _forget_share_code(self) -> None:
        if self.is_analyzing or self.is_downloading:
            return
        if self.share_code_store.forget(self.url_var.get()):
            self.remember_share_code_var.set(False)
            self.access_code_var.set("")
            self.advanced_error_var.set("已忘记此分享的本机提取码")
        else:
            self.advanced_error_var.set("无法移除已保存的提取码")

    def _remember_share_code(self, url: str, code: str) -> None:
        if code and self.remember_share_code_var.get() and self.share_code_store.supports(url):
            if not self.share_code_store.remember(url, code):
                self._log("Windows 未能保存提取码；不影响本次任务。", "warning")

    def _start_analyze(self, *, browser_media: BrowserCandidate | None = None) -> None:
        """Validate input and snapshot the share credential used by this analysis. @codex-comment"""

        if self.is_analyzing or self.is_downloading or self._closing:
            return
        url = self.url_var.get().strip()
        try:
            parsed = urlparse(url)
            valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        except ValueError:
            valid = False
        if not valid:
            self._show_notice("warning", "链接格式不正确", "请输入完整的 http 或 https 视频页面、媒体直链或播放列表地址。")
            self.url_entry.focus_set()
            return

        access_code = "" if browser_media else self._resolve_share_code(url)
        self._analysis_share_code = access_code

        self._hide_notice()
        self._analysis_url = url
        self.queue_stop_event.clear()
        self._progress_paused = False
        self.advanced_error_var.set("")
        self._set_advanced_visible(False)
        self._set_busy_analyzing(True)
        self._clear_candidates()
        self._set_progress_value(0, animate=False)
        self._set_progress_busy(True)
        self.progress_detail_var.set("正在检查页面、媒体地址和通用解析器")
        self._draw_segments(0)
        self._log("开始解析媒体：" + redact_url(url))
        threading.Thread(
            target=self._analyze_worker,
            args=(browser_media.url if browser_media else url, self.referer_var.get().strip(), access_code, browser_media),
            daemon=True,
        ).start()

    def _analyze_worker(self, url: str, referer: str, access_code: str, browser_media: BrowserCandidate | None = None) -> None:
        try:
            candidates = discover_candidates(
                url,
                referer=referer,
                callback=self._core_callback,
                access_code=access_code,
            )
            if browser_media:
                candidates = [
                    replace(item, source_url=browser_media.source_page)
                    if item.source_type in {"direct", "hls"} else item
                    for item in candidates
                ]
            self.event_buffer.put("analysis_done", {"candidates": candidates})
        except Exception as exc:
            self.event_buffer.put("analysis_error", {"error": exc})

    def _schedule_download(self) -> None:
        if self.is_downloading or self.is_analyzing or self.start_button.instate(["disabled"]):
            return
        source, selected = self.candidates, self.candidate_tree.selection()
        minutes = simpledialog.askinteger(
            "定时下载", "多少分钟后开始？等待期间请保持客户端运行。", parent=self,
            initialvalue=30, minvalue=1, maxvalue=1440,
        )
        if minutes and self.candidates is source and self.candidate_tree.selection() == selected:
            self._start_download(delay_seconds=minutes * 60)

    def _planner(self, retry=False, *, directory=None):
        name = self.file_name_var.get() if directory is None else None
        if directory is None:
            directory = Path(self.output_dir_var.get()).expanduser()
        prefs = DesktopPreferences() if retry else self.__dict__.get("settings", DesktopPreferences())

        def plan(candidates):
            queue = _plan_output_paths(candidates, directory, name, avoid_existing=False)
            return plan_queue(queue, order=prefs.order, archive=prefs.archive)

        return plan

    def _preview_plan(self):
        if self.is_downloading or self.is_analyzing or not self.output_dir_var.get().strip():
            return
        return show_plan(self, self._planner(), self._selected_candidates(), list(self.history_records),
                         self._reserved_ids(others_only=True))

    def _start_download(self, *, retry_unfinished: bool = False, retry_id: str = "", delay_seconds: int = 0) -> None:
        """Persist all selected files before dispatching or appending a batch. @codex-comment"""

        if self.is_analyzing or self.is_downloading or self._closing:
            return
        if not self.analyzed_url or self.analyzed_url != self.url_var.get().strip():
            self._show_notice("warning", "请重新解析链接", "当前链接已改变，原来的媒体列表不再适用。")
            self.url_entry.focus_set()
            return
        if self.__dict__.get("_filter_after_id") is not None:
            self._apply_candidate_filter()
        retry_entries = self._unfinished_queue_entries() if retry_unfinished else []
        selected_candidates = [item[0] for item in retry_entries] if retry_unfinished else self._selected_candidates()
        if not selected_candidates:
            self._show_notice("warning", "尚未选择媒体", "先解析链接，然后选择一个或多个媒体条目。")
            return
        candidates, repeated_selection_count = _deduplicate_candidates(selected_candidates)
        concurrency = self._validated_concurrency()
        if concurrency is None:
            return

        if not retry_unfinished and not self.output_dir_var.get().strip():
            self._show_notice("warning", "请选择保存目录", "保存目录不能为空。")
            self.output_dir_entry.focus_set()
            return
        try:
            output_dir = Path(self.output_dir_var.get()).expanduser()
            queue = ([(candidate, path) for candidate, path, _record_id in retry_entries] if retry_unfinished
                     else self._planner(retry=bool(retry_id))(candidates))
        except (ValueError, OSError, RuntimeError):
            self._show_notice("warning", "无法安排保存位置", "请检查保存目录或关闭自动归档后重试。")
            return
        queue, skipped_existing_count = _filter_duplicate_queue(queue, self.history_records)
        claims = self._other_claims()
        occupied = 0
        if claims.ids:
            available = [(c, p) for c, p in queue
                         if not claims.conflicts(_candidate_media_key(c), p, c.source_type, retry_id)]
            if queue and not available:
                self._project_conflict()
                return
            occupied = len(queue) - len(available)
            queue = available

        if not queue:
            total_skipped = repeated_selection_count + skipped_existing_count
            self._show_notice("info", "没有需要下载的项目", f"已跳过 {total_skipped} 个重复或已存在的视频。")
            self._log(f"重复检测已跳过 {total_skipped} 个条目")
            return
        share_source_url = self.url_var.get().strip()
        share_access_code = self._resolve_share_code(share_source_url)
        keep_cache = self.keep_cache_var.get()
        preferences = self._download_preferences()
        try:
            self.history_store.protect_queue()
            if not retry_unfinished:
                output_dir.mkdir(parents=True, exist_ok=True)
            self._persist_queue(queue, preferences, concurrency, keep_cache, retry_id=retry_id)
        except OSError as exc:
            self._release_idle_queue()
            self._show_error(classify_error(exc))
            return
        if len(queue) == 1 and queue[0][0].source_type != "baidupan":
            self.file_name_var.set(queue[0][1].name)
        if occupied:
            self._report_occupied(occupied, len(queue))
        elif repeated_selection_count or skipped_existing_count:
            total_skipped = repeated_selection_count + skipped_existing_count
            self._show_notice("info", "已跳过重复视频", f"已跳过 {total_skipped} 项，其余 {len(queue)} 项将继续下载。")
            self._log(f"重复检测已跳过 {total_skipped} 个条目")

        referer_override = self.referer_var.get().strip()

        owner = self._submit_to
        append = (not delay_seconds and owner in self._projects and owner.is_downloading
                  and owner._queue_token is self._submit_token
                  and not owner._closing and not owner._scheduled_at and not owner._finishing_export
                  and not owner.queue_stop_event.is_set())
        if append:
            ids = tuple(entry[2] for entry in self._queue_entries)
            tasks = owner._append_tasks(ids, self.remember_share_code_var.get())
            self.access_code_var.set("")
            self.destroy()
            owner._show_tasks(reset=True)
            owner._raise_project()
            owner._show_notice("info", "已加入队列", f"新增 {len(tasks)} 项，当前批次共 {owner.queue_total} 项。")
            worker = threading.Thread(target=partial(owner._download_worker, tasks=tasks),
                                      args=(queue, concurrency, keep_cache, preferences, referer_override,
                                            share_source_url, share_access_code), daemon=True)
            owner._start_worker(worker, tasks)
            return
        if owner is not None:
            self._submit_to = self._submit_token = None
            self._update_project_labels()
            self.start_button.configure(text="开始下载")
            if not delay_seconds:
                self._show_notice("info", "已在独立项目中开始下载", "原队列已结束或改变，当前任务可独立控制。")
        self._recovering = False
        self._begin_queue(len(queue))
        self.download_thread = threading.Thread(
            target=partial(self._download_worker, tasks=list(self._transfers.values())),
            args=(
                queue,
                concurrency,
                keep_cache,
                preferences,
                referer_override,
                share_source_url,
                share_access_code,
            ),
            daemon=True,
        )
        if delay_seconds > 0:
            self._scheduled_at = time.monotonic() + delay_seconds
            self.pause_button.grid_remove()
            self.start_now_button.grid()
            self.stop_button.configure(text="取消定时")
            self._set_progress_value(0, animate=False)
            self._tick_schedule(self._queue_token)
        else:
            self._start_worker(self.download_thread, self._transfers.values())

    def _append_tasks(self, ids, remember=False):
        journal = {row.record_id: row for row in self.history_records}
        tasks = [_LiveTask(journal[key], self.queue_total + i, appended=True, remember=remember)
                 for i, key in enumerate(ids, 1)]
        self._transfers.update((task.key, task) for task in tasks)
        self._running_history_ids.update(ids)
        self._recent_batch_ids = ids
        self.queue_total += len(tasks)
        self._group_count += 1
        self.stop_button.configure(text="停止…")
        return tasks

    def _submit_batch(self, selected, directory, name, preferences):
        """Admit a public-link group without adopting the single-link editor's state."""
        if self._closing or self.is_analyzing or self.pending_history_retry or (
            self.is_downloading and (self._scheduled_at or self._finishing_export or self.queue_stop_event.is_set())
        ):
            self._show_notice("warning", "当前项目暂时无法追加", "请等待当前操作结束，或在新项目中导入。")
            return False
        concurrency = self._validated_concurrency()
        if not concurrency or not selected:
            return False
        keep_cache = self.keep_cache_var.get()
        candidates, _ = _deduplicate_candidates(selected)
        try:
            queue = self._planner(directory=directory)(candidates)
            queue, _ = _filter_duplicate_queue(queue, self.history_records)
            occupied = self._reserved_ids()
            claims = ProjectClaims([r for r in self.history_records if r.record_id in occupied])
            queue = [(c, p) for c, p in queue if not claims.conflicts(_candidate_media_key(c), p, c.source_type)]
            if not queue:
                self._show_notice("info", "没有需要下载的项目", "已跳过重复、已存在或正在下载的项目。")
                return False
            directory.mkdir(parents=True, exist_ok=True)
            self.history_store.protect_queue()
            entries = self._write_batch(queue, preferences, concurrency, keep_cache, batch_name=name)
        except (ValueError, OSError, RuntimeError) as exc:
            self._release_idle_queue()
            self._show_error(classify_error(exc))
            return False
        ids = tuple(key for _, _, key in entries)
        append = self.is_downloading
        if append:
            tasks = self._append_tasks(ids)
            self._show_tasks(reset=True)
            for peer in self._projects:
                if peer is not self:
                    peer._refresh_history()
        else:
            self._recovering = True
            self._recent_batch_ids = ids
            self._begin_queue(len(ids), ids=ids)
            tasks = list(self._transfers.values())
        worker = threading.Thread(target=partial(self._download_worker, tasks=tasks),
                                  args=(queue, concurrency, keep_cache, preferences, ""), daemon=True)
        if not append:
            self.download_thread = worker
        self._start_worker(worker, tasks)
        skipped = len(selected) - len(ids)
        self._show_notice("info", "批次已加入队列", f"新增 {len(ids)} 项" + (f" · 已跳过 {skipped} 项" if skipped else ""))
        return True

    def _start_worker(self, worker, tasks):
        try:
            worker.start()
        except (OSError, RuntimeError) as exc:
            # The batch was already journaled and counted. Close just this group.
            for task in tasks:
                self.event_buffer.put("queue_unresolved", {
                    "transfer": task, "record_id": task.key, "code": "failed", "message": classify_error(exc).message,
                })
            self.event_buffer.put("queue_finished", {"total": len(tasks), "failed": len(tasks)})

    def _tick_schedule(self, token) -> None:
        if token is not self._queue_token or not self._scheduled_at:
            return
        remaining = self._scheduled_at - time.monotonic()
        if remaining <= 0:
            self._start_now()
            return
        self.status_var.set(f"等待开始 · 共 {self.queue_total} 项")
        self.progress_detail_var.set(f"{_format_eta(remaining)}后开始")
        self._scheduled_timer = self.after(min(1000, max(1, int(1000 * remaining))), self._tick_schedule, token)

    def _clear_schedule(self) -> None:
        if self._scheduled_timer is not None:
            self.after_cancel(self._scheduled_timer)
            self._scheduled_timer = None
        self._scheduled_at = 0.0
        self.start_now_button.grid_remove()
        self.pause_button.grid()
        self.stop_button.configure(text="停止…" if self.queue_total > 1 else "停止")

    def _start_now(self) -> None:
        if not self._scheduled_at or self.queue_stop_event.is_set():
            return
        self._clear_schedule()
        self._set_progress_busy(True)
        self.status_var.set("正在准备下载")
        self.progress_detail_var.set(f"共 {self.queue_total} 项")
        self._start_worker(self.download_thread, self._transfers.values())

    def _begin_queue(self, total: int, *, recovery: list[DownloadRecord] | None = None, ids=()) -> None:
        # A recovery worker may be about to process rows still labelled as failed.
        if not ids:
            ids = (tuple(r.record_id for r in recovery) if recovery is not None
                   else tuple(entry[2] for entry in self._queue_entries))
        self._running_history_ids = set(ids)
        journal = {row.record_id: row for row in self.history_records}
        self._transfers = {key: _LiveTask(journal[key], i) for i, key in enumerate(ids, 1) if key in journal}
        self._group_count = 1
        self._group_totals = Counter()
        self._foreground = None
        if len(ids) > 1:
            self._recent_batch_ids = ids
        self.current_candidate = None
        self.current_record_id = ""
        self.current_job = None
        self.queue_total = total
        self._queue_rate = self.settings.bandwidth_kib * 1024
        self._check_archive = self.settings.archive != "none"
        self._queue_token = object()
        self._queue_index = 0
        self._ready_job = self._defer_request = None
        self.stop_button.configure(text="停止…" if total > 1 else "停止")
        self.queue_completed = 0
        self.queue_failed = 0
        self.queue_stop_event.clear()
        self._progress_paused = False
        self._reset_progress_estimator()
        self.active_name.configure(text="")
        self.locate_button.configure(state=tk.DISABLED)
        if self.notice_title.cget("text") in {"解析完成", "播放列表解析完成", "继续下载"}:
            self._hide_notice()
        self._set_downloading_state(True)
        keep_scope = self._batch_view and self._running_history_ids.issubset(self._batch_view)
        self._show_tasks(reset=True, batch=self._batch_view if keep_scope else ())
        for peer in self._projects:
            if peer is not self:
                peer._refresh_history()
        self._draw_segments(0)
        self._set_progress_value(0, animate=False)
        self._set_progress_busy(True)
        self.status_var.set("正在准备下载")
        self.progress_detail_var.set(f"正在建立下载队列，共 {total} 项")
        self._log(f"准备下载 {total} 个媒体条目")

    def _persist_queue(
        self, queue: list[tuple[VideoCandidate, Path]], preferences: DownloadPreferences | None = None,
        concurrency: int = 8, keep_cache: bool = True, *, retry_id: str = "",
    ) -> None:
        """Record the complete batch and its ordering before the first network transfer."""
        reusable = {(_candidate_media_key(candidate), str(path)): record_id
                    for candidate, path, record_id in self._queue_entries}
        self._queue_entries = self._write_batch(queue, preferences, concurrency, keep_cache,
                                                retry_id=retry_id, reusable=reusable)
        self._queue_source = self.url_var.get().strip()
        self._queue_requires_code = bool(self.access_code_var.get().strip())
        self._refresh_history()

    def _write_batch(self, queue, preferences, concurrency, keep_cache, *, retry_id="", reusable=None, batch_name=""):
        reusable = reusable or {}
        previous = {row.record_id: row for row in self.history_records}
        records = []
        entries = []
        queued_at = time.time()
        batch_id = uuid.uuid4().hex
        for index, (candidate, path) in enumerate(queue):
            key = (_candidate_media_key(candidate), str(path))
            record_id = (retry_id if len(queue) == 1 else "") or reusable.get(key) or uuid.uuid4().hex
            old = previous.get(record_id)
            record = self._make_history_record(candidate, path, record_id, "queued")
            records.append(replace(
                record, updated_at=queued_at, queued_at=old.queued_at if old else queued_at,
                batch_id=old.batch_id if old else batch_id, batch_index=old.batch_index if old else index,
                batch_name=old.batch_name if old else batch_name,
                queue_rank=old.queue_rank if old else 0,
                progress=old.progress if old else 0.0, bytes_done=old.bytes_done if old else 0,
                preferences=preferences, concurrency=concurrency, keep_cache=keep_cache,
            ))
            entries.append((candidate, path, record_id))
        self.history_records[:] = TaskStore.project(
            self.history_store.upsert_many(records), self._live_ids() | {row.record_id for row in records},
        )
        return entries

    def _unfinished_queue_entries(self) -> list[tuple[VideoCandidate, Path, str]]:
        if self._queue_source != self.url_var.get().strip():
            return []
        video_states = HISTORY_RETRY_STATES - {"subtitle_pending"}
        ranks = {row.record_id: row.queue_rank or float("inf") for row in self.history_records
                 if row.status in video_states and not row.manual_hold}
        eligible = (entry for entry in self._queue_entries if entry[2] in ranks
                    and (entry[0].source_type == "baidupan" or not entry[1].exists()))
        return sorted(eligible, key=lambda entry: ranks[entry[2]])

    def _sync_queue_retry(self) -> None:
        entries = self._unfinished_queue_entries()
        enabled = bool(entries) and not self.is_downloading and not self.is_analyzing
        self.retry_queue_button.configure(state=tk.NORMAL if enabled else tk.DISABLED,
                                          text=f"重试未完成 ({len(entries)})" if entries else "重试未完成")

    def _retry_unfinished_queue(self) -> None:
        if self.is_downloading or self.is_analyzing:
            return
        entries = self._unfinished_queue_entries()
        if not entries:
            return
        if len(entries) == 1:
            candidate, _, record_id = entries[0]
            if javrate_stream_identity(candidate.source_url, candidate.url):
                record = next((item for item in self.history_records if item.record_id == record_id), None)
                if record is not None:
                    self._resume_history_record(record)
                    return
        if self._queue_requires_code and not self._resolve_share_code(self.url_var.get().strip()):
            self._show_notice("warning", "需要提取码", "未找到可用的提取码，请重新输入后点击重试未完成。")
            self._set_advanced_visible(True)
            self.access_code_entry.focus_set()
            return
        self._start_download(retry_unfinished=True)

    def _validated_concurrency(self) -> int | None:
        try:
            value = int(self.concurrency_var.get())
            if 1 <= value <= 32:
                self.advanced_error_var.set("")
                return value
        except (ValueError, TypeError, tk.TclError):
            pass
        self._show_notice("warning", "并发数不正确", "请输入 1 到 32 之间的整数。")
        self.advanced_error_var.set("并发数：请输入 1 到 32 之间的整数。")
        self._set_advanced_visible(True)
        self.concurrency_entry.focus_set()
        self.concurrency_entry.selection_range(0, tk.END)
        return None

    def _download_worker(
        self,
        queue: list[tuple[VideoCandidate, Path]],
        concurrency: int,
        keep_cache: bool,
        preferences: DownloadPreferences,
        referer_override: str,
        share_source_url: str = "",
        share_access_code: str = "",
        pikpak_source_url: str = "",
        pikpak_access_code: str = "",
        overwrite_existing: bool = False,
        *, tasks=None,
    ) -> None:
        """Admit files independently, preserving the attempt budget within each file."""

        factory = _QueueJobFactory(
            concurrency=concurrency, keep_cache=keep_cache, preferences=preferences,
            referer_override=referer_override, share_source_url=share_source_url or pikpak_source_url,
            share_access_code=share_access_code or pikpak_access_code,
            overwrite_existing=overwrite_existing,
            bandwidth_limit=self.__dict__.get("_queue_rate", 0),
        )
        self._run_batch(
            [WorkItem(candidate, path) for candidate, path in queue],
            lambda item, task: self._transfer_item(replace(factory, transfer=task), item),
            tasks=tasks,
        )

    def _run_batch(self, items, attempt, resolver=None, *, tasks=None):
        if not tasks:
            # Standalone worker callers have no GUI journal or per-row controls.
            self._scheduler().run(items, lambda item: attempt(item, None), resolver)
            return
        events = self.event_buffer
        by_task = dict(zip(tasks, items, strict=True))

        def execute(task):
            outcome = "stopped"

            def emit(event, payload):
                nonlocal outcome
                if event == "queue_finished":
                    return
                if event in {"queue_item_retry", "queue_unresolved", "queue_item_failed"}:
                    self.dispatcher.feedback(task, payload.get("code") or classify_error(payload.get("error", "")).code)
                if event == "queue_unresolved":
                    outcome = ("subtitle_pending" if task.record.status == "subtitle_pending"
                               else "skipped" if payload["code"] == "skipped" else "failed")
                elif event.startswith("queue_item_") and event not in {"queue_item_started", "queue_item_retry"}:
                    outcome = event.removeprefix("queue_item_")
                events.put(event, {**payload, "index": task.index, "total": len(tasks),
                                   "record_id": task.key, "transfer": task})

            queue = SerialQueue(task.cancel, emit, BATCH_ITEM_MAX_ATTEMPTS, BATCH_ITEM_RETRY_BACKOFF_SECONDS,
                                discover=discover_candidates)
            queue.run([by_task[task]], lambda item: attempt(item, task), resolver)
            if outcome == "stopped":
                events.put("transfer_cancelled", {"transfer": task})
            return outcome

        def failed(task, exc):
            events.put("queue_unresolved", {"record_id": task.key, "transfer": task,
                                           "code": "failed", "message": classify_error(exc).message})

        def cancelled(task):
            if task.record.status == "queued":
                events.put("transfer_cancelled", {"transfer": task})

        summary = self.dispatcher.run(tasks, execute, self.queue_stop_event, failed, on_cancel=cancelled)
        events.put("queue_finished", summary)

    def _transfer_item(self, factory: _QueueJobFactory, item: WorkItem) -> tuple[str, dict]:
        if item.candidate.source_type != "baidupan" and not factory.overwrite_existing:
            if self.__dict__.get("_check_archive"):
                recheck_destination(item.output)
            if item.output.exists():
                return "skipped", {}
        if item.candidate.source_type != "baidupan":
            check_storage(item.output)
        result = self._run_download_attempt(factory, item.candidate, item.output)
        return checked_result(item.candidate, item.output, result)

    def _scheduler(self) -> SerialQueue:
        return SerialQueue(
            self.queue_stop_event, self.event_buffer.put,
            BATCH_ITEM_MAX_ATTEMPTS, BATCH_ITEM_RETRY_BACKOFF_SECONDS, discover=discover_candidates,
        )

    def _report_occupied(self, occupied, available):
        message = f"{occupied} 项被其他项目占用，未加入队列。其余 {available} 项继续下载。"
        self._log(message, "warning")
        self._show_notice("warning", "部分任务未加入队列", message)

    def _start_history_queue(self, records: list[DownloadRecord]) -> None:
        """Snapshot only requested retryable rows on Tk, then dispatch without live UI credentials. @codex-comment"""
        if self.is_downloading or self.is_analyzing or self._closing:
            return
        requested_ids = {r.record_id for r in records}
        plan = recovery_plan([r for r in self.history_records if r.record_id in requested_ids])
        requested = len(plan)
        claims = self._other_claims()
        if plan and claims.ids:
            plan = [r for r in plan if not claims.conflicts(r.media_key, Path(r.output_path), r.source_type, r.record_id)]
            if not plan:
                self._project_conflict()
                return
        if not plan:
            self.history_detail_var.set("当前范围没有需要继续的任务")
            return
        try:
            self.history_store.protect_queue()
        except OSError as exc:
            self._show_error(classify_error(exc))
            return
        self.pending_history_retry = None
        self._queue_entries = []
        self._queue_source = ""
        self._recovering = True
        self._hide_notice()
        self._begin_queue(len(plan), recovery=plan)
        if len(plan) < requested:
            self._report_occupied(requested - len(plan), len(plan))
        self.download_thread = threading.Thread(
            target=partial(self._recovery_worker, tasks=list(self._transfers.values())),
            args=(plan, self.history_records.copy()), daemon=True,
        )
        self._start_worker(self.download_thread, self._transfers.values())

    def _recovery_worker(self, plan: list[DownloadRecord], history: list[DownloadRecord], *, tasks=None) -> None:
        resolver = RecoveryResolver(discover_candidates, self.share_code_store, _completed_media_keys(history))
        self._run_batch(plan, self._run_recovery_item, resolver, tasks=tasks)

    def _run_recovery_item(self, item: WorkItem, task=None) -> tuple[str, dict]:
        """Rebuild a single job from its saved options; caption-only retries never enter the video backend. @codex-comment"""
        record = item.record
        assert record is not None
        candidate = item.candidate
        if record.status == "subtitle_pending":
            result = ("completed", {"output": str(item.output)})
            before = checked_result(candidate, item.output, result, expected_size=record.bytes_done)
            if before[0] == "failed":
                return before
            available = {track.language: track for track in candidate.subtitles if track.url}
            tracks = tuple(available.get(lang, SubtitleTrack(lang)) for lang in record.pending_subtitles)
            stop = task.cancel if task else self.queue_stop_event
            missing = save_hls_subtitles(
                item.output, tracks, make_headers(candidate.referer or candidate.source_url),
                stop, self._core_callback,
                limiter=subtitle_limiter(self._queue_rate, stop, self.dispatcher.budget),
            )
            if missing:
                result = "subtitle_pending", {"output": str(item.output), "pending_subtitles": missing}
            return checked_result(candidate, item.output, result, expected_size=record.bytes_done)

        factory = _QueueJobFactory(
            record.concurrency, record.keep_cache, record.preferences or DownloadPreferences(),
            "", record.source_url, item.access_code, False, self.__dict__.get("_queue_rate", 0), task,
        )
        state, detail = self._transfer_item(factory, item)
        if state == "failed" and item.access_code and classify_error(detail["error"]).code in INVALID_SHARE_CODE_ERRORS:
            self.share_code_store.forget(record.source_url, only_if=item.access_code)
        return state, detail

    def _run_download_attempt(
        self, factory: _QueueJobFactory, candidate: VideoCandidate, output: Path
    ) -> tuple[str, dict]:
        """Forward live backend events, returning one normalized terminal outcome to the queue."""
        task = factory.transfer if isinstance(factory, _QueueJobFactory) else None
        stop = task.cancel if task else self.queue_stop_event
        if stop.is_set():
            return "stopped", {}
        outcome = ("failed", {"error": "媒体下载未完成"})
        # Control callbacks can arrive after the worker has advanced to another job.
        defer_request = threading.Event()

        def receive(event: str, payload: dict) -> None:
            nonlocal outcome
            if task:
                payload = {**payload, "transfer": task}
                if event == "share_access_confirmed" and task.appended:
                    if task.remember and factory.share_access_code:
                        self.share_code_store.remember(candidate.source_url, factory.share_access_code)
                    return
            if event == "completed":
                detail = {"output": str(payload.get("output") or output)}
                if payload.get("pending_subtitles"):
                    outcome = "subtitle_pending", {**detail, "pending_subtitles": payload["pending_subtitles"]}
                else:
                    outcome = "completed", detail
            elif event == "stopped":
                outcome = "stopped", {}
            elif event in {"failed", "fatal"}:
                outcome = "failed", {"error": payload.get("error") or payload.get("message") or "媒体下载未完成"}
            elif event in {"paused", "resumed", "stopping"}:
                self._core_callback(event, {**payload, "attempt_token": defer_request})
            else:
                self._core_callback(event, payload)

        try:
            if task and factory.bandwidth_limit:
                factory = replace(factory, budget=self.dispatcher.budget)
            job = factory.create(candidate, output, receive)
            if task:
                task.job = job
            else:
                self.current_job = job
            if stop.is_set():
                job.stop()
                return "stopped", {}
            ready = {"job": job, "defer_request": defer_request}
            if task:
                ready["transfer"] = task
            self.event_buffer.put("job_ready", ready)
            job.run()
        except Exception as exc:
            outcome = "failed", {"error": exc}
        finally:
            if task:
                task.job = None
            else:
                self.current_job = None
        if defer_request.is_set() and outcome[0] in {"failed", "stopped"}:
            return ("stopped", {}) if stop.is_set() else ("deferred", {})
        if (task and task.appended and factory.share_access_code and outcome[0] == "failed"
                and classify_error(outcome[1]["error"]).code in INVALID_SHARE_CODE_ERRORS):
            self.share_code_store.forget(candidate.source_url, only_if=factory.share_access_code)
        return outcome

    def _toggle_pause(self) -> None:
        job = self.current_job
        # The worker can switch jobs before Tk receives the next job_ready or pause event.
        if (not job or job is not self._ready_job or self.queue_stop_event.is_set()
                or self.pause_button.instate(["disabled"]) or job.pause_event.is_set() == self._progress_paused):
            return
        if self._progress_paused:
            if self._resume_blocked():
                return
            job.resume()
        else:
            job.pause()

    def _can_defer(self, request: threading.Event | None) -> bool:
        return (
            self.is_downloading and 0 < self._queue_index < self.queue_total
            and request is not None and request is self._defer_request and not request.is_set()
            and self._ready_job is not None and self.current_job is self._ready_job
            and not self.queue_stop_event.is_set()
        )

    def _defer_current(self, request: threading.Event | None) -> None:
        job = self.current_job
        if job is None or request is None or not self._can_defer(request):
            return
        request.set()
        self.pause_button.configure(state=tk.DISABLED)
        self.partial_button.configure(state=tk.DISABLED)
        self.status_var.set("正在暂缓当前项")
        job.stop()

    def _stop_target(self):
        return (self._queue_token, self._queue_index, self.current_record_id, id(self.current_job),
                self._defer_request, self._scheduled_at)

    def _confirm_stop(self, target) -> None:
        def active():
            return self.is_downloading and not self.queue_stop_event.is_set() and target == self._stop_target()

        if active() and messagebox.askyesno(
            "停止下载", "停止当前下载和后续排队任务？已下载的文件及续传缓存会保留。",
            default=messagebox.NO, parent=self,
        ) and active():
            self._stop_download()

    def _request_stop(self) -> None:
        if self._scheduled_at and self.queue_total > 1:
            self._confirm_stop(self._stop_target())
            return
        if self.queue_total <= 1:
            self._stop_download()
            return
        request = self._defer_request
        menu = self.stop_menu
        menu.delete(0, tk.END)
        menu.add_command(
            label="暂缓当前项，继续下一项", command=partial(self._defer_current, request),
            state=tk.NORMAL if self._can_defer(request) else tk.DISABLED,
        )
        menu.add_separator()
        menu.add_command(label="停止整个队列…", command=partial(self._confirm_stop, self._stop_target()))
        button = self.stop_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _stop_download(self) -> None:
        self.queue_stop_event.set()
        if self._scheduled_at:
            self._clear_schedule()
            self.download_thread = None
            self.event_buffer.put("queue_finished", {"stopped": True, "total": self.queue_total})
            if self.__dict__.get("_history_changes") is None:
                self._drain_events()
            return
        self._set_progress_value(self.current_progress_value, animate=False)
        self.pause_button.configure(state=tk.DISABLED)
        self.stop_button.configure(state=tk.DISABLED)
        self.partial_button.configure(state=tk.DISABLED)
        self.status_var.set("正在安全停止")
        job = self.current_job
        for task in self._transfers.values():
            task.stop()
        if job and self._foreground is None:
            job.stop()

    def _combine_partial(self) -> None:
        job = self.current_job
        if not self.is_downloading or self.queue_stop_event.is_set() or not isinstance(job, DownloadJob) or self.partial_export_job is not None:
            return
        task = self._foreground
        if task and not self.dispatcher.begin_export(task, job):
            return
        self.partial_export_job = job
        self._sync_partial_button()
        try:
            threading.Thread(target=partial(self._partial_export_worker, task=task), args=(job,), daemon=True).start()
        except (OSError, RuntimeError) as exc:
            if task:
                self.dispatcher.end_export(task)
            self.event_buffer.put("partial_export_failed", {"job": job, "error": exc})

    def _partial_export_worker(self, job: DownloadJob, *, task=None) -> None:
        try:
            output = job.combine(require_all=False)
            self.event_buffer.put("partial_export_completed", {"job": job, "output": str(output)})
        except Exception as exc:
            self.event_buffer.put("partial_export_failed", {"job": job, "error": exc})
        finally:
            if task:
                self.dispatcher.end_export(task)

    def _sync_partial_button(self) -> None:
        supported = self.is_downloading and isinstance(self.current_job, DownloadJob) and not self.queue_stop_event.is_set()
        if supported and self._defer_request and self._defer_request.is_set():
            supported = False
        self.partial_button.configure(
            state=tk.NORMAL if supported and self.partial_export_job is None else tk.DISABLED,
            text="正在导出" if self.partial_export_job is not None else "合并部分",
        )

    def _selected_candidate(self) -> VideoCandidate | None:
        candidates = self._selected_candidates()
        return candidates[0] if candidates else None

    def _selected_candidates(self) -> list[VideoCandidate]:
        selection = set(self.candidate_tree.selection())
        if not selection:
            return []
        indices: list[int] = []
        for item in self.candidate_tree.get_children():
            if item not in selection:
                continue
            try:
                index = int(item)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(self.candidates):
                indices.append(index)
        return [self.candidates[index] for index in indices]

    def _schedule_candidate_filter(self, *_args) -> None:
        if self._filter_after_id is not None:
            self.after_cancel(self._filter_after_id)
        self._filter_after_id = self.after(150, self._apply_candidate_filter)

    def _apply_candidate_filter(self) -> None:
        if self._filter_after_id is not None:
            self.after_cancel(self._filter_after_id)
            self._filter_after_id = None
        if self.is_analyzing or self.is_downloading:
            return
        indices = filter_candidates(self.candidates, self.candidate_query_var.get())
        order = self.candidate_sort_var.get()
        if order != "原始顺序":
            indices.sort(key=lambda i: _natural_title_key(self.candidates[i].title), reverse=order == "标题降序")
        visible = tuple(str(i) for i in indices)
        visible_set = set(visible)
        selection = tuple(i for i in self.candidate_tree.selection() if i in visible_set)
        self.candidate_tree.selection_set(selection)
        self.candidate_tree.set_children("", *visible)
        self.candidate_count_var.set(f"{len(visible)} / {len(self.candidates)} 项")
        if visible:
            self.candidate_empty_label.place_forget()
        elif self.candidates:
            self.candidate_empty_label.configure(text="没有匹配的媒体")
            self.candidate_empty_label.place(relx=0.5, rely=0.78, anchor=tk.CENTER)
        self._sync_selection()
        self.select_all_button.configure(state=tk.NORMAL if visible else tk.DISABLED)
        self.best_button.configure(state=tk.NORMAL if visible else tk.DISABLED)

    def _select_best_candidate(self) -> None:
        if not self.candidates or self.is_analyzing or self.is_downloading:
            return
        items = self.candidate_tree.get_children()
        if not items:
            return
        if self.candidates[0].playlist_count > 1:
            self.candidate_tree.selection_set(items)
            self.candidate_tree.focus(items[0])
            self._sync_selection()
            return
        iid = max(items, key=lambda item: candidate_score(self.candidates[int(item)]))
        self.candidate_tree.selection_set(iid)
        self.candidate_tree.focus(iid)
        self.candidate_tree.see(iid)
        self._sync_selection()

    def _candidate_click(self, event):
        tree = self.candidate_tree
        if (not (self.is_downloading or self.is_analyzing) and not event.state & 0x0D
                and tree.identify_region(event.x, event.y) == "nothing" and not tree.identify_row(event.y)):
            tree.focus_set()
            return self._deselect_candidates()

    def _candidate_context(self, event):
        tree = self.candidate_tree
        if self.is_downloading or self.is_analyzing or tree.identify_region(event.x, event.y) != "cell":
            return "break"
        key = tree.identify_row(event.y)
        if key:
            tree.focus_set()
            tree.focus(key)
            if key not in tree.selection():
                tree.selection_set(key)
            self._show_candidate_context(event.x_root, event.y_root)
        return "break"

    def _candidate_keyboard_context(self, _event):
        tree = self.candidate_tree
        selection = tree.selection()
        if selection and not (self.is_downloading or self.is_analyzing):
            key = tree.focus() if tree.focus() in selection else selection[0]
            tree.see(key)
            bounds = tree.bbox(key)
            if bounds:
                self._show_candidate_context(tree.winfo_rootx() + 40, tree.winfo_rooty() + bounds[1] + bounds[3])
        return "break"

    def _show_candidate_context(self, x, y):
        tree = self.candidate_tree
        selection = tree.selection()
        visible = tree.get_children()
        source = self.candidates
        if not selection or self._filter_after_id is not None:
            return
        self._sync_selection()
        menu = self.candidate_context_menu
        menu.delete(0, tk.END)

        def add(label, callback):
            def invoke():
                if (not self.is_downloading and not self.is_analyzing and self._filter_after_id is None
                        and source is self.candidates and selection == tree.selection() and visible == tree.get_children()):
                    callback()
            menu.add_command(label=label, command=invoke)

        if self.analyzed_url and not self.start_button.instate(["disabled"]):
            add(self.start_button.cget("text"), self._start_download)
        if len(selection) == 1:
            add("预览媒体", self._preview_candidate)
        if not self.file_name_entry.instate(["disabled"]):
            add("编辑保存文件名", self._edit_candidate_name)
        add("复制标题", lambda: self._copy_text("\n".join(tree.set(key, "title") for key in selection)))
        menu.add_separator()
        if len(visible) > len(selection):
            add("全选当前结果", self._select_all_candidates)
        add("取消选择", self._deselect_candidates)
        menu.tk_popup(x, y)

    def _preview_candidate(self):
        if self.is_analyzing or self.is_downloading:
            return
        self._apply_candidate_filter()
        candidates = self._selected_candidates()
        if len(candidates) == 1:
            show_preview(self, candidates[0])

    def _edit_candidate_name(self):
        entry = self.file_name_entry
        entry.focus_set()
        entry.selection_range(0, len(Path(entry.get()).stem))

    def _select_all_candidates(self, _event=None) -> str:
        if self.candidates and not self.is_analyzing and not self.is_downloading:
            self.candidate_tree.selection_set(self.candidate_tree.get_children())
            self._sync_selection()
        return "break"

    def _deselect_candidates(self, _event=None) -> str:
        if not self.is_analyzing and not self.is_downloading:
            self.candidate_tree.selection_remove(self.candidate_tree.selection())
            self._sync_selection()
        return "break"

    def _media_filters(self):
        menu = self.media_menu
        menu.delete(0, tk.END)
        for title, term in (("至少 1080p", "height:>=1080"), ("至少 4K", "height:>=2160"),
                            ("至少 5 分钟", "duration:>=5m"), ("短于 1 分钟", "duration:<1m"),
                            ("含字幕", "有字幕"), ("不含字幕", "无字幕")):
            menu.add_command(label=title, command=partial(self._add_filter, term))
        menu.add_separator()
        menu.add_command(label="清空筛选", command=lambda: self.candidate_query_var.set(""))
        menu.tk_popup(self.media_filter.winfo_rootx(), self.media_filter.winfo_rooty() + self.media_filter.winfo_height())

    def _add_filter(self, term):
        fields = self.candidate_query_var.get().split()
        groups = ({"有字幕", "无字幕"}, {"height:>=1080", "height:>=2160"}, {"duration:>=5m", "duration:<1m"})
        group = next((group for group in groups if term in group), {term})
        self.candidate_query_var.set(" ".join([word for word in fields if word not in group] + [term]))

    def _sync_selection(self) -> None:
        """Reflect candidate type and batch shape in output controls and task details. @codex-comment"""

        if self.is_analyzing or self.is_downloading:
            return
        selection = tuple(self.candidate_tree.selection())
        selection_changed = selection != self._selection_ids
        self._selection_ids = selection
        candidates = self._selected_candidates()
        self.deselect_button.configure(state=tk.NORMAL if candidates else tk.DISABLED)
        self.start_button.configure(state=tk.NORMAL if candidates and self.analyzed_url == self.url_var.get().strip() else tk.DISABLED)
        self.schedule_button.configure(state=self.start_button.cget("state"))
        self.plan_button.configure(state=self.start_button.cget("state"))
        self.preview_button.configure(state=tk.NORMAL if len(candidates) == 1 else tk.DISABLED)
        if not candidates:
            self.start_button.configure(text="开始下载", state=tk.DISABLED)
            self.file_name_var.set("未选择媒体")
            self.file_name_entry.configure(state=tk.DISABLED)
            self.selection_var.set(f"已选择 0 / {len(self.candidates)} 项" if self.candidates else "尚未解析")
            self._refresh_format_details([])
            self.partial_button.grid_remove()
            self.task_controls.columnconfigure(2, weight=0)
            return
        candidate = candidates[0]
        file_stem = sanitize_file_name(candidate.title.split(" / ", 1)[0], "video")
        editable_name = len(candidates) == 1 and candidate.source_type != "baidupan"
        self.file_name_entry.configure(state=tk.NORMAL if editable_name else tk.DISABLED)
        if selection_changed:
            if len(candidates) > 1:
                self.file_name_var.set("按各条目标题命名")
            elif candidate.source_type == "baidupan":
                self.file_name_var.set("由分享目录决定")
            else:
                self.file_name_var.set(file_stem + _default_suffix_for_candidate(candidate))
        if len(candidates) > 1:
            order = {"title": "按标题升序", "shortest": "短视频优先"}.get(self.settings.order, "按列表顺序")
            self.selection_var.set(f"已选择 {len(candidates)} / {len(self.candidates)} 项 · {order} · 同时下载 {self.settings.simultaneous} 项")
            self.start_button.configure(text=f"下载选中项 ({len(candidates)})")
        else:
            self.selection_var.set(_candidate_summary(candidate))
            self.start_button.configure(text="开始下载")
        if self._submit_to:
            self.start_button.configure(text=f"加入队列 ({len(candidates)})")
        if candidate.referer and not self.referer_var.get().strip():
            self.referer_var.set(candidate.referer)
        self._refresh_format_details(candidates)
        if candidate.source_type == "hls":
            self.task_controls.columnconfigure(2, weight=1)
            self.partial_button.grid()
        else:
            self.partial_button.grid_remove()
            self.task_controls.columnconfigure(2, weight=0)

    def _refresh_format_details(self, candidates: list[VideoCandidate]) -> None:
        for item in self.format_tree.get_children():
            self.format_tree.delete(item)
        if candidates and candidates[0].formats:
            self.format_tab.grid()
        else:
            self.format_tab.grid_remove()
        for index, media_format in enumerate(candidates[0].formats if candidates else ()):
            self.format_tree.insert(
                "",
                tk.END,
                iid=f"format-{index}",
                values=(
                    media_format.format_id or "-",
                    media_format.resolution or "仅音频",
                    f"{media_format.fps:g}" if media_format.fps else "-",
                    media_format.dynamic_range or "SDR",
                    media_format.vcodec or "-",
                    media_format.acodec or "-",
                    f"{media_format.tbr:.0f} kbps" if media_format.tbr else "-",
                    _format_size(media_format.filesize) if media_format.filesize else "-",
                    media_format.protocol or "-",
                ),
            )

        self.subtitle_choices = _subtitle_choice_map(candidates)
        native_vtt = bool(self.subtitle_choices) and all(candidate.source_type == "hls" for candidate in candidates)
        if native_vtt:
            self.subtitle_format_var.set("vtt")
        subtitle_values = ["不下载字幕", "全部可用", *self.subtitle_choices] if self.subtitle_choices else ["不下载字幕"]
        self.subtitle_combo.configure(values=subtitle_values)
        if self.subtitle_var.get() not in subtitle_values:
            self.subtitle_var.set("不下载字幕")
        subtitle_state = tk.NORMAL if self.subtitle_choices and not native_vtt else tk.DISABLED
        self.auto_subtitle_check.configure(state=subtitle_state)
        self.subtitle_combo.configure(state="readonly" if self.subtitle_choices else tk.DISABLED)
        self.subtitle_format_combo.configure(state="readonly" if self.subtitle_choices and not native_vtt else tk.DISABLED)
        self.embed_subtitle_check.configure(state=tk.NORMAL if self.subtitle_choices and not native_vtt and ffmpeg_capability().available else tk.DISABLED)
        self.quality_combo.configure(state="readonly" if any(item.source_type in {"youtube", "ytdlp"} for item in candidates) else tk.DISABLED)

    def _on_subtitle_selected(self) -> None:
        _language, automatic_only = self.subtitle_choices.get(self.subtitle_var.get(), ("", False))
        if automatic_only:
            self.auto_subtitle_var.set(True)

    def _download_preferences(self) -> DownloadPreferences:
        quality = {
            "最佳质量": "best",
            "最高 1080p": "1080p",
            "最高 720p": "720p",
            "较小文件": "compact",
        }.get(self.quality_var.get(), "best")
        subtitle = self.subtitle_var.get()
        languages: tuple[str, ...] = ()
        if subtitle == "全部可用":
            languages = ("all",)
        elif subtitle and subtitle != "不下载字幕":
            language, automatic_only = self.subtitle_choices.get(subtitle, (subtitle, False))
            languages = (language,)
            if automatic_only:
                self.auto_subtitle_var.set(True)
        return DownloadPreferences(
            quality=quality,
            subtitle_languages=languages,
            include_auto_subtitles=self.auto_subtitle_var.get(),
            subtitle_format=self.subtitle_format_var.get() or "srt",
            embed_subtitles=self.embed_subtitle_var.get() and ffmpeg_capability().available,
        )

    def _clear_candidates(self) -> None:
        if self._filter_after_id is not None:
            self.after_cancel(self._filter_after_id)
            self._filter_after_id = None
        for item in self._candidate_ids:
            if self.candidate_tree.exists(item):
                self.candidate_tree.delete(item)
        self._candidate_ids = ()
        self.workspace.grid_remove()
        self.defaults.grid()
        self.candidate_query_var.set("")
        self.candidate_sort_var.set("原始顺序")
        self.candidates = []
        self.analyzed_url = ""
        self._selection_ids = ()
        self.candidate_count_var.set("等待解析")
        self.selection_var.set("正在查找可下载媒体")
        if hasattr(self, "candidate_empty_label"):
            self.candidate_empty_label.configure(text="正在解析媒体" if self.is_analyzing else "暂无媒体")
            self.candidate_empty_label.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
        for item in self.candidate_tree.get_children():
            self.candidate_tree.delete(item)
        if hasattr(self, "format_tree"):
            self.format_tab.grid_remove()
            for item in self.format_tree.get_children():
                self.format_tree.delete(item)
        self.subtitle_combo.configure(values=("不下载字幕",))
        self.subtitle_choices = {}
        self.subtitle_var.set("不下载字幕")
        self.start_button.configure(text="开始下载")
        self.best_button.configure(state=tk.DISABLED)
        self.select_all_button.configure(state=tk.DISABLED)
        self.deselect_button.configure(state=tk.DISABLED)
        self.file_name_entry.configure(state=tk.DISABLED)
        self.start_button.configure(state=tk.DISABLED)

    def _set_busy_analyzing(self, busy: bool) -> None:
        """Reflect analysis state in primary and history actions. @codex-comment"""

        self.is_analyzing = busy
        self.active_name.configure(text="")
        self._sync_dock()
        self.candidate_empty_label.configure(text="正在解析媒体" if busy else "暂无媒体")
        self.analyze_button.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.status_var.set("正在解析媒体" if busy else "等待开始下载")
        self._sync_input_controls()
        self._sync_history_actions()

    def _poll_browser_inbox(self) -> None:
        if self.browser_inbox is None:
            return
        try:
            # Only one reader. Never deliver captured media to a hidden or busy project.
            focused = self.focus_displayof()
            target = focused.winfo_toplevel() if focused else self
            if focused is None and self not in self._projects:
                target = self._projects[0] if self._projects else None
            if target not in self._projects:
                return
            # Append editors close automatically on submit. Leave the message in the encrypted inbox.
            if (not target._closing and target._pending_browser is None and target._submit_to is None
                    and target.state() not in {"withdrawn", "iconic"}):
                candidate = self.browser_inbox.pop()
                if candidate:
                    target._offer_browser(candidate)
        except BrowserCompanionError as exc:
            self._log(f"浏览器伴侣收件箱已重置：{exc}", "warning")
            try:
                self.browser_inbox.clear()
            except BrowserCompanionError:
                pass
        finally:
            self._inbox_timer = self.after(BROWSER_INBOX_INTERVAL_MS, self._poll_browser_inbox)

    def _browser_lifetime(self, candidate):
        ttl = getattr(self._project_root.browser_inbox, "ttl_seconds", DEFAULT_TTL_SECONDS)
        age = time.time() - float(candidate.received_at)
        return ttl - age if 0 <= age < ttl else 0

    def _offer_browser(self, candidate):
        remaining = self._browser_lifetime(candidate)
        if not remaining:
            return
        if (self.is_downloading or self.is_analyzing or self.url_var.get().strip() or self.access_code_var.get()
                or self.referer_var.get() or self.candidates or self.main_notebook.select() == self.batch_workspace):
            self._pending_browser = candidate
            self._offer_timer = self.after(ceil(remaining * 1000), self._dismiss_browser)
            self.incoming.grid(row=3, column=0, sticky="ew")
        else:
            self._accept_browser_media(candidate)

    def _take_browser(self, accept):
        candidate = self._pending_browser
        if not candidate or self._closing:
            return
        if accept and self._browser_lifetime(candidate):
            self._open_project()._accept_browser_media(candidate)
        self._dismiss_browser()

    def _dismiss_browser(self):
        if self._offer_timer is not None:
            self.after_cancel(self._offer_timer)
            self._offer_timer = None
        self._pending_browser = None
        self.incoming.grid_remove()

    def _accept_browser_media(self, candidate: BrowserCandidate) -> None:
        """Use the captured URL for transport while retaining its page for history."""
        self.main_notebook.select(self.download_tab)
        self.url_var.set(candidate.source_page)
        self.referer_var.set(candidate.source_page)
        self._log(f"浏览器伴侣已发送 {candidate.kind.upper()} 媒体：{redact_url(candidate.url)}")
        self._start_analyze(browser_media=candidate)

    def _start_browser_companion_setup(self) -> None:
        if sys.platform != "win32":
            return
        installer, bridge, extension = _browser_companion_package_paths()
        if not installer.is_file() or not bridge.is_file() or not extension.is_dir():
            self._show_notice("warning", "浏览器组件不完整", "请使用正式便携包中的桌面程序启动此功能。")
            return
        approved = messagebox.askyesno(
            "连接浏览器",
            "将为当前 Windows 用户注册本地浏览器桥接，并打开扩展目录。是否继续？",
            parent=self,
        )
        if not approved:
            return
        self.companion_button.configure(state=tk.DISABLED)
        self.status_var.set("正在注册浏览器伴侣")
        threading.Thread(
            target=self._browser_companion_setup_worker,
            args=(installer, _browser_companion_installed_extension_path()),
            daemon=True,
        ).start()

    def _start_baidupan_login(self) -> None:
        """Open the isolated connector login console without reading account credentials. @codex-comment"""

        if sys.platform != "win32":
            return
        connector = find_baidupcs_executable()
        if connector is None:
            self._show_notice("warning", "百度网盘连接器缺失", "请使用包含 BaiduPCS-Go 的完整 Windows 便携包。")
            return
        approved = messagebox.askyesno(
            "连接百度网盘",
            "将打开独立的百度网盘连接器终端。账号输入和授权状态由连接器管理，本软件不会读取输入内容。是否继续？",
            parent=self,
        )
        if not approved:
            return
        try:
            subprocess.Popen(
                [str(connector), "login"],
                cwd=connector.parent,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
        except OSError as exc:
            self._show_error(classify_error(HlsError("百度网盘连接器无法启动")))
            self._log(f"百度网盘连接器启动失败：{exc}", "warning")
            return
        self.status_var.set("等待百度网盘登录")
        self._show_notice("info", "已打开百度网盘连接器", "在独立终端完成登录后，返回客户端重新开始下载。")

    def _browser_companion_setup_worker(self, installer: Path, extension: Path) -> None:
        try:
            completed = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(installer),
                ],
                cwd=installer.parent,
                capture_output=True,
                text=True,
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "注册脚本执行失败").strip().splitlines()[-1]
                raise OSError(detail)
            self.event_buffer.put("browser_companion_installed", {"extension": str(extension)})
        except (OSError, subprocess.SubprocessError) as exc:
            self.event_buffer.put("browser_companion_install_error", {"error": str(exc)})

    def _sync_dock(self):
        if self.is_analyzing or self.is_downloading:
            self.dock.grid()
            if self.is_downloading:
                self.task_controls.grid()
            else:
                self.task_controls.grid_remove()
        else:
            self.dock.grid_remove()

    def _set_downloading_state(self, active: bool) -> None:
        """Enable only controls supported by the current provider job. @codex-comment"""

        if not active and self.__dict__.get("partial_export_job") is not None:
            # Keep this project busy and retain its cache and journal claims until both workers finish.
            self._finishing_export = True
            self.stop_button.configure(state=tk.DISABLED)
            self.pause_button.configure(state=tk.DISABLED)
            return
        self.is_downloading = active
        if not active:
            self._running_history_ids = set()
            self._transfers = {}
            self._foreground = None
            self._ready_job = self._defer_request = None
            if self.__dict__.get("_history_changes") is None:
                self._release_idle_queue()
        if hasattr(self, "dock"):
            self._sync_dock()
        self.start_button.configure(state=tk.DISABLED if active else (tk.NORMAL if self.candidates else tk.DISABLED))
        self.analyze_button.configure(state=tk.DISABLED if active else tk.NORMAL)
        pause_supported = (
            active
            and self.current_candidate is not None
            and self.current_candidate.source_type not in {"baidupan", "ytdlp", "youtube"}
        )
        self.pause_button.configure(state=tk.NORMAL if pause_supported else tk.DISABLED)
        self.stop_button.configure(state=tk.NORMAL if active else tk.DISABLED)
        self._sync_partial_button()
        if not active:
            self.pause_button.configure(text="暂停")
            self._set_progress_value(self.current_progress_value, animate=False)
        self._sync_input_controls()
        self._sync_history_actions()

    def _core_callback(self, event: str, payload: dict) -> None:
        self.event_buffer.put(event, payload)

    def _poll_download_events(self):
        try:
            self._drain_events()
            self._refresh_activity()
        finally:
            self._events_timer = self.after(UI_REFRESH_INTERVAL_MS, self._poll_download_events)

    def _drain_events(self) -> None:
        """Apply ordered worker events on Tk and persist one last state per ID per tick. @codex-comment"""
        reservations = self._running_history_ids
        self._history_changes = {}
        try:
            for event, payload in self.event_buffer.drain():
                if event != "segment":
                    self._flush_segment_updates()
                task = payload.get("transfer")
                if task is not None:
                    if self._transfers.get(task.key) is not task or task.finished:
                        continue
                    self._transfer_event(task, event, payload)
                else:
                    self._handle_event(event, payload)
            self._flush_segment_updates()
            if self._history_changes:
                self.history_store.save_changes(list(self._history_changes.values()))
        except OSError:
            self._stop_download()
            self._show_notice("warning", "任务记录保存失败", "请检查磁盘空间和目录权限。已保留先前的续传记录。")
        finally:
            if not self.is_downloading:
                self._release_idle_queue()
            if self._history_changes or reservations is not self._running_history_ids:
                _publish_history(self)
            self._history_changes = None

    def _focus_transfer(self, task):
        """The dock follows one file. Switching it never touches a worker's actual state."""
        self._foreground = task
        self.current_record_id = task.key
        self.current_candidate = task.candidate
        self._queue_index = task.index
        self._ready_job = self.current_job = task.ready
        self._defer_request = task.token
        self._progress_paused = task.paused
        self._reset_progress_estimator()
        self.current_progress_value, self.current_bytes_done = task.percent, task.received
        self.last_progress_bytes = task.received
        self._set_progress_value(task.percent, animate=False)
        self._draw_segments(task.segments)
        self.active_name.configure(text=Path(task.record.output_path).name)
        self.locate_button.configure(state=tk.NORMAL)
        self.status_var.set("已暂停" if task.paused else f"正在下载 {task.index}/{self.queue_total}")
        self.progress_detail_var.set(f"{task.percent:.0f}% · {_format_size(task.received)}")
        can_pause = task.ready and task.job is task.ready and task.record.source_type not in {"youtube", "ytdlp", "baidupan"}
        self.pause_button.configure(text="继续" if task.paused else "暂停",
                                    image=self.theme.icon("play" if task.paused else "pause"),
                                    state=tk.NORMAL if can_pause else tk.DISABLED)
        if task.record.source_type == "hls":
            self.partial_button.grid()
        else:
            self.partial_button.grid_remove()
        self._sync_partial_button()

    def _transfer_event(self, task, event, payload):
        """Route coalesced progress by identity, never by completion order or selection."""
        if "attempt_token" in payload and payload["attempt_token"] is not task.token:
            return
        if event == "queue_item_started":
            payload["total"] = self.queue_total
            task.candidate = payload["candidate"]
            task.sampled = time.monotonic()
            if self._foreground is None:
                self._foreground = task
            if self._foreground is not task:
                self._create_history_record(task.candidate, Path(payload["output"]), task.key)
                return
        focused = self._foreground is task
        if event == "job_ready":
            if payload["job"] is not task.job or task.cancel.is_set():
                return
            task.ready, task.token = task.job, payload["defer_request"]
            task.retry_until = 0
            if self.dispatcher.snapshot()[2] and self._controllable(task):
                task.paused_by_all = True
                task.ready.pause()
            if focused:
                self.current_job = task.job
        elif event == "progress":
            task.sample(payload)
            if not focused:
                self._history_update(task=task)
                return
        elif event == "started":
            task.segments = int(payload.get("total", 0))
            if not focused:
                self._history_update(status="downloading", force=True, task=task)
                return
        elif event in {"paused", "resumed"}:
            task.paused = event == "paused"
            task.sampled = time.monotonic()
            if not focused:
                self._history_update(status="paused" if task.paused else "downloading", force=True, task=task)
                return
        elif event in {"queue_item_retry", "subtitles_started"}:
            if event == "queue_item_retry":
                task.speed = 0
                task.retry_until = time.monotonic() + payload.get("delay", 0)
                task.retry_number = payload["attempt"]
            task.ready = task.token = None
            task.paused = False
            if not focused and event == "queue_item_retry":
                self._log(f"任务 {task.index} 正在重试 · 第 {payload['attempt']} 次", "warning")
                return
        elif event == "transfer_cancelled":
            event = "queue_item_stopped"
        if not focused and event in {"job_ready", "stopping", "segment", "combining", "combined"}:
            return
        if event == "queue_resolving" and self._foreground:
            return
        self._handle_event(event, payload)
        if event in {"queue_item_completed", "queue_item_failed", "queue_item_stopped", "queue_item_skipped",
                     "queue_item_deferred", "queue_item_subtitle_pending", "queue_unresolved"}:
            task.finished = True
            task.ready = task.token = None
            if focused:
                self.current_job = self._ready_job = self._defer_request = self._foreground = None
                self.pause_button.configure(state=tk.DISABLED)
                self._sync_partial_button()
                other = next((t for t in self._transfers.values() if not t.finished and t.candidate), None)
                if other:
                    self._focus_transfer(other)
                elif any(t.state == "waiting" for t in self._transfers.values()):
                    self.status_var.set("等待下载")
                    self.active_name.configure(text="")
                    self.progress_detail_var.set("等待空闲下载位置")

    def _handle_event(self, event: str, payload: dict) -> None:
        """Apply coalesced worker events and clear in-memory share codes at terminal states. @codex-comment"""

        task = payload.get("transfer")
        focused = task is None or self._foreground is task
        if "attempt_token" in payload and payload["attempt_token"] is not self._defer_request:
            return
        if focused and event in {"queue_resolving", "queue_item_started", "queue_item_retry", "subtitles_started"}:
            self._ready_job = self._defer_request = None

        if event == "media_inspected":
            self.inspector.finish(payload)
        elif event == "analysis_done":
            self._on_analysis_done(payload["candidates"])
        elif event == "analysis_error":
            if self._discard_stale_analysis():
                return
            error = classify_error(payload.get("error", "解析失败"))
            used_code, self._analysis_share_code = self._analysis_share_code, ""
            if used_code and error.code in INVALID_SHARE_CODE_ERRORS:
                self.share_code_store.forget(self._analysis_url, only_if=used_code)
            retry_record = self.pending_history_retry
            self.pending_history_retry = None
            self.access_code_var.set("")
            self._set_progress_value(0, animate=False)
            self._set_busy_analyzing(False)
            self.candidate_count_var.set("解析未完成")
            self.progress_detail_var.set("解析未完成")
            if retry_record is not None:
                self.status_var.set("历史任务无法继续")
                self._log(f"历史任务重新解析失败：{error.detail or error.message}", "warning")
                if error.code in SHARE_CODE_ERRORS:
                    self.pending_history_retry = retry_record
                    self._show_notice("warning", "需要重新输入提取码", "输入提取码后按回车，匹配成功后会自动继续下载。")
                else:
                    self._show_notice("warning", "需要更新原链接", "脱敏来源已失效，请粘贴原视频页面链接后重新解析。")
            else:
                self._show_error(error)
            if error.code in SHARE_CODE_ERRORS:
                self.advanced_error_var.set(error.message)
                self._set_advanced_visible(True)
                self.after_idle(self.access_code_entry.focus_set)
        elif event == "browser_companion_installed":
            self.companion_button.configure(state=tk.NORMAL)
            extension = Path(str(payload.get("extension", "")))
            try:
                if extension.is_dir():
                    os.startfile(extension)
                _open_browser_extensions_page()
            except OSError as exc:
                self._log(f"浏览器扩展目录未能自动打开：{exc}", "warning")
            self.status_var.set("浏览器伴侣已注册")
            self._show_notice("success", "浏览器伴侣已注册", "扩展目录和浏览器扩展管理页已打开。")
        elif event == "browser_companion_install_error":
            self.companion_button.configure(state=tk.NORMAL)
            self.status_var.set("浏览器伴侣注册失败")
            self._show_notice("warning", "浏览器伴侣注册失败", str(payload.get("error", "请检查便携包是否完整。")))
        elif event == "job_ready":
            if payload["job"] is self.current_job and not self.queue_stop_event.is_set():
                self._ready_job = payload["job"]
                self._defer_request = payload.get("defer_request")
                self._set_downloading_state(True)
        elif event == "queue_resolving":
            self._queue_index = int(payload["index"])
            self.current_candidate = None
            self.current_record_id = ""
            self.active_name.configure(text=payload["title"])
            self.locate_button.configure(state=tk.DISABLED)
            self.pause_button.configure(text="暂停", state=tk.DISABLED)
            self.partial_button.configure(state=tk.DISABLED)
            self._set_progress_busy(True)
            self.status_var.set(f"正在恢复 {payload['index']}/{payload['total']}")
            self.progress_detail_var.set(f"正在核对来源和本地文件 · {payload['title']}")
        elif event == "queue_unresolved":
            record = next((r for r in self.history_records if r.record_id == payload["record_id"]), None)
            if record is not None:
                status = "skipped" if payload["code"] == "skipped" else "failed"
                if record.status == "subtitle_pending":
                    status = "subtitle_pending"
                _record_change(self, replace(
                    record, status=status, error_code=payload["code"], manual_hold=False,
                    error_message=payload["message"], updated_at=time.time(),
                ))
                self._log(f"{record.title}：{payload['message']}", "info" if status == "skipped" else "warning")
        elif event == "queue_item_started":
            self._progress_paused = False
            candidate = payload["candidate"]
            output_path = Path(payload["output"])
            self.current_candidate = candidate
            index = int(payload.get("index", 1))
            self._queue_index = index
            entry = self._queue_entries[index - 1] if 0 < index <= len(self._queue_entries) else None
            self.current_record_id = (
                payload.get("record_id") or (entry[2] if entry and entry[1] == output_path else "")
                or uuid.uuid4().hex
            )
            self._reset_progress_estimator()
            self._set_progress_value(0, animate=False)
            self._set_progress_busy(True)
            self._draw_segments(0)
            self.pause_button.configure(text="暂停", state=tk.DISABLED)
            self.partial_button.configure(state=tk.DISABLED)
            self.active_name.configure(text=output_path.name)
            self.locate_button.configure(state=tk.NORMAL)
            self.pause_button.configure(image=self.theme.icon("pause"))
            if candidate.source_type == "hls":
                self.partial_button.grid()
            else:
                self.partial_button.grid_remove()
            record = self._create_history_record(candidate, output_path)
            total = int(payload.get("total", 1))
            action = "正在补字幕" if record.status == "subtitle_pending" else "正在下载"
            self.status_var.set(f"{action} {index}/{total}")
            self.progress_detail_var.set(f"队列 {index}/{total} · 正在准备 {output_path.name}")
            self._log(f"队列 {index}/{total}：{redact_url(candidate.url)}")
        elif event == "share_access_confirmed":
            if not self._recovering and self.current_candidate is not None and self.current_candidate.source_type == "baidupan":
                self._remember_share_code(self.current_candidate.source_url, self.access_code_var.get().strip())
        elif event in {"subtitles_started", "queue_item_subtitle_pending"}:
            if focused:
                self._set_progress_value(100, animate=False)
            self._history_update(
                status="subtitle_pending", progress=100.0, output_path=Path(payload["output"]),
                pending_subtitles=tuple(payload["pending_subtitles"]), force=True, task=task,
            )
            if event == "subtitles_started" and focused:
                self.pause_button.configure(state=tk.DISABLED)
                self.partial_button.configure(state=tk.DISABLED)
                self.status_var.set("视频已保存，正在下载字幕")
            else:
                self._log("视频已保存，待补字幕：" + "、".join(payload["pending_subtitles"]), "warning")
        elif event == "queue_item_skipped":
            self._history_update(status="skipped", force=True, task=task)
            self._log("保存位置已存在同名文件，已跳过。")
        elif event == "queue_item_completed":
            self.queue_completed += 1
            if focused:
                self._set_progress_value(100, animate=False)
            output = Path(str(payload.get("output", "")))
            self._history_update(status="completed", progress=100.0, output_path=output, force=True, task=task)
            self._log("已完成：" + output.name)
        elif event == "queue_item_retry":
            if self.queue_stop_event.is_set():
                return
            self._progress_paused = False
            self.pause_button.configure(text="暂停", state=tk.DISABLED)
            self.partial_button.configure(state=tk.DISABLED)
            self._set_progress_busy(True)
            attempt = int(payload.get("attempt", 2))
            max_attempts = int(payload.get("max_attempts", BATCH_ITEM_MAX_ATTEMPTS))
            index = int(payload.get("index", 1))
            total = int(payload.get("total", 1))
            reason = payload.get("message") or classify_error(payload.get("error", "媒体下载未完成")).message
            self.status_var.set(f"正在重试当前文件 {attempt}/{max_attempts}")
            self.progress_detail_var.set(f"队列 {index}/{total} · 当前文件第 {attempt}/{max_attempts} 次尝试")
            self._log(f"当前文件上次尝试失败：{reason}；开始第 {attempt}/{max_attempts} 次尝试", "warning")
        elif event == "queue_item_failed":
            if focused:
                self._set_progress_value(self.current_progress_value, animate=False)
            self.queue_failed += 1
            error = classify_error(payload.get("error", "媒体下载未完成"))
            if not self._recovering and not (task and task.appended) and error.code in INVALID_SHARE_CODE_ERRORS:
                used_code = self.access_code_var.get().strip()
                if used_code:
                    self.share_code_store.forget(self.url_var.get(), only_if=used_code)
                self.access_code_var.set("")
            self._history_update(status="failed", error=error, force=True, task=task)
            self._log(f"下载失败：{error.message}", "error")
        elif event == "queue_item_deferred":
            error = UserFacingError("deferred", "已暂缓", "已暂缓此项，可稍后继续下载。", "继续下载")
            self._history_update(status="stopped", error=error, force=True, task=task)
            self._log("已暂缓当前项，继续处理队列。")
        elif event == "queue_item_stopped":
            self._history_update(status="stopped", force=True, task=task)
            self._log("当前条目已停止，已保留续传数据。")
        elif event == "queue_finished":
            if self.__dict__.get("_group_count", 0):
                self._group_count -= 1
                self._group_totals.update(payload)
                if self._group_count:
                    return
                payload = self._group_totals
            if self.settings.notify and not payload.get("stopped"):
                self.bell()
            if not self._recovering:
                self.access_code_var.set("")
            self._recovering = False
            queued_ids = {entry[2] for entry in self._queue_entries}
            queued_ids.update(self._running_history_ids)
            self._set_downloading_state(False)
            self.current_job = None
            if self._recent_batch_ids and not self._batch_view:
                self.batch_button.configure(text="最近一批")
            for record in self.history_records:
                if record.record_id in queued_ids and record.status == "queued":
                    _record_change(self, replace(record, status="stopped"))
            self._sync_queue_retry()
            completed = int(payload.get("completed", 0))
            failed = int(payload.get("failed", 0))
            total = int(payload.get("total", 0))
            skipped = int(payload.get("skipped", 0))
            pending = int(payload.get("subtitle_pending", 0))
            deferred = int(payload.get("deferred", 0))
            cancelled = int(payload.get("cancelled", 0))
            if cancelled and not payload.get("stopped"):
                summary = f"完成 {completed} · 停止 {cancelled} · 失败 {failed}"
                if pending or skipped or deferred:
                    summary += f" · 待补字幕 {pending} · 跳过 {skipped} · 暂缓 {deferred}"
                title = "队列已结束"
                self.status_var.set(title)
                self.progress_detail_var.set(summary)
                self._show_notice("warning" if failed or pending else "info", title, summary)
            elif pending or skipped or deferred:
                summary = f"完成 {completed} · 跳过 {skipped} · 待补字幕 {pending} · 失败 {failed}"
                title = "下载队列已停止" if payload.get("stopped") else "下载队列已完成"
                if deferred:
                    summary += f" · 暂缓 {deferred}"
                    if not payload.get("stopped"):
                        title = "队列已结束，仍有暂缓任务"
                self.status_var.set(title)
                self.progress_detail_var.set(summary)
                self._show_notice("warning" if pending or failed else "info", title, summary)
            elif payload.get("stopped"):
                self.status_var.set("下载队列已停止")
                self.progress_detail_var.set(f"已停止：完成 {completed} 项，失败 {failed} 项，未完成 {max(0, total - completed - failed)} 项")
                self._show_notice("info", "队列已停止", f"已完成 {completed}/{total} 项，已下载数据和续传缓存均已保留。")
            elif failed:
                self.status_var.set("下载队列已完成，部分项目需重试")
                self.progress_detail_var.set(f"已处理 {total} 项：完整下载 {completed} 项，失败 {failed} 项")
                self._show_notice("warning", "队列已完成", f"成功 {completed} 项，失败 {failed} 项。失败的任务已列入“需重试”。")
            else:
                self.status_var.set("下载队列已完成")
                self.progress_detail_var.set(f"已完成 {completed}/{total} 项")
                self._show_notice("success", "下载完成", f"队列中的 {completed} 个下载任务已完整写入保存目录。")
        elif event == "started":
            self._draw_segments(int(payload.get("total", 0)))
            self._history_update(status="downloading", force=True)
            self._log(f"已载入续传缓存，共 {payload.get('total', 0)} 个任务单元")
        elif event == "segment":
            self._update_segment(int(payload["index"]), str(payload["status"]))
        elif event == "progress":
            self._update_progress(payload)
        elif event == "paused":
            self._progress_paused = True
            self._paused_progress_busy = self._progress_busy
            self._set_progress_value(self.current_progress_value, animate=False)
            self.pause_button.configure(text="继续", image=self.theme.icon("play"))
            self.status_var.set("已暂停")
            self._history_update(status="paused", force=True)
        elif event == "resumed":
            self._progress_paused = False
            if self.__dict__.get("_paused_progress_busy"):
                self._set_progress_busy(True)
            self.pause_button.configure(text="暂停", image=self.theme.icon("pause"))
            self.status_var.set("继续下载")
            self._history_update(status="downloading", force=True)
        elif event == "stopping":
            deferring = self._defer_request and self._defer_request.is_set() and not self.queue_stop_event.is_set()
            self.status_var.set("正在暂缓当前项" if deferring else "正在安全停止")
            self._log("停止请求已发送，已完成数据和续传缓存会保留。")
        elif event == "stopped":
            self._set_downloading_state(False)
            self.status_var.set("已停止，可从原链接继续")
            self._history_update(status="stopped", force=True)
            self.current_job = None
            self._show_notice("info", "任务已停止", "已下载数据仍保留在本机，再次开始相同任务时会尝试续传。")
        elif event in {"partial_export_completed", "partial_export_failed"}:
            if payload.get("job") is not self.partial_export_job:
                return
            self.partial_export_job = None
            if self.__dict__.get("_finishing_export"):
                self._finishing_export = False
                self._set_downloading_state(False)
            self._sync_partial_button()
            if event == "partial_export_completed":
                name = Path(payload["output"]).name
                self._log("部分媒体已导出：" + name)
                self._show_notice("info", "部分媒体已导出", name)
            else:
                error = classify_error(payload.get("error", "部分媒体导出失败"))
                self._log(f"部分媒体导出失败：{error.detail or error.message}", "warning")
                self._show_notice("warning", "部分媒体暂未导出", "下载队列未受影响，可等待更多分片完成后重试；详情见活动日志。")
        elif event == "combining" and not payload.get("partial"):
            self._set_progress_busy(True)
            self.status_var.set("正在封装媒体文件")
            self._log("开始生成输出文件")
        elif event == "combined" and not payload.get("partial"):
            self._log("输出文件已生成：" + Path(payload.get("output", "")).name)
        elif event == "completed":
            self._set_downloading_state(False)
            self._set_progress_value(100, animate=False)
            self.status_var.set("下载完成")
            self.progress_detail_var.set("100% · 文件已写入保存位置")
            self._history_update(status="completed", progress=100.0, force=True)
            output = Path(payload.get("output", ""))
            self._log("下载完成：" + output.name)
            self._show_notice("success", "下载完成", f"{output.name} 已保存到 {output.parent}")
            self.current_job = None
        elif event == "failed":
            self._set_downloading_state(False)
            message = f"失败 {payload.get('failed', 0)} 个，缺失 {payload.get('missing', 0)} 个任务单元"
            self.status_var.set("任务未完成")
            self._history_update(status="failed", error=UserFacingError("partial_failure", "部分下载失败", message, "保留缓存并重新开始任务。"), force=True)
            self._show_notice("warning", "任务尚未完成", message + "。重新开始会继续未完成部分。")
            self.current_job = None
        elif event == "fatal":
            self._set_downloading_state(False)
            error = classify_error(payload.get("error") or payload.get("message", "未知错误"))
            self._history_update(status="failed", error=error, force=True)
            self._show_error(error)
            self.current_job = None
        elif event == "log":
            self._log(str(payload.get("message", "")), str(payload.get("level", "info")))

    def _discard_stale_analysis(self) -> bool:
        if self._analysis_url == self.url_var.get().strip():
            return False
        self._set_progress_value(0, animate=False)
        self._clear_candidates()
        self._set_busy_analyzing(False)
        self.pending_history_retry = None
        self.status_var.set("待解析新链接")
        self._show_notice("info", "链接已改变", "已忽略上一个链接的解析结果，请解析当前链接。")
        return True

    def _on_analysis_done(self, candidates: list[VideoCandidate]) -> None:
        """Render discovered media or auto-continue one pending history retry. @codex-comment"""

        if self._discard_stale_analysis():
            return
        used_code, self._analysis_share_code = self._analysis_share_code, ""
        if any(
            candidate.source_type == "pikpak" or candidate.extractor == "PikPak Share"
            for candidate in candidates
        ):
            self._remember_share_code(self._analysis_url, used_code)
        self._set_progress_value(0, animate=False)
        self.progress_detail_var.set("解析完成，等待开始下载")
        self._set_busy_analyzing(False)
        self._clear_candidates()
        self.analyzed_url = self._analysis_url
        self.advanced_error_var.set("")
        self.candidates = candidates
        self._candidate_ids = tuple(str(i) for i in range(len(candidates)))
        self.candidate_count_var.set(f"共 {len(candidates)} 项")
        if not candidates:
            retry_record = self.pending_history_retry
            self.pending_history_retry = None
            self.candidate_count_var.set("未找到可下载版本")
            self.selection_var.set("没有可下载版本。可以补充 Referer，或从浏览器伴侣重新发送当前媒体。")
            self.best_button.configure(state=tk.DISABLED)
            self.start_button.configure(state=tk.DISABLED)
            if retry_record is not None:
                self._show_notice("warning", "未找到原任务媒体", "请粘贴最新的原视频页面链接，再重新解析并选择该视频。")
            else:
                self._show_notice("warning", "没有找到可下载媒体", "请确认页面仍可访问；受保护页面可以尝试连接浏览器后重新解析。")
            return
        self.defaults.grid_remove()
        self.workspace.grid()
        self.candidate_empty_label.place_forget()
        for index, candidate in enumerate(candidates):
            self.candidate_tree.insert(
                "",
                tk.END,
                iid=str(index),
                values=(
                    candidate.title.split(" / ", 1)[0],
                    candidate.resolution or "自动",
                    _candidate_format_label(candidate),
                    _format_duration(candidate.duration),
                    _candidate_origin_label(candidate),
                ),
            )
        is_playlist = bool(candidates and candidates[0].playlist_count > 1)
        if is_playlist:
            self.best_button.grid_remove()
        else:
            self.best_button.grid()
        self._sync_input_controls()
        if any(track.url for candidate in candidates for track in candidate.subtitles):
            self.subtitle_var.set("全部可用")
        if self.pending_history_retry is not None:
            self._continue_history_after_analysis()
            return
        if is_playlist:
            self.candidate_tree.selection_set("0")
            self.candidate_tree.focus("0")
            self._sync_selection()
            self._log(f"发现播放列表中的 {len(candidates)} 个媒体条目，默认选择第一项。")
            self._show_notice("success", "播放列表解析完成", f"找到 {len(candidates)} 个条目。")
        else:
            self._select_best_candidate()
            self._log(f"发现 {len(candidates)} 个可下载媒体，已选择推荐项。")
            self._show_notice("success", "解析完成", f"找到 {len(candidates)} 个媒体版本，已按画质与码率排序。")

    def _cancel_progress_motion(self) -> None:
        if self._motion_after_id is not None:
            self.after_cancel(self._motion_after_id)
            self._motion_after_id = None

    def _set_progress_busy(self, busy: bool) -> None:
        self._cancel_progress_motion()
        self.progress.stop()
        self._progress_busy = busy
        moving = busy and not self.reduce_motion_var.get() and not self._progress_paused and not self.queue_stop_event.is_set()
        self.progress.configure(mode="indeterminate" if moving else "determinate",
                                value=0 if busy else self._progress_target)
        if moving:
            self.progress.start(35)

    def _set_progress_value(self, value: float, *, animate: bool = True) -> None:
        self._cancel_progress_motion()
        if self._progress_busy:
            self._set_progress_busy(False)
        self._progress_target = min(100.0, max(0.0, value))
        shown = float(self.progress["value"])
        if not animate or self.reduce_motion_var.get() or self._progress_paused or self.queue_stop_event.is_set() or shown >= self._progress_target:
            self._paint_progress(self._progress_target)
            return
        self._animate_progress()

    def _paint_progress(self, value):
        self.progress["value"] = value
        if self.is_downloading and self.current_record_id:
            self.history_tree.show_progress(self.current_record_id, value)

    def _animate_progress(self) -> None:
        self._motion_after_id = None
        shown = float(self.progress["value"])
        remaining = self._progress_target - shown
        self._paint_progress(self._progress_target if remaining < 0.1 else shown + remaining * 0.35)
        if remaining >= 0.1:
            self._motion_after_id = self.after(16, self._animate_progress)

    def _preferences(self):
        show_preferences(self, self.settings, self._apply_preferences,
                         busy=any(view.is_downloading or view.is_analyzing for view in self._projects))

    def _apply_preferences(self, settings: DesktopPreferences) -> None:
        save_preferences(self.preferences_path, settings)
        self.dispatcher.resize(settings.simultaneous, settings.per_source)
        if self.theme.dark != settings.dark:
            self.theme.set_dark(settings.dark)
        for view in self._projects:
            view.settings = settings
            view.limit_selector.set(str(settings.simultaneous))
            view.reduce_motion_var.set(settings.reduce_motion)
            view._settle_motion()
            if len(view._selection_ids) > 1 and not view.is_downloading:
                view._sync_selection()
            view._update_navigation()
            view.history_tree.invalidate()

    def _on_motion_preference_changed(self) -> None:
        try:
            self._apply_preferences(replace(self.settings, reduce_motion=self.reduce_motion_var.get()))
        except OSError:
            self.reduce_motion_var.set(self.settings.reduce_motion)
            self.advanced_error_var.set("无法保存偏好设置，请检查写入权限。")

    def _settle_motion(self) -> None:
        self.main_notebook.settle()
        if self._progress_busy:
            self._set_progress_busy(True)
        else:
            self._set_progress_value(self._progress_target, animate=False)

    def _reset_progress_estimator(self) -> None:
        self._set_progress_value(0, animate=False)
        self.last_progress_bytes = 0
        self.last_progress_done = 0
        self.last_progress_time = time.monotonic()
        self.smoothed_speed = 0.0
        self.smoothed_unit_rate = 0.0
        self.current_progress_value = 0.0
        self.current_bytes_done = 0

    def _update_progress(self, payload: dict) -> None:
        total = max(0, int(payload.get("total", 0)))
        done = max(0, int(payload.get("done", 0)))
        failed = max(0, int(payload.get("failed", 0)))
        downloading = max(0, int(payload.get("downloading", 0)))
        bytes_done = max(0, int(payload.get("bytes_done", 0)))
        percent = min(100.0, done / total * 100) if total else 0.0
        self.current_progress_value = percent
        self.current_bytes_done = max(self.current_bytes_done, bytes_done)
        if total:
            self._set_progress_value(percent)
        elif not self._progress_busy:
            self._set_progress_busy(True)

        now = time.monotonic()
        elapsed = max(0.05, now - self.last_progress_time)
        byte_delta = max(0, bytes_done - self.last_progress_bytes)
        done_delta = max(0, done - self.last_progress_done)
        if byte_delta:
            sample_speed = byte_delta / elapsed
            self.smoothed_speed = sample_speed if not self.smoothed_speed else self.smoothed_speed * 0.72 + sample_speed * 0.28
        if done_delta:
            sample_rate = done_delta / elapsed
            self.smoothed_unit_rate = sample_rate if not self.smoothed_unit_rate else self.smoothed_unit_rate * 0.72 + sample_rate * 0.28

        self.last_progress_bytes = max(self.last_progress_bytes, bytes_done)
        self.last_progress_done = max(self.last_progress_done, done)
        self.last_progress_time = now

        eta = (total - done) / self.smoothed_unit_rate if self.smoothed_unit_rate > 0 and done < total else 0
        parts = [f"{percent:.0f}%", f"{done}/{total}", _format_size(bytes_done)] if total else ["大小未知", _format_size(bytes_done)]
        if self.smoothed_speed > 0:
            parts.append(f"{_format_size(self.smoothed_speed)}/s")
        if eta > 0:
            parts.append("剩余 " + _format_eta(eta))
        if failed:
            parts.append(f"失败 {failed}")
        elif downloading:
            parts.append(f"进行中 {downloading}")
        self.progress_detail_var.set(" · ".join(parts))
        self._history_update(progress=percent, bytes_done=bytes_done)

    def _draw_segments(self, total: int) -> None:
        self.segment_total = max(0, total)
        self.segment_block_count = min(self.segment_total, MAX_SEGMENT_BLOCKS)
        self.segment_status = {}
        self._dirty_segment_blocks = set()
        self._redraw_segments()

    def _redraw_segments(self) -> None:
        if not hasattr(self, "segment_canvas"):
            return
        self.segment_canvas.delete("all")
        self.segment_items = {}
        if self.segment_block_count <= 0:
            self.segment_canvas.create_text(2, 20, text="等待下载任务", anchor=tk.W, fill=self.theme.color("#77808E"),
                                            font=("Microsoft YaHei UI", 9))
            return

        width = max(320, self.segment_canvas.winfo_width())
        gap = 3
        block_width = max(3, min(10, (width - gap * (self.segment_block_count - 1)) / self.segment_block_count))
        usable = max(1, int(width // (block_width + gap)))
        rows = 1 if self.segment_block_count <= usable else 2
        per_row = (self.segment_block_count + rows - 1) // rows
        block_width = max(3, (width - gap * (per_row - 1)) / max(1, per_row))
        block_height = 12
        for block in range(self.segment_block_count):
            row, column = divmod(block, per_row)
            x = column * (block_width + gap)
            y = row * (block_height + 8)
            rect = self.segment_canvas.create_rectangle(x, y, x + block_width, y + block_height,
                                                        fill=self.theme.color("#DDE2EA"), outline="")
            self.segment_items[block] = rect

    def _update_segment(self, index: int, status: str) -> None:
        if self.segment_total <= 0 or index < 0 or index >= self.segment_total:
            return
        self.segment_status[index] = status
        block = min(self.segment_block_count - 1, ((index + 1) * self.segment_block_count - 1) // self.segment_total)
        self._dirty_segment_blocks.add(block)

    def _flush_segment_updates(self) -> None:
        """Repaint each changed block once per contiguous event batch, not once per segment."""

        for block in self._dirty_segment_blocks:
            item = self.segment_items.get(block)
            if item:
                self.segment_canvas.itemconfigure(item, fill=self.theme.color(_status_color(self._block_status(block))))
        self._dirty_segment_blocks.clear()

    def _block_status(self, block: int) -> str:
        start = int(block * self.segment_total / self.segment_block_count)
        end = int((block + 1) * self.segment_total / self.segment_block_count)
        statuses = [self.segment_status.get(index, "pending") for index in range(start, max(start + 1, end))]
        if "error" in statuses:
            return "error"
        if "downloading" in statuses:
            return "downloading"
        if all(status == "done" for status in statuses):
            return "done"
        if "done" in statuses:
            return "partial"
        return "pending"

    def _create_history_record(self, candidate: VideoCandidate, output_path: Path, key="") -> DownloadRecord:
        """Retain the queue snapshot and don't change subtitle repair into a video job on restart."""
        key = key or self.current_record_id
        previous = next((r for r in self.history_records if r.record_id == key), None)
        if previous is not None and previous.status == "subtitle_pending":
            return previous
        if previous:
            record = replace(previous, status="preparing", updated_at=time.time(), error_code="", error_message="",
                             manual_hold=False)
        else:
            record = self._make_history_record(candidate, output_path, key)
        _record_change(self, record)
        return record

    def _make_history_record(self, candidate: VideoCandidate, output_path: Path,
                             record_id: str, status: str = "preparing") -> DownloadRecord:
        source_url = _history_source_url(candidate)
        host = urlparse(source_url).hostname or ""
        return DownloadRecord(
            record_id=record_id,
            title=sanitize_file_name(candidate.title.split(" / ", 1)[0], "video"),
            source_type=candidate.source_type,
            source_url=source_url,
            source_host=host,
            output_path=str(output_path),
            status=status,
            media_key=_candidate_media_key(candidate),
            updated_at=time.time(),
        )

    def _history_update(
        self,
        status: str | None = None,
        progress: float | None = None,
        bytes_done: int | None = None,
        error: UserFacingError | None = None,
        force: bool = False,
        output_path: Path | None = None,
        pending_subtitles: tuple[str, ...] = (),
        task: _LiveTask | None = None,
    ) -> None:
        key = task.key if task else self.current_record_id
        if not key:
            return
        now = time.time()
        if task:
            if progress is not None:
                task.percent = progress
            percent, received, last = task.percent, task.received, task.saved_at
        else:
            if progress is not None:
                self.current_progress_value = max(0.0, min(100.0, progress))
            if bytes_done is not None:
                self.current_bytes_done = max(self.current_bytes_done, bytes_done)
            percent, received, last = self.current_progress_value, self.current_bytes_done, self.last_history_write
        if not force and now - last < 1.0:
            return
        current = next((item for item in self.history_records if item.record_id == key), None)
        if current is None:
            return
        if current.status == "subtitle_pending" and status != "completed" and not (error and error.code == "media_integrity"):
            status = "subtitle_pending"
            pending_subtitles = pending_subtitles or current.pending_subtitles
        completed_bytes = None
        if status in {"completed", "subtitle_pending"} and output_path is not None:
            try:
                if output_path.is_file():
                    completed_bytes = output_path.stat().st_size
            except OSError:
                pass
        owner = task or self.__dict__.get("_foreground")
        held = (current.manual_hold if status is None or (status == "stopped" and not error)
                else status == "paused" and not (owner and owner.paused_by_all))
        updated = replace(
            current,
            status=status or current.status,
            manual_hold=held,
            progress=max(current.progress, percent),
            bytes_done=completed_bytes if completed_bytes is not None else max(current.bytes_done, received),
            output_path=str(output_path) if output_path is not None else current.output_path,
            updated_at=now,
            pending_subtitles=pending_subtitles,
            error_code=error.code if error else "",
            error_message=error.message if error else "",
        )
        if status == "subtitle_pending" and not error:
            updated.error_code = "subtitle_pending"
            updated.error_message = "视频已保存，待补字幕：" + "、".join(pending_subtitles)
        _record_change(self, updated)
        if task:
            task.saved_at = now
        else:
            self.last_history_write = now

    def _empty_history_action(self):
        if self._search_link():
            self._focus_url()
        elif self._empty_initial:
            self._paste_new()
        else:
            self._show_tasks(reset=True, batch=self._empty_batch)

    def _refresh_history(self) -> None:
        """Project one shared set of records into the sidebar counts and the current viewport. @codex-comment"""
        if self.main_notebook.select() == self.batch_workspace:
            self.batch_workspace.refresh()
        query = self.history_query.get().strip()
        if query == "搜索任务或来源":
            query = ""
        scope = self.history_filter_var.get()
        source = self.history_records
        if self._batch_view:
            by_id = {r.record_id: r for r in source}
            source = [by_id[key] for key in self._batch_view if key in by_id]
        pending, active, suspended = self.dispatcher.snapshot()
        self._history_admission = (pending, active, suspended)
        display = {t.key: "paused" if t.held or suspended else "queued" for t in pending if not t.cancel.is_set()}
        display.update({t.key: "paused" if t.paused else "downloading" for t in active if not t.finished})

        def visible(row):
            state = display.get(row.record_id)
            return replace(row, status=state) if state and row.status != state else row

        rows = [r for r in map(visible, source) if _history_record_matches(r, query, scope)]
        if pending or active:
            order = {t.key: i for i, t in enumerate(pending)}
            running = {t.key for t in active}
            rows.sort(key=lambda row: -1 if row.record_id in running else order.get(row.record_id, len(order)))
        self.history_tree.set_rows(rows)
        self._history_rows = self.history_tree.rows
        counts = Counter(display.get(r.record_id, r.status) for r in self.history_records)
        total = len(self.history_records)
        issues = Counter(filter(None, (attention(r) for r in rows))) if scope == "全部状态" and not query and not self._batch_view else {}
        if issues:
            summary = "  ·  ".join(f"{key} {n}" for key, n in issues.most_common(3))
            self.attention_button.configure(text=f"需要处理 {sum(issues.values())} 项    {summary}")
            self.attention_button.grid()
        else:
            self.attention_button.grid_remove()
        if self._batch_view:
            title = "本批任务" if scope == "全部状态" else f"本批 · {scope}"
            self.batch_button.configure(text="退出本批", image=self.theme.icon("x", "blue"))
            self.batch_button.grid()
        else:
            title = {"全部状态": "全部任务", "进行中": "下载队列"}.get(scope, scope)
            if self._recent_batch_ids:
                label = "本次队列" if self.is_downloading and self.queue_total > 1 else "最近一批"
                self.batch_button.configure(text=label, image=self.theme.icon("layers", "blue"))
                self.batch_button.grid()
            else:
                self.batch_button.grid_remove()
        if self.history_title.cget("text") != title:
            self.history_title.configure(text=title)
        for key, _, _icon in FILTERS:
            count = {
                "全部状态": total, "进行中": sum(counts[s] for s in ACTIVE),
                "未完成": total - counts["completed"] - counts["skipped"],
            }.get(key, counts[_history_filter_status(key)])
            badge = self.nav[key][1]
            label = str(count) if count else ""
            if badge.cget("text") != label:
                badge.configure(text=label)
        self._update_navigation()
        if self._batch_view:
            completed = sum(r.status == "completed" for r in source)
            self.history_summary_var.set(f"显示 {len(rows)}/{len(source)} 项 · 本批完成 {completed} 项")
        else:
            self.history_summary_var.set(f"找到 {len(rows)} 个任务" if query else f"{len(rows)} 个任务")
        if rows:
            self.empty.place_forget()
        else:
            initial = not total and not query and scope == "全部状态" and not self._batch_view
            title = "还没有下载任务" if initial else "未找到匹配的任务" if query else "这里暂无任务"
            self.empty_label.configure(image=self.theme.crop(240 if initial else 324, 192, 80), text="\n" + title)
            restore_batch = self._batch_view if self._batch_view and source else ()
            self._empty_initial, self._empty_batch = initial, restore_batch
            if self._search_link():
                self.empty_action.configure(text="用此链接新建下载", image=self.theme.icon("plus"))
            else:
                self.empty_action.configure(
                    text="粘贴链接" if initial else "显示本批任务" if restore_batch else "显示全部任务",
                    image=self.theme.icon("clipboard" if initial else "layers"),
                )
            self.empty.place(relx=0.5, rely=0.43, anchor="center")
        if total or query or self._batch_view:
            self.history_toolbar.grid()
            self.history_line.grid()
        else:
            self.history_toolbar.grid_remove()
            self.history_line.grid_remove()
        self._sync_history_actions()

    def _selected_history(self) -> DownloadRecord | None:
        selection = self.history_tree.selection()
        if not selection:
            return None
        record_id = selection[0]
        return next((item for item in self.history_records if item.record_id == record_id), None)

    def _sync_history_actions(self) -> None:
        """Enable history continuation only for inactive retryable records. @codex-comment"""

        if not hasattr(self, "history_retry_button") or not hasattr(self, "history_tree"):
            return
        record = self._selected_history()
        selected = set(self.history_tree.selection())
        if self.is_downloading and record and len(selected) == 1:
            task = self._transfers.get(record.record_id)
            if task and task is not self._foreground and task.candidate and task.state == "active":
                self._focus_transfer(task)
        idle = not self.is_analyzing and not self.is_downloading
        reserved = self._reserved_ids(others_only=True)
        unfinished = [r for r in self.history_records if r.status in HISTORY_RETRY_STATES and r.record_id not in reserved]
        count = sum(r.record_id in selected for r in unfinished)
        visible = sum(r.record_id in self._history_rows and not r.manual_hold for r in unfinished)
        multi = len(selected) > 1
        action = {"subtitle_pending": "补下载字幕", "failed": "重试下载"}.get(record.status if record else "", "继续下载")
        self.history_retry_button.configure(
            state=tk.NORMAL if idle and count else tk.DISABLED,
            text="继续所选" if multi else action,
        )
        filtered = self.history_filter_var.get() != "全部状态" or self.history_query.get().strip() not in {"", "搜索任务或来源"}
        retry_label = "继续本批未完成" if self._batch_view else "继续全部未完成"
        self.history_all_button.configure(
            state=tk.NORMAL if idle and visible else tk.DISABLED,
            text=f"继续筛选结果 ({visible})" if filtered else f"{retry_label} ({visible})",
        )
        removable = any(self._can_remove_history(r) for r in self._history_rows.values())
        self.history_clear_button.configure(state=tk.NORMAL if removable else tk.DISABLED)
        self.history_open_button.configure(state=tk.NORMAL if not multi and record and record.output_path else tk.DISABLED)
        for button, show in (
            (self.history_all_button, visible and idle), (self.history_clear_button, removable),
            (self.history_open_button, not multi), (self.history_retry_button, count and idle),
            (self.details_button, record and not multi),
        ):
            if show:
                button.grid()
            else:
                button.grid_remove()
        if self.inspector.active:
            self._show_details()
        if multi:
            self.history_detail_var.set(f"已选 {len(selected)} 项 · 可继续 {count} 项")
            self.location_entry.grid_remove()
        elif record:
            self.history_detail_var.set(f"{_history_record_label(record)} · {record.error_message or record.title}")
            self.location_entry.grid()
            if self.location_var.get() != record.output_path:
                self.location_var.set(record.output_path)
                self.location_entry.xview_moveto(1.0)
        if record:
            self.selection_bar.grid()
        else:
            self.selection_bar.grid_remove()
        self.history_tree.invalidate()

    def _toggle_details(self, _event=None):
        if self.inspector.active:
            self.inspector.close()
        else:
            self._show_details()
        return "break"

    def _show_details(self):
        record = self._selected_history()
        if not record or len(self.history_tree.selection()) != 1:
            self.inspector.close()
            return
        self.inspector.display(record, _history_record_label(record), _history_type_label(record.source_type),
                               _format_size(record.bytes_done), _has_media_output(record))

    def _preview_local(self):
        row = self._selected_history()
        if row and len(self.history_tree.selection()) == 1 and _has_media_output(row):
            show_local_preview(self, Path(row.output_path))

    def _retry_visible_history(self) -> None:
        self._start_history_queue([r for r in self.history_records if r.record_id in self._history_rows and not r.manual_hold])

    def _open_history_media(self) -> None:
        record = self._selected_history()
        if not record or not _has_media_output(record):
            return
        try:
            path = Path(record.output_path).resolve(strict=True)
            if not path.is_file() or not _local_media_path(path):
                self.history_detail_var.set("不是可打开的本地媒体文件。")
                return
            _open_local_path(path)
        except (OSError, RuntimeError, ValueError):
            self.history_detail_var.set("无法打开文件，请确认文件位置及默认播放器。")

    def _open_history_output(self) -> None:
        record = self._selected_history()
        if not record or not record.output_path:
            self.history_detail_var.set("请选择有保存位置的任务")
            return
        path, _name = _history_output_settings(record)
        try:
            path = path.expanduser().resolve()
            while not path.is_dir() and path != path.parent:
                path = path.parent
            if not path.is_dir():
                self.history_detail_var.set("保存目录不存在或磁盘未连接，请确认文件位置后重试。")
                return
            _open_folder(path)
        except OSError as exc:
            self.history_detail_var.set(classify_error(exc).message)

    def _retry_history(self) -> None:
        """Keep the interactive code prompt for one video; restore bulk and subtitle jobs in order."""
        tree = self.__dict__.get("history_tree")
        if tree is not None and len(tree.selection()) > 1:
            selected = set(tree.selection())
            self._start_history_queue([r for r in self.history_records if r.record_id in selected])
            return

        record = self._selected_history()
        if not record:
            self._show_notice("info", "请选择任务", "选择一条需重试、已停止或已中断的任务后，点击“继续下载”。")
            return
        if self.is_analyzing or self.is_downloading:
            self._show_notice("info", "当前任务仍在运行", "当前解析或下载结束后，再继续历史任务。")
            return
        if record.status not in HISTORY_RETRY_STATES:
            self._show_notice("info", "该任务无需重试", "只有需重试、已停止或已中断的任务可以继续下载。")
            return
        if not record.output_path:
            self._show_notice("warning", "保存位置不可用", "这条旧记录缺少保存位置，请重新建立下载任务。")
            return

        if self._other_claims().conflicts(record.media_key, Path(record.output_path), record.source_type, record.record_id):
            self._project_conflict()
            return
        if record.status == "subtitle_pending":
            self._start_history_queue([record])
        else:
            self._resume_history_record(record)

    def _refresh_source(self, record):
        link = simpledialog.askstring("更新原链接", "粘贴同一页面或媒体的新链接。将核对媒体标识后继续。", parent=self)
        if (not link or self.is_downloading or self.is_analyzing or self._closing or self._selected_history() != record
                or record.record_id in self._reserved_ids() or not record.output_path):
            return
        if self._other_claims().conflicts(record.media_key, Path(record.output_path), record.source_type, record.record_id):
            self._project_conflict()
            return
        if not same_source(record, link.strip()):
            messagebox.showwarning("来源不一致", "无法确认原来源，未修改任务或续传缓存。", parent=self)
            return
        self._resume_history_record(record, link.strip())

    def _resume_history_record(self, record: DownloadRecord, link: str = "") -> None:
        self.url_var.set(link or record.source_url)
        output_dir, file_name = _history_output_settings(record)
        self.output_dir_var.set(str(output_dir))
        self.file_name_var.set(file_name)
        self.main_notebook.select(self.download_tab)
        if not _history_retry_source_available(record):
            self.pending_history_retry = None
            self._show_notice("warning", "需要更新原链接", "这条旧记录只保留了脱敏地址，请粘贴完整的原视频页面链接后重新解析。")
            self.url_entry.focus_set()
            return

        self.pending_history_retry = record
        self._log(f"继续历史任务：{record.title}")
        self._show_notice("info", "正在恢复历史任务", "正在重新确认媒体地址；匹配成功后会从本机续传缓存继续。")
        self._start_analyze()

    def _continue_history_after_analysis(self) -> None:
        """Match a pending history item, restore its output, and start exactly one retry queue. @codex-comment"""

        record = self.pending_history_retry
        self.pending_history_retry = None
        if record is None:
            return
        candidate_index = _history_retry_candidate_index(record, self.candidates)
        if candidate_index is None:
            self.status_var.set("未找到原任务媒体")
            self._log(f"历史任务未匹配到原媒体：{record.title}", "warning")
            detail = "解析结果与历史记录不一致，请粘贴最新原链接并手动选择对应视频。"
            if any(javrate_stream_identity(record.source_url, item.url) for item in self.candidates):
                detail = "已解析到当前媒体，但找不到能与旧任务核对的分片。原缓存未改动；可手动选择画质，使用新文件名重新下载。"
            self._show_notice("warning", "未找到原任务媒体", detail)
            return

        iid = str(candidate_index)
        self.candidate_tree.selection_set(iid)
        self.candidate_tree.focus(iid)
        self.candidate_tree.see(iid)
        self._sync_selection()
        output_dir, file_name = _history_output_settings(record)
        self.output_dir_var.set(str(output_dir))
        self.file_name_var.set(file_name)
        if record.preferences is not None:
            prefs = record.preferences
            self.concurrency_var.set(str(record.concurrency))
            self.keep_cache_var.set(record.keep_cache)
            self.quality_var.set({"720p": "最高 720p", "1080p": "最高 1080p", "compact": "较小文件"}.get(prefs.quality, "最佳质量"))
            self.auto_subtitle_var.set(prefs.include_auto_subtitles)
            self.embed_subtitle_var.set(prefs.embed_subtitles)
            self.subtitle_format_var.set(prefs.subtitle_format)
            language = next(iter(prefs.subtitle_languages), "")
            choice = next((key for key, (lang, _) in self.subtitle_choices.items() if lang == language), language)
            self.subtitle_var.set("全部可用" if language == "all" else choice or "不下载字幕")
        self._show_notice("info", "继续下载", f"正在从已有进度继续 {Path(record.output_path).name}。")
        self._start_download(retry_id=record.record_id)

    def _can_remove_history(self, row: DownloadRecord) -> bool:
        return (
            row.status not in ACTIVE
            and not any(row.record_id in view._running_history_ids or
                        (view.pending_history_retry and view.pending_history_retry.record_id == row.record_id)
                        for view in self._projects)
        )

    def _show_history_context(self, x: int, y: int) -> None:
        selection = self.history_tree.selection()
        if not selection:
            return
        rows = [self._history_rows[key] for key in selection]
        single = rows[0] if len(rows) == 1 else None
        menu = self.history_context_menu
        menu.delete(0, tk.END)

        def add(label, command, enabled=True):
            def invoke():
                # Progress may refresh while a native menu is open. Never retarget its actions.
                if selection != self.history_tree.selection():
                    return
                for row in rows:
                    current = self._history_rows.get(row.record_id)
                    if not current or current.status != row.status or current.output_path != row.output_path:
                        return
                command()

            menu.add_command(label=label, command=invoke, state=tk.NORMAL if enabled else tk.DISABLED)

        if single:
            owner = self._other_owner(single.record_id)
            if owner:
                add(f"转到项目 {owner._project_number}", partial(self._show_project_record, single.record_id))
            add("任务详情", self._show_details)
        if single and _has_media_output(single):
            add("预览媒体", self._preview_local)
            add("打开文件", self._open_history_media)
        tasks = [task for key in selection if (task := self._file_task(key))]
        if tasks:
            waiting = [t for t in tasks if t.state == "waiting"]
            if waiting:
                add("优先下载", partial(self._move_waiting, waiting))
            for pause, title in ((True, "暂停所选"), (False, "继续所选")):
                targets = [t for t in tasks if (self._controllable(t) or t in waiting)
                           and (t.paused or t.held) != pause]
                if targets and not (single and single.record_id == self.current_record_id and not waiting):
                    add(title, partial(self._toggle_files, targets, pause))
            if not single or self.queue_total > 1 or single.record_id != self.current_record_id:
                add("停止所选任务…", partial(self._stop_selected, tasks))
        if single and self.is_downloading and single.record_id == self.current_record_id:
            job_id, paused = id(self.current_job), self._progress_paused

            def active():
                return (self.is_downloading and single.record_id == self.current_record_id
                        and id(self.current_job) == job_id and not self.queue_stop_event.is_set())

            def toggle():
                if active() and paused == self._progress_paused and not self.pause_button.instate(["disabled"]):
                    self._toggle_pause()

            if self.current_job and not self.pause_button.instate(["disabled"]):
                add("继续下载" if paused else "暂停下载", toggle)
            if self._can_defer(self._defer_request):
                add("暂缓当前项，继续下一项", partial(self._defer_current, self._defer_request))
            if not self.stop_button.instate(["disabled"]):
                add("停止整个队列…" if self.queue_total > 1 else "停止下载…",
                    partial(self._confirm_stop, self._stop_target()))
        elif not self.history_retry_button.instate(["disabled"]):
            retry_count = sum(row.status in HISTORY_RETRY_STATES for row in rows)
            label = self.history_retry_button.cget("text") if single else f"继续所选未完成任务 ({retry_count})"
            add(label, self._retry_history)
            if single and single.media_key and single.source_type in {"hls", "direct"} and single.status != "subtitle_pending":
                add("更新原链接…", partial(self._refresh_source, single))
        if not self.history_open_button.instate(["disabled"]):
            add("打开文件夹", self._open_history_output)
        if single:
            batch = self._original_batch(single)
            if len(batch) > 1 and batch != self._batch_view:
                add(f"查看同批任务 ({len(batch)})", partial(self._show_tasks, reset=True, batch=batch))
        if all(row.output_path for row in rows):
            add("复制保存路径", lambda: self._copy_text("\n".join(row.output_path for row in rows)))
        if menu.index(tk.END) is not None:
            menu.add_separator()
        add("删除记录…" if single else f"删除所选记录 ({len(selection)})…",
            self._delete_selected_history, all(self._can_remove_history(row) for row in rows))
        menu.tk_popup(x, y)

    def _copy_text(self, text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            self._show_notice("warning", "复制失败", "剪贴板暂时不可用，请稍后重试。")

    def _delete_selected_history(self) -> None:
        rows = [self._history_rows[key] for key in self.history_tree.selection()]
        self._remove_history(rows, "删除所选记录", require_selection=True)

    def _show_history_clear_menu(self) -> None:
        menu = self.history_clear_menu
        menu.delete(0, tk.END)
        rows = [r for r in self._history_rows.values() if self._can_remove_history(r)]
        for label, finished in (("清除未完成记录", False), ("清除已完成和已跳过记录", True)):
            group = [r for r in rows if (r.status in {"completed", "skipped"}) == finished]
            menu.add_command(label=f"{label} ({len(group)})…", state=tk.NORMAL if group else tk.DISABLED,
                             command=partial(self._remove_history, group, label))
        button = self.history_clear_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _remove_history(self, rows: list[DownloadRecord], title: str, *, require_selection: bool = False) -> None:
        """Remove confirmed visible records only, preserving all local media and resume data."""
        if not rows or not all(self._can_remove_history(r) for r in rows):
            return
        prompt = f"从当前列表删除 {len(rows)} 条任务记录？\n\n保留视频、字幕和续传缓存。可在 15 秒内撤销最近一次删除。"
        if not messagebox.askyesno(title, prompt, default=messagebox.NO, parent=self):
            return
        # A Tk confirmation dialog runs a nested event loop. Recheck before committing.
        if require_selection and set(self.history_tree.selection()) != {r.record_id for r in rows}:
            return
        if not all(self._history_rows.get(r.record_id) == r and self._can_remove_history(r) for r in rows):
            return
        try:
            remaining = self.history_store.delete_records(rows)
            root = self._project_root
            token = (self.history_store, time.monotonic() + 15, tuple(rows))
            root._deleted_rows = token
            root.after(15000, lambda: root._expire_undo(token))
            for view in self._projects:
                view.undo_button.grid()
        except OSError as exc:
            messagebox.showerror("未删除任务记录", str(exc), parent=self)
            try:
                remaining = self.history_store.load()
            except OSError:
                return
        self.history_records[:] = TaskStore.project(remaining, self._live_ids())
        retained = {r.record_id for r in remaining}
        for view in self._projects:
            view._forget_removed(retained)
        _publish_history(self)

    def _expire_undo(self, token):
        if self.__dict__.get("_deleted_rows") is token:
            self._deleted_rows = None
            for view in self._projects:
                view.undo_button.grid_remove()

    def _undo_history(self, _event=None):
        root = self._project_root
        token = root.__dict__.get("_deleted_rows")
        if not token or token[0] is not self.history_store:
            return "break"
        if time.monotonic() < token[1]:
            try:
                restored = self.history_store.restore_records(token[2])
            except OSError as exc:
                messagebox.showerror("未能撤销删除", str(exc), parent=self)
                return "break"
            self.history_records[:] = TaskStore.project(restored, self._live_ids())
            _publish_history(self)
        root._expire_undo(token)
        return "break"

    def _forget_removed(self, retained):
        self._recent_batch_ids = tuple(key for key in self._recent_batch_ids if key in retained)
        if not self.is_downloading:
            self._queue_entries = [entry for entry in self._queue_entries if entry[2] in retained]
            if self.current_record_id not in retained:
                self.current_record_id = ""
                self.locate_button.configure(state=tk.DISABLED)
        self._sync_queue_retry()

    def _show_error(self, error: UserFacingError) -> None:
        self.status_var.set(error.title)
        self._log(f"{error.title}：{error.detail or error.message}", "error")
        self._show_notice("error", error.title, f"{error.message} {error.action}")

    def _show_notice(self, kind: str, title: str, text: str) -> None:
        palette = {
            "success": ("#E8F7EF", "#18794E", "#2F6F52"),
            "warning": ("#FFF5D8", "#8A5A00", "#765B25"),
            "error": ("#FDEBEC", "#B4232A", "#85434A"),
            "info": ("#E9F2FF", "#1559A6", "#3E628D"),
        }
        background, title_color, text_color = map(self.theme.color, palette.get(kind, palette["info"]))
        self.notice_frame.configure(bg=background)
        self.notice_title.configure(text=title, bg=background, fg=title_color)
        self.notice_text.configure(text=text, bg=background, fg=text_color)
        self.notice_frame.grid()

    def _hide_notice(self) -> None:
        self.notice_frame.grid_remove()

    def _log(self, message: str, level: str = "info") -> None:
        if not message:
            return
        message = redact_sensitive_text(message)
        follow_tail = self.log_text.yview()[1] >= 0.999
        prefix = {"error": "[错误]", "warning": "[警告]", "debug": "[调试]", "info": "[信息]"}.get(level, "[信息]")
        self.log_text.configure(state=tk.NORMAL)
        try:
            self.log_text.insert(tk.END, f"{time.strftime('%H:%M:%S')} {prefix} {message}\n")
            excess = int(self.log_text.index("end-1c").split(".")[0]) - 1 - MAX_LOG_LINES
            if excess > 0:
                self.log_text.delete("1.0", f"{excess + 1}.0")
            if follow_tail:
                self.log_text.see(tk.END)
        finally:
            self.log_text.configure(state=tk.DISABLED)

    def _background(self):
        if self._closing or self.__dict__.get("_tray"):
            return
        try:
            self._tray = TrayIcon(_resource_path("assets/app_icon_v2.ico"), self._project_number)
        except (OSError, AttributeError):
            self.iconify()
            return
        self._set_advanced_visible(False)
        self.withdraw()
        self._poll_tray()

    def _poll_tray(self):
        self._tray_timer = None
        tray = self.__dict__.get("_tray")
        if not tray:
            return
        if tray.restore or self.state() != "withdrawn":
            self._clear_tray()
            self._raise_project()
            return
        pending, active, suspended = self.dispatcher.snapshot()
        info = "调度暂停" if suspended else f"运行 {len(active)} · 等待 {len(pending)}"
        if not tray.update(info):
            self._clear_tray()
            self._raise_project()
            return
        self._tray_timer = self.after(250, self._poll_tray)

    def _clear_tray(self):
        if self.__dict__.get("_tray_timer"):
            self.after_cancel(self._tray_timer)
            self._tray_timer = None
        if self.__dict__.get("_tray"):
            self._tray.close()
            self._tray = None

    def _on_close(self) -> None:
        """Close just this project. Keep reservations until its worker acknowledges stop. @codex-comment"""
        if self._closing:
            return
        multiple = len(self._projects) > 1
        prompt = ("关闭后不会自动开始定时任务，可从任务记录继续。" if self._scheduled_at
                  else "将停止当前项目的下载，保留已下载文件和续传缓存。")
        if multiple:
            prompt += "其他项目继续运行。"
        if self.is_downloading and not messagebox.askyesno(
            "关闭项目" if multiple else "退出下载器", prompt + "确定关闭吗？", parent=self, default=messagebox.NO,
        ):
            return
        self._closing = True
        if self.is_downloading:
            self._stop_download()
        self._finish_project_close()

    def _finish_project_close(self):
        if self.is_downloading or self.partial_export_job:
            self.after(UI_REFRESH_INTERVAL_MS, self._finish_project_close)
            return
        root = self._project_root
        if self is root and len(self._projects) > 1:
            # Tk owns the interpreter. Withdrawing keeps its independent Toplevels alive.
            self._projects.remove(self)
            self._set_advanced_visible(False)
            self.withdraw()
            self._update_project_labels()
            self._stop_project_timers()
            self._projects[0]._raise_project()
        else:
            self.destroy()
            if self is not root and not self._projects:
                root.destroy()

    def _stop_project_timers(self):
        self.batch_workspace.close()
        self._clear_tray()
        self._dismiss_browser()
        self.main_notebook.settle()
        self.inspector.close()
        self._set_progress_busy(False)
        for name in ("_filter_after_id", "_events_timer", "_scheduled_timer"):
            timer = getattr(self, name)
            if timer is not None:
                self.after_cancel(timer)
                setattr(self, name, None)

    def destroy(self) -> None:
        if self in self._projects:
            self._projects.remove(self)
            self._update_project_labels()
        self._release_idle_queue()
        self._stop_project_timers()
        if self._inbox_timer is not None:
            self.after_cancel(self._inbox_timer)
        super().destroy()


class UniversalVideoDownloaderApp(_DownloadProject, tk.Tk):
    """Own the application's single Tcl interpreter."""


class _ProjectWindow(_DownloadProject, tk.Toplevel):
    """Independent transfer controls on the application's Tk thread."""


def _publish_history(app):
    """Refresh each window's own filters without replacing its selection or search. @codex-comment"""
    for view in app.__dict__.get("_projects", (app,)):
        view._refresh_history()
        if hasattr(view, "_refresh_activity"):
            view._refresh_activity()


def _record_change(app: UniversalVideoDownloaderApp, record: DownloadRecord) -> None:
    """Update the visible row in place and journal it now or in the active event batch. @codex-comment"""
    changes = app.__dict__.get("_history_changes")
    if changes is None:
        app.history_store.upsert(record)
    else:
        changes[record.record_id] = record
    for index, previous in enumerate(app.history_records):
        if previous.record_id == record.record_id:
            app.history_records[index] = record
            break
    else:
        app.history_records.insert(0, record)
    if changes is None:
        _publish_history(app)


def _local_media_path(path: Path) -> bool:
    return (path.is_absolute() and not path.drive.startswith("\\\\")
            and ":" not in path.name and path.suffix.lower() in PLAYABLE_EXTENSIONS)


def _has_media_output(record: DownloadRecord) -> bool:
    return (record.status in {"completed", "subtitle_pending"} and record.source_type != "baidupan"
            and _local_media_path(Path(record.output_path)))


def _open_folder(path: Path) -> None:
    _open_local_path(path)


def _open_local_path(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)
        return
    command = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([command, str(path.resolve())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _status_color(status: str) -> str:
    return {
        "pending": "#DDE2EA",
        "partial": "#82B4F8",
        "downloading": "#F3B33D",
        "done": "#2BA471",
        "error": "#E5484D",
    }.get(status, "#DDE2EA")


def _natural_title_key(title: str) -> tuple:
    return tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                 for part in re.split(r"(\d+)", title))


def _format_duration(seconds: float) -> str:
    if not seconds:
        return "-"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _share_access_code_from_url(url: str) -> str:
    """Extract a provider-scoped query code without persisting the source URL. @codex-comment"""

    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host not in {"pan.baidu.com", "mypikpak.com", "mypikpak.net"}:
        return ""
    query = parse_qs(parsed.query, keep_blank_values=False)
    for key in ("pwd", "s_code"):
        value = str((query.get(key) or [""])[0]).strip()
        if value:
            return value[:128]
    return ""


def _format_size(value: float) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _format_eta(seconds: float) -> str:
    if 0 < seconds < 1:
        return "不到 1 秒"
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分"
    if minutes:
        return f"{minutes} 分 {secs} 秒"
    return f"{secs} 秒"


def _candidate_kind_label(candidate: VideoCandidate) -> str:
    return {
        "youtube": "YouTube",
        "ytdlp": "网页媒体",
        "direct": "视频直链",
        "pikpak": "PikPak 分享",
        "baidupan": "百度网盘分享",
        "hls": "HLS",
    }.get(candidate.source_type, "媒体")


def _candidate_format_label(candidate: VideoCandidate) -> str:
    if candidate.source_type == "baidupan":
        return "目录"
    if candidate.container:
        return candidate.container.upper()
    if candidate.source_type in {"direct", "pikpak"}:
        return Path(urlparse(candidate.url).path).suffix.lstrip(".").upper() or "VIDEO"
    if candidate.source_type == "hls":
        return "M3U8"
    return "自动"


def _candidate_engine_label(candidate: VideoCandidate) -> str:
    if candidate.source_type == "baidupan":
        return "BaiduPCS-Go"
    if candidate.source_type in {"youtube", "ytdlp"}:
        return "yt-dlp"
    if candidate.source_type in {"direct", "pikpak"}:
        return "HTTP"
    return "HLS / AES" if candidate.encrypted else "HLS"


def _candidate_origin_label(candidate: VideoCandidate) -> str:
    if candidate.extractor:
        return candidate.extractor
    return urlparse(candidate.url).hostname or "未知来源"


def _candidate_structure_label(candidate: VideoCandidate) -> str:
    if candidate.source_type == "baidupan":
        return "完整分享目录"
    if candidate.source_type in {"youtube", "ytdlp"}:
        return "自动选择并合并"
    if candidate.source_type in {"direct", "pikpak"}:
        return "单文件续传"
    return f"{candidate.segment_count} 个分片" if candidate.segment_count else "HLS 播放列表"


def _candidate_summary(candidate: VideoCandidate) -> str:
    parts = [_candidate_kind_label(candidate), _candidate_format_label(candidate), _candidate_engine_label(candidate)]
    if candidate.resolution:
        parts.append(candidate.resolution)
    if candidate.duration:
        parts.append(_format_duration(candidate.duration))
    parts.append(_candidate_structure_label(candidate))
    return " · ".join(parts)


def _subtitle_choice_map(candidates: list[VideoCandidate]) -> dict[str, tuple[str, bool]]:
    availability: dict[str, set[bool]] = {}
    for candidate in candidates:
        for track in candidate.subtitles:
            if track.language:
                availability.setdefault(track.language, set()).add(track.automatic)
    choices: dict[str, tuple[str, bool]] = {}
    for language in sorted(availability):
        automatic_only = availability[language] == {True}
        label = f"{language}（自动）" if automatic_only else language
        choices[label] = (language, automatic_only)
    return choices


def _history_display_status(record: DownloadRecord) -> str:
    # Keep the persisted stopped state compatible with older recovery clients.
    if record.manual_hold and record.status in HISTORY_RETRY_STATES:
        return "paused"
    return "deferred" if record.status == "stopped" and record.error_code == "deferred" else record.status


def _history_record_label(record: DownloadRecord) -> str:
    if record.manual_hold and record.status in HISTORY_RETRY_STATES:
        return "手动暂停"
    return _history_status_label(_history_display_status(record))


def _history_status_label(status: str) -> str:
    return {
        "queued": "排队中",
        "preparing": "准备中",
        "downloading": "下载中",
        "paused": "已暂停",
        "deferred": "已暂缓",
        "completed": "已完成",
        "subtitle_pending": "待补字幕",
        "skipped": "已跳过",
        "failed": "需重试",
        "stopped": "已停止",
        "interrupted": "已中断",
    }.get(status, "未知")


def _history_type_label(source_type: str) -> str:
    return {
        "youtube": "YouTube",
        "ytdlp": "网页",
        "direct": "直链",
        "pikpak": "PikPak",
        "baidupan": "百度网盘",
        "hls": "HLS",
    }.get(source_type, source_type.upper())


def _history_filter_status(label: str) -> str | None:
    return {
        "排队中": "queued",
        "准备中": "preparing",
        "下载中": "downloading",
        "已完成": "completed",
        "待补字幕": "subtitle_pending",
        "已跳过": "skipped",
        "需重试": "failed",
        "已暂停": "paused",
        "已暂缓": "deferred",
        "已中断": "interrupted",
        "已停止": "stopped",
    }.get(label)


def _history_record_matches(record: DownloadRecord, query: str, filter_label: str) -> bool:
    if filter_label == "需要处理" and not attention(record):
        return False
    if filter_label in ISSUES and attention(record) != filter_label:
        return False
    if filter_label == "进行中" and record.status not in ACTIVE:
        return False
    if filter_label == "未完成" and record.status in {"completed", "skipped"}:
        return False
    expected_status = _history_filter_status(filter_label)
    if expected_status and _history_display_status(record) != expected_status:
        return False
    normalized_query = query.strip().casefold()
    if not normalized_query:
        return True
    searchable = " ".join(
        (
            record.title,
            record.source_host,
            redact_url(record.source_url),
            record.source_type,
            record.output_path,
            _history_record_label(record),
        )
    ).casefold()
    return normalized_query in searchable


def _history_output_settings(record: DownloadRecord) -> tuple[Path, str]:
    """Map a history output to the directory and filename controls expected by its provider. @codex-comment"""

    output = Path(record.output_path).expanduser()
    if record.source_type == "baidupan":
        return output, "由分享目录决定"
    return output.parent, output.name


def _resource_path(relative_path: str) -> Path:
    base_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base_path / relative_path


def _browser_companion_package_paths(base_path: Path | None = None) -> tuple[Path, Path, Path]:
    root = base_path
    if root is None:
        root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    return (
        root / "install_browser_companion.ps1",
        root / "UniversalVideoDownloaderBridge.exe",
        root / "browser-extension",
    )


def _browser_companion_installed_extension_path(local_app_data: Path | None = None) -> Path:
    root = local_app_data or Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return root / "UniversalVideoDownloader" / "browser-companion" / "extension"


def _open_browser_extensions_page() -> bool:
    roots = [Path(value) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if (value := os.environ.get(name))]
    candidates = [root / relative for root in roots for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]
    for executable in candidates:
        if executable.is_file():
            subprocess.Popen([str(executable), "chrome://extensions/"])
            return True
    return False


if __name__ == "__main__":
    if sys.argv[1:] == ["--smoke-test"]:
        if not desktop_preferences._current_version():
            raise SystemExit("Desktop version metadata missing or invalid")
        with tempfile.TemporaryDirectory(prefix="downloader-smoke-") as directory:
            app = UniversalVideoDownloaderApp(data_dir=Path(directory))
            app.withdraw()
            app.update()
            app.destroy()
    else:
        try:
            app = UniversalVideoDownloaderApp()
        except OSError as exc:
            messagebox.showerror("无法打开下载器", str(exc))
            raise SystemExit(1) from exc
        app.mainloop()
