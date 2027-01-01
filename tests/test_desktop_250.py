"""Exercise real Tk controls against disposable local records and synthetic media."""

from dataclasses import replace
from pathlib import Path
import time
from tkinter import ttk
from types import SimpleNamespace
import weakref

import pytest

import m3u8_desktop_app as desktop
from download_queue import recovery_plan
from m3u8_core import VideoCandidate


def saved(app, tmp_path, name, status="failed", **extra):
    page = f"https://example.test/{name}"
    clip = VideoCandidate(name, page + ".mp4", page, source_type="direct")
    record = replace(app._make_history_record(clip, tmp_path / (name + ".mp4"), name, status), **extra)
    app.history_records[:] = app.history_store.upsert_many([record])
    app._refresh_history()
    return record


def test_attention_scope_and_manual_hold(desktop_ui, tmp_path, monkeypatch):
    app = desktop_ui
    saved(app, tmp_path, "low", error_code="disk_full")
    saved(app, tmp_path, "slow", error_code="network_timeout")
    saved(app, tmp_path, "held", status="interrupted", manual_hold=True)
    saved(app, tmp_path, "done", status="completed")
    assert "需要处理 2 项" in app.attention_button.cget("text")
    app.attention_button.invoke()
    assert set(app.history_tree.ids) == {"low", "slow"}
    app._show_tasks("存储问题")
    assert app.history_tree.ids == ["low"]
    app._show_tasks("已暂停")
    assert app.history_tree.ids == ["held"]
    app._show_tasks("未完成")
    batch = []
    monkeypatch.setattr(app, "_start_history_queue", batch.extend)
    app._retry_visible_history()
    assert {r.record_id for r in batch} == {"low", "slow"}


def test_reorder_and_manual_pause_survive_reopen(desktop_ui, tmp_path):
    app = desktop_ui
    tasks = [desktop._LiveTask(saved(app, tmp_path, str(i), status="queued"), i) for i in (1, 2, 3)]
    app.dispatcher._pending.extend(tasks)
    app._transfers = {task.key: task for task in tasks}
    app.is_downloading = True
    try:
        app._toggle_file(tasks[1], True)
        app._move_waiting([tasks[2]])
        fresh = desktop.TaskStore(tmp_path / "history.json")
        plan = recovery_plan(fresh.interrupted())
        assert [r.record_id for r in plan] == ["3", "1", "2"]
        assert [r.manual_hold for r in plan] == [False, False, True]
        app._toggle_file(tasks[1], False)
        assert not any(r.manual_hold for r in fresh.interrupted())
    finally:
        app.dispatcher._pending.clear()
        app.is_downloading = False


def test_undo_restores_only_rows_and_expires(desktop_ui, tmp_path, monkeypatch):
    app = desktop_ui
    record = saved(app, tmp_path, "file", status="completed")
    path = Path(record.output_path)
    path.write_bytes(b"unchanged")
    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *a, **kw: True)
    app.history_tree.selection_set("file")
    app._delete_selected_history()
    assert not app.history_store.load()
    assert app.undo_button.grid_info()
    app.undo_button.invoke()
    assert [r.record_id for r in app.history_store.load()] == ["file"]
    assert not app.is_downloading
    app.history_tree.selection_set("file")
    app._delete_selected_history()
    app._expire_undo(app._deleted_rows)
    app._undo_history()
    assert not app.history_store.load()
    assert path.read_bytes() == b"unchanged"


def test_batch_retry_honors_priority_without_resurrecting_held_items(desktop_ui, tmp_path):
    app = desktop_ui
    app.url_var.set("https://example.test/list")
    app._queue_source = app.url_var.get()
    for index, rank in enumerate((0, 2, 1, 3, 0)):
        key = str(index)
        record = saved(app, tmp_path, key, status="stopped", queue_rank=rank, manual_hold=index == 3)
        clip = VideoCandidate(key, record.source_url, app._queue_source, source_type="direct")
        app._queue_entries.append((clip, Path(record.output_path), key))
    assert [e[2] for e in app._unfinished_queue_entries()] == ["2", "1", "0", "4"]


def test_expired_offer_is_not_opened_after_sleep(desktop_ui, monkeypatch):
    app = desktop_ui
    app.url_var.set("https://example.test/draft")
    now = [time.time()]
    monkeypatch.setattr(desktop.time, "time", lambda: now[0])
    candidate = desktop.BrowserCandidate("https://example.test/file.mp4", "https://example.test/page", "clip", "video", now[0])
    app._offer_browser(candidate)
    handled = []
    monkeypatch.setattr(app, "_open_project", lambda: SimpleNamespace(_accept_browser_media=handled.append))
    now[0] += 3600
    app._take_browser(True)
    assert not handled and app._pending_browser is None
    assert not app.incoming.grid_info()
    assert app.url_var.get().endswith("/draft")


def test_browser_handoff_does_not_replace_draft(desktop_ui, monkeypatch):
    app = desktop_ui
    candidate = desktop.BrowserCandidate("https://media.test/file.mp4", "https://example.test/page", "clip", "video", time.time())
    app.url_var.set("https://example.test/draft")
    app.access_code_var.set("example")
    received = []
    monkeypatch.setattr(app, "_open_project", lambda: SimpleNamespace(_accept_browser_media=received.append))
    app._offer_browser(candidate)
    assert app.incoming.grid_info() and not received
    app._take_browser(False)
    assert not app.incoming.grid_info() and not received
    app._offer_browser(candidate)
    app._take_browser(True)
    assert received == [candidate]
    assert app.url_var.get().endswith("/draft") and app.access_code_var.get() == "example"


def test_refresh_requires_same_source_and_retains_retry_context(desktop_ui, tmp_path, monkeypatch):
    app = desktop_ui
    record = saved(app, tmp_path, "clip")
    app.history_tree.selection_set("clip")
    received = []
    monkeypatch.setattr(app, "_start_analyze", lambda: received.append(app.url_var.get()))
    monkeypatch.setattr(desktop.simpledialog, "askstring", lambda *a, **kw: record.source_url + "?expires=100")
    app._refresh_source(app._selected_history())
    assert received == [record.source_url + "?expires=100"]
    assert app.pending_history_retry.record_id == record.record_id
    assert "expires" not in repr(app.history_store.load())


def test_archive_preview_window_is_read_only(desktop_ui, tmp_path):
    app = desktop_ui
    app.settings = replace(app.settings, archive="type")
    app.url_var.set("https://example.test/page")
    app._analysis_url = app.url_var.get()
    app._on_analysis_done([VideoCandidate("Clip", "https://media.test/clip.mp4", app._analysis_url, source_type="direct")])
    app._select_all_candidates()
    app._add_filter("duration:<1m")
    app._add_filter("duration:>=5m")
    assert app.candidate_query_var.get() == "duration:>=5m"
    app.candidate_query_var.set("")
    app._add_filter("无字幕")
    app._add_filter("有字幕")
    assert app.candidate_query_var.get() == "有字幕"
    app.candidate_query_var.set("")
    window = app._preview_plan()
    try:
        table = next(w for w in window.winfo_children() if isinstance(w, ttk.Treeview))
        until = time.monotonic() + 3
        while not table.get_children() and time.monotonic() < until:
            app.update()
            time.sleep(0.01)
        values = table.item(table.get_children()[0], "values")
        assert values[0] == "待下载" and Path(values[2]).name == "HTTP"
        assert not Path(values[2]).exists()
        assert not app.is_downloading and not app.history_store.load()
    finally:
        window.destroy()


def test_tray_failure_does_not_hide_window(desktop_ui, monkeypatch):
    app = desktop_ui
    fallback = []

    def unavailable(*_):
        raise OSError

    monkeypatch.setattr(desktop, "TrayIcon", unavailable)
    monkeypatch.setattr(app, "iconify", lambda: fallback.append(True))
    app._background()
    assert fallback and not app.__dict__.get("_tray")


def test_preview_dismissal_cancels_pending_tk_poll(desktop_ui):
    app = desktop_ui
    before = set(app.tk.call("after", "info"))
    window = desktop.show_plan(app, lambda _: [], [], [], set())
    reference = weakref.ref(window)
    pending = set(app.tk.call("after", "info")) - before
    assert pending
    window.destroy()
    del window
    assert pending.isdisjoint(app.tk.call("after", "info"))
    assert reference() is None


def test_tray_restore_keeps_same_scheduler(desktop_ui, monkeypatch):
    app = desktop_ui
    original = app.dispatcher
    calls = []
    icon = SimpleNamespace(restore=False, update=lambda text: True, close=lambda: calls.append("close"))
    monkeypatch.setattr(desktop, "TrayIcon", lambda *_: icon)
    monkeypatch.setattr(app, "_raise_project", lambda: calls.append("restore"))
    app._background()
    app.after_cancel(app._tray_timer)
    icon.restore = True
    app._poll_tray()
    assert calls == ["close", "restore"]
    assert app.dispatcher is original


@pytest.mark.parametrize("status,manual", [("paused", True), ("downloading", False)])
def test_individual_pause_is_persisted(desktop_ui, tmp_path, status, manual):
    app = desktop_ui
    task = desktop._LiveTask(saved(app, tmp_path, "video", "downloading"), 1)
    app._history_update(status=status, task=task, force=True)
    assert app.history_store.interrupted()[0].manual_hold is manual
    app._history_update(status="stopped", task=task, force=True)
    assert app.history_store.interrupted()[0].manual_hold is manual
    task.paused_by_all = True
    app._history_update(status="paused", task=task, force=True)
    assert not app.history_store.interrupted()[0].manual_hold
