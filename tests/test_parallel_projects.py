"""Exercise independent project windows against an isolated journal and local HTTP fixture."""

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from unittest.mock import patch

import pytest

from desktop_services import ProjectClaims
import m3u8_core as core
from m3u8_core import DownloadRecord, VideoCandidate


def wait(app, ready):
    deadline = time.monotonic() + 8
    while not ready() and time.monotonic() < deadline:
        app.update()
        time.sleep(0.02)
    assert ready()


@pytest.fixture
def project(desktop_ui):
    app = desktop_ui
    app.reduce_motion_var.set(True)
    yield app
    if app not in app._projects:
        # Restore the shared, withdrawn test interpreter after a real root-first close.
        app._projects.insert(0, app)
        app._closing = False
        app._events_timer = app.after(100, app._poll_download_events)
    for view in list(reversed(app._projects)):
        if view.is_downloading:
            view._stop_download()
            wait(app, lambda: not view.is_downloading)
        if view is not app:
            view.destroy()


def prepare(view, url, name):
    view.url_var.set(url)
    view._analysis_url = url
    view._on_analysis_done([VideoCandidate(name, url, url, source_type="direct")])
    view.file_name_var.set(name)


def test_claims_protect_provider_directories_and_aliases(tmp_path):
    target = tmp_path / "library" / "video.mp4"
    item = DownloadRecord("r", "Clip", "direct", "", "", str(target), "queued")
    claims = ProjectClaims([item])
    assert claims.conflicts("", target.parent / ".." / "library" / target.name, "direct")
    assert claims.conflicts("", tmp_path, "baidupan")
    assert not claims.conflicts("", target.with_name("another.mp4"), "direct")
    directory = ProjectClaims([replace(item, source_type="baidupan", output_path=str(target.parent))])
    assert directory.conflicts("", target, "direct")
    assert not directory.conflicts("", tmp_path / "library-2" / "video.mp4", "direct")


@pytest.mark.parametrize("kind, first, other", [
    ("hls", "clip.ts", "clip.partial.ts"),
    ("youtube", "clip.mp4", "clip.webm"),
    ("ytdlp", "clip.mp4", "clip.en.vtt"),
    ("direct", "clip.mp4", "clip.mp4/child.mp4"),
])
def test_claims_are_symmetric_for_derived_and_nested_outputs(tmp_path, kind, first, other):
    a = DownloadRecord("a", "First", kind, "", "", str(tmp_path / first), "queued")
    b = replace(a, record_id="b", source_type="direct", output_path=str(tmp_path / other))
    assert ProjectClaims([a]).conflicts("", tmp_path / other, "direct")
    assert ProjectClaims([b]).conflicts("", tmp_path / first, kind)
    assert not ProjectClaims([a]).conflicts("", tmp_path / "clip2.mp4", "direct")


def test_partial_export_preserves_an_existing_sibling_file(tmp_path):
    playlist = core.parse_playlist("https://example.test/index.m3u8", "#EXTM3U\n#EXTINF:1,\n1.ts\n#EXT-X-ENDLIST\n").media
    job = core.DownloadJob(playlist, tmp_path / "clip.ts")
    job._prepare()
    job._segment_path(playlist.segments[0]).write_bytes(b"partial")
    sibling = tmp_path / "clip.partial.ts"
    sibling.write_bytes(b"complete")
    with pytest.raises(core.HlsError, match="同名"):
        job.combine(require_all=False)
    assert sibling.read_bytes() == b"complete"


def test_hls_subtitle_recovery_reserves_the_same_namespace_as_all_languages(tmp_path):
    active = DownloadRecord("a", "First", "hls", "", "", str(tmp_path / "clip.ts"), "downloading",
                            preferences=core.DownloadPreferences(subtitle_languages=("all",)))
    retry = replace(active, record_id="b", output_path=str(tmp_path / "clip.mp4"), status="subtitle_pending",
                    pending_subtitles=("en",))
    for owner, other in ((active, retry), (retry, active)):
        claims = ProjectClaims([owner])
        assert claims.conflicts("", Path(other.output_path), "hls")
        assert claims.conflicts("", tmp_path / "clip.en.vtt", "direct")
        assert not claims.conflicts("", tmp_path / "clip2.en.vtt", "direct")


def test_ytdlp_uses_exact_literal_output_stem(tmp_path):
    job = core.YouTubeDownloadJob("https://example.test/watch", tmp_path / "clip[1].mp4")
    for name in ("clip1.mp4", "clip[1].other.mkv"):
        (tmp_path / name).touch()
    assert job._find_output_file() == job.output_path
    target = tmp_path / "clip[1].webm"
    target.touch()
    assert job._find_output_file() == target


def test_baidu_savedir_is_exclusive_and_wait_is_cancellable(tmp_path, monkeypatch):
    selected, destinations = [], []
    entered, release, waiting = (threading.Event() for _ in range(3))
    monkeypatch.setattr(core, "find_baidupcs_executable", lambda _: tmp_path / "fake")

    def connector(job, _exe, args, **kwargs):
        if args[0] == "config":
            selected.append(Path(args[-1]))
            entered.set()
            release.wait(5)
        if args[0] == "transfer":
            destinations.append((job.output_dir, selected[-1]))
            return 0, core.BAIDUPAN_TRANSFER_CONFIRMED + "下载结束"
        return 0, "uid: 1"

    def observe(event, payload):
        if event == "log" and "等待" in payload["message"]:
            waiting.set()

    monkeypatch.setattr(core.BaiduPanDownloadJob, "_run_connector", connector)
    jobs = [core.BaiduPanDownloadJob("https://pan.baidu.com/s/1SyntheticShareToken", tmp_path / name,
                                     callback=observe) for name in ("a", "b", "cancel")]
    threads = [threading.Thread(target=job.run) for job in jobs]
    threads[0].start()
    try:
        assert entered.wait(2)
        threads[2].start()
        assert waiting.wait(2)
        jobs[2].stop()
        threads[2].join(2)
        assert not threads[2].is_alive()
        waiting.clear()
        threads[1].start()
        assert waiting.wait(2) and selected == [tmp_path / "a"]
    finally:
        release.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(3)
    assert destinations == [(j.output_dir, j.output_dir) for j in jobs[:2]]


def test_directory_collision_is_rejected_before_mkdir(project):
    prepare(project, "https://example.test/a.mp4", "a.mp4")
    project._start_download(delay_seconds=90)
    target = Path(project.history_records[0].output_path)
    other = project._open_project()
    prepare(other, "https://example.test/b.mp4", "b.mp4")
    with patch("m3u8_desktop_app.filedialog.askdirectory", return_value=str(target)) as choose:
        other._choose_output_dir()
    other._start_download(delay_seconds=90)
    assert not target.exists() and not other.is_downloading
    assert choose.call_args.kwargs["parent"] is other


def test_recovery_reservations_do_not_revive_interrupted_rows(project, tmp_path):
    rows = [DownloadRecord(name, name, "direct", "https://example.test/" + name, "",
                           str(tmp_path / name), "downloading") for name in ("first", "second")]
    project.history_store.upsert_many(rows)
    project.history_records[:] = project.history_store.interrupted()
    with patch.object(project, "_recovery_worker"):
        project._start_history_queue(project.history_records.copy())
        project.download_thread.join(2)
    try:
        other = project._open_project()
        prepare(other, "https://example.test/b.mp4", "b.mp4")
        other._start_download(delay_seconds=90)
    finally:
        project.event_buffer.put("queue_finished", {"stopped": True, "total": 2})
        project._drain_events()
    assert {r.record_id: r.status for r in project.history_records if r.record_id in {"first", "second"}} == {
        "first": "interrupted", "second": "interrupted",
    }
    assert other._scheduled_at and not project.is_downloading


def test_export_holds_reservation_after_queue_acknowledges_close(project):
    child = project._open_project()
    prepare(child, "https://example.test/a.mp4", "a.mp4")
    child._start_download(delay_seconds=90)
    job = child.partial_export_job = object()
    with patch("m3u8_desktop_app.messagebox.askyesno", return_value=True):
        child._on_close()
    try:
        assert project.history_store._queue_lock is not None
        prepare(project, "https://example.test/b.mp4", "a.mp4")
        project._start_download(delay_seconds=90)
        assert not project.is_downloading
    finally:
        child.event_buffer.put("partial_export_completed", {"job": job, "output": "a.partial.ts"})
        wait(project, lambda: child not in project._projects)
    assert project.history_store._queue_lock is None


def test_editor_from_search_preserves_analysis_and_shares_theme(project):
    a = project
    a.history_query.set("ordinary text")
    a._submit_search()
    assert a.main_notebook.select() == a.history_tab and len(a._projects) == 1
    a.url_var.set("https://example.test/first")
    a._set_busy_analyzing(True)
    a.history_query.set("https://example.test/new?q=2")
    assert a.empty_action.cget("text") == "用此链接新建下载"
    a.empty_action.invoke()
    b = a._projects[-1]
    assert a.is_analyzing and not b.is_analyzing
    assert a.url_var.get().endswith("/first") and b.url_var.get().endswith("/new?q=2")
    assert b.history_store is a.history_store and b.theme is a.theme
    assert b.browser_inbox is None and b.event_buffer is not a.event_buffer
    b._apply_preferences(replace(b.settings, dark=True))
    assert a.settings.dark and a.theme.dark
    b._on_close()
    a._set_busy_analyzing(False)
    assert a._projects == [a]


def test_idle_project_switcher_and_independent_editors(project):
    a = project
    a.project_button.invoke()
    b = a._projects[-1]
    assert b is not a and "切换项目" in a.project_button.cget("text")
    b.url_var.set("https://example.test/second")
    b._new_project_shortcut()
    c = b._projects[-1]
    assert len(a._projects) == 3 and not c.url_var.get()
    b._on_close()
    c.update()
    assert c.winfo_exists() and a._projects == [a, c]
    c._on_close()
    assert a.project_button.cget("text") == "新建项目窗口"


def test_busy_search_opens_an_isolated_project_and_reserves_scheduled_outputs(project):
    a = project
    prepare(a, "https://example.test/a.mp4", "a.mp4")
    a.referer_var.set("https://example.test/course")
    a.access_code_var.set("synthetic")
    a._start_download(delay_seconds=120)
    assert a.new_button.instate(["!disabled"])
    a.history_query.set("https://example.test/b.mp4")
    a.new_button.invoke()
    a.update()
    b = a._projects[-1]
    assert b is not a and b.main_notebook.select() == b.download_tab
    assert b.url_var.get() == "https://example.test/b.mp4"
    assert not b.referer_var.get() and not b.access_code_var.get()
    assert b.output_dir_var.get() == a.output_dir_var.get()
    assert a._scheduled_at and a.url_var.get() == "https://example.test/a.mp4"
    original, = b.history_records
    assert original.status == "queued" and not b._can_remove_history(original)
    b._show_tasks()
    b.history_tree.selection_set(original.record_id)
    assert b._task_action("icon", original) == ("layers", "blue")
    b._task_action("open")
    assert a.history_tree.selection() == (original.record_id,)
    for url, name in [("https://example.test/b.mp4", "a.mp4"), (a.url_var.get(), "other.mp4")]:
        prepare(b, url, name)
        b._start_download(delay_seconds=60)
        assert not b.is_downloading and len(b.history_records) == 1
        assert "其他项目" in b.notice_title.cget("text")
    b._start_history_queue([replace(original, status="failed")])
    assert not b.is_downloading
    prepare(b, "https://example.test/b.mp4", "b.mp4")
    b._start_download(delay_seconds=60)
    assert a._scheduled_at and b._scheduled_at and len(a.history_records) == 2
    assert "定时等待" in b._project_summary()
    with patch("m3u8_desktop_app.messagebox.askyesno", return_value=True):
        b._on_close()
    a.update()
    assert a._projects == [a] and a._scheduled_at
    assert {r.status for r in a.history_records} == {"queued", "stopped"}
    assert a.history_store._queue_lock is not None
    a._stop_download()
    assert a.history_store._queue_lock is None
    a._start_download(delay_seconds=60)
    assert a._scheduled_at


@pytest.mark.parametrize("close", [None, "root", "child"])
def test_two_live_transfers_and_independent_pause(project, close):
    a = project
    release = {"/a.mp4": threading.Event(), "/b.mp4": threading.Event()}
    half = 512 * 1024

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = self.path[1].encode() * half
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(half * 2))
            self.end_headers()
            self.wfile.write(data)
            release[self.path].wait(20)
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        prepare(a, base + "/a.mp4", "a.mp4")
        a.start_button.invoke()
        wait(a, lambda: a.current_bytes_done == half)
        a.new_button.invoke()
        b = a._projects[-1]
        assert b is not a
        prepare(b, base + "/b.mp4", "b.mp4")
        b.start_button.invoke()
        wait(a, lambda: b.current_bytes_done == half)
        assert a.is_downloading and b.is_downloading and a.current_record_id != b.current_record_id
        assert set(a.history_tree.ids) == set(b.history_tree.ids) == {a.current_record_id, b.current_record_id}
        if close:
            closing, survivor = (b, a) if close == "child" else (a, b)
            with patch("m3u8_desktop_app.messagebox.askyesno", side_effect=[False, True]):
                closing._on_close()
                assert not closing.queue_stop_event.is_set() and not closing._closing
                closing._on_close()
            release["/b.mp4" if close == "child" else "/a.mp4"].set()
            wait(a, lambda: closing not in a._projects)
            assert survivor.is_downloading and not survivor.queue_stop_event.is_set()
            assert survivor.history_store._queue_lock is not None
            release["/a.mp4" if close == "child" else "/b.mp4"].set()
            wait(a, lambda: not survivor.is_downloading)
            rows = survivor.history_store.load()
            assert sorted(r.status for r in rows) == ["completed", "stopped"]
            path = Path(next(r.output_path for r in rows if r.status == "completed"))
            assert path.read_bytes() == path.stem.encode() * (2 * half)
            assert survivor.history_store._queue_lock is None
            return
        a.pause_button.invoke()
        wait(a, lambda: a._progress_paused)
        assert "已暂停 1/1" in a._project_summary() and "50%" in a._project_summary()
        assert not b._progress_paused
        release["/b.mp4"].set()
        wait(a, lambda: not b.is_downloading)
        assert a.is_downloading and a._progress_paused
        assert b.history_tree.rows[a.current_record_id].status == "paused"
        assert a.history_store._queue_lock is not None
        a.pause_button.invoke()
        release["/a.mp4"].set()
        wait(a, lambda: not a.is_downloading)
        rows = a.history_store.load()
        assert len(rows) == 2 and all(r.status == "completed" for r in rows)
        for row in rows:
            path = Path(row.output_path)
            assert path.read_bytes() == path.stem.encode() * (2 * half)
        assert a.history_store._queue_lock is None
    finally:
        for event in release.values():
            event.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
