from pathlib import Path
import os
import struct
import threading
from types import SimpleNamespace
from dataclasses import replace
import zlib
import tkinter as tk
from unittest.mock import patch

import pytest

import m3u8_core
import m3u8_desktop_app
from desktop_services import _available_output_path, _duplicate_queue_indices
from m3u8_core import CoalescingEventBuffer, DownloadPreferences, DownloadRecord, HlsError, SubtitleTrack, VideoCandidate
from m3u8_desktop_app import (
    MAX_LOG_LINES,
    MAX_SEGMENT_BLOCKS,
    UI_REFRESH_INTERVAL_MS,
    UniversalVideoDownloaderApp,
    _browser_companion_installed_extension_path,
    _browser_companion_package_paths,
    _candidate_format_label,
    _candidate_kind_label,
    _candidate_media_key,
    _candidate_summary,
    _default_suffix_for_candidate,
    _deduplicate_candidates,
    _filter_duplicate_queue,
    _history_type_label,
    _history_status_label,
    _history_filter_status,
    _history_output_settings,
    _history_record_matches,
    _history_retry_candidate_index,
    _history_retry_source_available,
    _history_source_url,
    _plan_output_paths,
    _share_access_code_from_url,
    _subtitle_choice_map,
)


def _render_demo_candidates(app, count=3, source_type="direct"):
    app.url_var.set("https://example.com/collection")
    app._analysis_url = app.url_var.get()
    app._on_analysis_done([
        VideoCandidate(f"Episode {i:03}", f"https://example.com/{i}.mp4", app.url_var.get(),
                       source_type=source_type, playlist_count=count)
        for i in range(count)
    ])
    app.update()


def test_source_change_clears_stale_media_and_source_credentials(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.access_code_var.set("demo-only")
    app.referer_var.set("https://example.com/old-page")
    app.pending_history_retry = object()
    app.url_var.set("https://example.com/new-collection")
    app.update()
    assert not app.candidates
    assert not app.analyzed_url
    assert not app.pending_history_retry
    assert not app.access_code_var.get()
    assert not app.referer_var.get()
    assert app.start_button.instate(["disabled"])
    assert not app.candidate_tree.get_children()


def test_source_whitespace_does_not_reset_ready_selection(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.url_var.set("  " + app.url_var.get() + "  ")
    assert len(app.candidates) == 3
    assert not app.start_button.instate(["disabled"])


@pytest.mark.parametrize("event", ["analysis_done", "analysis_error"])
def test_changed_source_discards_late_analysis_events(desktop_ui, event):
    app = desktop_ui
    app.url_var.set("https://example.com/old")
    app._analysis_url = app.url_var.get()
    app._set_busy_analyzing(True)
    app.url_var.set("https://example.com/new")
    candidate = VideoCandidate("Old", "https://example.com/old.mp4", "https://example.com/old")
    app._handle_event(event, {"candidates": [candidate], "error": HlsError("PikPak 需要提取码")})
    assert not app.is_analyzing
    assert not app.candidates
    assert app.start_button.instate(["disabled"])
    assert not app.advanced_visible


@pytest.mark.parametrize("busy_state", ["is_analyzing", "is_downloading"])
def test_busy_shortcuts_cannot_start_overlapping_workers(desktop_ui, monkeypatch, busy_state):
    app = desktop_ui
    _render_demo_candidates(app)
    setattr(app, busy_state, True)
    app._sync_input_controls()
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kwargs: pytest.fail("overlapping worker"))
    app._start_analyze()
    app._start_download()
    app._paste_url()
    app._clear_url()
    assert len(app.candidates) == 3
    assert app.url_entry.instate(["disabled"])
    assert app.paste_button.instate(["disabled"])
    assert app.output_dir_entry.instate(["disabled"])
    assert str(app.candidate_tree.cget("selectmode")) == "none"


def test_batch_selection_and_empty_selection_controls(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app, count=125)
    assert app._select_all_candidates() == "break"
    assert len(app._selected_candidates()) == 125
    assert "125 / 125" in app.selection_var.get()
    assert app.file_name_var.get() == "按各条目标题命名"
    assert app.file_name_entry.instate(["disabled"])
    assert app._deselect_candidates() == "break"
    assert app.start_button.instate(["disabled"])
    assert app.deselect_button.instate(["disabled"])
    assert "0 / 125" in app.selection_var.get()
    assert not app.format_tree.get_children()


def test_queue_item_start_resets_previous_progress(desktop_ui, tmp_path):
    app = desktop_ui
    app.progress["value"] = 100
    app._draw_segments(12)
    app._handle_event(
        "queue_item_started",
        {
            "candidate": VideoCandidate("Next", "https://example.com/next.mp4", "https://example.com", source_type="direct"),
            "output": str(tmp_path / "next.mp4"),
            "index": 2,
            "total": 3,
        },
    )
    assert app._progress_target == 0 and str(app.progress["mode"]) == "indeterminate"
    assert app.segment_total == 0
    assert "队列 2/3" in app.progress_detail_var.get()


def test_repeated_selection_event_preserves_custom_filename(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.file_name_var.set("custom-output.mp4")
    app.candidate_tree.event_generate("<<TreeviewSelect>>")
    app.update()
    assert app.file_name_var.get() == "custom-output.mp4"
    app.candidate_tree.selection_set("1")
    app.update()
    assert app.file_name_var.get() == "Episode 001.mp4"


@pytest.mark.parametrize("value", ["", "invalid", "0", "33", "1.5", "-1"])
def test_invalid_concurrency_is_recoverable_without_starting_worker(desktop_ui, monkeypatch, value):
    app = desktop_ui
    _render_demo_candidates(app)
    app.concurrency_var.set(value)
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kwargs: pytest.fail("invalid worker"))
    app._start_download()
    assert not app.is_downloading
    assert app.advanced_visible
    assert "1 到 32" in app.advanced_error_var.get()
    assert not Path(app.output_dir_var.get()).exists()


@pytest.mark.parametrize("value", ["1", "8", "32"])
def test_valid_concurrency_boundaries(desktop_ui, value):
    desktop_ui.concurrency_var.set(value)
    assert desktop_ui._validated_concurrency() == int(value)


@pytest.mark.parametrize("error", ["PikPak 需要提取码", "PikPak 提取码错误", "百度网盘分享需要提取码", "百度网盘提取码错误"])
def test_share_code_error_opens_recovery_input(desktop_ui, monkeypatch, error):
    app = desktop_ui
    app.url_var.set("https://example.com/share")
    app._analysis_url = app.url_var.get()
    app._set_busy_analyzing(True)
    app.access_code_var.set("demo-only")
    focused = []
    monkeypatch.setattr(app.access_code_entry, "focus_set", lambda: focused.append(True))
    app._handle_event("analysis_error", {"error": HlsError(error)})
    app.update()
    assert app.advanced_visible
    assert focused
    assert not app.access_code_var.get()
    assert not app.access_code_entry.instate(["disabled"])


def test_history_recovery_keeps_exact_filename_after_tk_selection_event(desktop_ui, monkeypatch, tmp_path):
    app = desktop_ui
    _render_demo_candidates(app)
    candidate = app.candidates[1]
    output = tmp_path / "original" / "custom-name.mp4"
    app.pending_history_retry = DownloadRecord(
        record_id="retry-demo", title=candidate.title, source_type=candidate.source_type,
        source_url=candidate.source_url, source_host="example.com", output_path=str(output),
        status="failed", media_key=_candidate_media_key(candidate),
    )
    started = []
    monkeypatch.setattr(app, "_start_download", lambda *, retry_id: started.append((retry_id, app.file_name_var.get())))
    app._continue_history_after_analysis()
    app.update()
    assert started == [("retry-demo", output.name)]
    assert app.file_name_var.get() == output.name


def test_output_directory_cannot_be_empty(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    app.output_dir_var.set("   ")
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kwargs: pytest.fail("empty directory worker"))
    app._start_download()
    assert not app.is_downloading
    assert app.notice_title.cget("text") == "请选择保存目录"


def test_failed_analysis_clears_loading_placeholder(desktop_ui):
    app = desktop_ui
    app.url_var.set("https://example.com/video")
    app._analysis_url = app.url_var.get()
    app._set_busy_analyzing(True)
    app._clear_candidates()
    app._handle_event("analysis_error", {"error": HlsError("network timeout")})
    assert not app.is_analyzing
    assert app.candidate_empty_label.cget("text") == "暂无媒体"
    assert app.candidate_count_var.get() == "解析未完成"
    assert "正在" not in app.progress_detail_var.get()


def test_share_code_recovery_error_clears_after_success_or_source_change(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.advanced_error_var.set("old error")
    app._on_analysis_done(list(app.candidates))
    assert not app.advanced_error_var.get()
    app.advanced_error_var.set("old error")
    app.url_var.set("https://example.com/new")
    assert not app.advanced_error_var.get()


@pytest.mark.parametrize("url", ["https://[broken", "not a url", "file:///demo.mp4"])
def test_malformed_url_shows_inline_validation(desktop_ui, url):
    app = desktop_ui
    app.url_var.set(url)
    app._start_analyze()
    assert not app.is_analyzing
    assert app.notice_title.cget("text") == "链接格式不正确"


def test_ui_refresh_budget_and_segment_cap() -> None:
    assert UI_REFRESH_INTERVAL_MS >= 100
    assert UI_REFRESH_INTERVAL_MS <= 100
    assert MAX_SEGMENT_BLOCKS <= 200


def _demo_hls_job(tmp_path):
    from m3u8_core import DownloadJob, parse_playlist

    media = parse_playlist("https://example.com/video.m3u8", "#EXTM3U\n#EXTINF:1,\none.ts\n").media
    return DownloadJob(media, tmp_path / "video.ts")


def test_partial_export_failure_does_not_unlock_queue(desktop_ui, tmp_path):
    app = desktop_ui
    _render_demo_candidates(app, source_type="hls")
    job = _demo_hls_job(tmp_path)
    app.current_job = job
    app.current_candidate = app.candidates[0]
    app._set_downloading_state(True)
    app.partial_export_job = job
    status = app.status_var.get()
    app._partial_export_worker(job)
    events = app.event_buffer.drain()
    assert [event for event, _ in events] == ["partial_export_failed"]
    for event, payload in events:
        app._handle_event(event, payload)
    assert app.is_downloading
    assert app.current_job is job
    assert app.status_var.get() == status
    assert app.analyze_button.instate(["disabled"])
    assert app.partial_export_job is None


def test_partial_export_captures_job_and_rejects_double_click(desktop_ui, monkeypatch, tmp_path):
    app = desktop_ui
    job = _demo_hls_job(tmp_path)
    app.current_job = job
    app.is_downloading = True
    workers = []
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: workers.append(kw)))
    app._combine_partial()
    app._combine_partial()
    assert len(workers) == 1
    assert workers[0]["args"] == (job,)
    assert app.partial_button.instate(["disabled"])
    app.current_job = object()
    app._handle_event("partial_export_completed", {"job": job, "output": "video.partial.ts"})
    assert app.is_downloading
    assert app.partial_button.instate(["disabled"])


@pytest.mark.parametrize("event", ["combining", "combined"])
def test_partial_assembly_events_do_not_replace_queue_status(desktop_ui, event):
    app = desktop_ui
    app.status_var.set("Current queue state")
    app._handle_event(event, {"partial": True, "output": "demo.partial.ts"})
    assert app.status_var.get() == "Current queue state"


def test_new_queue_item_resets_old_progress_and_controls(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.progress["value"] = 100
    app._draw_segments(2)
    app._update_segment(0, "done")
    app.pause_button.configure(state="normal", text="继续")
    app._handle_event("queue_item_started", {
        "candidate": app.candidates[1], "output": "demo.mp4", "index": 2, "total": 3,
    })
    assert app._progress_target == 0 and str(app.progress["mode"]) == "indeterminate"
    assert app.segment_total == 0
    assert app.pause_button.instate(["disabled"])
    assert app.pause_button.cget("text") == "暂停"


def test_stop_request_disables_controls_before_worker_ack(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.current_candidate = app.candidates[0]
    app._set_downloading_state(True)
    app._stop_download()
    assert app.queue_stop_event.is_set()
    assert app.stop_button.instate(["disabled"])
    assert app.pause_button.instate(["disabled"])
    assert app.is_downloading


def test_retry_wait_disables_attempt_controls_but_allows_stop(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.current_candidate = app.candidates[0]
    app._set_downloading_state(True)
    app.pause_button.configure(text="继续", state="normal")
    app.partial_button.configure(state="normal")
    payload = {"attempt": 2, "max_attempts": 3}
    app._handle_event("queue_item_retry", payload)
    assert app.pause_button.instate(["disabled"]) and app.partial_button.instate(["disabled"])
    assert app.stop_button.instate(["!disabled"])
    app._stop_download()
    app._handle_event("queue_item_retry", payload)
    assert app.status_var.get() == "正在安全停止"


def test_stopped_queue_summary_does_not_show_stale_preparation(desktop_ui):
    app = desktop_ui
    app.progress_detail_var.set("正在准备")
    app._handle_event("queue_finished", {"stopped": True, "total": 5, "completed": 2, "failed": 1})
    assert app.progress_detail_var.get() == "已停止：完成 2 项，失败 1 项，未完成 2 项"


@pytest.mark.parametrize("source_type", ["direct", "baidupan"])
def test_history_opens_provider_output_directory(desktop_ui, monkeypatch, tmp_path, source_type):
    app = desktop_ui
    directory = tmp_path / "saved"
    directory.mkdir()
    record = DownloadRecord(
        record_id="demo-record", title="Demo", source_type=source_type, source_url="https://example.com/",
        source_host="example.com", output_path=str(directory if source_type == "baidupan" else directory / "video.mp4"),
        status="completed",
    )
    monkeypatch.setattr(app, "_selected_history", lambda: record)
    opened = []
    monkeypatch.setattr(m3u8_desktop_app, "_open_folder", opened.append)
    app._open_history_output()
    assert opened == [directory]


@pytest.mark.parametrize("platform, command", [("linux", "xdg-open"), ("darwin", "open")])
def test_non_windows_folder_opener_uses_platform_command(monkeypatch, tmp_path, platform, command):
    calls = []
    monkeypatch.setattr(m3u8_desktop_app, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(m3u8_desktop_app.subprocess, "Popen", lambda args, **kwargs: calls.append(args))
    m3u8_desktop_app._open_folder(tmp_path)
    assert calls == [[command, str(tmp_path.resolve())]]


@pytest.mark.parametrize("output", ["", "missing"])
def test_history_browse_never_creates_missing_directories(desktop_ui, monkeypatch, tmp_path, output):
    app = desktop_ui
    directory = tmp_path / "missing"
    record = DownloadRecord(
        record_id="demo-record", title="Demo", source_type="direct", source_url="https://example.com/",
        source_host="example.com", output_path=str(directory / "video.mp4") if output else "", status="failed",
    )
    monkeypatch.setattr(app, "_selected_history", lambda: record)
    opened = []
    monkeypatch.setattr(m3u8_desktop_app, "_open_folder", opened.append)
    app._open_history_output()
    assert not directory.exists()
    assert opened == ([tmp_path] if output else [])


def test_log_is_readonly_bounded_and_redacted(desktop_ui):
    app = desktop_ui
    app.log_text.configure(state="normal")
    app.log_text.delete("1.0", "end")
    app.log_text.configure(state="disabled")
    for i in range(m3u8_desktop_app.MAX_LOG_LINES + 30):
        app._log(f"Entry {i}")
    app._log("Authorization: Bearer demo-secret\nCookie: a=first-private; b=second-private")
    app._log("large entry " + "x" * 20000)
    text = app.log_text.get("1.0", "end-1c")
    assert len(text.splitlines()) <= m3u8_desktop_app.MAX_LOG_LINES
    assert "demo-secret" not in text and "second-private" not in text
    assert "Entry 0\n" not in text
    assert "x" * 1001 not in text
    assert str(app.log_text.cget("state")) == "disabled"
    before = text
    app.log_text.insert("end", "manual edit")
    assert app.log_text.get("1.0", "end-1c") == before


def test_log_respects_reader_scroll_position(desktop_ui, monkeypatch):
    app = desktop_ui
    followed = []
    monkeypatch.setattr(app.log_text, "yview", lambda: (0.1, 0.3))
    monkeypatch.setattr(app.log_text, "see", lambda where: followed.append(where))
    app._log("New event while reading older entries")
    assert not followed
    monkeypatch.setattr(app.log_text, "yview", lambda: (0.8, 1.0))
    app._log("New event while following latest entries")
    assert followed == ["end"]


def test_browser_companion_package_paths_are_portable(tmp_path) -> None:
    installer, bridge, extension = _browser_companion_package_paths(tmp_path)

    assert installer == tmp_path / "install_browser_companion.ps1"
    assert bridge == tmp_path / "UniversalVideoDownloaderBridge.exe"
    assert extension == tmp_path / "browser-extension"
    assert _browser_companion_installed_extension_path(tmp_path) == (
        tmp_path / "UniversalVideoDownloader" / "browser-companion" / "extension"
    )


def test_browser_companion_setup_worker_uses_argument_list(monkeypatch, tmp_path) -> None:
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="registered", stderr="")

    monkeypatch.setattr(m3u8_desktop_app.subprocess, "run", fake_run)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    installer = tmp_path / "install_browser_companion.ps1"
    extension = tmp_path / "browser-extension"

    app._browser_companion_setup_worker(installer, extension)

    assert captured["command"][-2:] == ["-File", str(installer)]
    assert captured["kwargs"]["check"] is False
    assert "shell" not in captured["kwargs"]
    assert app.event_buffer.drain() == [("browser_companion_installed", {"extension": str(extension)})]


def test_browser_companion_setup_worker_reports_failure(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        m3u8_desktop_app.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stdout="", stderr="registration denied"),
    )
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()

    app._browser_companion_setup_worker(tmp_path / "install.ps1", tmp_path / "extension")

    assert app.event_buffer.drain() == [("browser_companion_install_error", {"error": "registration denied"})]


def test_output_path_avoids_overwriting_existing_file(tmp_path) -> None:
    original = tmp_path / "video.mp4"
    original.write_bytes(b"existing")

    candidate = _available_output_path(original)

    assert candidate == tmp_path / "video (1).mp4"
    assert original.read_bytes() == b"existing"


def test_media_key_ignores_signed_query_and_deduplicates_selection() -> None:
    first = VideoCandidate(
        "Video",
        "https://cdn.example.com/video.mp4?token=first#fragment",
        "https://example.com/watch",
        source_type="direct",
    )
    refreshed = VideoCandidate(
        "Video",
        "https://cdn.example.com/video.mp4?token=second",
        "https://example.com/watch",
        source_type="direct",
    )

    candidates, repeated = _deduplicate_candidates([first, refreshed])

    assert _candidate_media_key(first) == _candidate_media_key(refreshed)
    assert len(_candidate_media_key(first)) == 64
    assert "token" not in _candidate_media_key(first)
    assert candidates == [first]
    assert repeated == 1


def test_duplicate_queue_detects_existing_target_and_completed_media(tmp_path) -> None:
    existing_target = tmp_path / "existing.mp4"
    existing_target.write_bytes(b"complete")
    archived_output = tmp_path / "archive.mp4"
    archived_output.write_bytes(b"complete")
    first = VideoCandidate("First", "https://example.com/first", "https://example.com/first", source_type="ytdlp")
    second = VideoCandidate("Second", "https://example.com/second", "https://example.com/second", source_type="ytdlp")
    history = [
        DownloadRecord(
            record_id="completed-2",
            title="Second",
            source_type="ytdlp",
            source_url="https://example.com/second",
            source_host="example.com",
            output_path=str(archived_output),
            status="completed",
            media_key=_candidate_media_key(second),
        )
    ]

    duplicates = _duplicate_queue_indices(
        [(first, existing_target), (second, tmp_path / "new-location.mp4")],
        history,
    )

    assert duplicates == {0, 1}


def test_duplicate_filter_skips_existing_items_and_preserves_missing_order(tmp_path) -> None:
    first = VideoCandidate("First", "https://example.com/first", "https://example.com/first", source_type="ytdlp")
    second = VideoCandidate("Second", "https://example.com/second", "https://example.com/second", source_type="ytdlp")
    third = VideoCandidate("Third", "https://example.com/third", "https://example.com/third", source_type="ytdlp")
    existing = tmp_path / "second.mp4"
    existing.write_bytes(b"complete")
    queue = [
        (first, tmp_path / "first.mp4"),
        (second, existing),
        (third, tmp_path / "third.mp4"),
    ]

    filtered, skipped = _filter_duplicate_queue(queue, [])

    assert filtered == [queue[0], queue[2]]
    assert skipped == 1


def test_start_download_does_not_create_worker_when_filename_exists(monkeypatch, tmp_path) -> None:
    candidate = VideoCandidate(
        "Video",
        "https://example.com/video",
        "https://example.com/video",
        source_type="ytdlp",
    )
    (tmp_path / "video.mp4").write_bytes(b"complete")
    notices: list[tuple[str, str, str]] = []
    logs: list[str] = []
    app = object.__new__(UniversalVideoDownloaderApp)
    app._selected_candidates = lambda: [candidate]
    app.is_analyzing = False
    app.is_downloading = False
    app.analyzed_url = candidate.source_url
    app.url_var = SimpleNamespace(get=lambda: candidate.source_url)
    app._validated_concurrency = lambda: 8
    app.output_dir_var = SimpleNamespace(get=lambda: str(tmp_path))
    app.file_name_var = SimpleNamespace(get=lambda: "video.mp4")
    app.history_records = []
    app._show_notice = lambda kind, title, text: notices.append((kind, title, text))
    app._log = lambda message, *_args: logs.append(message)

    def unexpected_thread(*_args, **_kwargs):
        raise AssertionError("download worker must not start for an existing filename")

    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", unexpected_thread)

    app._start_download()

    assert notices == [("info", "没有需要下载的项目", "已跳过 1 个重复或已存在的视频。")]
    assert logs == ["重复检测已跳过 1 个条目"]


def test_output_planning_can_preserve_existing_name_for_confirmed_overwrite(tmp_path) -> None:
    candidate = VideoCandidate(
        "Video",
        "https://example.com/video",
        "https://example.com/video",
        source_type="ytdlp",
    )
    (tmp_path / "video.mp4").write_bytes(b"complete")

    planned = _plan_output_paths([candidate], tmp_path, "video.mp4", avoid_existing=False)

    assert planned == [(candidate, tmp_path / "video.mp4")]


def test_candidate_presentation_uses_human_labels() -> None:
    candidate = VideoCandidate(
        title="Example",
        url="https://cdn.example.com/video.m3u8",
        source_url="https://example.com/watch",
        resolution="1920x1080",
        segment_count=42,
        source_type="hls",
        container="m3u8",
    )

    assert _candidate_format_label(candidate) == "M3U8"
    assert "1920x1080" in _candidate_summary(candidate)
    assert "42 个分片" in _candidate_summary(candidate)
    assert _history_status_label("interrupted") == "已中断"


def test_pikpak_candidate_uses_direct_resume_presentation() -> None:
    candidate = VideoCandidate(
        title="Episode 01 / PikPak",
        url="https://cdn.example.com/file?signature=private",
        source_url="https://mypikpak.com/s/share-id",
        source_type="pikpak",
        container="mp4",
        extractor="PikPak Share",
    )

    assert _candidate_kind_label(candidate) == "PikPak 分享"
    assert _candidate_format_label(candidate) == "MP4"
    assert "单文件续传" in _candidate_summary(candidate)
    assert _default_suffix_for_candidate(candidate) == ".mp4"
    assert _history_type_label(candidate.source_type) == "PikPak"


def test_baidupan_candidate_uses_directory_task_presentation_and_output(tmp_path) -> None:
    candidate = VideoCandidate(
        title="Lessons / 百度网盘",
        url="https://pan.baidu.com/s/1SyntheticShareToken",
        source_url="https://pan.baidu.com/s/1SyntheticShareToken",
        source_type="baidupan",
        container="folder",
        extractor="Baidu Netdisk Connector",
    )

    assert _candidate_kind_label(candidate) == "百度网盘分享"
    assert _candidate_format_label(candidate) == "目录"
    assert "BaiduPCS-Go" in _candidate_summary(candidate)
    assert "完整分享目录" in _candidate_summary(candidate)
    assert _default_suffix_for_candidate(candidate) == ""
    assert _history_type_label(candidate.source_type) == "百度网盘"
    assert _plan_output_paths([candidate], tmp_path, "ignored.mp4") == [(candidate, tmp_path)]


def test_analysis_worker_forwards_access_code_without_returning_it(monkeypatch) -> None:
    captured: dict[str, object] = {}
    candidate = VideoCandidate(
        title="PikPak Video",
        url="https://cdn.example.com/video.mp4",
        source_url="https://mypikpak.com/s/share-id",
        source_type="pikpak",
    )

    def fake_discover(url: str, **kwargs) -> list[VideoCandidate]:
        captured.update({"url": url, **kwargs})
        return [candidate]

    monkeypatch.setattr(m3u8_desktop_app, "discover_candidates", fake_discover)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app._core_callback = lambda *_args, **_kwargs: None

    app._analyze_worker("https://mypikpak.com/s/share-id", "", "2468")

    assert captured["access_code"] == "2468"
    assert app.event_buffer.drain() == [("analysis_done", {"candidates": [candidate]})]


def test_share_access_code_is_read_only_from_supported_provider_query() -> None:
    assert _share_access_code_from_url("https://pan.baidu.com/s/1SyntheticShareToken?pwd=a1b2") == "a1b2"
    assert _share_access_code_from_url("https://mypikpak.com/s/synthetic?s_code=c3d4") == "c3d4"
    assert _share_access_code_from_url("https://example.com/watch?pwd=should-not-be-used") == ""


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows user DPAPI")
def test_share_code_recovers_history_after_reopening(desktop_ui, monkeypatch):
    app = desktop_ui
    source = "https://mypikpak.com/s/SyntheticShare001"
    code = "LocalFixtureCode42"
    candidate = VideoCandidate(
        "Fixture", "https://example.test/video.mp4", source, source_type="pikpak", media_id="test-item",
    )
    calls = []
    def discover(url, *, referer, callback, access_code):
        calls.append((url, access_code))
        return [candidate]
    monkeypatch.setattr(m3u8_desktop_app, "discover_candidates", discover)
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda target, args, daemon:
                        SimpleNamespace(start=lambda: target(*args)))
    app.url_var.set(f"{source}?s_code={code}")
    app._start_analyze()
    for event, payload in app.event_buffer.drain():
        assert code not in repr(payload)
        app._handle_event(event, payload)
    output = Path(app.output_dir_var.get()) / "fixture.mp4"
    record = app._make_history_record(candidate, output, "fixture-record", "failed")
    app.history_store.upsert(record)
    assert code.encode() not in app.history_store.path.read_bytes()
    assert code not in app.log_text.get("1.0", "end")

    app.url_var.set("")
    app.share_code_store = m3u8_desktop_app.ShareCodeStore(app.share_code_store.root)
    started = []
    monkeypatch.setattr(app, "_start_download", lambda *, retry_id: started.append((retry_id, app.access_code_var.get())))
    app._resume_history_record(record)
    for event, payload in app.event_buffer.drain():
        app._handle_event(event, payload)
    assert calls == [(f"{source}?s_code={code}", code), (source, code)]
    assert started == [(record.record_id, code)]


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows user DPAPI")
def test_queue_retry_restores_baidu_share_code_and_forgets_rejected_value(desktop_ui, monkeypatch):
    app = desktop_ui
    source = "https://pan.baidu.com/s/1SyntheticShare001"
    code = "t3st"
    output = Path(app.output_dir_var.get())
    candidate = VideoCandidate("Fixture", source, source, source_type="baidupan")
    app.url_var.set(source)
    app.access_code_var.set(code)
    app._persist_queue([(candidate, output)])
    app.current_candidate = candidate
    assert app.share_code_store.read(source) == ""
    app._handle_event("share_access_confirmed", {})
    app.access_code_var.set("")
    started = []
    monkeypatch.setattr(app, "_start_download", lambda **kw: started.append((kw, app.access_code_var.get())))
    app._retry_unfinished_queue()
    assert started == [({"retry_unfinished": True}, code)]

    app._handle_event("queue_item_failed", {"error": HlsError("百度网盘提取码错误")})
    assert app.access_code_var.get() == "" and app.share_code_store.read(source) == ""
    app._retry_unfinished_queue()
    assert app.advanced_visible and len(started) == 1


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows user DPAPI")
def test_manual_code_and_forget_controls_take_precedence_over_store(desktop_ui):
    app = desktop_ui
    source = "https://mypikpak.com/s/SyntheticShare001"
    app.url_var.set(source)
    app._remember_share_code(source, "stored")
    app.access_code_var.set("manual")
    assert app._resolve_share_code(source) == "manual"
    app.forget_share_code_button.invoke()
    assert app.share_code_store.read(source) == ""
    assert app.access_code_var.get() == ""
    assert not app.remember_share_code_var.get()
    app._remember_share_code(source, "just-once")
    assert app.share_code_store.read(source) == ""


def test_browser_handoff_keeps_page_identity_and_uses_captured_media(desktop_ui, monkeypatch):
    app = desktop_ui
    page = "https://example.com/watch/42"
    media = "https://cdn.example.com/720p/video.m3u8?token=temporary"
    captured = m3u8_desktop_app.BrowserCandidate(media, page, "Example", "hls", 0)
    app.url_var.set(page)
    app.access_code_var.set("private")
    def discover(url, *, referer, access_code, callback):
        assert (url, referer, access_code) == (media, page, "")
        return [VideoCandidate("720p", url, url)]
    monkeypatch.setattr(m3u8_desktop_app, "discover_candidates", discover)
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda target, args, daemon:
                        SimpleNamespace(start=lambda: target(*args)))
    app._accept_browser_media(captured)
    for event, payload in app.event_buffer.drain():
        app._handle_event(event, payload)
    assert app.analyzed_url == app.url_var.get() == page
    assert app.candidates[0].url == media
    assert _history_source_url(app.candidates[0]) == page
    assert not app.start_button.instate(["disabled"])


def test_batch_output_paths_use_titles_and_reserve_duplicate_names(tmp_path) -> None:
    first = VideoCandidate(
        title="Episode / 网页",
        url="https://example.com/one",
        source_url="https://example.com/playlist",
        source_type="ytdlp",
    )
    second = VideoCandidate(
        title="Episode / 网页",
        url="https://example.com/two",
        source_url="https://example.com/playlist",
        source_type="ytdlp",
    )
    (tmp_path / "Episode.mp4").write_bytes(b"existing")

    planned = _plan_output_paths([first, second], tmp_path, "ignored.mp4")

    assert [path.name for _candidate, path in planned] == ["Episode (1).mp4", "Episode (2).mp4"]


def test_download_queue_continues_after_an_item_fails(monkeypatch, tmp_path) -> None:
    run_order: list[str] = []

    class FakeJob:
        def __init__(self, url: str, output_path: Path, callback, **_kwargs) -> None:
            self.url = url
            self.output_path = output_path
            self.callback = callback

        def run(self) -> None:
            run_order.append(self.url)
            if self.url.endswith("one"):
                self.callback("fatal", {"message": "synthetic failure"})
            else:
                self.output_path.write_bytes(b"media")
                self.callback("completed", {"output": str(self.output_path)})

        def stop(self) -> None:
            return None

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", FakeJob)
    monkeypatch.setattr(m3u8_desktop_app, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    first = VideoCandidate("One", "https://example.com/one", "https://example.com/list", source_type="ytdlp")
    second = VideoCandidate("Two", "https://example.com/two", "https://example.com/list", source_type="ytdlp")

    app._download_worker(
        [(first, tmp_path / "one.mp4"), (second, tmp_path / "two.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
    )

    events = app.event_buffer.drain()
    assert run_order == [
        "https://example.com/one",
        "https://example.com/one",
        "https://example.com/one",
        "https://example.com/two",
    ]
    assert [event for event, _payload in events].count("queue_item_retry") == 2
    assert [event for event, _payload in events].count("queue_item_failed") == 1
    assert [event for event, _payload in events].count("queue_item_completed") == 1
    assert events[-1] == (
        "queue_finished",
        {"completed": 1, "failed": 1, "total": 2, "stopped": False},
    )


def test_download_queue_retries_current_item_until_it_succeeds(monkeypatch, tmp_path) -> None:
    run_order: list[str] = []
    attempts: dict[str, int] = {}

    class FakeJob:
        def __init__(self, url: str, output_path: Path, callback, **_kwargs) -> None:
            self.url = url
            self.output_path = output_path
            self.callback = callback

        def run(self) -> None:
            run_order.append(self.url)
            attempts[self.url] = attempts.get(self.url, 0) + 1
            if self.url.endswith("one") and attempts[self.url] < 3:
                self.callback("fatal", {"message": "synthetic connection failure"})
            else:
                self.output_path.write_bytes(b"media")
                self.callback("completed", {"output": str(self.output_path)})

        def stop(self) -> None:
            return None

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", FakeJob)
    monkeypatch.setattr(m3u8_desktop_app, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    first = VideoCandidate("One", "https://example.com/one", "https://example.com/list", source_type="ytdlp")
    second = VideoCandidate("Two", "https://example.com/two", "https://example.com/list", source_type="ytdlp")

    app._download_worker(
        [(first, tmp_path / "one.mp4"), (second, tmp_path / "two.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
    )

    events = app.event_buffer.drain()
    assert run_order == [
        "https://example.com/one",
        "https://example.com/one",
        "https://example.com/one",
        "https://example.com/two",
    ]
    assert [event for event, _payload in events].count("queue_item_retry") == 2
    assert [event for event, _payload in events].count("queue_item_failed") == 0
    assert events[-1] == (
        "queue_finished",
        {"completed": 2, "failed": 0, "total": 2, "stopped": False},
    )


def test_queue_retry_reuses_finished_hls_segments(monkeypatch, tmp_path):
    page = "https://example.test/watch/item"
    url = "https://example.test/video.m3u8"
    playlist = m3u8_core.parse_playlist(url, "#EXTM3U\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n#EXT-X-ENDLIST\n").media
    fetched = []

    def load(request_url, headers):
        assert request_url == url and headers["Referer"] == page
        return playlist

    def fetch(request_url, path, headers, stop_event):
        name = request_url.rsplit("/", 1)[-1]
        fetched.append(name)
        assert headers["Referer"] == page
        if name == "b.ts" and fetched.count(name) == 1:
            raise OSError("simulated connection loss")
        return path.write_bytes(name.encode("ascii"))

    monkeypatch.setattr(m3u8_desktop_app, "load_best_media_playlist", load)
    monkeypatch.setattr(m3u8_desktop_app, "DownloadJob", lambda **kw: m3u8_core.DownloadJob(**kw, retries=1))
    monkeypatch.setattr(m3u8_core, "fetch_binary", fetch)
    monkeypatch.setattr(m3u8_desktop_app, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    output = tmp_path / "episode.ts"
    candidate = VideoCandidate("Episode", url, page)
    app._download_worker([(candidate, output)], 1, False, DownloadPreferences(), "")
    events = app.event_buffer.drain()
    assert [e for e, _ in events if e.startswith("queue_item_")] == [
        "queue_item_started", "queue_item_retry", "queue_item_completed",
    ]
    assert fetched == ["a.ts", "b.ts", "b.ts"]
    assert output.read_bytes() == b"a.tsb.ts"
    assert events[-1] == ("queue_finished", {"completed": 1, "failed": 0, "total": 1, "stopped": False})


def test_download_queue_does_not_retry_permanent_item_error(monkeypatch, tmp_path) -> None:
    run_order: list[str] = []

    class FakeJob:
        def __init__(self, url: str, output_path: Path, callback, **_kwargs) -> None:
            self.url = url
            self.output_path = output_path
            self.callback = callback

        def run(self) -> None:
            run_order.append(self.url)
            if self.url.endswith("one"):
                self.callback("fatal", {"error": HlsError("PikPak 提取码错误。")})
            else:
                self.output_path.write_bytes(b"media")
                self.callback("completed", {"output": str(self.output_path)})

        def stop(self) -> None:
            return None

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", FakeJob)
    monkeypatch.setattr(m3u8_desktop_app, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    first = VideoCandidate("One", "https://example.com/one", "https://example.com/list", source_type="ytdlp")
    second = VideoCandidate("Two", "https://example.com/two", "https://example.com/list", source_type="ytdlp")

    app._download_worker(
        [(first, tmp_path / "one.mp4"), (second, tmp_path / "two.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
    )

    events = app.event_buffer.drain()
    assert run_order == ["https://example.com/one", "https://example.com/two"]
    assert [event for event, _payload in events].count("queue_item_retry") == 0
    assert [event for event, _payload in events].count("queue_item_failed") == 1


def test_download_queue_forwards_confirmed_overwrite_to_ytdlp(monkeypatch, tmp_path) -> None:
    captured: dict[str, object] = {}

    class FakeJob:
        def __init__(self, url: str, output_path: Path, callback, overwrite_existing: bool, **_kwargs) -> None:
            captured.update(
                {
                    "url": url,
                    "output_path": output_path,
                    "overwrite_existing": overwrite_existing,
                }
            )
            self.output_path = output_path
            self.callback = callback

        def run(self) -> None:
            self.output_path.write_bytes(b"media")
            self.callback("completed", {"output": str(self.output_path)})

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", FakeJob)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    candidate = VideoCandidate(
        "Video",
        "https://example.com/video",
        "https://example.com/video",
        source_type="ytdlp",
    )

    app._download_worker(
        [(candidate, tmp_path / "video.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
        overwrite_existing=True,
    )

    assert captured["overwrite_existing"] is True
    assert app.event_buffer.drain()[-1] == (
        "queue_finished",
        {"completed": 1, "failed": 0, "total": 1, "stopped": False},
    )


def test_baidupan_download_uses_share_connector_job(monkeypatch, tmp_path) -> None:
    captured: dict[str, object] = {}

    class FakeBaiduJob:
        def __init__(self, source_url: str, output_dir: Path, access_code: str, callback) -> None:
            captured.update(
                {
                    "source_url": source_url,
                    "output_dir": output_dir,
                    "access_code": access_code,
                }
            )
            self.output_dir = output_dir
            self.callback = callback

        def run(self) -> None:
            self.callback("completed", {"output": str(self.output_dir)})

        def stop(self) -> None:
            return None

    monkeypatch.setattr(m3u8_desktop_app, "BaiduPanDownloadJob", FakeBaiduJob)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    candidate = VideoCandidate(
        "Lessons",
        "https://pan.baidu.com/s/1SyntheticShareToken",
        "https://pan.baidu.com/s/1SyntheticShareToken",
        source_type="baidupan",
    )

    app._download_worker(
        [(candidate, tmp_path)],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
        share_source_url="https://pan.baidu.com/s/1SyntheticShareToken",
        share_access_code="a1b2",
    )

    assert captured == {
        "source_url": "https://pan.baidu.com/s/1SyntheticShareToken",
        "output_dir": tmp_path,
        "access_code": "a1b2",
    }
    assert app.event_buffer.drain()[-1] == (
        "queue_finished",
        {"completed": 1, "failed": 0, "total": 1, "stopped": False},
    )


def test_download_queue_stop_during_retry_backoff_cancels_remaining_items(monkeypatch, tmp_path) -> None:
    run_order: list[str] = []

    class StopOnWaitEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert app.current_job is None, "a finished attempt must not remain available for pause or partial export"
            self.set()
            return True

    class FakeJob:
        def __init__(self, url: str, output_path: Path, callback, **_kwargs) -> None:
            self.url = url
            self.callback = callback

        def run(self) -> None:
            run_order.append(self.url)
            self.callback("fatal", {"message": "synthetic connection failure"})

        def stop(self) -> None:
            return None

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", FakeJob)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = StopOnWaitEvent()
    app.current_job = None
    first = VideoCandidate("One", "https://example.com/one", "https://example.com/list", source_type="ytdlp")
    second = VideoCandidate("Two", "https://example.com/two", "https://example.com/list", source_type="ytdlp")

    app._download_worker(
        [(first, tmp_path / "one.mp4"), (second, tmp_path / "two.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
    )

    events = app.event_buffer.drain()
    assert run_order == ["https://example.com/one"]
    assert [event for event, _payload in events].count("queue_item_retry") == 1
    assert events[-1] == (
        "queue_finished",
        {"completed": 0, "failed": 0, "total": 2, "stopped": True},
    )


def test_download_queue_stops_remaining_items_after_explicit_stop(monkeypatch, tmp_path) -> None:
    run_order: list[str] = []

    class FakeJob:
        def __init__(self, url: str, output_path: Path, callback, **_kwargs) -> None:
            self.url = url
            self.callback = callback

        def run(self) -> None:
            run_order.append(self.url)
            self.callback("stopped", {})

        def stop(self) -> None:
            return None

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", FakeJob)
    monkeypatch.setattr(m3u8_desktop_app, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    first = VideoCandidate("One", "https://example.com/one", "https://example.com/list", source_type="ytdlp")
    second = VideoCandidate("Two", "https://example.com/two", "https://example.com/list", source_type="ytdlp")

    app._download_worker(
        [(first, tmp_path / "one.mp4"), (second, tmp_path / "two.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
    )

    events = app.event_buffer.drain()
    assert run_order == ["https://example.com/one"]
    assert [event for event, _payload in events].count("queue_item_stopped") == 1
    assert events[-1] == (
        "queue_finished",
        {"completed": 0, "failed": 0, "total": 2, "stopped": True},
    )


@pytest.mark.parametrize("refreshed_type", ["pikpak", "hls"])
def test_pikpak_download_uses_resumable_direct_job(monkeypatch, tmp_path, refreshed_type) -> None:
    captured: dict[str, object] = {}

    class FakeDirectJob:
        def __init__(
            self,
            url: str,
            output_path: Path,
            headers: dict,
            callback,
            url_refresher=None,
            resume_key: str = "",
        ) -> None:
            captured.update(
                {
                    "url": url,
                    "output_path": output_path,
                    "headers": headers,
                    "url_refresher": url_refresher,
                    "resume_key": resume_key,
                }
            )
            self.output_path = output_path
            self.callback = callback
            self.url_refresher = url_refresher

        def run(self) -> None:
            if self.url_refresher:
                captured["refreshed_url"] = self.url_refresher()
            self.output_path.write_bytes(b"media")
            self.callback("completed", {"output": str(self.output_path)})

    def fake_refresh(candidate, source_url: str, access_code: str, callback) -> VideoCandidate:
        captured.update(
            {
                "refresh_candidate": candidate,
                "refresh_source_url": source_url,
                "refresh_access_code": access_code,
                "refresh_callback": callback,
            }
        )
        return VideoCandidate(
            candidate.title,
            "https://cdn.example.com/video.mp4?signature=fresh",
            candidate.source_url,
            source_type=refreshed_type,
            container="mp4",
            media_id=candidate.media_id,
        )

    monkeypatch.setattr(m3u8_desktop_app, "DirectDownloadJob", FakeDirectJob)
    monkeypatch.setattr(m3u8_desktop_app, "refresh_pikpak_candidate", fake_refresh)
    monkeypatch.setattr(m3u8_desktop_app, "BATCH_ITEM_RETRY_BACKOFF_SECONDS", 0)
    app = object.__new__(UniversalVideoDownloaderApp)
    app.event_buffer = CoalescingEventBuffer()
    app.queue_stop_event = threading.Event()
    app.current_job = None
    candidate = VideoCandidate(
        "PikPak Video",
        "https://cdn.example.com/video.mp4?signature=private",
        "https://mypikpak.com/s/share-id",
        source_type="pikpak",
        container="mp4",
        media_id="stable-video-id",
    )

    app._download_worker(
        [(candidate, tmp_path / "video.mp4")],
        concurrency=4,
        keep_cache=True,
        preferences=DownloadPreferences(),
        referer_override="",
        pikpak_source_url="https://mypikpak.com/s/share-id",
        pikpak_access_code="sample-code",
    )

    assert captured["url"] == candidate.url
    assert captured["output_path"] == tmp_path / "video.mp4"
    assert captured["resume_key"] == candidate.media_id
    assert callable(captured["url_refresher"])
    if refreshed_type == "hls":
        assert "refreshed_url" not in captured
        assert app.event_buffer.drain()[-1][1] == {"completed": 0, "failed": 1, "total": 1, "stopped": False}
        return
    assert captured["refreshed_url"] == "https://cdn.example.com/video.mp4?signature=fresh"
    assert captured["refresh_candidate"] is candidate
    assert captured["refresh_source_url"] == candidate.source_url
    assert captured["refresh_access_code"] == "sample-code"
    assert "sample-code" not in repr(candidate)
    assert app.event_buffer.drain()[-1] == (
        "queue_finished",
        {"completed": 1, "failed": 0, "total": 1, "stopped": False},
    )


def test_subtitle_choices_mark_automatic_only_languages() -> None:
    candidate = VideoCandidate(
        title="Video",
        url="https://example.com/video",
        source_url="https://example.com/video",
        subtitles=(
            SubtitleTrack("zh-Hans", automatic=False),
            SubtitleTrack("en", automatic=True),
            SubtitleTrack("ja", automatic=False),
            SubtitleTrack("ja", automatic=True),
        ),
    )

    choices = _subtitle_choice_map([candidate])

    assert choices == {
        "en（自动）": ("en", True),
        "ja": ("ja", False),
        "zh-Hans": ("zh-Hans", False),
    }


def test_history_filter_matches_status_and_searchable_metadata() -> None:
    record = DownloadRecord(
        record_id="task-1",
        title="Lecture 01",
        source_type="hls",
        source_url="https://example.com/watch",
        source_host="example.com",
        output_path="C:/Videos/Lecture 01.mp4",
        status="failed",
    )

    assert _history_filter_status("需重试") == "failed"
    assert _history_filter_status("全部状态") is None
    assert _history_record_matches(record, "example.com", "需重试")
    assert _history_record_matches(record, "lecture", "全部状态")
    assert not _history_record_matches(record, "lecture", "已完成")
    assert not _history_record_matches(record, "missing", "全部状态")


def test_history_retry_source_uses_query_free_youtube_identity() -> None:
    candidate = VideoCandidate(
        title="Video / YouTube",
        url="https://www.youtube.com/watch?v=VIDEO_ID&token=private",
        source_url="https://www.youtube.com/watch?v=VIDEO_ID&token=private",
        source_type="youtube",
        media_id="VIDEO_ID",
    )
    record = DownloadRecord(
        record_id="retry-1",
        title="Video",
        source_type="youtube",
        source_url=_history_source_url(candidate),
        source_host="youtu.be",
        output_path="C:/Videos/Video.mp4",
        status="failed",
    )
    legacy = DownloadRecord(
        record_id="legacy",
        title="Video",
        source_type="youtube",
        source_url="https://www.youtube.com/watch",
        source_host="youtube.com",
        output_path="C:/Videos/Video.mp4",
        status="failed",
    )

    assert record.source_url == "https://youtu.be/VIDEO_ID"
    assert "token" not in record.source_url
    assert _history_retry_source_available(record)
    assert not _history_retry_source_available(legacy)


def test_history_retry_candidate_prefers_media_key_and_rejects_ambiguous_fallback() -> None:
    expected = VideoCandidate("Episode 01", "https://cdn.example.com/one.m3u8", "https://example.com/watch", source_type="hls")
    other = VideoCandidate("Episode 02", "https://cdn.example.com/two.m3u8", "https://example.com/watch", source_type="hls")
    record = DownloadRecord(
        record_id="retry-1",
        title="Episode 01",
        source_type="hls",
        source_url="https://example.com/watch",
        source_host="example.com",
        output_path="C:/Videos/Episode 01.mp4",
        status="failed",
        media_key=_candidate_media_key(expected),
    )

    assert _history_retry_candidate_index(record, [other, expected]) == 1
    assert _history_retry_candidate_index(record, [other, VideoCandidate("Episode 03", "https://cdn.example.com/three.m3u8", "https://example.com/watch", source_type="hls")]) is None


def test_retry_history_restores_output_and_starts_analysis(tmp_path) -> None:
    output = tmp_path / "episode.mp4"
    record = DownloadRecord(
        record_id="retry-1",
        title="Episode",
        source_type="hls",
        source_url="https://example.com/watch/episode",
        source_host="example.com",
        output_path=str(output),
        status="failed",
    )
    values: dict[str, str] = {}
    analyzed: list[bool] = []
    app = object.__new__(UniversalVideoDownloaderApp)
    app._selected_history = lambda: record
    app.is_analyzing = False
    app.is_downloading = False
    app.url_var = SimpleNamespace(set=lambda value: values.__setitem__("url", value))
    app.output_dir_var = SimpleNamespace(set=lambda value: values.__setitem__("dir", value))
    app.file_name_var = SimpleNamespace(set=lambda value: values.__setitem__("name", value))
    app.main_notebook = SimpleNamespace(select=lambda _tab: None)
    app.download_tab = object()
    app.url_entry = SimpleNamespace(focus_set=lambda: None)
    app._show_notice = lambda *_args: None
    app._log = lambda *_args: None
    app._start_analyze = lambda: analyzed.append(True)

    app._retry_history()

    assert app.pending_history_retry is record
    assert values == {"url": record.source_url, "dir": str(tmp_path), "name": "episode.mp4"}
    assert analyzed == [True]


def test_continue_history_after_analysis_reuses_record_id_and_exact_output(tmp_path) -> None:
    candidate = VideoCandidate("Episode", "https://cdn.example.com/video.m3u8", "https://example.com/watch", source_type="hls")
    output = tmp_path / "episode.mp4"
    record = DownloadRecord(
        record_id="retry-1",
        title="Episode",
        source_type="hls",
        source_url="https://example.com/watch",
        source_host="example.com",
        output_path=str(output),
        status="failed",
        media_key=_candidate_media_key(candidate),
    )
    values: dict[str, str] = {}
    started: list[str] = []
    selected: list[str] = []
    app = object.__new__(UniversalVideoDownloaderApp)
    app.pending_history_retry = record
    app.candidates = [candidate]
    app.candidate_tree = SimpleNamespace(
        selection_set=lambda iid: selected.append(iid),
        focus=lambda _iid: None,
        see=lambda _iid: None,
    )
    app._sync_selection = lambda: None
    app.output_dir_var = SimpleNamespace(set=lambda value: values.__setitem__("dir", value))
    app.file_name_var = SimpleNamespace(set=lambda value: values.__setitem__("name", value))
    app._show_notice = lambda *_args: None
    app._start_download = lambda *, retry_id: started.append(retry_id)

    app._continue_history_after_analysis()

    assert selected == ["0"]
    assert values == {"dir": str(tmp_path), "name": "episode.mp4"}
    assert started == ["retry-1"]


@pytest.mark.parametrize("candidate_count", [1, 2])
def test_continue_history_does_not_start_when_media_cannot_be_matched(tmp_path, candidate_count) -> None:
    record = DownloadRecord(
        record_id="retry-1",
        title="Missing",
        source_type="hls",
        source_url="https://example.com/watch",
        source_host="example.com",
        output_path=str(tmp_path / "missing.mp4"),
        status="failed",
        media_key="a" * 64,
    )
    notices: list[tuple[str, str, str]] = []
    app = object.__new__(UniversalVideoDownloaderApp)
    app.pending_history_retry = record
    app.candidates = [
        VideoCandidate("First", "https://cdn.example.com/first.m3u8", record.source_url, source_type="hls"),
        VideoCandidate("Second", "https://cdn.example.com/second.m3u8", record.source_url, source_type="hls"),
    ][:candidate_count]
    app.status_var = SimpleNamespace(set=lambda _value: None)
    app._log = lambda *_args: None
    app._show_notice = lambda *args: notices.append(args)
    app._start_download = lambda: (_ for _ in ()).throw(AssertionError("unmatched history must not start"))

    app._continue_history_after_analysis()

    assert app.pending_history_retry is None
    assert notices == [("warning", "未找到原任务媒体", "解析结果与历史记录不一致，请粘贴最新原链接并手动选择对应视频。")]


def test_history_output_settings_keep_baidupan_directory(tmp_path) -> None:
    record = DownloadRecord(
        record_id="retry-1",
        title="Share",
        source_type="baidupan",
        source_url="https://pan.baidu.com/s/share",
        source_host="pan.baidu.com",
        output_path=str(tmp_path),
        status="failed",
    )

    assert _history_output_settings(record) == (tmp_path, "由分享目录决定")


def test_open_history_output_uses_existing_parent_without_creating_missing_folder(tmp_path, monkeypatch):
    output = tmp_path / "removed-folder" / "video.mp4"
    record = DownloadRecord(
        record_id="missing-output",
        title="Video",
        source_type="direct",
        source_url="https://example.com/video",
        source_host="example.com",
        output_path=str(output),
        status="failed",
    )
    opened: list[Path] = []
    details: list[str] = []
    app = SimpleNamespace(
        _selected_history=lambda: record,
        history_detail_var=SimpleNamespace(set=details.append),
    )
    monkeypatch.setattr(m3u8_desktop_app, "_open_folder", opened.append)

    UniversalVideoDownloaderApp._open_history_output(app)

    assert opened == [tmp_path]
    assert not output.parent.exists()
    assert details == []


def test_log_is_bounded_redacted_and_does_not_force_reader_to_tail(desktop_ui):
    app = desktop_ui
    app.log_text.configure(state=tk.NORMAL)
    app.log_text.delete("1.0", tk.END)
    app.log_text.configure(state=tk.DISABLED)
    for index in range(MAX_LOG_LINES):
        app._log(f"line {index}")
    app.update_idletasks()
    app.log_text.yview_moveto(0.2)
    app._log("Authorization: Bearer secret-value")
    app.update_idletasks()

    line_count = int(app.log_text.index("end-1c").split(".")[0]) - 1
    assert line_count <= MAX_LOG_LINES
    assert "secret-value" not in app.log_text.get("1.0", tk.END)
    assert app.log_text.yview()[0] < 0.8


def test_partial_export_failure_does_not_fail_active_queue():
    job = object()
    logs: list[tuple[str, str]] = []
    notices: list[tuple[str, str, str]] = []
    app = SimpleNamespace(
        partial_export_job=job,
        current_job=job,
        is_downloading=True,
        partial_button=SimpleNamespace(configure=lambda **_values: None),
        _sync_partial_button=lambda: None,
        _log=lambda message, level="info": logs.append((message, level)),
        _show_notice=lambda kind, title, text: notices.append((kind, title, text)),
    )

    UniversalVideoDownloaderApp._handle_event(
        app,
        "partial_export_failed",
        {"job": job, "error": HlsError("尚无完整下载的分片")},
    )

    assert app.partial_export_job is None
    assert app.current_job is job
    assert logs[-1][1] == "warning"
    assert notices[-1][0] == "warning"


def test_media_identity_preserves_query_selectors_but_ignores_signatures():
    one = VideoCandidate("One", "https://cdn.example.com/video.mp4?id=1&token=first", "https://example.com/watch", source_type="direct")
    refreshed = replace(one, url="https://cdn.example.com/video.mp4?token=second&id=1")
    two = replace(one, title="Two", url="https://cdn.example.com/video.mp4?id=2&token=third")
    assert _candidate_media_key(one) == _candidate_media_key(refreshed)
    assert _candidate_media_key(one) != _candidate_media_key(two)
    assert _deduplicate_candidates([one, refreshed, two]) == ([one, two], 1)


def test_history_retry_rejects_conflicting_identity_even_with_same_title():
    original = VideoCandidate("Episode", "https://cdn.example.com/v.mp4?id=1", "https://example.com/watch", source_type="direct")
    other = replace(original, url="https://cdn.example.com/v.mp4?id=2")
    record = DownloadRecord("r", "Episode", "direct", original.source_url, "example.com", "video.mp4", "failed", media_key=_candidate_media_key(original))
    assert _history_retry_candidate_index(record, [other]) is None


@pytest.mark.parametrize("cdn_tier", ["hot", "warm"])
def test_history_retry_uses_legacy_manifest_not_title_for_rotating_hls(tmp_path, cdn_tier):
    page = "https://www.javrate.com/movie/detail/00000000-0000-0000-0000-000000000001.html"
    stream_id = "00000000-0000-0000-0000-000000000002"
    old_url = f"https://cloud-{cdn_tier}-4.avking.xyz/20261119/{stream_id}/1080p/video.m3u8?vid=old"
    new_url = f"https://cloud-{cdn_tier}-6.avking.xyz/20261120/{stream_id}/1080p/video.m3u8?vid=new"
    old_key = m3u8_core.hashlib.sha256(f"hls|url|{m3u8_core.media_identity_url(old_url)}".encode()).hexdigest()
    output = tmp_path / "movie.ts"
    media = m3u8_core.parse_playlist(old_url, "#EXTM3U\n#EXTINF:1,\none.ts\n").media
    job = m3u8_core.DownloadJob(media, output, resume_key=old_key)
    job._prepare()
    record = DownloadRecord("r", "video", "hls", page, "www.javrate.com", str(output), "failed", media_key=old_key)
    current = VideoCandidate("video", new_url, page)
    lower = replace(current, url=current.url.replace("1080p", "720p"))
    (job.segment_dir / "unknown-export.ts").write_bytes(b"not a verified fragment")
    assert _history_retry_candidate_index(record, [lower, current]) is None
    job._segment_path(media.segments[0]).write_bytes(b"valid")
    assert _history_retry_candidate_index(record, [lower, current]) == 1
    assert _history_retry_candidate_index(record, [lower]) is None
    assert _candidate_media_key(current) == _candidate_media_key(replace(current, url=old_url))
    assert _candidate_media_key(current) != _candidate_media_key(lower)
    unrelated_host = replace(current, url=current.url.replace("avking.xyz", "avking.xyz.example.test"))
    unknown_selector = replace(current, url=current.url + "&id=another")
    assert _history_retry_candidate_index(record, [unrelated_host, unknown_selector]) is None


def test_hls_public_vtt_is_selected_by_default(desktop_ui):
    app = desktop_ui
    page = "https://example.com/watch"
    app.url_var.set(page)
    app._analysis_url = page
    track = SubtitleTrack("zh-hant", formats=("vtt",), url="https://example.com/subtitle.vtt")
    app._on_analysis_done([VideoCandidate("Media", "https://example.com/video.m3u8", page, subtitles=(track,))])
    assert app._download_preferences().subtitle_languages == ("all",)
    assert app.subtitle_format_var.get() == "vtt"
    assert app.embed_subtitle_check.instate(["disabled"])


@pytest.mark.parametrize(("result", "expected"), [
    ("stopped", "deferred"),
    ("error", "deferred"),
    ("completed", "completed"),
    ("pending", "subtitle_pending"),
    ("stop_all", "stopped"),
    ("startup_error", "failed"),
])
def test_attempt_deferral_respects_terminal_result_and_queue_stop(result, expected):
    app = SimpleNamespace(queue_stop_event=threading.Event(), event_buffer=CoalescingEventBuffer())
    candidate = VideoCandidate("Clip", "https://example.test/a.mp4", "https://example.test/")

    def create(_candidate, _path, receive):
        if result == "startup_error":
            raise OSError("cannot initialize")

        def run():
            (event, payload), = app.event_buffer.drain()
            assert event == "job_ready"
            payload["defer_request"].set()
            if result == "error":
                raise OSError("transfer interrupted")
            if result == "stop_all":
                app.queue_stop_event.set()
                receive("stopped", {})
            elif result == "pending":
                receive("completed", {"pending_subtitles": ("en",)})
            else:
                receive(result, {})

        return SimpleNamespace(run=run)

    state, detail = UniversalVideoDownloaderApp._run_download_attempt(
        app, SimpleNamespace(create=create), candidate, Path("a.mp4")
    )
    assert state == expected
    assert app.current_job is None
    if result == "startup_error":
        assert isinstance(detail["error"], OSError)


def test_stale_job_ready_cannot_replace_active_job():
    latest = object()
    states = []
    app = SimpleNamespace(current_job=latest, queue_stop_event=threading.Event(), _set_downloading_state=states.append)
    UniversalVideoDownloaderApp._handle_event(app, "job_ready", {"job": object()})
    assert app.current_job is latest
    assert states == []
    UniversalVideoDownloaderApp._handle_event(app, "job_ready", {"job": latest})
    assert states == [True]
    app.queue_stop_event.set()
    UniversalVideoDownloaderApp._handle_event(app, "job_ready", {"job": latest})
    assert states == [True]


def test_pause_control_enabled_for_native_active_job():
    states = {}
    def button(name):
        return SimpleNamespace(configure=lambda **values: states.setdefault(name, {}).update(values))
    app = SimpleNamespace(
        candidates=[], current_candidate=VideoCandidate("Video", "https://example.com/v.mp4", "https://example.com", source_type="direct"),
        start_button=button("start"), analyze_button=button("analyze"), pause_button=button("pause"),
        stop_button=button("stop"), partial_button=button("partial"), _sync_history_actions=lambda: None,
        _sync_input_controls=lambda: None,
        partial_export_job=None,
        _sync_partial_button=lambda: None,
    )
    UniversalVideoDownloaderApp._set_downloading_state(app, True)
    assert states["pause"]["state"] == "normal"
    app.current_candidate = replace(app.current_candidate, source_type="youtube")
    UniversalVideoDownloaderApp._set_downloading_state(app, True)
    assert states["pause"]["state"] == "disabled"


def test_stop_during_job_preparation_prevents_run(monkeypatch, tmp_path):
    stopped = []
    app = object.__new__(UniversalVideoDownloaderApp)
    app.queue_stop_event = threading.Event()
    app.event_buffer = CoalescingEventBuffer()
    app.current_job = None

    class Job:
        def __init__(self, *_args, **_kwargs):
            app.queue_stop_event.set()

        def run(self):
            pytest.fail("a cancelled prepared job must not run")

        def stop(self):
            stopped.append(True)

    monkeypatch.setattr(m3u8_desktop_app, "YouTubeDownloadJob", Job)
    candidate = VideoCandidate("Video", "https://example.com/v", "https://example.com/v", source_type="ytdlp")
    app._download_worker([(candidate, tmp_path / "v.mp4")], 4, True, DownloadPreferences(), "")
    assert stopped == [True]
    assert app.event_buffer.drain()[-1][1]["stopped"] is True


def test_completed_history_uses_actual_output_and_clears_failure(tmp_path):
    output = tmp_path / "video.webm"
    output.write_bytes(b"complete")
    record = DownloadRecord("r", "Video", "ytdlp", "https://example.com/v", "example.com", str(tmp_path / "video.mp4"), "failed", bytes_done=900, error_code="network", error_message="old failure")
    saved = []
    app = SimpleNamespace(
        current_record_id="r", current_progress_value=0, current_bytes_done=900,
        last_history_write=0, history_records=[record],
        history_store=SimpleNamespace(upsert=lambda row: saved.append(row) or [row]), _refresh_history=lambda: None,
    )
    UniversalVideoDownloaderApp._history_update(app, status="completed", progress=100, output_path=output, force=True)
    assert saved[0].output_path == str(output)
    assert saved[0].bytes_done == len(b"complete")
    assert saved[0].error_code == saved[0].error_message == ""


def test_segment_batch_repaints_each_block_once():
    app = object.__new__(UniversalVideoDownloaderApp)
    app.theme = SimpleNamespace(color=lambda value: value)
    app.segment_total = 64000
    app.segment_block_count = MAX_SEGMENT_BLOCKS
    app.segment_status = {}
    app._dirty_segment_blocks = set()
    app.segment_items = {i: i + 1 for i in range(MAX_SEGMENT_BLOCKS)}
    painted = []
    app.segment_canvas = SimpleNamespace(itemconfigure=lambda item, **_kwargs: painted.append(item))
    for index in range(app.segment_total):
        app._update_segment(index, "done")
    app._flush_segment_updates()
    assert len(painted) == MAX_SEGMENT_BLOCKS
    assert len(set(painted)) == MAX_SEGMENT_BLOCKS
    assert all(app._block_status(i) == "done" for i in range(MAX_SEGMENT_BLOCKS))
    app._flush_segment_updates()
    assert len(painted) == MAX_SEGMENT_BLOCKS


def test_segment_dirty_block_matches_nondivisible_boundaries():
    app = object.__new__(UniversalVideoDownloaderApp)
    app.segment_total = 161
    app.segment_block_count = 160
    app.segment_status = {}
    app._dirty_segment_blocks = set()
    app._update_segment(1, "done")
    assert app._dirty_segment_blocks == {1}
    assert app._block_status(1) == "done"


def test_history_refresh_updates_rows_in_place(desktop_ui):
    app = desktop_ui
    app.update()
    app.geometry("1040x720+-4000+20")
    app.deiconify()
    try:
        template = DownloadRecord("a", "A", "direct", "", "", "sample.mp4", "downloading")
        app.history_records = [replace(template, record_id=str(i)) for i in range(50)]
        app._show_tasks(reset=True)
        app.update()
        tree = app.history_tree
        tree.selection_set("21")
        app.update()
        tree.scroll("moveto", 0.4)
        app.update()
        scroll = tree.yview()
        before = {idx: tree.find_withtag(f"row{idx}") for idx in tree.painted}
        assert 20 in before and 21 in before
        app.history_records[20] = replace(app.history_records[20], progress=20)
        app._refresh_history()
        app.update()
        after = {idx: tree.find_withtag(f"row{idx}") for idx in tree.painted}
        assert [idx for idx in before if before[idx] != after[idx]] == [20]
        assert tree.selection() == ("21",) and tree.yview() == scroll
        app._refresh_history()
        app.update()
        assert {idx: tree.find_withtag(f"row{idx}") for idx in tree.painted} == after
    finally:
        app.withdraw()

def test_v2_brand_assets_cover_windows_icon_sizes() -> None:
    assets = Path(__file__).resolve().parents[1] / "assets"
    assert _png_metadata(assets / "app_brand_v2.png") == (1024, 1024, 0)
    assert _png_metadata(assets / "app_icon_v2_64.png") == (64, 64, 0)
    assert _png_metadata(assets / "app_brand_v2_40.png") == (40, 40, 0)
    assert {(16, 16), (32, 32), (64, 64), (256, 256)} <= _ico_sizes(assets / "app_icon_v2.ico")


def _png_metadata(path: Path) -> tuple[int, int, int]:
    """Return width, height, and top-left alpha for an 8-bit RGBA PNG."""

    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    position = 8
    idat = bytearray()
    width = height = 0
    while position < len(data):
        length = struct.unpack(">I", data[position : position + 4])[0]
        chunk_type = data[position + 4 : position + 8]
        payload = data[position + 8 : position + 8 + length]
        position += length + 12
        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", payload[:10])
            assert bit_depth == 8
            assert color_type == 6
        elif chunk_type == b"IDAT":
            idat.extend(payload)
        elif chunk_type == b"IEND":
            break

    scanline = bytearray(zlib.decompress(bytes(idat))[1 : 1 + width * 4])
    filter_type = zlib.decompress(bytes(idat))[0]
    for index, value in enumerate(scanline):
        left = scanline[index - 4] if index >= 4 else 0
        if filter_type == 1:
            scanline[index] = (value + left) & 0xFF
        elif filter_type == 2:
            scanline[index] = value
        elif filter_type == 3:
            scanline[index] = (value + left // 2) & 0xFF
        elif filter_type == 4:
            scanline[index] = (value + left) & 0xFF
        else:
            assert filter_type == 0
    return width, height, scanline[3]


def _ico_sizes(path: Path) -> set[tuple[int, int]]:
    data = path.read_bytes()
    reserved, image_type, count = struct.unpack("<HHH", data[:6])
    assert (reserved, image_type) == (0, 1)
    sizes: set[tuple[int, int]] = set()
    for index in range(count):
        width, height = struct.unpack("BB", data[6 + index * 16 : 8 + index * 16])
        sizes.add((width or 256, height or 256))
    return sizes


def test_candidate_filter_drops_hidden_selection_and_restores_rows(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app, 125)
    app._select_all_candidates()
    app.candidate_query_var.set("EPISODE 012")
    app._apply_candidate_filter()
    assert len(app._selected_candidates()) == 1
    assert app.candidate_tree.get_children() == ("12",)
    app.candidate_query_var.set("no match at all")
    app._apply_candidate_filter()
    assert not app._selected_candidates()
    assert app.start_button.instate(["disabled"])
    assert app.select_all_button.instate(["disabled"])
    app.candidate_query_var.set("")
    app._apply_candidate_filter()
    assert len(app.candidate_tree.get_children()) == 125
    assert not app._selected_candidates()


def test_natural_sort_controls_actual_download_order(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    app._on_analysis_done([replace(item, title=title) for item, title in
                           zip(app.candidates, ("Episode 10", "Episode 2", "Episode 1"))])
    app.candidate_sort_var.set("标题升序")
    app._apply_candidate_filter()
    app._select_all_candidates()
    assert [item.title for item in app._selected_candidates()] == ["Episode 1", "Episode 2", "Episode 10"]
    workers = []
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: workers.append(kw)))
    app._start_download()
    assert [item[0].title for item in workers[0]["args"][0]] == ["Episode 1", "Episode 2", "Episode 10"]


def test_candidate_search_matches_quality_format_and_recommendation(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    items = [replace(item, title=f"Clip {i}", resolution=quality, container="mp4",
                     playlist_count=0, extractor="Demo")
             for i, (item, quality) in enumerate(zip(app.candidates, ("480p", "1080p", "720p")))]
    app._on_analysis_done(items)
    app.candidate_query_var.set("MP4 Demo")
    app._apply_candidate_filter()
    app._select_best_candidate()
    assert app._selected_candidate().resolution == "1080p"
    app.candidate_query_var.set("720p mp4")
    app._apply_candidate_filter()
    assert len(app.candidate_tree.get_children()) == 1
    assert not app._selected_candidates()
    app._select_best_candidate()
    assert app._selected_candidate().resolution == "720p"


def test_filter_is_flushed_before_download_and_busy_filter_is_frozen(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    app._select_all_candidates()
    workers = []
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: workers.append(kw)))
    app.candidate_query_var.set("001")
    app._start_download()
    assert len(workers[0]["args"][0]) == 1
    assert workers[0]["args"][0][0][0].title == "Episode 001"
    app.candidate_query_var.set("002")
    app._apply_candidate_filter()
    assert app.candidate_tree.get_children() == ("1",)
    assert app.candidate_search.instate(["disabled"])


def test_clear_source_removes_detached_rows_and_retry_context(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    app.candidate_query_var.set("002")
    app._apply_candidate_filter()
    assert app.candidate_tree.exists("0")
    app.url_var.set("https://example.com/new")
    assert not app.candidate_tree.exists("0")
    assert not app._queue_entries
    assert app.retry_queue_button.instate(["disabled"])


def test_whole_queue_saved_before_worker_start_and_restart_recovers_it(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app, 125)
    app._select_all_candidates()
    captured = []
    def start():
        captured.extend(app.history_store.load())
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: SimpleNamespace(start=start))
    app._start_download()
    assert len(captured) == 125 and {r.status for r in captured} == {"queued"}
    assert [r.record_id for r in captured] == [entry[2] for entry in app._queue_entries]
    restored = app._load_history()
    assert len(restored) == 125 and {r.status for r in restored} == {"interrupted"}
    assert {r.output_path for r in captured} == {r.output_path for r in restored}


def test_history_write_failure_prevents_download(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    monkeypatch.setattr(app.history_store, "upsert_many", lambda _records: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: pytest.fail("must not start without queue journal"))
    app._start_download()
    assert not app.is_downloading and not app._queue_entries


def test_retry_unfinished_preserves_ids_paths_and_excludes_completed(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    app._select_all_candidates()
    workers = []
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: workers.append(kw)))
    app._start_download()
    original = list(app._queue_entries)
    for index in (1, 2):
        candidate, path, record_id = original[index - 1]
        app._handle_event("queue_item_started", {"candidate": candidate, "output": str(path), "index": index, "total": 3})
        assert app.current_record_id == record_id
        app._handle_event("queue_item_completed" if index == 1 else "queue_item_failed",
                          {"output": str(path), "error": HlsError("network timeout")})
    app._handle_event("queue_finished", {"completed": 1, "failed": 1, "total": 3, "stopped": True})
    records = {r.record_id: r for r in app.history_store.load()}
    assert [records[item[2]].status for item in original] == ["completed", "failed", "stopped"]
    assert not app.retry_queue_button.instate(["disabled"])
    changed_directory = Path(app.output_dir_var.get()) / "changed"
    app.output_dir_var.set(str(changed_directory))
    app.file_name_var.set("renamed.mp4")
    app._retry_unfinished_queue()
    assert app._queue_entries == original[1:]
    assert not changed_directory.exists()
    assert workers[1]["args"][0] == [(candidate, path) for candidate, path, _id in original[1:]]


def test_queue_retry_requires_reentry_of_cleared_share_code(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    app.access_code_var.set("demo-code")
    app._persist_queue([(app.candidates[0], Path(app.output_dir_var.get()) / "demo.mp4")])
    app.access_code_var.set("")
    monkeypatch.setattr(app, "_start_download", lambda **kw: pytest.fail("must ask for code first"))
    app._retry_unfinished_queue()
    assert app.advanced_visible
    assert "提取码" in app.notice_title.cget("text")
    assert b"demo-code" not in app.history_store.path.read_bytes()


@pytest.mark.parametrize("status,expected", [("queued", True), ("failed", True), ("stopped", True),
                                           ("downloading", True), ("preparing", True), ("paused", True), ("completed", False)])
def test_unfinished_history_filter(status, expected):
    record = DownloadRecord("r", "Demo", "direct", "https://example.com", "example.com", "demo.mp4", status)
    assert _history_record_matches(record, "", "未完成") is expected


def test_progress_interpolation_is_bounded_and_terminal_cancels_timer(desktop_ui, monkeypatch):
    app = desktop_ui
    # Force a real download poll to fall due while this test is using a fake animation clock.
    app.after_cancel(app._events_timer)
    app._events_timer = app.after(0, app._poll_download_events)
    callbacks = {}
    monkeypatch.setattr(app, "after", lambda _ms, callback: callbacks.setdefault("pending", callback) and "timer")
    monkeypatch.setattr(app, "after_cancel", lambda _id: callbacks.pop("pending", None))
    app._set_progress_value(80)
    values = [float(app.progress["value"])]
    for _ in range(30):
        callback = callbacks.pop("pending", None)
        if callback is None:
            break
        callback()
        values.append(float(app.progress["value"]))
    assert values == sorted(values) and values[0] > 0 and values[-1] == 80
    assert not app._motion_after_id
    app._set_progress_value(90)
    assert app._motion_after_id
    app._set_progress_value(100, animate=False)
    assert not app._motion_after_id and not callbacks
    assert float(app.progress["value"]) == 100


def test_reduced_motion_and_pause_disable_motion(desktop_ui):
    app = desktop_ui
    app._set_progress_busy(True)
    assert str(app.progress["mode"]) == "indeterminate"
    app.reduce_motion_var.set(True)
    app._on_motion_preference_changed()
    assert str(app.progress["mode"]) == "determinate"
    app._set_progress_value(45)
    assert float(app.progress["value"]) == 45 and not app._motion_after_id
    app.reduce_motion_var.set(False)
    app._handle_event("paused", {})
    app._update_progress({"done": 50, "total": 100, "bytes_done": 50})
    assert float(app.progress["value"]) == 50 and not app._motion_after_id
    app._stop_download()
    app._set_progress_busy(True)
    assert str(app.progress["mode"]) == "determinate"


def test_unknown_size_progress_never_claims_completion(desktop_ui):
    app = desktop_ui
    app._update_progress({"done": 1024, "total": 0, "bytes_done": 1024})
    assert app.current_progress_value == 0
    assert "100%" not in app.progress_detail_var.get()
    assert "大小未知" in app.progress_detail_var.get()
    assert str(app.progress["mode"]) == "indeterminate"
    app._handle_event("queue_finished", {"completed": 0, "failed": 1, "total": 1})
    assert str(app.progress["mode"]) == "determinate" and not app._motion_after_id


def test_unfinished_retry_skips_file_appearing_after_failure(desktop_ui, tmp_path):
    app = desktop_ui
    _render_demo_candidates(app)
    output = tmp_path / "already-saved.mp4"
    app._persist_queue([(app.candidates[0], output)])
    output.write_bytes(b"synthetic complete output")
    app._sync_queue_retry()
    assert not app._unfinished_queue_entries()
    assert app.retry_queue_button.instate(["disabled"])


def test_new_analysis_after_stop_starts_busy_motion(desktop_ui, monkeypatch):
    app = desktop_ui
    _render_demo_candidates(app)
    app.queue_stop_event.set()
    app._progress_paused = True
    monkeypatch.setattr(m3u8_desktop_app.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    app._start_analyze()
    assert not app.queue_stop_event.is_set() and not app._progress_paused
    assert str(app.progress["mode"]) == "indeterminate"
    app._handle_event("analysis_error", {"error": HlsError("network timeout")})
    assert str(app.progress["mode"]) == "determinate" and not app._motion_after_id


def _finish_recovery(app):
    app.download_thread.join(timeout=5)
    assert not app.download_thread.is_alive()
    app._drain_events()
    assert not app.is_downloading


@pytest.mark.parametrize("action", ["selected", "filtered"])
def test_restart_recovery_from_history_respects_order_settings_and_scope(desktop_ui, tmp_path, monkeypatch, action):
    app = desktop_ui
    app._apply_preferences(replace(app.settings, simultaneous=1))
    _render_demo_candidates(app, 4)
    candidates = app.candidates.copy()
    prefs = DownloadPreferences("720p", ("en",), True, "vtt")
    app._persist_queue([(c, tmp_path / f"{i}.mp4") for i, c in enumerate(candidates)], prefs, 3, False)
    initial = app.history_store.load()
    app.history_store.save_changes([
        replace(initial[0], status="failed", updated_at=4),
        replace(initial[1], status="failed", updated_at=10),
        replace(initial[3], status="completed"),
    ])
    app.history_store = m3u8_desktop_app.TaskStore(tmp_path / "history.json")
    app.history_records = app._load_history()
    app._queue_entries = []
    app.url_var.set("https://example.test/unrelated")
    app.access_code_var.set("irrelevant")
    app.referer_var.set("https://example.test/other")
    calls = []

    def attempt(factory, candidate, output):
        assert factory.preferences == prefs and not factory.keep_cache and factory.concurrency == 3
        assert not factory.referer_override and not factory.share_access_code
        calls.append((candidate, output))
        output.write_bytes(b"done")
        return "completed", {"output": str(output)}

    monkeypatch.setattr(app, "_run_download_attempt", attempt)
    with patch.object(m3u8_desktop_app, "discover_candidates", return_value=list(reversed(candidates))) as discover:
        if action == "filtered":
            app.history_filter_var.set("需重试")
        app._refresh_history()
        if action == "selected":
            app.history_tree.selection_set(*(initial[i].record_id for i in (0, 1, 3)))
            app._sync_history_actions()
            assert app.history_retry_button.cget("text") == "继续所选"
            app.history_retry_button.invoke()
        else:
            assert app.history_all_button.cget("text") == "继续筛选结果 (2)"
            app.history_all_button.invoke()
        _finish_recovery(app)
        discover.assert_called_once_with(candidates[0].source_url, access_code="")
    assert calls == [(candidates[i], tmp_path / f"{i}.mp4") for i in (0, 1)]
    records = {r.record_id: r for r in app._load_history()}
    assert [records[r.record_id].status for r in initial] == ["completed", "completed", "interrupted", "completed"]
    assert app.access_code_var.get() == "irrelevant"
    assert len(records) == 4
    app.referer_var.set("")


def test_subtitle_only_repair_survives_restart_and_missing_track(desktop_ui, tmp_path, monkeypatch):
    app = desktop_ui
    output = tmp_path / "lecture.ts"
    output.write_bytes(b"existing movie")
    candidate = VideoCandidate("Lecture", "https://example.test/movie.m3u8", "https://example.test/source")
    app._persist_queue([(candidate, output)], DownloadPreferences(subtitle_languages=("en",)))
    app._handle_event("queue_item_started", {"candidate": candidate, "output": str(output)})
    # Simulate losing the process before the subtitle request returns any terminal event.
    app._handle_event("subtitles_started", {"output": str(output), "pending_subtitles": ("en",)})
    app.history_store = m3u8_desktop_app.TaskStore(tmp_path / "history.json")
    app.current_record_id = ""
    app._queue_entries = []
    monkeypatch.setattr(app, "_run_download_attempt", lambda *_: pytest.fail("must never transfer video"))
    app.history_filter_var.set("待补字幕")
    for retry in range(2):
        app.history_records = app._load_history()
        row, = app.history_records
        assert row.status == "subtitle_pending" and row.pending_subtitles == ("en",)
        assert row.progress == 100 and row.bytes_done == len(b"existing movie")
        app._refresh_history()
        app.history_tree.selection_set(row.record_id)
        app._sync_history_actions()
        assert app.history_retry_button.cget("text") == "补下载字幕"
        if retry:
            output.with_suffix(".en.vtt").write_bytes(b"WEBVTT\n\nCaption\n")
        with patch.object(m3u8_desktop_app, "discover_candidates", return_value=[candidate]):
            app.history_retry_button.invoke()
            _finish_recovery(app)
    finished, = app.history_store.load()
    assert finished.status == "completed" and not finished.pending_subtitles
    assert output.read_bytes() == b"existing movie"


def test_bulk_recovery_reports_unusable_source_and_skips_existing_file(desktop_ui, tmp_path):
    app = desktop_ui
    _render_demo_candidates(app, 2)
    app._persist_queue([(c, tmp_path / f"{i}.mp4") for i, c in enumerate(app.candidates)])
    output = tmp_path / "0.mp4"
    output.write_bytes(b"existing")
    app.history_records = app._load_history()
    app._refresh_history()
    with patch.object(m3u8_desktop_app, "discover_candidates", return_value=[]) as discover:
        app.history_all_button.invoke()
        _finish_recovery(app)
        assert discover.call_count == 1
    records = {r.status: r for r in app.history_store.load()}
    assert records["failed"].error_code == "no_match"
    assert records["skipped"].error_code == "skipped"
    assert output.read_bytes() == b"existing" and "跳过 1" in app.progress_detail_var.get()
    assert app.history_all_button.cget("text") == "继续全部未完成 (1)"


def test_positive_subsecond_eta_does_not_claim_zero_seconds():
    assert m3u8_desktop_app._format_eta(0.1) == "不到 1 秒"


def test_quick_retry_never_redownloads_a_missing_subtitle_target(desktop_ui, tmp_path):
    app = desktop_ui
    _render_demo_candidates(app)
    app._persist_queue([(app.candidates[0], tmp_path / "moved.ts")])
    app.history_records = [replace(app.history_records[0], status="subtitle_pending", pending_subtitles=("en",))]
    assert not app._unfinished_queue_entries()


def test_invalid_archived_output_does_not_block_other_target(tmp_path):
    candidate = VideoCandidate("Clip", "https://example.test/item.mp4", "https://example.test/", source_type="direct")
    old = tmp_path / "old.mp4"
    record = DownloadRecord("1", "Clip", "direct", candidate.source_url, "example.test", str(old),
                            "completed", bytes_done=8, media_key=_candidate_media_key(candidate))
    queue = [(candidate, tmp_path / "new.mp4")]
    for content in (b"", b"short", b"complete"):
        old.write_bytes(content)
        assert _duplicate_queue_indices(queue, [record]) == ({0} if len(content) == 8 else set())
        assert _duplicate_queue_indices([(candidate, old)], [record]) == {0}
    assert not _duplicate_queue_indices(queue, [replace(record, output_path=str(tmp_path))])


def test_failed_enqueue_does_not_reuse_history_id(desktop_ui):
    app = desktop_ui
    _render_demo_candidates(app)
    with patch.object(app.history_store, "upsert_many", side_effect=OSError("disk full")) as save:
        app._start_download(retry_id="original")
        app.file_name_var.set("another.mp4")
        app._start_download()
    first, second = save.call_args_list
    assert first.args[0][0].record_id == "original"
    assert second.args[0][0].record_id != "original"
