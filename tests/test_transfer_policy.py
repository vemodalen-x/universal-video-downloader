from __future__ import annotations

import io
import stat
import threading
import time
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import m3u8_core as core
import transfer_policy
from transfer_policy import plan_queue


URL = "https://cdn.example.test/media"


def _response(payload, content_range=None):
    response = requests.Response()
    response.status_code = 206 if content_range else 200
    response.headers["Content-Length"] = str(len(payload))
    if content_range:
        response.headers["Content-Range"] = content_range
    response.raw = io.BytesIO(payload)
    return response


def _observe_budget(monkeypatch, job, get):
    """Freeze time so each wait is the cumulative reservation, even across workers. @codex-comment"""
    waits = []
    monkeypatch.setattr(core, "_http_session", lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(core, "time", SimpleNamespace(perf_counter=lambda: 0, strftime=time.strftime, time=time.time))
    monkeypatch.setattr(job.stop_event, "wait", waits.append)
    return waits


def test_timer_rounding_does_not_accumulate_or_credit_idle_time(monkeypatch):
    clock = 0.0
    tick = 1 / 64
    stop = threading.Event()
    resume = threading.Event()
    resume.set()
    limiter = core._ByteRateLimiter(16384, stop, resume, workers=32)

    def wait(delay):
        nonlocal clock
        clock += max(tick, delay)

    monkeypatch.setattr(core, "time", SimpleNamespace(perf_counter=lambda: clock))
    monkeypatch.setattr(stop, "wait", wait)
    for _ in range(2):
        start = clock
        assert b"".join(limiter.stream(_response(bytes(512)), 512)) == bytes(512)
        assert 512 / 16384 <= clock - start < 512 / 16384 + tick
        clock += 10


def test_direct_limit_charges_only_new_bytes_across_ranges(tmp_path, monkeypatch):
    output = tmp_path / "clip.mp4"
    job = core.DirectDownloadJob(URL, output, retries=0, bandwidth_limit=1024)
    job.cache_dir.mkdir(parents=True)
    job._resume_path().write_bytes(b"old")
    replies = iter([_response(b"a" * 256, "bytes 3-258/515"), _response(b"b" * 256, "bytes 259-514/515")])
    waits = _observe_budget(monkeypatch, job, lambda *args, **kwargs: next(replies))
    job.run()
    assert output.read_bytes() == b"old" + b"a" * 256 + b"b" * 256
    assert waits[-1] == pytest.approx(0.5)
    assert len(waits) > 2


def test_concurrent_whole_and_ranged_hls_share_budget_with_subtitles(tmp_path, monkeypatch):
    output = tmp_path / "clip.ts"
    tracks = (core.SubtitleTrack("en", url=URL + ".vtt"),)
    segments = [
        core.Segment(0, URL + "/first", 1, "first.ts"),
        core.Segment(1, URL + "/range", 1, "range.ts", byte_range=core.ByteRange(10, 256)),
    ]
    job = core.DownloadJob(core.MediaPlaylist(URL, segments), output, concurrency=2, retries=1,
                           subtitles=tracks, bandwidth_limit=1024)
    ready = threading.Barrier(2, timeout=3)

    def get(url, headers, **kwargs):
        if url.endswith(".vtt"):
            return _response(b"WEBVTT\n\n")
        ready.wait()
        if url.endswith("/range"):
            assert headers["Range"] == "bytes=10-265"
            return _response(b"b" * 256, "bytes 10-265/300")
        return _response(b"a" * 256)

    waits = _observe_budget(monkeypatch, job, get)
    job.run()
    assert output.read_bytes() == b"a" * 256 + b"b" * 256
    assert output.with_suffix(".en.vtt").read_bytes() == b"WEBVTT\n\n"
    assert max(waits) == pytest.approx(520 / 1024)
    assert len(waits) > 3


@pytest.mark.parametrize("backend", ["direct", "hls"])
@pytest.mark.parametrize("limited", [False, True])
def test_unlimited_or_interrupt_throttled_read(tmp_path, monkeypatch, backend, limited):
    events = []
    output = tmp_path / "clip.ts"
    options = {"callback": lambda event, payload: events.append(event)}
    if limited:
        options["bandwidth_limit"] = 1
    if backend == "direct":
        job = core.DirectDownloadJob(URL, output, retries=0, **options)
    else:
        playlist = core.MediaPlaylist(URL, [core.Segment(0, URL, 1, "part.ts")])
        job = core.DownloadJob(playlist, output, retries=1, **options)
    reply = _response(b"media" * 1024)
    monkeypatch.setattr(core, "_http_session", lambda: SimpleNamespace(get=lambda *a, **kw: reply))
    entered = threading.Event()
    original_wait = job.stop_event.wait

    def wait(delay):
        entered.set()
        return original_wait(delay)

    monkeypatch.setattr(job.stop_event, "wait", wait)
    if not limited:
        job.run()
        assert not entered.is_set()
        assert events[-1] == "completed" and output.read_bytes() == b"media" * 1024
        return

    worker = threading.Thread(target=job.run, daemon=True)
    worker.start()
    try:
        assert entered.wait(3)
        assert 0 < reply.raw.tell() < 1024
    finally:
        job.stop()
        worker.join(3)
    assert not worker.is_alive()
    assert events[-1] == "stopped" and not output.exists()


@pytest.mark.parametrize("rate", [0, 4096])
def test_ytdlp_options_only_limit_on_request(tmp_path, monkeypatch, rate):
    captured = {}

    def youtube_dl(options):
        captured.update(options)
        return nullcontext(SimpleNamespace(download=lambda urls: None))

    monkeypatch.setattr(core, "yt_dlp", SimpleNamespace(YoutubeDL=youtube_dl))
    monkeypatch.setattr(core, "ffmpeg_capability", lambda: core.FFmpegCapability(False))
    core.YouTubeDownloadJob(URL, tmp_path / "clip.mp4", concurrency=5, bandwidth_limit=rate).run()
    assert captured["concurrent_fragment_downloads"] == (1 if rate else 5)
    if rate:
        assert captured["ratelimit"] == rate
    else:
        assert "ratelimit" not in captured


def test_order_is_stable_preserves_duplicates_and_skips_baidu(tmp_path):
    entries = [(core.VideoCandidate(title, URL, URL, duration=seconds), tmp_path / f"{i}.ts")
               for i, (title, seconds) in enumerate([("Z", 0), ("a", 5), ("A", 2), ("B", 2), ("Y", -1)])]
    a, b, c, d, e = entries
    share = (core.VideoCandidate("Share", URL, URL, source_type="baidupan"), tmp_path)
    queue = [a, share, b, c, d, e, a]
    assert plan_queue(queue) == queue and plan_queue(queue) is not queue
    assert plan_queue(queue, order="title") == [b, share, c, d, e, a, a]
    assert plan_queue(queue, order="shortest") == [c, share, d, b, a, e, a]
    assert plan_queue(queue, order="title", archive="host")[1] == share
    assert queue == [a, share, b, c, d, e, a]


@pytest.mark.parametrize(("source", "folder"), [
    ("https://user:pass@Example.test:443/path?q=hidden", "example.test"),
    ("https://CON.example/file", "_con.example"),
    ("https://lpt1/file", "_lpt1"),
    ("https://[::1]/file", "_1"),
    (r"https://bad\folder*name/file", "bad_folder_name"),
    ("https://../other", "cdn.example.test"),
    ("https://[malformed", "cdn.example.test"),
])
def test_host_archive_uses_one_safe_source_component_without_writes(tmp_path, source, folder):
    candidate = core.VideoCandidate("title", URL, source)
    output = tmp_path / "selected" / "custom (1).ts"
    queue = [(candidate, output)]
    assert plan_queue(queue, archive="host") == [(candidate, output.parent / folder / output.name)]
    assert queue == [(candidate, output)] and not output.parent.exists()


def test_date_archive_leaves_duplicate_for_caller(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer_policy, "date", SimpleNamespace(today=lambda: date(2026, 1, 2)))
    candidate = core.VideoCandidate("title", URL, URL)
    target = tmp_path / "2026-01-02" / "sample.ts"
    target.parent.mkdir()
    target.write_bytes(b"original")
    assert plan_queue([(candidate, tmp_path / target.name)], archive="date") == [(candidate, target)]
    assert target.read_bytes() == b"original"


@pytest.mark.parametrize("level", ["root", "folder", "output"])
@pytest.mark.parametrize("junction", [False, True])
def test_archive_rejects_symlinks_and_reparse_points(tmp_path, monkeypatch, level, junction):
    root = tmp_path / "selected"
    folder = root / "cdn.example.test"
    link = {"root": root, "folder": folder, "output": folder / "clip.ts"}[level]
    lstat = Path.lstat

    def inspect(path):
        if path == link:
            return SimpleNamespace(st_mode=stat.S_IFDIR if junction else stat.S_IFLNK,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if junction else 0)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", inspect)
    with pytest.raises(ValueError, match="符号链接"):
        plan_queue([(core.VideoCandidate("title", URL, URL), root / "clip.ts")], archive="host")


@pytest.mark.parametrize("name", ["../escape.ts", "NUL.ts", "COM1 .mp4", "unsafe:stream", "bad."])
def test_archive_rejects_unsafe_output_instead_of_renaming(tmp_path, name):
    with pytest.raises(ValueError):
        plan_queue([(core.VideoCandidate("title", URL, URL), tmp_path / name)], archive="date")


def test_integrity_guidance_precedes_generic_errors_and_redacts_details():
    error = core.classify_error(core.HlsError("媒体文件校验失败：HTTP 403 token=sample"))
    assert error == core.UserFacingError(
        "media_integrity", "文件校验失败", "媒体文件校验失败：HTTP 403 token=[已隐藏]",
        "请检查原文件，必要时更换文件名后重新下载。", False,
    )
    for unsafe in (r"C:\fixture\private.mp4", "/tmp/private.mp4", URL + "?token=private", "[Errno 3] private"):
        assert "private" not in str(core.classify_error("媒体文件校验失败：" + unsafe))
