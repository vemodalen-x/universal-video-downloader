"""Offline fixtures only: fake HTTP, synthetic images, no browser state or user media."""

from __future__ import annotations

import io
import os
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from tkinter import ttk
from unittest.mock import MagicMock, Mock

import pytest

import media_preview as preview
from m3u8_core import FFmpegCapability, MediaFormat, SubtitleTrack, VideoCandidate


def _clip(**kwargs):
    base = VideoCandidate(
        "Episode 012", "https://cdn.example.org/video.mp4", "https://page.example.org/watch",
        source_type="direct", resolution="1920x1080", extractor="Demo", duration=3661,
    )
    return replace(base, **kwargs)


def test_search_uses_original_indices_and_alternative_formats():
    items = [
        _clip(title="4K 字幕", source_type="hls", container="m3u8", resolution="1280×720"),
        _clip(),
        _clip(title="Episode 014", source_type="ytdlp", resolution="4K", container="webm",
              formats=(MediaFormat("v", ext="mp4", height=720, has_video=True),),
              subtitles=(SubtitleTrack("zh-Hans"), SubtitleTrack("en", automatic=True))),
        _clip(title="Episode 015", resolution="3840X2160"),
    ]
    for query, expected in (
        ("  ", [0, 1, 2, 3]), ("Episode 012", [1]), ("mp4 Demo", [1, 2, 3]),
        ("4k", [2, 3]), ("2160p 直链", [3]), ("720p", [0, 2]), ("720p mp4", [2]),
        ("1080P DIRECT page.example.org", [1]), ("字幕", [2]), ("无字幕", [0, 1, 3]),
        ("m3u8 hls", [0]), ("source:yt-dlp host:cdn.example.org subtitle:zh-hans", [2]),
        ("format:WEBM quality:4K 自动字幕", [2]), ("caption 720p", [2]), ("1080p 字幕", []),
    ):
        assert preview.filter_candidates(iter(items), query) == expected, query


def test_untrusted_metadata_is_not_searchable_or_presented():
    item = _clip(
        title="Episode token=hiddenvalue", playlist_title="https://test.invalid/hiddenvalue",
        url="https://hiddenvalue:pwd@cdn.example.org/token/hiddenvalue/movie.mp4?key=hiddenvalue",
        source_url="https://page.example.org/watch?key=hiddenvalue#hiddenvalue",
        extractor="Cookie: hiddenvalue", referer="https://hiddenvalue.test",
        container="mp4?token=hiddenvalue", resolution="720p?token=hiddenvalue",
        formats=(MediaFormat("hiddenvalue", ext="hiddenvalue", vcodec="hiddenvalue"),),
        subtitles=(SubtitleTrack("en?token=hiddenvalue", name="hiddenvalue", url="https://hiddenvalue.test"),),
    )
    assert preview.filter_candidates([item], "host:page.example.org cdn.example.org 字幕") == [0]
    for term in ("hiddenvalue", "token", "pwd", "movie", "watch", "https"):
        assert preview.filter_candidates([item], term) == []
    assert "hiddenvalue" not in repr(preview._details(item))
    assert preview._direct_url(item) == ""
    assert preview.filter_candidates([_clip(url="https://[bad", source_url="file:///hiddenvalue")], "hiddenvalue") == []


@pytest.mark.parametrize("url", [
    "file:///tmp/movie.mp4", "pipe:0", "ftp://cdn.example.org/video.mp4", "https://localhost/clip.mp4",
    "https://user:pw@cdn.example.org/video.mp4", "https://cdn.example.org:8443/video.mp4",
    "https://cdn.example.org/main.m3u8", "https://cdn.example.org/master.mpd",
    "https://cdn.example.org/dir/../video.mp4", "https://cdn.example.org/%2e%2e/video.mp4",
    "https://cdn.example.org/video.mp4?signature=hidden", "https://cdn.example.org/token/hidden/video.mp4",
    "http://[::1]/movie.mp4", "https://cdn.example.org\\@other.example.org/movie.mp4",
])
def test_reject_unsafe_remote_inputs(monkeypatch, url):
    resolver = Mock()
    monkeypatch.setattr(preview, "_public_address", resolver)
    assert not preview._direct_url(_clip(url=url))
    with pytest.raises(ValueError):
        preview._fetch(url, threading.Event())
    resolver.assert_not_called()


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.1.1", "169.254.169.254", "224.0.0.1", "100.64.0.1", "168.63.129.16"])
def test_no_connection_to_private_or_mixed_dns_answers(monkeypatch, ip):
    connect = Mock()
    monkeypatch.setattr(preview.http.client, "HTTPConnection", connect)
    monkeypatch.setattr(preview.socket, "getaddrinfo", lambda *_: [
        (None, None, None, None, ("93.184.216.34", 0)), (None, None, None, None, (ip, 0)),
    ])
    with pytest.raises(ValueError):
        preview._fetch(f"http://{ip}/clip.mp4", threading.Event())
    with pytest.raises(ValueError):
        preview._fetch("http://cdn.example.org/clip.mp4", threading.Event())
    connect.assert_not_called()


@pytest.mark.parametrize("status", [200, 206, 302, 307, 404])
def test_pinned_https_no_redirects_or_credentials(monkeypatch, status):
    resolver = Mock(return_value=[(None, None, None, None, ("93.184.216.34", 0))])
    monkeypatch.setattr(preview.socket, "getaddrinfo", resolver)
    connection = Mock()
    connect = Mock(return_value=connection)
    monkeypatch.setattr(preview.http.client, "HTTPConnection", connect)
    tls = Mock()
    monkeypatch.setattr(preview.ssl, "SSLContext", Mock(return_value=tls))
    response = io.BytesIO(b"video" * 10)
    response.status = status
    response.getheader = lambda key, default=None: "http://127.0.0.1/private" if key == "Location" else default
    connection.getresponse.return_value = response
    monkeypatch.setattr(preview, "_MAX_BYTES", 16)
    if status in (200, 206):
        assert preview._fetch(_clip().url, threading.Event()) == (b"video" * 10)[:16]
    else:
        with pytest.raises(ValueError):
            preview._fetch(_clip().url, threading.Event())
    resolver.assert_called_once()
    connect.assert_called_once()
    assert connect.call_args.args == ("93.184.216.34", 443)
    assert 0 < connect.call_args.kwargs["timeout"] <= preview._FETCH_SECONDS
    assert tls.wrap_socket.call_args.kwargs["server_hostname"] == "cdn.example.org"
    connection.request.assert_called_once_with("GET", "/video.mp4", headers={
        "Host": "cdn.example.org", "Connection": "close", "Range": "bytes=0-15",
    })
    assert response.closed
    connection.close.assert_called_once()


def test_expired_dns_answer_cannot_start_request(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(preview.http.client, "HTTPConnection", connect)
    monkeypatch.setattr(preview, "_public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr(preview, "time", Mock(monotonic=Mock(side_effect=[0, preview._FETCH_SECONDS + 1])))
    with pytest.raises(TimeoutError):
        preview._fetch(_clip().url, threading.Event())
    connect.assert_not_called()


def test_local_paths_are_not_executed_and_playlists_are_not_probed(tmp_path, monkeypatch):
    run = Mock()
    monkeypatch.setattr(preview.subprocess, "Popen", run)
    if os.name == "nt":
        assert not preview._local_video(tmp_path / "CON.mp4")
    for path in (tmp_path / "clip.cmd", tmp_path / "clip.mp4.ps1", tmp_path / "script:stream.mp4",
                 Path("relative.mp4"), Path("//server/share/media.mp4")):
        with pytest.raises(ValueError):
            preview._read_local(path)
    for data in (b"#EXTM3U\nhttp://localhost/file", b"ffconcat version 1.0\nfile secret", b"MZ", b""):
        path = tmp_path / "renamed.mp4"
        path.write_bytes(data)
        with pytest.raises(ValueError):
            preview._decode("ffmpeg", preview._read_local(path))
    run.assert_not_called()


def test_decoder_bounds_output_and_uses_only_pipes(monkeypatch):
    run = MagicMock()
    process = run.return_value.__enter__.return_value
    process.returncode = 0
    process.communicate.return_value = b"not a frame", None
    monkeypatch.setattr(preview.subprocess, "Popen", run)
    data = b"\0\0\0\x10ftypisom\0\0\0\0"
    with pytest.raises(ValueError):
        preview._decode("ffmpeg", data)
    command = run.call_args.args[0]
    options = run.call_args.kwargs
    assert command[command.index("-protocol_whitelist") + 1] == "pipe"
    assert command[command.index("-i") + 1] == "pipe:0"
    assert command[command.index("-f") + 1] == "mov"
    assert command[command.index("-frames:v") + 1] == "1"
    assert command[-1] == "pipe:1"
    process.communicate.assert_called_once_with(data, timeout=preview._DECODE_SECONDS)
    assert options["stdin"] == subprocess.PIPE and 0 < preview._DECODE_SECONDS <= 10
    assert not options.get("shell") and set(options["env"]) <= {"SYSTEMROOT", "WINDIR"}


def test_decoder_watchdog_interrupts_blocked_input(monkeypatch):
    killed = threading.Event()
    run = MagicMock()
    process = run.return_value.__enter__.return_value
    process.kill.side_effect = killed.set
    process.returncode = -1

    def blocked(_data, timeout):
        assert killed.wait(1)
        return b"", None

    process.communicate.side_effect = blocked
    monkeypatch.setattr(preview.subprocess, "Popen", run)
    monkeypatch.setattr(preview, "_DECODE_SECONDS", 0.02)
    with pytest.raises(ValueError):
        preview._decode("ffmpeg", b"\x1a\x45\xdf\xa3")
    process.kill.assert_called_once()
    run.return_value.__exit__.assert_called_once()


def _wait(window):
    deadline = time.monotonic() + 5
    while window.poll_id and time.monotonic() < deadline:
        window.update()
        time.sleep(0.01)
    assert window.poll_id is None


def _visible_text(widget):
    text = []
    if "text" in widget.keys():
        text.append(str(widget.cget("text")))
    if isinstance(widget, ttk.Treeview):
        text.extend(str(widget.item(child, "values")) for child in widget.get_children())
    for child in widget.winfo_children():
        text.extend(_visible_text(child))
    return text


def test_preview_metadata_redacted_and_offline_by_default(desktop_ui, monkeypatch):
    fetch = Mock()
    monkeypatch.setattr(preview, "_fetch", fetch)
    item = _clip(
        title="hiddenvalue", playlist_title="hiddenvalue", playlist_index=2, playlist_count=5,
        source_url="https://user:hiddenvalue@page.example.org/watch?token=hiddenvalue",
        formats=(MediaFormat("hiddenvalue", ext="webm", height=720, has_video=True),
                 MediaFormat("hiddenvalue", ext="m4a", has_audio=True)),
        subtitles=(SubtitleTrack("zh-Hans"), SubtitleTrack("en", automatic=True, url="https://hiddenvalue.test")),
    )
    dialog = preview.show_preview(desktop_ui, item)
    try:
        dialog.update_idletasks()
        text = " ".join(_visible_text(dialog))
        for expected in ("视频直链", "cdn.example.org", "1080p", "MP4", "1:01:01", "第 2 项", "共 5 项",
                         "视频", "音频", "WEBM", "720p", "zh-Hans", "en (自动)"):
            assert expected in text
        assert "hiddenvalue" not in text and "https:" not in text and "token" not in text
        assert dialog.winfo_reqwidth() < 700 and dialog.winfo_reqheight() < 680
        assert dialog.grab_current() is None and dialog.poll_id is None
        fetch.assert_not_called()
    finally:
        dialog.destroy()


def test_explicit_remote_failure_retry_and_close(desktop_ui, monkeypatch, tmp_path):
    binary = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    monkeypatch.setattr(preview, "ffmpeg_capability", lambda: FFmpegCapability(True, str(binary)))
    fetch = Mock(side_effect=[TimeoutError("token=hiddenvalue"), b"video"])
    monkeypatch.setattr(preview, "_fetch", fetch)
    monkeypatch.setattr(preview, "_decode", lambda *_: b"P6\n1 1\n255\n\xff\x00\x00")
    dialog = preview.show_preview(desktop_ui, _clip())
    try:
        fetch.assert_not_called()
        dialog.load.invoke()
        _wait(dialog)
        assert "hiddenvalue" not in str(_visible_text(dialog))
        assert dialog.load.cget("text") == "重试"
        dialog.load.invoke()
        _wait(dialog)
        assert dialog.frame_image.get(0, 0) == (255, 0, 0)
        assert fetch.call_count == 2
    finally:
        dialog.destroy()
    assert dialog.cancelled.is_set()


def test_close_during_fetch_discards_late_bytes(desktop_ui, monkeypatch, tmp_path):
    started = threading.Event()
    finished = threading.Event()

    def fetch(_url, cancelled):
        started.set()
        cancelled.wait(3)
        return b"late"

    binary = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    monkeypatch.setattr(preview, "ffmpeg_capability", lambda: FFmpegCapability(True, str(binary)))
    monkeypatch.setattr(preview, "_fetch", fetch)
    decode = Mock()
    monkeypatch.setattr(preview, "_decode", decode)
    monkeypatch.setattr(preview, "_WORKERS", Mock(release=finished.set))
    dialog = preview.show_preview(desktop_ui, _clip())
    try:
        dialog.load.invoke()
        assert started.wait(2) and dialog.poll_id
    finally:
        dialog.destroy()
    assert finished.wait(2)
    assert dialog.cancelled.is_set() and dialog.poll_id is None and dialog.results.empty()
    desktop_ui.update()
    decode.assert_not_called()


def test_missing_decoder_no_network_or_script_launch(desktop_ui, monkeypatch, tmp_path):
    fetch = Mock()
    monkeypatch.setattr(preview, "_fetch", fetch)
    monkeypatch.setattr(preview, "ffmpeg_capability", lambda: FFmpegCapability(False))
    dialog = preview.show_preview(desktop_ui, _clip())
    try:
        dialog.load.invoke()
        _wait(dialog)
        assert "FFmpeg" in dialog.status.cget("text")
        fetch.assert_not_called()
    finally:
        dialog.destroy()
    for dialog in (preview.show_local_preview(desktop_ui, tmp_path / "hiddenvalue.bat"),
                   preview.show_preview(desktop_ui, _clip(source_type="hls"))):
        assert not dialog.source and not hasattr(dialog, "load")
        assert "hiddenvalue" not in repr(_visible_text(dialog))
        dialog.destroy()


def test_real_ffmpeg_synthetic_local_video(desktop_ui, tmp_path):
    import shutil
    from media_integrity import inspect_media

    executable = preview.ffmpeg_capability().path
    if not executable:
        pytest.skip("Optional FFmpeg not installed")
    video = subprocess.run(
        [executable, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=64x36",
         "-frames:v", "2", "-c:v", "mpeg4", "-movflags", "empty_moov+frag_keyframe", "-f", "mp4", "pipe:1"],
        stdout=subprocess.PIPE, timeout=8, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ},
    ).stdout
    path = tmp_path / "hiddenvalue.mp4"
    path.write_bytes(video)
    if shutil.which("ffprobe"):
        report = inspect_media(path, expected_size=len(video), probe=True)
        assert report.ok and "64 × 36" in report.detail
    dialog = preview.show_local_preview(desktop_ui, path)
    try:
        _wait(dialog)
        assert "hiddenvalue" not in repr(_visible_text(dialog))
        red, green, blue = dialog.frame_image.get(preview._WIDTH // 2, preview._HEIGHT // 2)
        assert red > 230 and green < 20 and blue < 20
    finally:
        dialog.destroy()
