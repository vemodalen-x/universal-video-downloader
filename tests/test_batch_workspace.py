from dataclasses import replace
from pathlib import Path
import threading

import test_task_center
from test_task_center import assert_files, wait

import batch_workspace
from m3u8_core import DownloadRecord, VideoCandidate

center = test_task_center.center


def test_small_window_with_transfer_dock_and_notice(center):
    app, *_ = center
    app.bulk_button.invoke()
    page = app.batch_workspace
    app._show_notice("info", "Example", "Notice")
    app._set_busy_analyzing(True)
    try:
        app.update()
        assert app.project_button.winfo_height() >= app.project_button.winfo_reqheight()
        assert page.send.winfo_rooty() + page.send.winfo_height() <= page.winfo_rooty() + page.winfo_height()
        assert page.table.winfo_height() >= 72
    finally:
        app._set_busy_analyzing(False)


def test_paste_retry_and_edit_guard(desktop_ui, monkeypatch):
    app = desktop_ui
    page = app.batch_workspace
    calls = []
    text = "https://a.example\nhttps://b.example"

    def discover(url):
        calls.append(url)
        if url.endswith("b.example") and calls.count(url) == 1:
            raise ValueError("token=private")
        return [VideoCandidate(label, url + "/" + label, url, resolution=label)
                for label in ("640x360", "1280x720")]

    monkeypatch.setattr(batch_workspace, "discover_candidates", discover)
    monkeypatch.setattr(app, "clipboard_get", lambda: text)
    app.history_search.event_generate("<<Paste>>")
    assert app.main_notebook.select() == page
    page.resolve.invoke()
    wait(app, lambda: not page.scan)
    assert page.checked == {(0, 1)}
    page.select("none")
    page._toggle_rows(["0:0"])
    page.retry.invoke()
    wait(app, lambda: not page.scan)
    assert calls.count("https://a.example") == 1
    assert page.checked == {(0, 0), (1, 1)}
    assert page.table.get_children() == ("0:0", "0:1", "1:0", "1:1")
    page.add_text("https://c.example")
    page.submit()
    app.update()
    assert not app.is_downloading and page.send.instate(["disabled"])


def test_reset_drops_late_discovery(desktop_ui, monkeypatch):
    page = desktop_ui.batch_workspace
    gate = threading.Event()
    monkeypatch.setattr(batch_workspace, "discover_candidates", lambda _: gate.wait(5) and [])
    desktop_ui._open_batch("https://example.test")
    page.start()
    scan = page.scan
    page.reset()
    gate.set()
    assert scan.cancelled.is_set() and page.timer is None and not page.links


def test_deselect_all_during_discovery_applies_to_late_items(desktop_ui, monkeypatch):
    page = desktop_ui.batch_workspace
    gate = threading.Event()

    def discover(link):
        gate.wait(5)
        return [VideoCandidate("Episode", link, link)]

    monkeypatch.setattr(batch_workspace, "discover_candidates", discover)
    desktop_ui._open_batch("https://example.test/1")
    page.start()
    try:
        page.select("none")
    finally:
        gate.set()
    wait(desktop_ui, lambda: not page.scan)
    assert not page.checked and page.send.instate(["disabled"])
    page.select("best")
    assert page.checked == {(0, 0)}


def test_one_retry_does_not_fetch_other_failures(desktop_ui, monkeypatch, tmp_path):
    page = desktop_ui.batch_workspace
    calls = []

    def discover(link):
        calls.append(link)
        if len(calls) <= 2:
            return []
        return [VideoCandidate("Lecture 2.1", link, link, source_type="direct")]

    monkeypatch.setattr(batch_workspace, "discover_candidates", discover)
    desktop_ui._open_batch("https://one.example\n\nhttps://two.example")
    page.start()
    wait(desktop_ui, lambda: not page.scan)
    page._retry_one(1)
    wait(desktop_ui, lambda: not page.scan)
    assert calls.count("https://two.example") == 2 and len(calls) == 3
    assert page.table.get_children() == ("error0", "1:0")
    page._locate(1)
    assert page.input.get("sel.first", "sel.last") == "https://two.example"
    plan = desktop_ui._planner(directory=tmp_path)
    assert plan(page.results[1].items)[0][1].name == "Lecture 2.1.mp4"


def test_library_resume_respects_latest_hold_and_keeps_scope(desktop_ui, monkeypatch):
    app = desktop_ui
    page = app.batch_workspace
    row = DownloadRecord("a", "one", "direct", "https://example.test", "example.test", "one.mp4", "stopped",
                         batch_id="a" * 32, batch_name="Example")
    app.history_records[:] = [row, replace(row, record_id="b", batch_index=1, title="two")]
    app._open_batch()
    page.toggle()
    page.query.set("Two")
    app.history_records[0] = replace(row, manual_hold=True)
    calls = []
    monkeypatch.setattr(app, "_start_history_queue", calls.extend)
    page.resume.invoke()
    assert [r.record_id for r in calls] == ["b"]
    page.view.invoke()
    assert app._batch_view == ("a", "b")


def test_live_append_avoids_inflight_existing_and_repeated_media(center, monkeypatch):
    app, submit, requests, gates = center
    submit(app, 1)
    wait(app, lambda: 1 in requests)
    token = app._queue_token
    base = app.url_var.get().removesuffix("/list")
    folder = Path(app.output_dir_var.get())
    (folder / "Example 3.mp4").write_bytes(b"existing")

    def discover(url):
        number = url.rsplit("/", 1)[1].split(".")[0]
        return [VideoCandidate(f"Example {number}", url.split("?")[0], url, source_type="direct")]

    monkeypatch.setattr(batch_workspace, "discover_candidates", discover)
    app._open_batch("\n".join(base + path for path in ("/1.mp4", "/2.mp4", "/2.mp4?token=sample", "/3.mp4")))
    page = app.batch_workspace
    page.name.set("Example group")
    page.resolve.invoke()
    wait(app, lambda: not page.scan)
    page.send.invoke()
    wait(app, lambda: 2 in requests)
    assert token is app._queue_token and app.queue_total == 2
    gates[2].set()
    wait(app, lambda: any(r.status == "completed" for r in app.history_records))
    assert app.is_downloading
    gates[1].set()
    wait(app, lambda: not app.is_downloading)
    assert requests == [1, 2]
    assert (folder / "Example 3.mp4").read_bytes() == b"existing"
    assert_files(app, {1: "completed", 2: "completed"})
    app.history_records[:] = app.history_store.load()
    app._open_batch()
    page.toggle()
    page.query.set("group")
    assert page._selected().finished == 1
    assert page._selected().rows[0].title == "Example 2"
    assert page.resume.instate(["disabled"])


def test_default_folder_follows_project_but_explicit_choice_wins(desktop_ui, tmp_path):
    app = desktop_ui
    app._open_batch()
    page = app.batch_workspace
    app._show_tasks()
    app.output_dir_var.set(str(tmp_path / "changed"))
    app._open_batch()
    assert page.directory.get() == app.output_dir_var.get()
    page.directory.set(str(tmp_path / "chosen"))
    app._show_tasks()
    app.output_dir_var.set(str(tmp_path / "another"))
    app._open_batch()
    assert page.directory.get() == str(tmp_path / "chosen")


def test_new_batch_keeps_draft_and_can_be_resumed_from_store(center, monkeypatch):
    app, submit, requests, gates = center
    submit(app, 1)
    base = app.url_var.get().removesuffix("/list")
    gates[1].set()
    wait(app, lambda: not app.is_downloading)
    app.url_var.set("https://draft.example")
    app.access_code_var.set("private-value")
    app.referer_var.set("https://draft.example/ref")
    app._open_batch(base + "/2.mp4\nhttps://broken.example")
    page = app.batch_workspace
    monkeypatch.setattr(batch_workspace, "discover_candidates",
                        lambda url: [VideoCandidate("Example 2", url, url, source_type="direct")]
                        if url.startswith(base) else [])
    page.resolve.invoke()
    wait(app, lambda: not page.scan)
    page.name.set("Recovery")
    page.send.invoke()
    wait(app, lambda: 2 in requests)
    assert page.input.get("1.0", "end-1c") == "https://broken.example"
    gates[2].set()
    wait(app, lambda: not app.is_downloading)
    assert app.access_code_var.get() == "private-value"
    assert app.url_var.get() == "https://draft.example"
    assert_files(app, {1: "completed", 2: "completed"})
    row = next(r for r in app.history_store.load() if r.batch_name == "Recovery")
    retry = replace(row, status="failed", output_path=str(Path(row.output_path).with_name("retry.mp4")))
    app.history_store.upsert(retry)
    app.history_records[:] = app.history_store.load()
    app._open_batch()
    page.toggle()
    page.query.set("Recovery")
    page.resume.invoke()
    wait(app, lambda: not app.is_downloading)
    assert requests == [1, 2, 2]
    assert_files(app, {1: "completed", 2: "completed"})
