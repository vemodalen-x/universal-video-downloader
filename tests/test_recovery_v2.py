"""Offline signed-link recovery and file verification regressions."""

import subprocess
import threading
from dataclasses import FrozenInstanceError, replace
from unittest.mock import Mock, call

import pytest
import requests

import media_integrity
from download_queue import RecoveryResolver, SerialQueue, WorkItem, _candidate_media_key
from m3u8_core import DownloadRecord, HlsError, VideoCandidate, classify_error
from media_integrity import MediaIntegrityError, inspect_media, verify_download


@pytest.fixture
def work(tmp_path):
    candidate = VideoCandidate(
        "Clip", "https://cdn.example.test/a.mp4?id=1&token=old-sample",
        "https://page.example.test/watch/1", source_type="direct",
    )
    return WorkItem(candidate, tmp_path / "clip.mp4", access_code="local-only")


def _record(work):
    media = work.candidate
    return DownloadRecord(
        "clip1", media.title, media.source_type, media.source_url, "page.example.test",
        str(work.output), "failed", media_key=_candidate_media_key(media),
    )


def _new_url(candidate):
    return replace(candidate, url=candidate.url.replace("old-sample", "new-sample"))


def _run(items, attempt, discover, *, resolver=None, stop=None, attempts=3):
    events = []
    queue = SerialQueue(stop or threading.Event(), lambda k, v: events.append((k, v)), attempts, 0, discover=discover)
    queue.run(items, attempt, resolver)
    return events


@pytest.mark.parametrize("recovered", [False, True])
@pytest.mark.parametrize("kind", ["direct", "hls"])
def test_refresh_once_in_place_preserving_the_source_and_history_key(work, recovered, kind):
    old = work.candidate
    if kind == "hls":
        old = replace(old, source_type=kind, url=old.url.replace(".mp4", ".m3u8"))
        failure = f"还有 1 个分片未完成：403 Client Error: Forbidden for url: {old.url}"
    else:
        response = requests.Response()
        response.status_code = 403
        failure = requests.HTTPError(f"Forbidden: {old.url}", response=response)
    work = replace(work, candidate=old)
    fresh = _new_url(old)
    other = replace(fresh, url=fresh.url.replace("id=1", "id=2"))
    discover = Mock(return_value=[other, fresh])
    initial = Mock(return_value=[old])
    codes = Mock()
    codes.read.return_value = work.access_code
    resolver = RecoveryResolver(initial, codes, set())
    item = _record(work) if recovered else work
    attempt = Mock(side_effect=[("failed", {"error": failure}), ("completed", {})])
    events = _run([item], attempt, discover, resolver=resolver)
    discover.assert_called_once_with(old.source_url)
    if recovered:
        initial.assert_called_once_with(old.source_url, access_code=work.access_code)
        assert resolver.completed == {item.media_key}
    else:
        initial.assert_not_called()
    first, second = [c.args[0] for c in attempt.call_args_list]
    assert first.candidate == old and second == replace(first, candidate=fresh)
    started, = [v for k, v in events if k == "queue_item_started"]
    assert _candidate_media_key(started["candidate"]) == _candidate_media_key(old)
    retry, = [v for k, v in events if k == "queue_item_retry"]
    assert "链接" in retry["message"] and (retry["attempt"], retry["max_attempts"]) == (2, 3)
    assert events[-1] == ("queue_finished", {"total": 1, "completed": 1, "failed": 0, "stopped": False})
    assert not any(s in repr(events) for s in ("old-sample", "new-sample", work.access_code))


@pytest.mark.parametrize("case", ["duplicate", "unchanged", "fragment", "selector", "source", "type", "unsafe", "empty"])
def test_no_guessing_after_expiry(work, case):
    fresh = _new_url(work.candidate)
    alternatives = {
        "duplicate": [fresh, fresh],
        "unchanged": [work.candidate],
        "fragment": [replace(work.candidate, url=work.candidate.url + "#changed")],
        "selector": [replace(fresh, url=fresh.url.replace("id=1", "id=2"))],
        "source": [replace(fresh, source_url=fresh.source_url + "?episode=2")],
        "type": [replace(fresh, source_type="hls")],
        "unsafe": [replace(fresh, url=fresh.url.replace("https://", "https://user@"))],
        "empty": [],
    }
    attempt = Mock(side_effect=HlsError("临时链接已失效"))
    discover = Mock(return_value=alternatives[case])
    events = _run([work], attempt, discover)
    assert attempt.call_count == discover.call_count == events[-1][1]["failed"] == 1


@pytest.mark.parametrize("message", [
    "HTTP 401 Unauthorized", "HTTP 403: login required", "HTTP 403 需要会员权限",
    "HTTP 403 caused by Cloudflare anti-bot challenge", "HTTP 404 Not Found",
    "HTTP 403 session expired", "HTTP 403 permission denied", "HTTP 403 DRM protected",
    "Segment 403 is incomplete", "HTTP 503", "connection timed out", "HTTP 403 cookie expired",
])
def test_login_ambiguous_and_transient_errors_do_not_refresh(work, message):
    discover = Mock()
    attempt = Mock(side_effect=HlsError(message))
    events = _run([work], attempt, discover)
    discover.assert_not_called()
    assert events[-1][1]["failed"] == 1
    if "HTTP 403" in message or "401" in message:
        assert attempt.call_count == 1


@pytest.mark.parametrize("change", [
    {"url": "https://cdn.example.test/clip.mp4?id=1"},
    {"source_url": "file:///clip"}, {"source_url": "https://page.example.test/REDACTED"},
    {"source_url": "https://user@page.example.test/watch"}, {"source_url": ""},
    {"source_type": "pikpak"}, {"source_type": "youtube"}, {"source_type": "ytdlp"},
])
def test_no_refresh_for_unsigned_denial_or_unsupported_source(work, change):
    discover = Mock()
    attempt = Mock(side_effect=HlsError("HTTP 403 Forbidden"))
    _run([replace(work, candidate=replace(work.candidate, **change))], attempt, discover)
    discover.assert_not_called()
    assert attempt.call_count == 1


def test_no_refresh_for_stale_or_missing_record_identity(work):
    record = _record(work)
    discover = Mock()
    for bad in (replace(record, media_key=""), replace(record, source_url="https://other.example.test/")):
        attempt = Mock(side_effect=HlsError("signed URL expired"))
        _run([replace(work, record=bad)], attempt, discover)
        assert attempt.call_count == 1
    discover.assert_not_called()


def test_recovery_rejects_same_key_from_another_page_before_starting(work):
    source = work.candidate.source_url
    initial = Mock(return_value=[replace(work.candidate, source_url="https://other.example.test/")])
    codes = Mock()
    codes.read.return_value = work.access_code
    attempt, discover = Mock(), Mock()
    events = _run([_record(work)], attempt, discover, resolver=RecoveryResolver(initial, codes, set()))
    initial.assert_called_once_with(source, access_code=work.access_code)
    discover.assert_not_called()
    attempt.assert_not_called()
    assert events[-2][0] == "queue_unresolved" and events[-2][1]["code"] == "no_match"
    assert work.access_code not in repr(events)


def test_refresh_denial_is_not_retried_and_diagnostics_stay_private(work):
    discover = Mock(side_effect=HlsError(f"HTTP 403 login required {work.access_code}"))
    attempt = Mock(return_value=("failed", {"message": "signed URL expired"}))
    events = _run([work], attempt, discover)
    assert discover.call_count == attempt.call_count == events[-1][1]["failed"] == 1
    assert work.access_code not in repr(events)


def test_unconfigured_and_exhausted_queues_do_not_rediscover(work):
    for discover, attempts in ((None, 3), (Mock(), 1)):
        attempt = Mock(side_effect=HlsError("HTTP 403 Forbidden"))
        _run([work], attempt, discover, attempts=attempts)
        assert attempt.call_count == 1
        if discover:
            discover.assert_not_called()


def test_second_expiry_advances_to_next_item(work):
    fresh = _new_url(work.candidate)
    other = replace(work, candidate=replace(fresh, title="Second", url="https://cdn.example.test/b.mp4"))
    discover = Mock(return_value=[fresh])
    attempt = Mock(side_effect=[HlsError("token expired"), HlsError("签名已过期"), ("deferred", {})])
    events = _run([work, other], attempt, discover)
    assert attempt.call_args_list == [call(work), call(replace(work, candidate=fresh)), call(other)]
    assert discover.call_count == 1
    assert events[-1][1] == {"total": 2, "completed": 0, "failed": 1, "deferred": 1, "stopped": False}


@pytest.mark.parametrize("timeouts", [1, 2])
def test_transient_discovery_consumes_existing_budget(work, timeouts):
    discover = Mock(side_effect=[TimeoutError("not-for-events")] * timeouts + [[_new_url(work.candidate)]])
    attempt = Mock(side_effect=[HlsError("HTTP 410 Gone"), ("completed", {})])
    events = _run([work], attempt, discover)
    assert [v["attempt"] for k, v in events if k == "queue_item_retry"] == [2, 3]
    assert "not-for-events" not in repr(events)
    assert discover.call_count == 2 and attempt.call_count == 3 - timeouts
    assert events[-1][1]["completed"] == 2 - timeouts


@pytest.mark.parametrize("phase", ["wait", "discover", "network_wait"])
def test_stop_cancels_refresh_and_remaining_queue(work, phase):
    stop = threading.Event()
    events = []

    def refresh(source):
        if phase == "network_wait":
            raise TimeoutError()
        stop.set()
        return [_new_url(work.candidate)]

    def emit(kind, data):
        events.append((kind, data))
        if kind == "queue_item_retry" and (phase == "wait" or data["attempt"] == 3):
            stop.set()

    discover = Mock(side_effect=refresh)
    attempt = Mock(side_effect=HlsError("signature expired"))
    SerialQueue(stop, emit, 3, 0, discover=discover).run([work, work], attempt)
    assert attempt.call_count == 1 and discover.call_count == int(phase != "wait")
    assert events[-2][0] == "queue_item_stopped"
    assert events[-1][1] == {"total": 2, "completed": 0, "failed": 0, "stopped": True}


def test_caption_repair_never_restarts_video(work):
    work = replace(work, candidate=replace(work.candidate, source_type="hls"))
    work.output.write_bytes(b"saved")
    record = replace(_record(work), status="subtitle_pending", pending_subtitles=("zh",))
    resolver = RecoveryResolver(Mock(return_value=[work.candidate]), Mock(), set())
    discover = Mock()
    attempt = Mock(side_effect=HlsError("HTTP 403 Forbidden"))
    events = _run([record], attempt, discover, resolver=resolver)
    discover.assert_not_called()
    assert events[-2][0] == "queue_item_subtitle_pending" and events[-2][1]["pending_subtitles"] == ("zh",)
    assert work.output.read_bytes() == b"saved"


def test_ordinary_network_retries_keep_the_new_url_and_redact_failures(work):
    fresh = _new_url(work.candidate)
    discover = Mock(return_value=[fresh])
    attempt = Mock(side_effect=[HlsError("HTTP 403"), TimeoutError(f"timeout {fresh.url}"),
                                HlsError(f"HTTP 503 {fresh.url}")])
    events = _run([work], attempt, discover)
    assert [c.args[0].candidate for c in attempt.call_args_list] == [work.candidate, fresh, fresh]
    assert "new-sample" not in repr(events) and "old-sample" not in repr(events)
    assert discover.call_count == 1 and events[-1][1]["failed"] == 1


@pytest.mark.parametrize("content", [
    b"", b"\xef\xbb\xbf \r\n<!DOCTYPE html>", b"<HTML>denied", b"<Error>ExpiredToken</Error>",
    b'{"error":"denied"}', b'{"code": 403}', b"#EXTM3U\n", b"403 Forbidden", b"Access Denied",
    b"HTTP/1.1 500 Internal Server Error", b"502 Bad Gateway",
    b"\x00\x00\x00\x18ftypisom", b"\x00\x00\x00\x01mdat\x00\x00\x00\x00\x00\x00\x00\x40",
    b"\x00\x00\x00\x0cftypisom\x00\x00\x00\x20mdat", b"RIFF\x40\x00\x00\x00AVI ",
    (b"G" + bytes(187)) * 2 + b"G",
])
def test_invalid_downloads_are_reported_not_removed(work, content, monkeypatch):
    probe = Mock()
    monkeypatch.setattr(media_integrity.shutil, "which", probe)
    work.output.write_bytes(content)
    report = inspect_media(work.output, probe=True)
    assert not report.ok and report.size == len(content) and report.message and report.detail
    assert not report.message.isascii() and not report.detail.isascii()
    with pytest.raises(MediaIntegrityError):
        verify_download(work.output)
    probe.assert_not_called()
    assert work.output.read_bytes() == content


@pytest.mark.parametrize("content", [
    b"x", b"a.tsb.ts", b"video", b"\x00\x00\x00\x0cftypisom\x00\x00\x00\x00mdat",
    (b"G" + bytes(187)) * 3,
])
def test_basic_check_is_read_only_and_never_probes(work, content, monkeypatch):
    probe = Mock()
    monkeypatch.setattr(media_integrity.shutil, "which", probe)
    assert not inspect_media(work.output).ok
    assert not inspect_media(work.output.parent).ok
    work.output.write_bytes(content)
    report = verify_download(work.output, expected_size=len(content))
    assert report == inspect_media(work.output) and report.ok and report.size == len(content)
    with pytest.raises(FrozenInstanceError):
        report.size = 0
    for size in (len(content) + 1, len(content) - 1):
        if size > 0:
            mismatch = inspect_media(work.output, expected_size=size)
            assert not mismatch.ok and mismatch.size == len(content)
    probe.assert_not_called()


def test_failed_verification_is_terminal(work):
    work.output.write_bytes(b"not enough")
    attempt = Mock(side_effect=lambda item: verify_download(item.output, expected_size=100))
    discover = Mock()
    events = _run([work], attempt, discover)
    assert attempt.call_count == 1 and events[-1][1]["failed"] == 1
    assert classify_error(events[-2][1]["error"]).code == "media_integrity"
    discover.assert_not_called()


def test_optional_probe_uses_local_protocol_only_and_no_shell(work, monkeypatch):
    path = work.output.with_name("-clip & test.mp4")
    path.write_bytes(b"sample")
    monkeypatch.setattr(media_integrity.shutil, "which", lambda name: "local-ffprobe")
    result = b'{"streams":[{"codec_type":"video","width":1280,"height":720}]}'
    run = Mock(return_value=subprocess.CompletedProcess([], 0, result))
    monkeypatch.setattr(media_integrity.subprocess, "run", run)
    report = inspect_media(path, probe=True)
    assert report.ok and "1280" in report.detail and "720" in report.detail
    args, = run.call_args.args
    options = run.call_args.kwargs
    assert args[0] == "local-ffprobe" and args[args.index("-protocol_whitelist") + 1] == "file"
    assert args[-1] == str(path.absolute()) and options["shell"] is False and 0 < options["timeout"] <= 10


@pytest.mark.parametrize("outcome", [
    subprocess.TimeoutExpired(["private"], 8), OSError("private"),
    subprocess.CompletedProcess([], 1, b"", b"private"),
    subprocess.CompletedProcess([], 0, b"{private"),
    subprocess.CompletedProcess([], 0, None),
    subprocess.CompletedProcess([], 0, b'{"streams": [null, {"codec_type":"subtitle"}]}'),
])
def test_probe_fails_closed_on_bad_results_without_disclosing_diagnostics(work, monkeypatch, outcome):
    work.output.write_bytes(b"sample")
    monkeypatch.setattr(media_integrity.shutil, "which", lambda name: "local-ffprobe")
    monkeypatch.setattr(media_integrity.subprocess, "run", Mock(side_effect=[outcome]))
    report = inspect_media(work.output, probe=True)
    assert not report.ok and "private" not in repr(report)


def test_probe_absent_explicitly_reports_only_basic_checks(work, monkeypatch):
    work.output.write_bytes(b"clip")
    monkeypatch.setattr(media_integrity.shutil, "which", lambda name: None)
    report = inspect_media(work.output, probe=True)
    assert report.ok and "基础" in report.message and "ffprobe" in report.detail


@pytest.mark.parametrize("missing", ["resource_key", "legacy_media_key"])
def test_legacy_cache_cannot_prove_lost_resource_selectors(tmp_path, missing):
    import json
    from m3u8_core import DownloadJob, parse_playlist

    url = "https://example.test/watch.m3u8?sig="
    old = parse_playlist(url + "expired", "#EXTM3U\n#EXTINF:2,\na.ts?part=1\n#EXTINF:2,\nb.ts\n").media
    new = parse_playlist(url + "new", "#EXTM3U\n#EXTINF:2,\na.ts\n#EXTINF:2,\nb.ts\n").media
    output = tmp_path / "lesson.ts"
    previous = DownloadJob(old, output, resume_key="same")
    previous._prepare()
    first = previous._segment_path(old.segments[0])
    first.write_bytes(b"old")
    manifest = json.loads(previous.manifest_path.read_bytes())
    if missing == "resource_key":
        for row in manifest["segments"]:
            row.pop("resource_key")
    else:
        manifest.pop("legacy_media_key")
        new = old
    previous.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    retry = DownloadJob(new, output, resume_key="same")
    with pytest.raises(HlsError, match="续传缓存"):
        retry._prepare()
    assert not output.exists() and first.read_bytes() == b"old"
    assert json.loads(previous.manifest_path.read_bytes()) == manifest


@pytest.mark.parametrize("old,new", [
    ("part=1&part=2", "part=2&part=1"), ("a=1&b=2", "b=2&a=1"), ("id=%FE", "id=%FF"),
    ("a", "a="), ("a=hello+world", "a=hello%20world"), ("x-amz-version-id=a", "x-amz-version-id=b"),
])
def test_refresh_preserves_raw_selectors(work, old, new):
    url = "https://cdn.example.test/clip.mp4?"
    original = replace(work.candidate, url=url + old + "&sig=old")
    changed = replace(original, url=url + "sig=new&" + new)
    assert _candidate_media_key(original) != _candidate_media_key(changed)
    assert _candidate_media_key(original) == _candidate_media_key(replace(original, url=url + "sig=new&" + old))
    attempt = Mock(return_value=("failed", {"error": "HTTP 403 Forbidden"}))
    events = _run([replace(work, candidate=original)], attempt, Mock(return_value=[changed]))
    assert attempt.call_count == 1 and events[-1][1]["failed"] == 1


def test_history_cannot_claim_pre_upgrade_sorted_direct_identity(work):
    import hashlib

    url = "https://cdn.example.test/a.mp4?part=1&part=2"
    old = hashlib.sha256(f"direct|url|{url}".encode()).hexdigest()
    row = replace(_record(work), media_key=old)
    fresh = replace(work.candidate, url=url + "&sig=fresh")
    codes = Mock()
    codes.read.return_value = ""
    resolver = RecoveryResolver(Mock(return_value=[fresh]), codes, set())
    attempt = Mock(return_value=("completed", {}))
    events = _run([row], attempt, Mock(), resolver=resolver)
    assert events[-2][0] == "queue_unresolved" and events[-2][1]["code"] == "no_match"
    attempt.assert_not_called()


@pytest.mark.parametrize("origin", ["unknown", "metadata", "mismatch", "visible"])
def test_managed_direct_cache_requires_bound_identity(work, monkeypatch, origin):
    import json
    import m3u8_core as core

    request = Mock()
    monkeypatch.setattr(core, "_http_session", request)
    job = core.DirectDownloadJob(work.candidate.url, work.output, resume_key="selected", retries=0)
    job.cache_dir.mkdir(parents=True)
    cache = work.output.with_suffix(".mp4.part") if origin == "visible" else job._resume_path()
    cache.write_bytes(b"old")
    if origin in {"metadata", "mismatch"}:
        info = {"size": 6, "etag_hash": ""}
        if origin == "mismatch":
            info["resource_key"] = "a" * 64
        job._metadata_path().write_text(json.dumps(info), encoding="utf-8")
    job.run()
    request.assert_not_called()
    assert cache.read_bytes() == b"old" and not work.output.exists()


@pytest.mark.parametrize("change", [True, False])
def test_direct_restart_binds_selectors_not_signatures(work, monkeypatch, change):
    from io import BytesIO
    import m3u8_core as core

    session = Mock()
    monkeypatch.setattr(core, "_http_session", lambda: session)
    replies = []
    for offset, data in [(0, b"first"), (5, b"last")]:
        response = requests.Response()
        response.status_code = 206
        response.headers["Content-Range"] = f"bytes {offset}-{offset + len(data) - 1}/9"
        response.raw = BytesIO(data)
        replies.append(response)
    session.get.side_effect = replies
    old = core.DirectDownloadJob(work.candidate.url, work.output, resume_key="stable", retries=0)
    old.callback = lambda event, info: old.stop() if event == "progress" and info["bytes_done"] == 5 else None
    old.run()
    assert old._resume_path().read_bytes() == b"first"
    assert "old-sample" not in old._metadata_path().read_text(encoding="utf-8")
    fresh = _new_url(work.candidate).url
    if change:
        fresh = fresh.replace("id=1", "id=2")
    core.DirectDownloadJob(fresh, work.output, resume_key="stable", retries=0).run()
    if change:
        assert session.get.call_count == 1 and not work.output.exists()
        assert old._resume_path().read_bytes() == b"first"
    else:
        assert session.get.call_args.kwargs["headers"]["Range"].startswith("bytes=5-")
        assert work.output.read_bytes() == b"firstlast"


@pytest.mark.parametrize("kind", ["direct", "hls"])
@pytest.mark.parametrize("legacy", ["x-amz-version-id", "x-goog-generation", "missing"])
def test_bare_resource_does_not_match_legacy_versioned_media(work, kind, legacy):
    import hashlib
    from download_queue import _history_retry_candidate_index

    url = "https://cdn.example.test/file" + (".mp4" if kind == "direct" else ".m3u8")
    fresh = replace(work.candidate, url=url, source_type=kind)
    # The old algorithm stripped all cloud fields, so its digest is indistinguishable from a bare URL.
    key = "" if legacy == "missing" else hashlib.sha256(f"{kind}|url|{url}".encode()).hexdigest()
    row = replace(_record(work), media_key=key, source_type=kind)
    codes = Mock()
    codes.read.return_value = ""
    attempt = Mock(return_value=("completed", {}))
    resolver = RecoveryResolver(Mock(return_value=[fresh]), codes, set())
    events = _run([row], attempt, Mock(), resolver=resolver)
    assert events[-2][0] == "queue_unresolved" and events[-2][1]["code"] == "no_match"
    attempt.assert_not_called()
    assert _history_retry_candidate_index(row, [fresh]) is None
    assert _history_retry_candidate_index(replace(row, media_key=_candidate_media_key(fresh)), [fresh]) == 0
    if legacy != "missing":
        versioned = replace(fresh, url=f"{url}?{legacy}=42")
        assert _candidate_media_key(fresh) != _candidate_media_key(versioned)
