"""Synthetic scheduling proofs. No downloads, credentials or installed task history."""

from dataclasses import replace
import threading
import time

import pytest

from m3u8_core import CoalescingEventBuffer, DownloadRecord
from task_scheduler import TaskScheduler, Transfer


def test_shared_bandwidth_charges_both_files_but_stop_is_independent(monkeypatch):
    import m3u8_core as core
    scheduler = TaskScheduler()
    first, second = entries(2)
    first_limiter = core.subtitle_limiter(1024, first.cancel, scheduler.budget)
    second_limiter = core.subtitle_limiter(1024, second.cancel, scheduler.budget)
    waits = []
    monkeypatch.setattr(core.time, "perf_counter", lambda: 1.0)
    monkeypatch.setattr(first.cancel, "wait", waits.append)
    monkeypatch.setattr(second.cancel, "wait", waits.append)
    from types import SimpleNamespace
    data = SimpleNamespace(iter_content=lambda chunk_size: [bytes(chunk_size)])
    list(first_limiter.stream(data, 128))
    first.stop()
    list(second_limiter.stream(data, 128))
    assert waits == [0.125, 0.25]
    assert not second.cancel.is_set()


def entries(count, prefix="file"):
    return [Transfer(DownloadRecord(str(i), "Clip", "direct", "", "", f"{prefix}-{i}.mp4", "queued"), i)
            for i in range(1, count + 1)]


def until(done):
    deadline = time.monotonic() + 4
    while not done() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert done()


def test_shared_capacity_priority_and_auto_refill():
    scheduler = TaskScheduler(2)
    first = entries(5)
    second = entries(2, "other")
    for task in second:
        task.record = replace(task.record, record_id="other-" + task.key)
    barrier = {t: threading.Event() for t in first + second}
    starts, results = [], []
    stop = threading.Event()

    def attempt(task):
        starts.append(task)
        assert barrier[task].wait(6)
        return "failed" if task is first[0] else "completed"

    def batch(tasks):
        results.append(scheduler.run(tasks, attempt, stop, lambda *_: pytest.fail("worker raised")))

    a = threading.Thread(target=batch, args=(first,))
    b = threading.Thread(target=batch, args=(second,))
    a.start()
    try:
        until(lambda: len(starts) == 2)
        b.start()
        until(lambda: len(scheduler.snapshot()[0]) == 5)
        assert set(starts) == set(first[:2])
        assert scheduler.prioritize([second[1]])
        assert not scheduler.prioritize([first[0]])
        barrier[first[0]].set()
        until(lambda: second[1] in starts)
        assert starts[2:] == [second[1]]
        scheduler.resize(1)
        barrier[second[1]].set()
        until(lambda: len(scheduler.snapshot()[1]) == 1)
        scheduler.suspend(True)
        barrier[first[1]].set()
        until(lambda: not scheduler.snapshot()[1])
        assert len(starts) == 3
        assert scheduler.hold(first[2], True)
        assert scheduler.prioritize([first[4]], before=first[3])
        scheduler.suspend(False)
        until(lambda: len(starts) == 4)
        assert starts[-1] is first[4]
        first[3].stop()
    finally:
        scheduler.suspend(False)
        scheduler.hold(first[2], False)
        for event in barrier.values():
            event.set()
        a.join(5)
        if b.ident is not None:
            b.join(5)
    assert len(results) == 2 and len(starts) == 6
    assert first[3] not in starts
    assert sum(x["failed"] for x in results) == 1
    assert sum(x["completed"] for x in results) == 5
    assert scheduler.snapshot() == ((), (), False)


def test_cancel_suspended_batch_does_not_need_a_free_slot():
    scheduler = TaskScheduler(1)
    scheduler.suspend(True)
    items, stop = entries(100), threading.Event()
    starts = []
    worker = threading.Thread(target=scheduler.run, args=(items, starts.append, stop, pytest.fail))
    worker.start()
    try:
        until(lambda: len(scheduler.snapshot()[0]) == len(items))
    finally:
        stop.set()
        worker.join(2)
    assert not starts and not worker.is_alive()
    assert not scheduler.snapshot()[0]
    assert all(t.state == "stopped" for t in items)


def test_simultaneous_claims_exclude_connector_and_file_aliases():
    scheduler = TaskScheduler(4)
    items = entries(5)
    for i in (0, 1):
        items[i].record = replace(items[i].record, source_type="baidupan", output_path=f"folder-{i}")
    items[2].record = replace(items[2].record, source_type="hls", output_path="clip.ts")
    items[3].record = replace(items[3].record, output_path="clip.partial.ts")
    release = threading.Event()
    starts = []

    def run(item):
        starts.append(item)
        release.wait(5)
        return "completed"

    worker = threading.Thread(target=scheduler.run, args=(items, run, threading.Event(), pytest.fail))
    worker.start()
    try:
        until(lambda: len(starts) >= 3)
        assert set(starts) == {items[0], items[2], items[4]}
    finally:
        release.set()
        worker.join(5)
    assert len(starts) == 5


def test_worker_start_failure_releases_slot_even_if_pool_queued_the_work(monkeypatch):
    scheduler = TaskScheduler(1)
    items = entries(2)
    started, failures = [], []
    start = threading.Thread.start

    def fail_once(thread):
        if thread.name.startswith("media") and not failures:
            raise RuntimeError("cannot start worker")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", fail_once)
    result = scheduler.run(items, lambda t: started.append(t) or "completed", threading.Event(),
                           lambda t, exc: failures.append(t))
    assert failures == items[:1] and started == items[1:]
    assert result["failed"] == result["completed"] == 1
    assert scheduler.snapshot() == ((), (), False)


def test_partial_export_keeps_destination_reserved_but_releases_slot():
    scheduler = TaskScheduler(1)
    first, conflicting, other = entries(3)
    first.record = replace(first.record, source_type="hls", output_path="clip.ts")
    conflicting.record = replace(conflicting.record, output_path="clip.partial.ts")
    job = first.job = object()
    starts = []

    def run(task):
        if task is first:
            assert scheduler.begin_export(first, job)
        starts.append(task)
        return "completed"

    worker = threading.Thread(target=scheduler.run, args=([first, conflicting, other], run, threading.Event(), pytest.fail))
    worker.start()
    try:
        until(lambda: other in starts)
        assert starts == [first, other]
        assert not scheduler.begin_export(first, job)
    finally:
        scheduler.end_export(first)
        worker.join(3)
    assert starts == [first, other, conflicting] and not worker.is_alive()


def test_coalescing_is_scoped_to_each_file_and_segment():
    buffer = CoalescingEventBuffer()
    tasks = entries(2)
    for n in range(50):
        for task in tasks:
            buffer.put("progress", {"transfer": task, "done": n})
            buffer.put("segment", {"transfer": task, "index": 1, "done": n})
    events = buffer.drain()
    assert len(events) == 4
    assert {(event, payload["transfer"], payload["done"]) for event, payload in events} == {
        (event, task, 49) for task in tasks for event in ("progress", "segment")
    }


@pytest.mark.parametrize("limit", [0, 7, True, 1.5, "2"])
def test_limit_is_bounded(limit):
    with pytest.raises(ValueError):
        TaskScheduler(limit)
