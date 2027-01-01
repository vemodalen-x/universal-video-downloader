"""End-to-end task center exercises use only a loopback media server."""

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from unittest.mock import patch

import pytest

from desktop_preferences import load_preferences
from m3u8_core import VideoCandidate


HALF = 512 * 1024


def wait(app, ready):
    deadline = time.monotonic() + 10
    while not ready() and time.monotonic() < deadline:
        app.update()
        time.sleep(0.02)
    assert ready()


@pytest.fixture
def center(desktop_ui):
    app = desktop_ui
    app._apply_preferences(replace(app.settings, simultaneous=2, reduce_motion=True))
    app.geometry("1040x720+-4000+20")
    app.deiconify()
    gates = {n: threading.Event() for n in range(1, 9)}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            n = int(self.path[1:-4])
            data = bytes([64 + n]) * HALF
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(2 * HALF))
            self.end_headers()
            requests.append(n)
            self.wfile.write(data)
            gates[n].wait(20)
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def submit(view, *numbers):
        view.url_var.set(base + "/list")
        view._analysis_url = view.url_var.get()
        view._on_analysis_done([
            VideoCandidate(f"Example {n}", f"{base}/{n}.mp4", base + "/list", source_type="direct")
            for n in numbers
        ])
        view._select_all_candidates()
        view.start_button.invoke()

    try:
        yield app, submit, requests, gates
    finally:
        for event in gates.values():
            event.set()
        app.dispatcher.suspend(False)
        for view in list(reversed(app._projects)):
            if view.is_downloading:
                view._stop_download()
                wait(app, lambda: not view.is_downloading)
            if view is not app:
                view.destroy()
        server.shutdown()
        server.server_close()
        thread.join(2)
        app.dispatcher.resize(3)
        app.withdraw()


def assert_files(app, expected):
    rows = app.history_store.load()
    assert len(rows) == len(expected)
    for row in rows:
        number = int(row.title.split()[-1])
        assert row.status == expected[number]
        if row.status == "completed":
            assert row.progress == 100 and row.bytes_done == HALF * 2
            assert Path(row.output_path).read_bytes() == bytes([64 + number]) * (2 * HALF)
    assert app.history_store._queue_lock is None


def test_single_center_priority_pause_stop_and_independent_refill(center):
    app, submit, requests, gates = center
    submit(app, 1, 2, 3, 4, 5)
    first, second, third, fourth, fifth = app._transfers.values()
    wait(app, lambda: first.received == second.received == HALF)
    assert set(requests) == {1, 2} and app.transfer_strip.winfo_ismapped()
    assert app.history_tree.activity[first.key][1] == app.history_tree.activity[second.key][1] == 50
    assert app.waiting_count.cget("text") == "等待 3"
    assert app.suspend_button.winfo_rootx() + app.suspend_button.winfo_width() <= app.winfo_rootx() + app.winfo_width()
    assert app.project_button.winfo_ismapped()
    app.waiting_count.invoke()
    assert app.history_tree.ids == [third.key, fourth.key, fifth.key]
    app.running_count.invoke()
    assert set(app.history_tree.ids) == {first.key, second.key}
    app.nav["全部状态"][0].invoke()
    app.history_tree.selection_set(second.key)
    assert app.current_record_id == second.key
    app._task_action("primary")
    wait(app, lambda: second.paused)
    assert not first.paused
    app.suspend_button.invoke()
    wait(app, lambda: first.paused)
    app._toggle_pause()
    app._toggle_file(first, False)
    assert not first.job.pause_event.is_set() and not second.job.pause_event.is_set()
    app.suspend_button.invoke()
    wait(app, lambda: not first.paused)
    assert second.paused
    app._task_action("move", (fifth.key, third.key, False))
    assert [t.index for t in app.dispatcher.snapshot()[0]] == [5, 3, 4]
    app.history_tree.selection_set(fourth.key)
    with patch.object(app.history_context_menu, "tk_popup"), patch("m3u8_desktop_app.messagebox.askyesno", return_value=True):
        app._show_history_context(0, 0)
        app.history_context_menu.invoke("停止所选任务*")
    gates[1].set()
    wait(app, lambda: fifth.received == HALF)
    assert requests[2:] == [5]
    app.history_tree.selection_set(second.key)
    app._task_action("primary")
    gates[2].set()
    wait(app, lambda: third.received == HALF)
    gates[5].set()
    gates[3].set()
    wait(app, lambda: not app.is_downloading)
    assert 4 not in requests
    assert "停止 1" in app.progress_detail_var.get()
    assert_files(app, {1: "completed", 2: "completed", 3: "completed", 4: "stopped", 5: "completed"})


def test_busy_add_returns_to_same_window_and_waits_for_every_batch(center):
    app, submit, requests, gates = center
    submit(app, 1)
    wait(app, lambda: app.current_bytes_done == HALF)
    original = app.current_record_id
    app.new_button.invoke()
    editor = app._projects[-1]
    assert editor is not app and editor._submit_to is app
    submit(editor, 2, 3)
    wait(app, lambda: requests == [1, 2])
    assert app._projects == [app] and app.queue_total == 3
    assert len(app._running_history_ids) == 3
    app.limit_selector.set("3")
    app.limit_selector.event_generate("<<ComboboxSelected>>")
    wait(app, lambda: requests == [1, 2, 3])
    assert load_preferences(app.preferences_path).simultaneous == 3
    gates[2].set()
    gates[3].set()
    wait(app, lambda: sum(r.status == "completed" for r in app.history_records) == 2)
    assert app.is_downloading and app.current_record_id == original
    assert app.history_store._queue_lock is not None
    gates[1].set()
    wait(app, lambda: not app.is_downloading)
    assert_files(app, {1: "completed", 2: "completed", 3: "completed"})


def test_editor_never_appends_to_a_replacement_queue(center):
    app, submit, requests, gates = center
    submit(app, 1)
    wait(app, lambda: app.current_bytes_done == HALF)
    app.new_button.invoke()
    editor = app._projects[-1]
    gates[1].set()
    wait(app, lambda: not app.is_downloading)
    submit(app, 2)
    wait(app, lambda: app.current_bytes_done == HALF)
    submit(editor, 3)
    wait(app, lambda: len(requests) == 3)
    assert editor in app._projects and editor.is_downloading
    assert app.queue_total == editor.queue_total == 1
    app._stop_download()
    gates[2].set()
    wait(app, lambda: not app.is_downloading)
    assert editor.is_downloading
    gates[3].set()
    wait(app, lambda: not editor.is_downloading)
    assert_files(app, {1: "completed", 2: "stopped", 3: "completed"})


def test_appended_worker_start_failure_keeps_original_download(center):
    app, submit, requests, gates = center
    submit(app, 1)
    wait(app, lambda: app.current_bytes_done == HALF)
    app.new_button.invoke()
    with patch.object(threading.Thread, "start", side_effect=RuntimeError("cannot start worker")):
        submit(app._projects[-1], 2, 3)
    wait(app, lambda: sum(row.status == "failed" for row in app.history_records) == 2)
    assert requests == [1] and app.is_downloading and app._group_count == 1
    assert app.history_store._queue_lock is not None
    gates[1].set()
    wait(app, lambda: not app.is_downloading)
    assert_files(app, {1: "completed", 2: "failed", 3: "failed"})


def test_other_project_obeys_same_limit(center):
    app, submit, requests, gates = center
    submit(app, 1, 2)
    wait(app, lambda: app.current_bytes_done == HALF and len(requests) == 2)
    other = app._open_project()
    submit(other, 3)
    wait(app, lambda: len(app.dispatcher.snapshot()[0]) == 1)
    assert set(requests) == {1, 2}
    gates[1].set()
    wait(app, lambda: other.current_bytes_done == HALF)
    app._stop_download()
    gates[2].set()
    wait(app, lambda: not app.is_downloading)
    assert other.is_downloading
    gates[3].set()
    wait(app, lambda: not other.is_downloading)
    assert_files(app, {1: "completed", 2: "stopped", 3: "completed"})


def test_recovery_retries_one_file_without_stalling_others(desktop_ui, tmp_path, monkeypatch):
    app = desktop_ui
    app._apply_preferences(replace(app.settings, simultaneous=2))
    url = "https://example.test/course"
    candidates = [VideoCandidate(f"Example {i}", f"{url}/{i}.mp4", url, source_type="direct")
                  for i in range(1, 5)]
    app._persist_queue([(c, tmp_path / f"{i}.mp4") for i, c in enumerate(candidates, 1)])
    app.history_records[:] = app.history_store.interrupted()
    original = {r.record_id for r in app.history_records}
    calls, unblock = [], threading.Event()

    def attempt(factory, candidate, output):
        calls.append(output.name)
        if output.name == "1.mp4":
            if not unblock.wait(8):
                raise AssertionError("no other file started")
            return "failed", {"error": TimeoutError("network timeout")}
        output.write_bytes(b"complete")
        return "completed", {"output": str(output)}

    monkeypatch.setattr(app, "_run_download_attempt", attempt)
    monkeypatch.setattr("m3u8_desktop_app.BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    with patch("m3u8_desktop_app.discover_candidates", return_value=candidates) as discover:
        stale = replace(app.history_records[0], record_id="deleted")
        app._start_history_queue([stale, *app.history_records, app.history_records[0]])
        assert app.queue_total == 4
        try:
            wait(app, lambda: sum(r.status == "completed" for r in app.history_records) == 3)
            assert app.is_downloading and calls.count("1.mp4") == 1
        finally:
            unblock.set()
            wait(app, lambda: not app.is_downloading)
    assert discover.call_count == 1
    assert calls.count("1.mp4") == 3 and len(calls) == 6
    rows = app.history_store.load()
    assert {r.record_id for r in rows} == original
    assert [r.title for r in rows if r.status == "failed"] == ["Example 1"]
    assert not (tmp_path / "1.mp4").exists()
    assert app.history_store._queue_lock is None
