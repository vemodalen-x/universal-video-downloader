import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace

import pytest

from download_queue import recovery_plan
from download_store import TaskStore
from m3u8_core import DownloadPreferences, DownloadRecord


def task(key="first", status="downloading"):
    return DownloadRecord(
        key, "Lecture", "direct", "https://example.test/course", "example.test",
        "output.mp4", status, updated_at=3, queued_at=1, batch_id="a" * 32,
        preferences=DownloadPreferences("720p", ("zh-Hans",), True, "vtt"),
        concurrency=3, keep_cache=False,
    )


@pytest.mark.parametrize("backup", [False, True])
def test_legacy_import_preserves_input_and_does_not_reappear_after_clear(tmp_path, backup):
    path = tmp_path / "history.json"
    row = asdict(task(status="completed"))
    for key in ("preferences", "queued_at", "batch_index", "batch_id"):
        row.pop(key)
    data = json.dumps({"records": [row]}).encode()
    legacy = path.with_suffix(".json.bak") if backup else path
    legacy.write_bytes(data)
    if backup:
        path.write_bytes(b"{")
    store = TaskStore(path)
    imported, = store.load()
    assert imported.record_id == "first" and imported.queued_at == 3
    assert imported.preferences is None
    assert store.clear_completed() == []
    assert TaskStore(path).load() == []
    assert legacy.read_bytes() == data
    if backup:
        assert path.read_bytes() == b"{"


def test_storage_removes_secrets_before_sql_and_preserves_settings(tmp_path):
    path = tmp_path / "history.json"
    store = TaskStore(path)
    store.upsert(replace(
        task(), source_url="https://user:secret-value@example.test/course?pwd=secret-value#secret-value",
        error_message="Authorization: secret-value",
    ))
    with closing(sqlite3.connect(store.path)) as db:
        assert "secret-value" not in db.execute("SELECT metadata FROM tasks").fetchone()[0]
    other = TaskStore(path)
    restored, = other.interrupted()
    assert restored == replace(task(), status="interrupted", error_message=restored.error_message)
    assert store.load()[0].status == "downloading"
    other.upsert(task("second", "completed"))
    assert len(store.load()) == 2


def test_bad_batch_is_rolled_back(tmp_path):
    store = TaskStore(tmp_path / "history.json")
    store.upsert(task())
    with pytest.raises(ValueError):
        store.upsert_many([task("second"), task("")])
    assert store.load() == [task()]


def test_large_restart_recovers_order_and_prunes_only_terminal_history(tmp_path):
    path = tmp_path / "history.json"
    store = TaskStore(path, limit=10)
    rows = [replace(task(str(i)), batch_index=i, updated_at=i+1) for i in range(1000)]
    store.upsert_many(rows + [task(f"done{i}", "completed") for i in range(25)])
    store.upsert(replace(rows[231], status="failed", updated_at=2000, bytes_done=19))
    records = TaskStore(path, limit=10).interrupted()
    assert len(records) == 1010
    plan = recovery_plan(records)
    assert [r.record_id for r in plan] == [str(i) for i in range(1000)]
    assert plan[231].bytes_done == 19
    assert len(store.clear_completed()) == 1000
    assert not path.exists()


@pytest.mark.parametrize("data", [b"{", b'{"records":[{"no_id":true}]}'])
def test_unreadable_legacy_history_does_not_finalize_import(tmp_path, data):
    path = tmp_path / "history.json"
    path.write_bytes(data)
    backup = path.with_suffix(".json.bak")
    backup.write_bytes(b"{")
    with pytest.raises(OSError, match="旧版"):
        TaskStore(path)
    assert path.read_bytes() == data and backup.read_bytes() == b"{"
    path.write_text(json.dumps({"records": [asdict(task())]}), encoding="utf-8")
    assert TaskStore(path).load() == [task()]


def test_unreadable_metadata_prevents_accidental_clear(tmp_path):
    store = TaskStore(tmp_path / "history.json")
    store.upsert_many([task(), task("second", "completed")])
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("UPDATE tasks SET metadata='[]' WHERE id='first'")
    with pytest.raises(OSError, match="任务记录"):
        store.clear_completed()
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone() == (2,)
