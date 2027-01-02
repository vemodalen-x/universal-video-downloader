from dataclasses import asdict, replace
import threading

import pytest

from batch_intake import Scan, parse_links, saved_batches
from desktop_services import _plan_output_paths
from m3u8_core import DownloadRecord, VideoCandidate


def test_preserves_order_signed_links_and_large_inputs():
    urls = [f"https://media.example/{i}?signature=sample" for i in range(1000)]
    assert parse_links(" \r\n".join(urls + urls) + "\n") == urls


@pytest.mark.parametrize("bad", ["file:///tmp/video", "https://a:b@example.test", "https://[invalid",
                                 "http://test:99999/x", "https://x/ https://y/", "https://a\\b/", "note"])
def test_bad_lines_fail_without_echo(bad):
    with pytest.raises(ValueError) as exc:
        parse_links("https://example.test\n\n" + bad)
    assert "3" in str(exc.value) and bad not in str(exc.value)


def test_parallel_scans_share_budget_and_cancel_pending_and_late_results():
    gate = threading.Event()
    started = threading.Barrier(4)
    called = []

    def discover(url):
        called.append(url)
        started.wait(5)
        gate.wait(5)
        return []

    first = Scan(enumerate(["https://a.example"] * 10), discover)
    try:
        started.wait(5)
        second = Scan([(0, "https://b.example")], lambda _: [])
        assert second.results.empty()
        first.cancel()
    finally:
        gate.set()
    assert second.results.get(timeout=5).error
    assert first.results.empty() and len(called) == 3


def test_failures_and_titles_do_not_echo_sensitive_details():
    def discover(url):
        if "/ok" in url:
            return [VideoCandidate(url, url, url)]
        if "/share" in url:
            return [VideoCandidate("file", url, url, source_type="pikpak")]
        raise RuntimeError("password=private-value")

    scan = Scan(enumerate(f"https://example.test/{key}?token=private-value" for key in ("ok", "share", "error")), discover)
    results = {r.index: r for r in (scan.results.get(timeout=3) for _ in range(3))}
    assert results[0].items[0].title == "example.test"
    assert all(r.error and "private-value" not in r.error and not r.items for r in (results[1], results[2]))


def test_start_failure_reports_every_link_and_frees_scan_slots(monkeypatch):
    # Previous tests' in-flight workers may still be returning their last result.
    class IsolatedScan(Scan):
        _waiting = type(Scan._waiting)()
        _workers = 0

    def fail(_):
        raise RuntimeError("out of threads")

    monkeypatch.setattr(threading.Thread, "start", fail)
    scan = IsolatedScan(enumerate(["https://example.test/1", "https://example.test/2"]), lambda _: [])
    assert all(scan.results.get(timeout=2).error for _ in range(2))
    assert not IsolatedScan._waiting and not IsolatedScan._workers


def test_second_window_uses_spare_scan_slot():
    gate, entered = threading.Event(), threading.Event()

    def slow(_):
        entered.set()
        gate.wait(5)
        return []

    first = Scan([(0, "https://slow.example")], slow)
    try:
        assert entered.wait(2)
        second = Scan([(0, "https://fast.example")], lambda _: [])
        assert second.results.get(timeout=1).host == "fast.example"
    finally:
        gate.set()
        first.results.get(timeout=2)


@pytest.mark.parametrize("reverse", [False, True])
def test_import_reserves_related_names_for_subtitles_and_remuxes(tmp_path, reverse):
    hls = VideoCandidate("Episode", "https://example.test/1", "https://example.test")
    other = replace(hls, url="https://example.test/2", source_type="youtube")
    clips = [hls, other]
    if reverse:
        clips.reverse()
    paths = [p for _, p in _plan_output_paths(clips, tmp_path, None, avoid_existing=False)]
    assert paths[0].stem == "Episode"
    assert len({path.with_suffix(".en.vtt") for path in paths}) == 2


def test_batch_projection_looks_up_whole_group_and_excludes_reserved_and_paused():
    one = DownloadRecord("a", "Alpha", "direct", "https://example.test", "example.test", "a.mp4", "failed",
                         batch_id="a" * 32, batch_name="Course", queued_at=1)
    two = replace(one, record_id="b", title="Beta", manual_hold=True, batch_index=1)
    three = replace(one, record_id="c", batch_index=2)
    old = replace(one, record_id="d", batch_id="b" * 32, batch_name="", queued_at=2, status="completed")
    records = [old, three, two, one, replace(one, batch_id="")]
    assert list(saved_batches(records, set(), "example")) == [old.batch_id, one.batch_id]
    assert saved_batches(records, set())[old.batch_id].name == "Alpha"
    batch, = saved_batches(records, {"c"}, "BETA").values()
    assert batch.rows == (one, two, three)
    assert batch.ready == (one,) and batch.held == 1 and batch.name == "Course"
    assert not DownloadRecord.from_dict(dict(asdict(one), batch_name="https://example.test/?token=x")).batch_name
    assert not DownloadRecord.from_dict({}).batch_name
