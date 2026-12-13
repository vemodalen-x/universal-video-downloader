import threading
from dataclasses import replace
from unittest.mock import Mock

import pytest

from download_queue import (
    RecoveryIssue, RecoveryResolver, SerialQueue, _candidate_media_key, recovery_plan,
)
from m3u8_core import DownloadRecord, HlsError, VideoCandidate


def fixture_record(tmp_path, name, source="https://example.test/series"):
    candidate = VideoCandidate(name, f"https://example.test/{name}.mp4", source, source_type="direct")
    return candidate, DownloadRecord(
        name, name, "direct", source, "example.test", str(tmp_path / f"{name}.mp4"),
        "failed", media_key=_candidate_media_key(candidate),
    )


def test_resume_retries_first_item_before_next_one_and_reuses_discovery(tmp_path):
    a, first = fixture_record(tmp_path, "a")
    b, second = fixture_record(tmp_path, "b")
    discover = Mock(return_value=[b, a])
    codes = Mock()
    codes.read.return_value = "test-code"
    resolver = RecoveryResolver(discover, codes, set())
    runs = []
    events = []

    def attempt(item):
        assert item.access_code == "test-code" and "test-code" not in repr(item)
        runs.append(item.record.record_id)
        if item.record == first:
            return "failed", {"error": HlsError("network timeout")}
        return "completed", {"output": str(item.output)}

    queue = SerialQueue(threading.Event(), lambda kind, data: events.append((kind, data)), 3, 0)
    queue.run([first, second], attempt, resolver)
    assert runs == ["a", "a", "a", "b"]
    discover.assert_called_once_with(first.source_url, access_code="test-code")
    assert events[-1] == ("queue_finished", {"total": 2, "completed": 1, "failed": 1, "stopped": False})


def test_bad_code_is_scoped_to_one_share_and_later_source_still_runs(tmp_path):
    _, bad = fixture_record(tmp_path, "a")
    good_media, good = fixture_record(tmp_path, "b", "https://new.example.test/video")
    codes = Mock()
    codes.read.side_effect = ["stale-code", ""]
    discover = Mock(side_effect=[HlsError("百度网盘提取码错误"), [good_media]])
    events = []
    queue = SerialQueue(threading.Event(), lambda kind, data: events.append((kind, data)), 3, 0)
    attempt = Mock(return_value=("completed", {}))
    queue.run([bad, replace(bad, record_id="a2"), good], attempt, RecoveryResolver(discover, codes, set()))
    codes.forget.assert_called_once_with(bad.source_url, only_if="stale-code")
    assert discover.call_count == 2
    assert attempt.call_count == 1 and attempt.call_args.args[0].record == good
    assert [e["record_id"] for k, e in events if k == "queue_unresolved"] == ["a", "a2"]
    assert "stale-code" not in repr(events)


def test_skips_existing_before_network_and_rejects_ambiguous_source(tmp_path):
    media, row = fixture_record(tmp_path, "sample")
    discover = Mock(return_value=[media, media])
    resolver = RecoveryResolver(discover, Mock(), set())
    output = tmp_path / "sample.mp4"
    output.write_bytes(b"complete")
    for size, code in ((0, "skipped"), (100, "conflict")):
        with pytest.raises(RecoveryIssue) as caught:
            resolver.resolve(replace(row, bytes_done=size))
        assert caught.value.code == code
    assert output.read_bytes() == b"complete"
    discover.assert_not_called()
    for key in ("", row.media_key, "e" * 64):
        with pytest.raises(RecoveryIssue) as caught:
            resolver.resolve(replace(row, output_path=str(tmp_path / "other.mp4"), media_key=key))
        assert caught.value.code == "no_match"


def test_stop_during_resolution_preserves_unstarted_items(tmp_path):
    media, row = fixture_record(tmp_path, "sample")
    stop = threading.Event()
    emit = Mock()

    def discover(*args, **kwargs):
        stop.set()
        return [media]

    attempt = Mock()
    SerialQueue(stop, emit, 3, 0).run([row], attempt, RecoveryResolver(discover, Mock(), set()))
    attempt.assert_not_called()
    assert emit.call_args.args == ("queue_finished", {"completed": 0, "failed": 0, "total": 1, "stopped": True})


def test_only_retryable_rows_ordered_by_initial_enqueue_time(tmp_path):
    _, row = fixture_record(tmp_path, "item")
    later = replace(row, queued_at=2, updated_at=10)
    earlier = replace(row, queued_at=1, updated_at=99, status="subtitle_pending")
    assert recovery_plan([later, replace(row, status="completed"), replace(row, status="skipped"), earlier]) == [earlier, later]


@pytest.mark.parametrize("timeouts, completed", [(1, ["a", "b"]), (3, ["b"])])
def test_transient_resolution_failure_does_not_poison_entire_share(tmp_path, timeouts, completed):
    a, first = fixture_record(tmp_path, "a")
    b, second = fixture_record(tmp_path, "b")
    discover = Mock(side_effect=[HlsError("network timeout") for _ in range(timeouts)] + [[a, b]])
    runs = []
    events = []

    def attempt(work):
        runs.append(work.record.record_id)
        return "completed", {}

    queue = SerialQueue(threading.Event(), lambda kind, data: events.append((kind, data)), 3, 0)
    queue.run([first, second], attempt, RecoveryResolver(discover, Mock(), set()))
    assert runs == completed
    assert discover.call_count == timeouts + 1
    assert [data["attempt"] for kind, data in events if kind == "queue_item_retry"] == list(range(2, min(timeouts, 2) + 2))
    assert events[-1][1]["failed"] == 2 - len(completed)


def test_cancel_resolution_retry_preserves_history(tmp_path):
    _, record = fixture_record(tmp_path, "a")
    stop = threading.Event()
    events = []

    def emit(kind, data):
        events.append(kind)
        if kind == "queue_item_retry":
            stop.set()

    discover = Mock(side_effect=HlsError("network timeout"))
    SerialQueue(stop, emit, 3, 1).run([record], Mock(), RecoveryResolver(discover, Mock(), set()))
    assert events == ["queue_resolving", "queue_item_retry", "queue_finished"]
    assert discover.call_count == 1
