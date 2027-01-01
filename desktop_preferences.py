"""Desktop defaults and an opt-in, information-only release check."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import queue
import re
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
import webbrowser


_ORDERS = {"source": "原始顺序", "title": "按标题排序", "shortest": "时长从短到长"}
_ARCHIVES = {"none": "不分文件夹", "host": "按来源域名", "date": "按下载日期",
             "host_date": "按日期与来源", "type": "按下载类型"}
_MAX_RATE = 999_999_999
_REPOSITORY = "vemodalen-x/universal-video-downloader"
_RELEASES_PAGE = f"https://github.com/{_REPOSITORY}/releases"
_TIMEOUT = 5
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")


@dataclass(frozen=True, slots=True)
class DesktopPreferences:
    bandwidth_kib: int = 0
    order: str = "source"
    archive: str = "none"
    dark: bool = False
    reduce_motion: bool = False
    notify: bool = True
    simultaneous: int = 3
    per_source: int = 0


def _allowed_fields(values: dict) -> dict:
    """Whitelist both keys and scalar types in both directions. @codex-comment"""
    clean = {}
    simultaneous = values.get("simultaneous")
    if type(simultaneous) is int and 1 <= simultaneous <= 6:
        clean["simultaneous"] = simultaneous
    per_source = values.get("per_source")
    if type(per_source) is int and 0 <= per_source <= 6:
        clean["per_source"] = per_source
    rate = values.get("bandwidth_kib")
    if type(rate) is int and 0 <= rate <= _MAX_RATE:
        clean["bandwidth_kib"] = rate
    for key, choices in (("order", _ORDERS), ("archive", _ARCHIVES)):
        value = values.get(key)
        if type(value) is str and value in choices:
            clean[key] = value
    for key in ("dark", "reduce_motion", "notify"):
        if type(values.get(key)) is bool:
            clean[key] = values[key]
    return clean


def _json_object(stream, limit: int) -> dict:
    """Bound reads even for a missing or inaccurate Content-Length. @codex-comment"""
    raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized JSON")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def load_preferences(path: Path) -> DesktopPreferences:
    """Keep valid fields; missing, corrupt or invalid values use defaults. @codex-comment"""
    try:
        with path.open("rb") as stream:
            return DesktopPreferences(**_allowed_fields(_json_object(stream, 8192)))
    except (OSError, ValueError, RecursionError):
        return DesktopPreferences()


def save_preferences(path: Path, settings: DesktopPreferences) -> None:
    """Replace in the same directory after closing the file, propagating I/O errors. @codex-comment"""
    data = _allowed_fields(asdict(settings))
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, indent=2)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _stable_version(value: object) -> str:
    """Only accept bounded, canonical ASCII major.minor.patch numbers. @codex-comment"""
    if not isinstance(value, str) or len(value) > 32 or not _VERSION.fullmatch(value):
        raise ValueError("Invalid stable version")
    return value


def _current_version() -> str | None:
    """Read the companion shipped alongside the executable, embedded, or in source. @codex-comment"""
    root = Path(__file__).resolve().parent
    locations = []
    if getattr(sys, "frozen", False):
        locations.append(Path(sys.executable).resolve().parent / "browser-extension")
    locations.extend((Path(getattr(sys, "_MEIPASS", root)) / "browser-extension", root / "browser_extension"))
    for directory in locations:
        try:
            with (directory / "manifest.json").open("rb") as stream:
                return _stable_version(_json_object(stream, 64 * 1024).get("version"))
        except (OSError, ValueError, RecursionError):
            continue
    return None


def _latest_version() -> str:
    """A single HTTPS request, without redirect handling, cookies or ambient credentials. @codex-comment"""
    connection = HTTPSConnection("api.github.com", timeout=_TIMEOUT)
    try:
        endpoint = "/".join(("", "repos", _REPOSITORY, "releases", "latest"))
        connection.request("GET", endpoint, headers={
            "Accept": "application/vnd.github+json", "User-Agent": "UniversalVideoDownloader",
        })
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("Release request failed")
            data = _json_object(response, 256 * 1024)
    finally:
        connection.close()
    tag = data.get("tag_name")
    if data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("Not a published stable release")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("Invalid release tag")
    return _stable_version(tag[1:])


def _check_update(current: str | None, results: queue.SimpleQueue[str]) -> None:
    """Worker thread: publish only safe status text, never a URL or a Tk callback. @codex-comment"""
    try:
        latest = _latest_version()
        if current is None:
            message = f"最新正式版 v{latest}"
        elif tuple(map(int, latest.split("."))) > tuple(map(int, current.split("."))):
            message = f"发现新版本 v{latest}"
        elif latest == current:
            message = "已是最新版本"
        else:
            message = "当前版本高于已发布版本"
    except TimeoutError:
        message = "检查超时，请重试"
    except (OSError, HTTPException, ValueError, RecursionError):
        message = "检查失败，请稍后重试"
    results.put(message)


class _PreferencesSheet(tk.Toplevel):
    """Keep edits local until Apply; never block the parent's event loop. @codex-comment"""

    def __init__(self, parent, settings: DesktopPreferences, on_apply, busy: bool):
        super().__init__(parent)
        self.withdraw()
        self.title("偏好设置")
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        self.bind("<Escape>", lambda _event: self.destroy())
        self._on_apply = on_apply
        self._timer = None
        self._current = _current_version()
        self.dark = tk.BooleanVar(self, settings.dark)
        self.reduce_motion = tk.BooleanVar(self, settings.reduce_motion)
        self.notify = tk.BooleanVar(self, settings.notify)
        self.status = tk.StringVar(self, "尚未检查更新")
        self.error = tk.StringVar(self)

        panel = ttk.Frame(self, style="Surface.TFrame", padding=(24, 20))
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, minsize=110)
        panel.columnconfigure(1, minsize=336, weight=1)
        downloads = ttk.Frame(panel, style="Surface.TFrame")
        downloads.grid(row=0, columnspan=2, sticky="ew")
        downloads.columnconfigure(0, minsize=110)
        downloads.columnconfigure(1, weight=1)
        self._download_controls(downloads, settings, busy)
        ttk.Separator(panel).grid(row=5, columnspan=2, sticky="ew", pady=16)
        ttk.Label(panel, text="界面与提醒", style="Section.TLabel").grid(row=6, columnspan=2, sticky="w")
        switches = ttk.Frame(panel, style="Surface.TFrame")
        switches.grid(row=7, columnspan=2, sticky="ew", pady=(10, 0))
        for i, (text, variable) in enumerate((
            ("深色模式", self.dark), ("减少动效", self.reduce_motion), ("下载完成提醒", self.notify),
        )):
            switches.columnconfigure(i, weight=1 if i < 2 else 0)
            ttk.Checkbutton(switches, text=text, variable=variable).grid(row=0, column=i, sticky="w")

        ttk.Separator(panel).grid(row=8, columnspan=2, sticky="ew", pady=16)
        ttk.Label(panel, text="软件更新", style="Section.TLabel").grid(row=9, sticky="w")
        version = f"当前版本 v{self._current}" if self._current else "当前版本未知"
        ttk.Label(panel, text=version, style="Muted.TLabel").grid(row=9, column=1, sticky="e")
        updates = ttk.Frame(panel, style="Surface.TFrame")
        updates.grid(row=10, columnspan=2, sticky="ew", pady=(10, 0))
        updates.columnconfigure(0, weight=1)
        ttk.Label(updates, textvariable=self.status, style="Body.TLabel", wraplength=224).grid(row=0, sticky="w")
        ttk.Button(updates, text="GitHub 发布页", style="Link.TButton", command=self._open_releases).grid(
            row=0, column=1, padx=(8, 10))
        self.check_button = ttk.Button(updates, text="检查更新", style="Compact.TButton", command=self._start_check)
        self.check_button.grid(row=0, column=2)

        ttk.Separator(panel).grid(row=11, columnspan=2, sticky="ew", pady=16)
        actions = ttk.Frame(panel, style="Surface.TFrame")
        actions.grid(row=12, columnspan=2, sticky="ew")
        actions.columnconfigure(0, weight=1)
        ttk.Label(actions, textvariable=self.error, style="Body.TLabel", wraplength=250).grid(row=0, sticky="w")
        ttk.Button(actions, text="取消", command=self.destroy).grid(row=0, column=1, padx=(8, 10))
        ttk.Button(actions, text="应用", command=self._apply, style="Primary.TButton").grid(row=0, column=2)

        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f"+{x}+{y}")
        self.deiconify()
        self.grab_set()
        (self.check_button if busy else self.rate).focus_set()

    def _download_controls(self, panel, settings: DesktopPreferences, busy: bool) -> None:
        """Lock transfer settings while work is in progress, not display preferences. @codex-comment"""
        ttk.Label(panel, text="下载策略", style="Section.TLabel").grid(row=0, sticky="w")
        if busy:
            ttk.Label(panel, text="下载中可调整同时下载数", style="Muted.TLabel").grid(row=0, column=1, sticky="e")
        for row, title in ((1, "下载限速"), (3, "下载顺序"), (4, "文件归档")):
            ttk.Label(panel, text=title, style="Body.TLabel").grid(row=row, sticky="w", pady=(10, 0))
        speed = ttk.Frame(panel, style="Surface.TFrame")
        speed.grid(row=1, column=1, sticky="ew", pady=(10, 0))
        self.rate = ttk.Spinbox(speed, from_=0, to=_MAX_RATE, increment=128, width=12)
        self.rate.set(str(settings.bandwidth_kib))
        self.rate.grid(row=0, column=0)
        self.rate.bind("<Return>", lambda _event: self._apply())
        ttk.Label(speed, text="KiB/s", style="Body.TLabel").grid(row=0, column=1, padx=10)
        ttk.Label(panel, text="直链与 HLS 共享，0 表示不限速", style="Muted.TLabel").grid(
            row=2, column=1, sticky="w", pady=(4, 0))
        self.order = ttk.Combobox(panel, values=tuple(_ORDERS.values()), state="readonly")
        self.archive = ttk.Combobox(panel, values=tuple(_ARCHIVES.values()), state="readonly")
        self.order.set(_ORDERS[settings.order])
        self.archive.set(_ARCHIVES[settings.archive])
        self.order.grid(row=3, column=1, sticky="ew", pady=(10, 0))
        self.archive.grid(row=4, column=1, sticky="ew", pady=(10, 0))
        ttk.Label(panel, text="同时下载", style="Body.TLabel").grid(row=5, sticky="w", pady=(10, 0))
        self.simultaneous = ttk.Combobox(panel, values=tuple(f"{n} 个文件" for n in range(1, 7)), state="readonly")
        self.simultaneous.current(settings.simultaneous - 1)
        self.simultaneous.grid(row=5, column=1, sticky="ew", pady=(10, 0))
        ttk.Label(panel, text="单一来源上限", style="Body.TLabel").grid(row=6, sticky="w", pady=(10, 0))
        self.per_source = ttk.Combobox(panel, values=("跟随全局", *(f"{n} 个文件" for n in range(1, 7))), state="readonly")
        self.per_source.current(settings.per_source)
        self.per_source.grid(row=6, column=1, sticky="ew", pady=(10, 0))
        if busy:
            for control in (self.rate, self.order, self.archive):
                control.state(["disabled"])

    def _apply(self) -> None:
        raw = self.rate.get().strip()
        if not re.fullmatch(r"[0-9]{1,10}", raw) or int(raw) > _MAX_RATE:
            self.error.set(f"限速请输入 0 至 {_MAX_RATE:,} 的整数")
            self.rate.focus_set()
            self.rate.selection_range(0, "end")
            return
        settings = DesktopPreferences(
            bandwidth_kib=int(raw), order=tuple(_ORDERS)[self.order.current()],
            archive=tuple(_ARCHIVES)[self.archive.current()], dark=self.dark.get(),
            reduce_motion=self.reduce_motion.get(), notify=self.notify.get(),
            simultaneous=self.simultaneous.current() + 1,
            per_source=self.per_source.current(),
        )
        try:
            self._on_apply(settings)
        except OSError:
            self.error.set("无法保存偏好设置，请重试")
            return
        self.destroy()

    def _start_check(self) -> None:
        """Only this explicit action starts a worker; no Tk objects cross threads. @codex-comment"""
        self.check_button.state(["disabled"])
        self.status.set("正在检查更新…")
        results = queue.SimpleQueue()
        try:
            threading.Thread(target=_check_update, args=(self._current, results), daemon=True).start()
        except RuntimeError:
            self.status.set("检查失败，请稍后重试")
            self.check_button.state(["!disabled"])
            return
        self._poll(results, time.monotonic() + _TIMEOUT * 2)

    def _poll(self, results: queue.SimpleQueue[str], deadline: float) -> None:
        """Also bound UI wait time for DNS or a trickling response. @codex-comment"""
        try:
            message = results.get_nowait()
        except queue.Empty:
            if time.monotonic() < deadline:
                self._timer = self.after(80, self._poll, results, deadline)
                return
            message = "检查超时，请重试"
        self._timer = None
        self.status.set(message)
        self.check_button.state(["!disabled"])

    def _open_releases(self) -> None:
        try:
            if webbrowser.open(_RELEASES_PAGE):
                return
        except (OSError, webbrowser.Error):
            pass
        self.status.set("无法打开浏览器")

    def destroy(self) -> None:
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        super().destroy()
        # Break widget/master cycles on Tk's thread before a worker can trigger cyclic GC.
        self.rate = self.order = self.archive = self.check_button = None
        self.dark = self.reduce_motion = self.notify = self.status = self.error = None
        self._on_apply = None


def show_preferences(
    parent, settings: DesktopPreferences, on_apply: Callable[[DesktopPreferences], None], *, busy: bool = False,
) -> tk.Toplevel:
    """Show a transient sheet and deliver a fresh immutable value on Apply. @codex-comment"""
    return _PreferencesSheet(parent, settings, on_apply, busy)
