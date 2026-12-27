"""Exercise the task center against disposable files, a real Tk root and offline jobs."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

import m3u8_desktop_app as desktop
import m3u8_core as core
import task_inspector
from desktop_preferences import DesktopPreferences, load_preferences
from m3u8_core import DownloadRecord, VideoCandidate
from media_integrity import MediaReport


def _select(app, names=("Clip",)):
    source = "https://example.test/collection"
    app.url_var.set(source)
    app._analysis_url = source
    app._on_analysis_done([
        VideoCandidate(name, f"https://example.test/{name}.mp4", source,
                       source_type="direct", playlist_count=len(names)) for name in names
    ])
    app._select_all_candidates()


def _finish(app):
    app.download_thread.join(timeout=3)
    assert not app.download_thread.is_alive()
    app._drain_events()
    assert not app.is_downloading


def test_wait_persists_order_then_cancel_preserves_batch(desktop_ui, monkeypatch):
    app = desktop_ui
    app._apply_preferences(DesktopPreferences(order="title", archive="host", bandwidth_kib=36, notify=False))
    _select(app, ("Second", "First"))
    assert "标题" in app.selection_var.get()
    monkeypatch.setattr(desktop.simpledialog, "askinteger", lambda *a, **kw: 20)
    app.schedule_button.invoke()
    assert app._scheduled_at and app.download_thread.ident is None
    assert app._queue_rate == 36 * 1024
    assert [path.name for _, path, _ in app._queue_entries] == ["First.mp4", "Second.mp4"]
    assert {path.parent.name for _, path, _ in app._queue_entries} == {"example.test"}
    assert [r.status for r in app.history_store.load()] == ["queued", "queued"]
    token = app._queue_token
    monkeypatch.setattr(desktop.messagebox, "askyesno", Mock(side_effect=[False, True]))
    app._request_stop()
    assert app.is_downloading and app._scheduled_at
    app._request_stop()
    app._tick_schedule(token)
    assert not app.is_downloading and not app._scheduled_at and app.download_thread is None
    assert [r.status for r in app.history_store.load()] == ["stopped", "stopped"]


def test_late_file_during_wait_is_not_overwritten(desktop_ui, monkeypatch):
    app = desktop_ui
    _select(app)
    run = Mock()
    monkeypatch.setattr(app, "_run_download_attempt", run)
    app._start_download(delay_seconds=300)
    path = app._queue_entries[0][1]
    path.write_bytes(b"original")
    app.start_now_button.invoke()
    app._start_now()
    _finish(app)
    assert path.read_bytes() == b"original" and not run.called
    assert app.history_records[0].status == "skipped"


@pytest.mark.parametrize("data,expected", [(None, "failed"), (b"<html>error</html>", "failed"), (b"media", "completed")])
def test_timer_launch_and_integrity_before_completion(desktop_ui, monkeypatch, data, expected):
    app = desktop_ui
    app._apply_preferences(DesktopPreferences(bandwidth_kib=8, notify=False))
    _select(app)
    calls = []

    def attempt(factory, candidate, output):
        calls.append(factory.bandwidth_limit)
        if data:
            output.write_bytes(data)
        return "completed", {"output": str(output)}

    monkeypatch.setattr(app, "_run_download_attempt", attempt)
    app._start_download(delay_seconds=60)
    app._scheduled_at = desktop.time.monotonic() - 1
    app._tick_schedule(app._queue_token)
    _finish(app)
    assert calls == [8192]
    row = app.history_records[0]
    assert row.status == expected
    if expected == "failed":
        assert row.error_code == "media_integrity"
    if data:
        assert Path(row.output_path).read_bytes() == data


def _record(key, path):
    return DownloadRecord(key, key, "direct", "https://example.test/watch", "example.test", str(path),
                          "completed", bytes_done=5)


def test_inspector_ignores_late_results_and_hides_on_multiselect(desktop_ui, tmp_path, monkeypatch):
    app = desktop_ui
    first, second = (_record(key, tmp_path / f"{key}.mp4") for key in ("one", "two"))
    app.history_records = [first, second]
    app._refresh_history()
    app.history_tree.selection_set(first.record_id)
    app.details_button.invoke()
    panel = app.inspector
    assert panel.active and panel.title.cget("text") == "one"
    start = Mock()
    monkeypatch.setattr(task_inspector.threading, "Thread", start)
    panel.check.invoke()
    token = panel._pending
    assert token and start.call_count == 1
    app.history_tree.selection_set(second.record_id)
    app._handle_event("media_inspected", {"token": token, "report": MediaReport(True, "old", "old", 5)})
    assert "old" not in panel.note.cget("text") and not panel.check.instate(["disabled"])
    app.history_tree.selection_set((first.record_id, second.record_id))
    assert not panel.active


def test_inspector_and_selection_preview_use_current_item_only(desktop_ui, monkeypatch, tmp_path):
    app = desktop_ui
    _select(app, ("A", "B"))
    preview = Mock()
    local = Mock()
    monkeypatch.setattr(desktop, "show_preview", preview)
    monkeypatch.setattr(desktop, "show_local_preview", local)
    assert app.preview_button.instate(["disabled"])
    app.candidate_tree.selection_set("1")
    app._sync_selection()
    app.preview_button.invoke()
    preview.assert_called_once_with(app, app.candidates[1])
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"data")
    row = _record("item", path)
    app.history_records = [row]
    app._show_tasks(reset=True)
    app.history_tree.selection_set(row.record_id)
    app._show_details()
    app._preview_local()
    local.assert_called_once_with(app, path)
    app.inspector._pending = app.inspector._worker = token = object()
    task_inspector._inspect(app.event_buffer, token, path, row.bytes_done)
    app._drain_events()
    assert "大小不符" in app.inspector.note.cget("text")
    assert path.read_bytes() == b"data" and app.history_records == [row]


def test_preference_disk_failure_is_atomic_and_search_is_current(desktop_ui, monkeypatch):
    app = desktop_ui
    settings = replace(app.settings, dark=True, reduce_motion=True)
    app._apply_preferences(settings)
    assert load_preferences(app.preferences_path) == settings
    assert app.theme.dark and app.reduce_motion_var.get()
    monkeypatch.setattr(desktop, "save_preferences", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        app._apply_preferences(DesktopPreferences())
    assert app.theme.dark and app.settings == settings
    app.history_records = [_record("first", "a.mp4"), _record("second", "b.mp4")]
    app.history_query.set("second")
    assert list(app.history_tree.ids) == ["second"]


@pytest.mark.parametrize("change", ["path", "selector", "reordered", "duration", "signature"])
def test_refresh_proves_segment_compatibility_before_reuse(desktop_ui, tmp_path, monkeypatch, change):
    app = desktop_ui
    page = "https://example.test/episode"
    base = "https://cdn.example.test/index.m3u8?token="
    old, new = (VideoCandidate("Clip", base + value, page) for value in ("old", "new"))
    output = tmp_path / "episode.ts"
    calls = []

    def load(url, headers):
        fresh = url == new.url
        prefix = "next" if fresh and change == "path" else "original"
        part = 2 if fresh and change == "selector" else 1
        if change == "reordered":
            part = "2&part=1" if fresh else "1&part=2"
        duration = 3 if fresh and change == "duration" else 2
        sig = "fresh" if fresh else "stale"
        return core.parse_playlist(url, f"#EXTM3U\n#EXTINF:{duration},\n{prefix}.ts?part={part}&sig={sig}\n"
                                   f"#EXTINF:2,\nlast.ts?sig={sig}\n#EXT-X-ENDLIST\n").media

    def fetch(url, path, **kwargs):
        calls.append(url)
        if "last.ts?sig=stale" in url:
            raise core.HlsError("HTTP 403 Forbidden")
        return path.write_bytes(b"first" if "original" in url else b"last")

    monkeypatch.setattr(desktop, "load_best_media_playlist", load)
    monkeypatch.setattr(desktop, "DownloadJob", lambda **kw: core.DownloadJob(**kw, retries=1))
    monkeypatch.setattr(desktop, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(desktop, "discover_candidates", lambda source: [new])
    monkeypatch.setattr(core, "fetch_binary", fetch)
    app._download_worker([(old, output)], 1, True, desktop.DownloadPreferences(), "")
    events = app.event_buffer.drain()
    assert any(event == "queue_item_retry" for event, _ in events)
    if change == "signature":
        assert events[-1][1]["completed"] == 1 and output.read_bytes() == b"firstlast"
        assert len(calls) == 3
    else:
        assert events[-1][1]["failed"] == 1 and not output.exists()
        assert len(calls) == 2
        assert any(path.read_bytes() == b"first" for path in tmp_path.glob(".m3u8_resume/*/segments/*"))


@pytest.mark.parametrize("data", [b"<html>error</html>", b"movie"])
def test_caption_repair_requires_valid_media_and_obeys_budget(desktop_ui, tmp_path, monkeypatch, data):
    app = desktop_ui
    app._apply_preferences(DesktopPreferences(bandwidth_kib=7, notify=False))
    path = tmp_path / "clip.ts"
    path.write_bytes(data)
    candidate = VideoCandidate("Clip", "https://example.test/list.m3u8", "https://example.test/watch")
    app._persist_queue([(candidate, path)])
    row = replace(app.history_records[0], status="subtitle_pending", pending_subtitles=("en",), bytes_done=len(data))
    app.history_records = [row]
    saved = Mock(return_value=())
    monkeypatch.setattr(desktop, "discover_candidates", lambda *args, **kw: [candidate])
    monkeypatch.setattr(desktop, "save_hls_subtitles", saved)
    app._start_history_queue([row])
    _finish(app)
    if data == b"movie":
        assert app.history_records[0].status == "completed"
        assert saved.call_args.kwargs["limiter"]._rate == 7 * 1024
    else:
        assert app.history_records[0].status == "failed"
        assert app.history_records[0].error_code == "media_integrity"
        saved.assert_not_called()
    assert path.read_bytes() == data
