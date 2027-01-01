"""Offline user paths for the task-first desktop shell, including a real direct transfer."""

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time
from unittest.mock import Mock, patch

import pytest

from download_store import TaskStore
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
    with patch.object(app.history_clear_menu, "tk_popup"), patch(
        "m3u8_desktop_app.messagebox.askyesno", side_effect=[False, True]
    ):
        app.history_clear_button.invoke()
        app.history_clear_menu.invoke("清除已完成和已跳过记录*")
        assert len(app.history_store.load()) == 3
        app.history_clear_button.invoke()
        app.history_clear_menu.invoke("清除已完成和已跳过记录*")
    assert app.history_store.load() == [row(2)]
    assert saved.read_bytes() == b"synthetic"


def test_task_action_requires_release_on_same_button_without_modifiers(window):
    app = window
    app.history_records = [row(i) for i in range(3)]
    app._refresh_history()
    app.update()
    tree = app.history_tree
    x = tree.winfo_width() - 39
    with patch.object(app, "_retry_history") as retry, patch.object(app, "_open_history_output") as folder:
        tree.event_generate("<Button-1>", x=x, y=8)
        tree.event_generate("<ButtonRelease-1>", x=x, y=8)
        # On macOS Control-click opens the native context menu instead of extending selection.
        extend = "<Command-Button-1>" if sys.platform == "darwin" else "<Control-Button-1>"
        tree.event_generate(extend, x=x, y=tree.ROW + 41)
        tree.event_generate("<ButtonRelease-1>", x=x, y=tree.ROW + 41)
        assert tree.selection() == ("0", "1")
        tree.event_generate("<Shift-Button-1>", x=x, y=2 * tree.ROW + 41)
        tree.event_generate("<ButtonRelease-1>", x=x, y=2 * tree.ROW + 41)
        assert tree.selection() == ("1", "2")
        tree.event_generate("<Button-1>", x=x, y=41, time=1000)
        tree.event_generate("<B1-Motion>", x=x - 70, y=41)
        tree.event_generate("<ButtonRelease-1>", x=x, y=41)
        assert tree.selection() == ("1", "2")
        tree.event_generate("<Button-1>", x=x, y=41, time=2000)
        app.history_records[0] = row(0, "completed")
        app._refresh_history()
        tree.event_generate("<ButtonRelease-1>", x=x, y=41)
        retry.assert_not_called()
        folder.assert_not_called()
        tree.event_generate("<Button-1>", x=x, y=tree.ROW + 41, time=3000)
        retry.assert_not_called()
        tree.event_generate("<ButtonRelease-1>", x=x, y=tree.ROW + 41)
        tree.event_generate("<Button-1>", x=x, y=tree.ROW + 41, time=3100)
        tree.event_generate("<ButtonRelease-1>", x=x, y=tree.ROW + 41)
        retry.assert_called_once()
        assert tree.selection() == ("1",)


def test_bottom_button_stays_under_pointer_until_released(window):
    app = window
    app.history_records = [row(i) for i in range(30)]
    app._refresh_history()
    app.update()
    tree = app.history_tree
    last = (tree.winfo_height() - tree.ROW // 2 - 1) // tree.ROW
    x, y = tree.winfo_width() - 39, last * tree.ROW + tree.ROW // 2
    with patch.object(app, "_retry_history") as retry:
        tree.event_generate("<Button-1>", x=x, y=y, time=4000)
        app.update()
        tree.event_generate("<ButtonRelease-1>", x=x, y=y, time=4070)
        retry.assert_called_once()
        assert tree.selection() == (str(last),)


def test_batch_view_scopes_search_retry_and_delete_after_restart(window):
    app = window
    records = [
        replace(row(1), batch_id="a" * 32, batch_index=1, updated_at=5),
        replace(row(2), batch_id="b" * 32, updated_at=4),
        replace(row(3, "completed"), batch_id="a" * 32, batch_index=0, updated_at=2),
        replace(row(4, "stopped"), batch_id="a" * 32, batch_index=2, updated_at=1),
    ]
    app.history_store.upsert_many(records)
    app.history_records = app._load_history()
    app._refresh_history()
    app.update()
    tree = app.history_tree
    tree.selection_set("1")
    with patch.object(app.history_context_menu, "tk_popup"):
        app._show_history_context(0, 0)
        app.history_context_menu.invoke("查看同批任务*")
    assert tree.ids == ["3", "1", "4"]
    assert not tree.selection()
    assert app.history_title.cget("text") == "本批任务"
    app.status_menu.invoke("需重试")
    assert tree.ids == ["1"]
    with patch.object(app, "_start_history_queue") as retry:
        app.history_all_button.invoke()
        assert [r.record_id for r in retry.call_args.args[0]] == ["1"]
    app.status_menu.invoke("全部状态")
    app._focus_search()
    app.history_search.insert(0, "Lesson 4")
    assert tree.ids == ["4"]
    with patch.object(app.history_clear_menu, "tk_popup"), patch(
        "m3u8_desktop_app.messagebox.askyesno", return_value=True
    ):
        app.history_clear_button.invoke()
        app.history_clear_menu.invoke("清除未完成记录*")
    assert not tree.ids
    assert {r.record_id for r in app.history_store.load()} == {"1", "2", "3"}
    app.empty_action.invoke()
    assert tree.ids == ["3", "1"]
    assert app.history_title.cget("text") == "本批任务"
    app.batch_button.invoke()
    assert set(tree.ids) == {"1", "2", "3"} and not tree.selection()


def test_recent_queue_includes_only_recovery_selection_in_execution_order(window):
    app = window
    app.history_records = app.history_store.upsert_many([row(1), row(2), row(3)])
    app._refresh_history()
    app._begin_queue(2, recovery=[app.history_records[2], app.history_records[0]])
    try:
        app.batch_button.invoke()
        assert app.history_tree.ids == ["3", "1"]
        # This synthetic queue has no worker to end the indeterminate progress animation.
        app.update_idletasks()
        assert app.batch_button.winfo_ismapped()
        assert app.batch_button.winfo_rootx() + app.batch_button.winfo_width() <= app.filter_button.winfo_rootx()
        app.nav["全部状态"][0].invoke()
        assert app.history_tree.ids == ["1", "2", "3"]
    finally:
        app._set_downloading_state(False)
    app.batch_button.invoke()
    assert app.history_tree.ids == ["3", "1"]


def test_double_click_opens_only_finished_media_and_never_retries(window, tmp_path):
    app = window
    saved = tmp_path / "test.MP4"
    saved.write_bytes(b"offline test")
    app.history_records = [replace(row(0, "completed"), output_path=str(saved)), row(1)]
    app._refresh_history()
    app.update()
    tree = app.history_tree
    with patch("m3u8_desktop_app._open_local_path") as opened, patch.object(
        app, "_open_history_output"
    ) as folder, patch.object(app, "_retry_history") as retry:
        for i in (0, 1):
            for timestamp in (5000, 5100):
                tree.event_generate("<Button-1>", x=100, y=i * tree.ROW + 36, time=timestamp)
                tree.event_generate("<ButtonRelease-1>", x=100, y=i * tree.ROW + 36)
        opened.assert_called_once_with(saved.resolve())
        folder.assert_called_once()
        retry.assert_not_called()
        tree.selection_set("0")
        saved.unlink()
        app._task_action("open")
        assert "无法打开" in app.history_detail_var.get()
        script = tmp_path / "script.cmd"
        script.write_bytes(b"test")
        with patch.object(Path, "resolve", return_value=script):
            app._open_history_media()
        app.history_records[0] = replace(row(0, "completed"), output_path=str(script))
        app._refresh_history()
        app._open_history_media()
        opened.assert_called_once()


def test_history_menu_cannot_switch_targets_or_stop_next_job(window):
    app = window
    app.history_records = [row(0, "downloading"), row(1, "queued")]
    app._begin_queue(2)
    app.current_record_id = "0"
    app.current_candidate = VideoCandidate("Clip", "https://example.test/0", "https://example.test/")
    app.current_job = Mock()
    app.current_job.pause_event.is_set.return_value = True
    app._queue_index = 1
    app._handle_event("job_ready", {"job": app.current_job, "defer_request": threading.Event()})
    app._refresh_history()
    tree = app.history_tree
    menu = app.history_context_menu
    tree.selection_set("0")
    with patch.object(menu, "tk_popup"), patch.object(app, "_copy_text") as copy:
        app._show_history_context(0, 0)
        menu.invoke("暂停下载")
        app.current_job.pause.assert_called_once()
        app.current_job.pause_event.is_set.return_value = False
        app.pause_button.invoke()
        app.current_job.resume.assert_not_called()
        app._progress_paused = True
        menu.invoke("暂停下载")
        app.current_job.pause.assert_called_once()
        app._show_history_context(0, 0)
        menu.invoke("继续下载")
        app.current_job.resume.assert_called_once()
        tree.selection_set("1")
        menu.invoke("复制保存路径")
        copy.assert_not_called()
        tree.selection_set("0")

        with patch.object(app.stop_menu, "tk_popup"):
            app.stop_button.invoke()
            app.current_job = Mock()
            app._handle_event("job_ready", {"job": app.current_job, "defer_request": threading.Event()})
            menu.invoke("暂缓当前项*")
            app.stop_menu.invoke("暂缓当前项*")
            app.current_job.stop.assert_not_called()
            assert not app._defer_request.is_set()
            app._queue_index = 2
            app.stop_button.invoke()
            assert app.stop_menu.entrycget("暂缓当前项*", "state") == "disabled"
            app._show_history_context(0, 0)

        def advance(*args, **kwargs):
            app.current_record_id = "1"
            app.current_job = Mock()
            return True

        with patch("m3u8_desktop_app.messagebox.askyesno", side_effect=advance) as confirm:
            menu.invoke("停止整个队列*")
            confirm.assert_called_once()
        assert not app.queue_stop_event.is_set()
        tree.selection_set("0", "1")
        app._show_history_context(0, 0)
        menu.invoke("复制保存路径")
        copy.assert_called_once_with("output/0.mp4\noutput/1.mp4")
    app._set_downloading_state(False)


def test_right_click_targets_clicked_row_or_existing_multiselection(window):
    app = window
    app.history_records = app.history_store.upsert_many([row(0), row(1, "completed"), row(2, "skipped")])
    app._refresh_history()
    app.update()
    tree = app.history_tree
    tree.selection_set("0", "2")
    with patch.object(app.history_context_menu, "tk_popup") as popup, patch(
        "m3u8_desktop_app.messagebox.askyesno", side_effect=[False, True, True]
    ) as confirm:
        tree.event_generate("<Button-3>", x=18, y=tree.ROW + 12)
        assert tree.selection() == ("1",)
        app.history_context_menu.invoke("删除记录*")
        assert len(app.history_store.load()) == 3
        tree.event_generate("<Button-3>", x=18, y=tree.ROW + 12)
        app.history_context_menu.invoke("删除记录*")
        assert app.history_store.load() == [row(0), row(2, "skipped")]
        assert not tree.selection()
        tree.event_generate("<Button-3>", x=18, y=tree.ROW * 2 + 20)
        assert popup.call_count == 2
        tree.selection_set("0", "2")
        tree.event_generate("<Button-3>", x=18, y=tree.ROW + 12)
        assert tree.selection() == ("0", "2")
        app.history_context_menu.invoke("删除所选记录*")
        assert "2" in confirm.call_args.args[1]
    assert app.history_store.load() == [] and not tree.ids


def test_changed_selection_cancels_confirmed_deletion(window):
    app = window
    records = app.history_records = app.history_store.upsert_many([row(1), row(2)])
    app._refresh_history()
    app.history_tree.selection_set("1")

    def select_other(*args, **kwargs):
        app.history_tree.selection_set("2")
        return True

    with patch("m3u8_desktop_app.messagebox.askyesno", side_effect=select_other):
        app._delete_selected_history()
    assert app.history_store.load() == records


def test_clear_unfinished_respects_search_and_retry_state(window, tmp_path):
    app = window
    candidate = VideoCandidate("Lesson 1", "https://example.test/1.mp4", "https://example.test/", source_type="direct")
    app._queue_entries = [(candidate, tmp_path / "1.mp4", "1")]
    app.history_records = app.history_store.upsert_many([
        row(1), row(10, "subtitle_pending"), row(11, "completed"), row(12, "skipped"), row(2, "stopped"),
    ])
    app._refresh_history()
    app._focus_search()
    app.history_search.insert(0, "Lesson 1")
    app._sync_queue_retry()
    assert not app.retry_queue_button.instate(["disabled"])
    with patch.object(app.history_clear_menu, "tk_popup"), patch(
        "m3u8_desktop_app.messagebox.askyesno", return_value=True
    ) as confirm:
        app.history_clear_button.invoke()
        app.history_clear_menu.invoke("清除未完成记录*")
    assert "2" in confirm.call_args.args[1]
    assert app.history_store.load() == [row(11, "completed"), row(12, "skipped"), row(2, "stopped")]
    assert app.history_tree.ids == ["11", "12"]
    assert not app._queue_entries and app.retry_queue_button.instate(["disabled"])


def test_delete_protects_active_recovery_and_catches_state_change(window):
    app = window
    records = app.history_records = app.history_store.upsert_many([row(1), row(2, "failed")])
    app._refresh_history()
    other = TaskStore(app.history_store.path)
    with patch("m3u8_desktop_app.threading.Thread"):
        app._start_history_queue(records[:1])
    app.update_idletasks()
    tree = app.history_tree
    try:
        with patch.object(app.history_context_menu, "tk_popup"), patch(
            "m3u8_desktop_app.messagebox.askyesno", return_value=True
        ):
            tree.event_generate("<Button-3>", x=18, y=15)
            assert app.history_context_menu.entrycget("删除记录*", "state") == "disabled"
            app._delete_selected_history()
            assert app.history_store.load() == records
            tree.selection_set("2")
            app._delete_selected_history()
            assert app.history_store.load() == records[:1]
            with pytest.raises(OSError, match="其他窗口"):
                other.delete_records(records[:1])
    finally:
        app.event_buffer.put("queue_finished", {"total": 1, "stopped": True})
        app._drain_events()
    tree.selection_set("1")
    with patch("m3u8_desktop_app.messagebox.askyesno", return_value=True), patch(
        "m3u8_desktop_app.messagebox.showerror"
    ) as warning:
        app.history_store.upsert(row(1, "completed"))
        app._delete_selected_history()
        warning.assert_called_once()
    assert app.history_store.load() == [row(1, "completed")]
    assert app.history_tree.rows["1"].status == "completed"
    assert other.delete_records(other.load()) == []


def test_old_batch_stop_menu_cannot_stop_another_queue_in_preparation(window):
    app = window
    app._begin_queue(2)
    with patch.object(app.stop_menu, "tk_popup"), patch(
        "m3u8_desktop_app.messagebox.askyesno", return_value=True
    ) as confirm:
        app.stop_button.invoke()
        app._handle_event("queue_finished", {"total": 2, "completed": 2})
        app._begin_queue(2)
        app.stop_menu.invoke("停止整个队列*")
        assert not app.queue_stop_event.is_set()
        confirm.assert_not_called()
    app._set_downloading_state(False)


def test_late_controls_do_not_change_the_next_item(window):
    app = window
    app._begin_queue(2)
    factory = Mock()
    candidate = VideoCandidate("Clip", "https://example.test/1.mp4", "https://example.test/")
    app._run_download_attempt(factory, candidate, Path("clip.mp4"))
    callback = factory.create.call_args.args[2]
    app._drain_events()
    app._handle_event("queue_item_started", {
        "record_id": "2", "candidate": candidate, "output": "next.mp4", "index": 2, "total": 2,
    })
    app.current_job = Mock()
    app._handle_event("job_ready", {"job": app.current_job, "defer_request": threading.Event()})
    status = app.status_var.get()
    for event in ("paused", "resumed", "stopping"):
        callback(event, {})
        app._drain_events()
        assert app.status_var.get() == status
        assert not app._progress_paused
    app._set_downloading_state(False)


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
    assert app.pause_button.instate(["!disabled"]) and app.new_button.instate(["!disabled"])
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
    with patch.object(app.stop_menu, "tk_popup"), patch(
        "m3u8_desktop_app.messagebox.askyesno", side_effect=[False, True]
    ):
        app.stop_button.invoke()
        assert app.stop_menu.entrycget("暂缓当前项*", "state") == "disabled"
        app.stop_menu.invoke("停止整个队列*")
        assert not app.queue_stop_event.is_set()
        app.stop_button.invoke()
        app.stop_menu.invoke("停止整个队列*")
    assert app.queue_stop_event.is_set() and app.stop_button.instate(["disabled"])


def test_media_menu_follows_visible_selection_and_ignores_stale_actions(window):
    app = window
    app.reduce_motion_var.set(True)
    app.new_button.invoke()
    app.url_var.set("https://example.test/lesson")
    app._analysis_url = app.url_var.get()
    app._on_analysis_done([
        VideoCandidate(title, f"https://example.test/{i}.mp4", app.url_var.get(), source_type="direct")
        for i, title in enumerate(("Part 1", "Part 2", "Trailer"))
    ])
    app.candidate_query_var.set("Part")
    app._apply_candidate_filter()
    app.update()
    tree = app.candidate_tree
    menu = app.candidate_context_menu
    _, y, _, height = tree.bbox("1")
    with patch.object(menu, "tk_popup") as popup, patch.object(app, "_start_download") as download, patch.object(
        app, "_copy_text"
    ) as copy:
        tree.event_generate("<Button-3>", x=32, y=4)
        popup.assert_not_called()
        tree.event_generate("<Button-3>", x=32, y=y + height // 2)
        assert tree.selection() == ("1",)
        app.file_name_var.set("Custom.mp4")
        menu.invoke("编辑保存文件名")
        assert app.file_name_entry.selection_present()
        assert app.file_name_entry.index("sel.last") == len("Custom")
        tree.event_generate("<Button-3>", x=32, y=y + height // 2)
        assert app.file_name_var.get() == "Custom.mp4"
        menu.invoke("全选当前结果")
        assert tree.selection() == ("0", "1")
        tree.event_generate("<Button-3>", x=32, y=y + height // 2)
        menu.invoke("复制标题")
        copy.assert_called_once_with("Part 1\nPart 2")
        download.assert_not_called()
        menu.invoke("下载选中项*")
        download.assert_called_once()
        tree.event_generate("<Button-1>", x=55, y=tree.winfo_height() - 12)
        assert not tree.selection()
        app._select_all_candidates()
        app.candidate_query_var.set("Trailer")
        menu.invoke("下载选中项*")
        app._apply_candidate_filter()
        assert not tree.selection()
        app.is_downloading = True
        tree.event_generate("<Button-3>", x=32, y=tree.bbox("2")[1] + 6)
        assert not tree.selection() and popup.call_count == 3
        download.assert_called_once()
        app.is_downloading = False


def test_entry_context_respects_readonly_and_masked_fields(window):
    app = window
    with patch("tkinter.Menu.tk_popup"):
        for entry, expected in (
            (app.url_entry, ["剪切", "复制", "粘贴", "全选"]),
            (app.access_code_entry, ["粘贴", "全选"]),
            (app.location_entry, ["复制", "全选"]),
        ):
            entry.event_generate("<Button-3>", x=12, y=10)
            menu, = entry.winfo_children()
            assert [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                    if menu.type(i) == "command"] == expected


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


def test_defer_paused_file_then_resume_from_range_after_next_download(window):
    window._apply_preferences(replace(window.settings, simultaneous=1))
    app = window
    half = 512 * 1024
    payload = b"a" * half + b"b" * half
    release = threading.Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            offset = int(self.headers.get("Range", "bytes=0-")[6:].split("-")[0])
            requests.append((self.path, offset))
            self.send_response(206 if offset else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(payload) - offset))
            self.send_header("ETag", '"lesson"')
            if offset:
                self.send_header("Content-Range", f"bytes {offset}-{len(payload) - 1}/{len(payload)}")
            self.end_headers()
            if len(requests) == 1:
                self.wfile.write(payload[:half])
                release.wait(8)
                offset = half
            self.wfile.write(payload[offset:])

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        app.new_button.invoke()
        base = f"http://127.0.0.1:{server.server_port}"
        app.url_var.set(f"{base}/course")
        app._analysis_url = app.url_var.get()
        app._on_analysis_done([
            VideoCandidate(f"Clip {n}", f"{base}/{n}.mp4", app.url_var.get(), source_type="direct")
            for n in (1, 2)
        ])
        app._select_all_candidates()
        app.start_button.invoke()
        wait_ui(app, lambda: app._can_defer(app._defer_request) and app.current_bytes_done == half)
        app.pause_button.invoke()
        wait_ui(app, lambda: app._progress_paused)
        app.history_tree.selection_set(app.current_record_id)
        with patch.object(app.history_context_menu, "tk_popup"):
            app._show_history_context(0, 0)
            app.history_context_menu.invoke("暂缓当前项*")
        release.set()
        wait_ui(app, lambda: not app.is_downloading)
        assert not app.queue_stop_event.is_set()
        assert "暂缓 1" in app.progress_detail_var.get()
        assert requests == [("/1.mp4", 0), ("/2.mp4", 0)]
        first, second = sorted(app.history_store.load(), key=lambda r: r.batch_index)
        assert (first.status, first.error_code, first.bytes_done) == ("stopped", "deferred", half)
        assert not first.manual_hold
        assert app.batch_button.cget("text") == "最近一批"
        app.batch_button.invoke()
        app.status_menu.invoke("已暂缓")
        assert app.history_tree.ids == [first.record_id]
        assert app.history_tree.status_label(first) == "已暂缓"
        app.status_menu.invoke("已停止")
        assert not app.history_tree.ids
        app.status_menu.invoke("全部状态")
        assert not Path(first.output_path).exists()
        assert second.status == "completed" and Path(second.output_path).read_bytes() == payload
        app.retry_queue_button.invoke()
        wait_ui(app, lambda: not app.is_downloading)
        assert requests[2:] == [("/1.mp4", half)]
        assert Path(first.output_path).read_bytes() == payload
        assert all(r.status == "completed" for r in app.history_store.load())
        assert app.history_tree.ids == [first.record_id, second.record_id]
        app.status_menu.invoke("已暂缓")
        assert not app.history_tree.ids
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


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
        tree.event_generate("<ButtonRelease-1>", x=tree.winfo_width() - 39, y=41)
        wait_ui(app, lambda: not app.is_analyzing and not app.is_downloading)
        done, = app.history_store.load()
        assert done.record_id == failed.record_id and done.status == "completed"
        assert Path(done.output_path).read_bytes() == payload
        assert not list((tmp_path / "output").rglob("*.part"))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
