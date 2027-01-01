"""Isolated task-center regressions: no live network, credentials or user paths."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
import threading
from types import SimpleNamespace

import pytest

from desktop_preferences import DesktopPreferences, load_preferences, save_preferences
from desktop_services import _plan_output_paths
from download_queue import RecoveryResolver, SerialQueue, WorkItem, _candidate_media_key, recovery_plan
from download_store import TaskStore
from m3u8_core import DownloadRecord, HlsError, MediaFormat, VideoCandidate, classify_error
from media_preview import filter_candidates
from task_center import attention, check_storage, preview_rows, same_source
from task_scheduler import TaskScheduler, Transfer
from transfer_policy import plan_queue


def media(key):
    url = f"https://media.test/{key}.mp4"
    return VideoCandidate(f"Example {key}", url, url, source_type="direct")


def row(key, root):
    candidate = media(key)
    return DownloadRecord(str(key), candidate.title, "direct", candidate.url, "media.test",
                          str(root / f"{key}.mp4"), "failed", media_key=_candidate_media_key(candidate))


def test_source_discovery_shares_only_the_same_source(tmp_path):
    first, second = row(1, tmp_path), row(2, tmp_path)
    barrier = threading.Barrier(2)
    calls = []

    def discover(url, *, access_code):
        calls.append(url)
        barrier.wait(timeout=3)
        return [media(1), media(2)]

    resolver = RecoveryResolver(discover, SimpleNamespace(read=lambda _: ""), set())
    with ThreadPoolExecutor(max_workers=3) as pool:
        found = list(pool.map(resolver.resolve, [first, first, second]))
    assert [item.candidate for item in found] == [media(1), media(1), media(2)]
    assert sorted(calls) == [first.source_url, second.source_url]


def test_source_pressure_recovers_and_manual_ceiling_survives(tmp_path, monkeypatch):
    scheduler = TaskScheduler(6, per_source=3)
    task = Transfer(row(1, tmp_path), 1)
    clock = [0]
    monkeypatch.setattr("task_scheduler.time.monotonic", lambda: clock[0])
    scheduler.feedback(task, "rate_limited")
    assert scheduler.source_limit("media.test") == 1
    assert scheduler.source_limit("other.test") == 3
    scheduler.feedback(task, "completed")
    assert scheduler.source_limit("media.test") == 1
    clock[0] = 11
    scheduler.feedback(task, "completed")
    assert scheduler.source_limit("media.test") == 2
    clock[0] = 100
    assert scheduler.source_limit("media.test") == 3
    settings = DesktopPreferences(per_source=3, archive="host_date")
    path = tmp_path / "settings.json"
    save_preferences(path, settings)
    assert load_preferences(path) == settings
    with pytest.raises(ValueError):
        scheduler.resize(2, True)


def test_other_source_fills_slot_before_throttled_second_file(tmp_path):
    scheduler = TaskScheduler(2, per_source=1)
    tasks = [Transfer(row(i, tmp_path), i) for i in range(3)]
    tasks[-1].record = replace(tasks[-1].record, source_host="other.test")
    started = threading.Event()
    release = threading.Event()
    failures = []

    def execute(task):
        if task is tasks[0]:
            started.set()
            assert release.wait(3)
        elif task is tasks[2]:
            assert started.wait(3)
            release.set()
        else:
            assert release.is_set()
        return "completed"

    result = scheduler.run(tasks, execute, threading.Event(), lambda _, exc: failures.append(exc))
    assert not failures and result["completed"] == 3


def test_network_backoff_starts_at_effective_ceiling_not_global(tmp_path, monkeypatch):
    clock = [10]
    monkeypatch.setattr("task_scheduler.time.monotonic", lambda: clock[0])
    scheduler = TaskScheduler(6, per_source=2)
    task = Transfer(row(1, tmp_path), 1)
    scheduler.feedback(task, "network_timeout")
    assert scheduler.source_limit("media.test") == 1
    assert scheduler.source_limit("other.test") == 2
    clock[0] += 11
    scheduler.feedback(task, "completed")
    scheduler.resize(6, 0)
    assert scheduler.source_limit("media.test") == 6
    scheduler.feedback(task, "rate_limited")
    clock[0] += 80
    scheduler.feedback(task, "server_error")
    assert scheduler.source_limit("media.test") == 3


def test_rate_limit_retries_are_bounded_and_cancellable(tmp_path):
    waits, events = [], []
    stop = threading.Event()
    stop.wait = lambda delay: waits.append(delay) or False
    queue = SerialQueue(stop, lambda name, data: events.append((name, data)), 3, 2)
    queue.run([WorkItem(media(1), tmp_path / "a")], lambda _: ("failed", {"error": "HTTP 429"}))
    assert waits == [4, 8]
    assert [(item["delay"], item["code"]) for name, item in events if name == "queue_item_retry"] == [
        (4, "rate_limited"), (8, "rate_limited")]
    assert events[-1][1]["failed"] == 1
    stop.wait = lambda _: True
    assert not queue._retry({}, 2, {"code": "server_error"})


def test_restored_queue_and_undo_are_atomic(tmp_path):
    store = TaskStore(tmp_path / "history.json")
    a = replace(row(1, tmp_path), queue_rank=2, status="queued", manual_hold=True)
    b = replace(row(2, tmp_path), queue_rank=1, status="paused")
    store.save_changes([a, b])
    recovered = recovery_plan(store.interrupted())
    assert [r.record_id for r in recovered] == ["2", "1"]
    assert recovered[-1].manual_hold
    assert store.delete_records(recovered) == []
    store.upsert(replace(a, status="completed"))
    with pytest.raises(OSError):
        store.restore_records(recovered)
    assert [r.status for r in store.load()] == ["completed"]


def test_storage_preflight_and_attention(tmp_path, monkeypatch):
    monkeypatch.setattr("task_center.shutil.disk_usage", lambda _: SimpleNamespace(free=1))
    with pytest.raises(HlsError) as exc:
        check_storage(tmp_path / "new" / "video.mp4")
    assert not (tmp_path / "new").exists()
    failed = replace(row(1, tmp_path), error_code=classify_error(exc.value).code)
    assert attention(failed) == "存储问题"
    assert attention(replace(failed, status="completed")) == ""
    assert attention(replace(failed, status="subtitle_pending")) == "待补字幕"
    assert not attention(replace(failed, manual_hold=True))


def test_same_source_never_accepts_different_resource_or_embedded_login(tmp_path):
    record = row(1, tmp_path)
    assert same_source(record, record.source_url + "?expires=10")
    assert not same_source(record, media(2).url)
    assert not same_source(record, "https://name@media.test/1.mp4")
    assert not same_source(record, "https://[")
    assert not same_source(replace(record, media_key=""), record.source_url)


def test_metadata_constraints_preserve_indices_and_exclude_unknowns():
    clips = [media(1), replace(media(2), duration=300, resolution="1920x1080"),
             replace(media(3), title="预告", duration=1200, formats=(MediaFormat("a", height=2160),))]
    assert filter_candidates(clips, "height:>=1080 duration:>=5m -预告") == [1]
    assert filter_candidates(clips, "height:>1080p duration:<1h") == [2]
    assert filter_candidates(clips, "duration:<10m") == [1]
    assert filter_candidates(clips, "duration:>=5p") == []


def test_archive_preview_matches_start_without_mutating(tmp_path):
    def plan(clips):
        return plan_queue(_plan_output_paths(clips, tmp_path, "", False), archive="host_date")

    first, second, third = media(1), media(2), media(3)
    targets = plan([first, second, third])
    folder = targets[0][1].parent
    assert folder == tmp_path / f"{date.today().isoformat()}_media.test"
    assert not folder.exists()
    folder.mkdir()
    targets[0][1].touch()
    rows, summary = preview_rows(plan, [first, second, third, first], [row(2, tmp_path)], {"2"})
    assert [s for s, *_ in rows] == ["已存在", "其他项目占用", "待下载"]
    assert "合并重复 1" in summary
    assert list(folder.iterdir()) == [targets[0][1]]
    assert plan_queue([(third, tmp_path / "3.mp4")], archive="type")[0][1] == tmp_path / "HTTP" / "3.mp4"


def test_over_thousand_same_titles_never_reuse_a_destination(tmp_path):
    clips = [replace(media(i), title="clip") for i in range(1100)]
    planned = _plan_output_paths(clips, tmp_path, "", avoid_existing=False)
    assert len({path for _, path in planned}) == len(clips)
    assert not list(tmp_path.iterdir())


def test_redirected_target_fails_before_worker_writes(tmp_path, monkeypatch):
    scheduler = TaskScheduler(1)
    task = Transfer(row(1, tmp_path), 1)
    failures = []
    monkeypatch.setattr("task_scheduler.ProjectClaims._target", staticmethod(
        lambda p: p if p == tmp_path else tmp_path / "different.mp4"))
    outcome = scheduler.run([task], lambda _: "completed", threading.Event(), lambda _, exc: failures.append(exc))
    assert outcome["failed"] == 1 and isinstance(failures[0], OSError)
