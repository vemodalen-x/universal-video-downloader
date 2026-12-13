"""Offline user paths for the task-first desktop shell, including a real direct transfer."""

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from unittest.mock import patch

import pytest

from m3u8_core import DownloadRecord, MediaFormat, VideoCandidate


@pytest.fixture
def window(desktop_ui):
    app = desktop_ui
    app.update()
    app.geometry("1040x720+-4000+30")
    app.deiconify()
    app.update()
    try:
        yield app
    finally:
        app.queue_stop_event.set()
        if app.current_job:
            app.current_job.stop()
        if app.download_thread:
            app.download_thread.join(timeout=3)
        app.withdraw()


def row(i, status="failed"):
    return DownloadRecord(str(i), f"Lesson {i}", "direct", "https://example.test/course",
                          "example.test", f"output/{i}.mp4", status)


def wait_ui(app, condition):
    deadline = time.monotonic() + 6
    while not condition() and time.monotonic() < deadline:
        app.update()
        time.sleep(0.02)
    app.update()
    assert condition(), app.status_var.get()


def test_empty_state_editor_and_reduced_motion(window):
    app = window
    assert app.main_notebook.select() == app.history_tab
    assert app.empty.winfo_ismapped() and not app.dock.winfo_ismapped()
    with patch.object(app, "clipboard_get", return_value="https://example.test/movie.mp4"):
        app.empty_action.invoke()
    assert app.url_var.get().endswith("movie.mp4") and app.main_notebook.timer
    app.log_button.invoke()
    app.reduce_motion_check.invoke()
    app.update()
    assert app.main_notebook.timer is None and app.log_tab.winfo_x() == 0
    app.nav["全部状态"][0].invoke()
    app.new_button.invoke()
    app.update()
    assert app.main_notebook.timer is None
    assert app.defaults.winfo_ismapped() and not app.workspace.winfo_ismapped()
    app.url_var.set("invalid")
    app.analyze_button.invoke()
    assert app.notice_title.cget("text") == "链接格式不正确"
    app.dismiss_notice.invoke()
    assert not app.notice_frame.winfo_ismapped()


def test_many_tasks_virtualization_and_filter_scope(window):
    app = window
    app.history_records = [row(i, "failed" if i % 2 else "completed") for i in range(1000)]
    app._refresh_history()
    app.update()
    tree = app.history_tree
    assert len(tree.painted) <= tree.winfo_height() // tree.ROW + 2
    tree.see("999")
    app.update()
    assert 999 in tree.painted and 0 not in tree.painted
    app.nav["需重试"][0].invoke()
    app.update()
    assert len(tree.rows) == 500
    tree.event_generate("<Button-1>", x=130, y=20)
    tree.event_generate("<Shift-Button-1>", x=130, y=tree.ROW * 2 + 20)
    assert tree.selection() == ("1", "3", "5")
    app._focus_search()
    app.history_search.insert(0, "Lesson 5")
    assert tree.selection() == ("5",)
    app.history_search.insert("end", "missing")
    app.update()
    assert not tree.selection() and app.empty.winfo_ismapped()
    assert app.history_all_button.instate(["disabled"])
    app.empty_action.invoke()
    assert len(tree.rows) == 1000 and not tree.selection()


def test_clear_requires_confirmation_and_keeps_files(window, tmp_path):
    app = window
    saved = tmp_path / "finished.mp4"
    saved.write_bytes(b"synthetic")
    app.history_records = app.history_store.upsert_many([
        replace(row(0, "completed"), output_path=str(saved)), row(1, "skipped"), row(2),
    ])
    app._refresh_history()
    with patch("m3u8_desktop_app.messagebox.askyesno", side_effect=[False, True]):
        app.history_clear_button.invoke()
        assert len(app.history_store.load()) == 3
        app.history_clear_button.invoke()
    assert app.history_store.load() == [row(2)]
    assert saved.read_bytes() == b"synthetic"


def test_live_controls_follow_the_job_across_pages(window):
    app = window
    app.history_records = [row(i, "queued") for i in range(50)]
    app._begin_queue(50)
    app._handle_event("queue_item_started", {
        "record_id": "44", "candidate": VideoCandidate("Clip", "https://example.test/v", "https://example.test"),
        "index": 45, "total": 50, "output": "clip.ts",
    })
    app._set_downloading_state(True)
    app.nav["需重试"][0].invoke()
    app.log_button.invoke()
    app.update()
    assert app.dock.winfo_ismapped() and app.active_name.cget("text") == "clip.ts"
    assert app.pause_button.instate(["!disabled"]) and app.new_button.instate(["disabled"])
    app.locate_button.invoke()
    app.update()
    tree = app.history_tree
    assert tree.selection() == ("44",) and 44 in tree.painted
    assert app._task_action("icon", tree.rows["44"]) == ("pause", "blue")
    app._handle_event("started", {"total": 10})
    app.update()
    assert tree.rows["44"].status == "downloading"
    app._set_progress_value(45, animate=False)
    assert tree.itemcget("row44amount", "text") == "45%"
    assert float(app.progress["value"]) == 45
    app._handle_event("paused", {})
    assert app._task_action("icon", tree.rows["44"]) == ("play", "blue")
    app.stop_button.invoke()
    assert app.queue_stop_event.is_set() and app.stop_button.instate(["disabled"])


@pytest.mark.parametrize("size", ["1040x720", "1180x780"])
def test_results_and_actions_fit_desktop_window(window, size):
    app = window
    app.geometry(f"{size}+-4000+20")
    app.reduce_motion_check.invoke()
    app.new_button.invoke()
    app.url_var.set("https://example.test/lesson")
    app._analysis_url = app.url_var.get()
    app._on_analysis_done([VideoCandidate(
        "long name " * 30, app.url_var.get(), app.url_var.get(), source_type="ytdlp",
        formats=(MediaFormat("01", "mp4", "1080p"),),
    )])
    app.update()
    assert app.workspace.winfo_ismapped() and not app.defaults.winfo_ismapped()
    assert app.format_tab.winfo_ismapped()
    for w in (app.nav["已跳过"][0], app.log_button, app.analyze_button, app.start_button,
              app.quality_combo, app.subtitle_format_combo, app.format_tree, app.candidate_tree):
        assert w.winfo_width() > 20
        x = w.winfo_rootx() - app.winfo_rootx()
        y = w.winfo_rooty() - app.winfo_rooty()
        assert 0 <= x < x + w.winfo_width() <= app.winfo_width()
        assert 0 <= y < y + w.winfo_height() <= app.winfo_height()
    assert app.candidate_tree.column("title", "width") >= 140
    assert app.start_button.winfo_rooty() + app.start_button.winfo_height() <= app.format_tab.winfo_rooty()


def test_create_fail_reopen_and_retry_through_task_action(window, tmp_path, monkeypatch):
    payload = b"local media fixture" * 1024
    ready = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = payload if ready.is_set() else b"<html>not video</html>"
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4" if ready.is_set() else "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    monkeypatch.setattr("m3u8_desktop_app.BATCH_ITEM_MAX_ATTEMPTS", 1)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app = window
    try:
        app.new_button.invoke()
        app.url_var.set(f"http://127.0.0.1:{server.server_port}/lesson.mp4")
        app.analyze_button.invoke()
        wait_ui(app, lambda: not app.is_analyzing)
        app.start_button.invoke()
        assert app.main_notebook.select() == app.history_tab
        wait_ui(app, lambda: not app.is_downloading)
        failed, = app.history_store.load()
        assert failed.status == "failed" and not Path(failed.output_path).exists()
        ready.set()
        app._clear_url()
        app.history_records = app._load_history()
        app.nav["需重试"][0].invoke()
        app.update()
        tree = app.history_tree
        tree.event_generate("<Button-1>", x=tree.winfo_width() - 39, y=41)
        wait_ui(app, lambda: not app.is_analyzing and not app.is_downloading)
        done, = app.history_store.load()
        assert done.record_id == failed.record_id and done.status == "completed"
        assert Path(done.output_path).read_bytes() == payload
        assert not list((tmp_path / "output").rglob("*.part"))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
