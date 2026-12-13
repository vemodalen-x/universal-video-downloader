"""SQLite journal for the desktop queue. The v1 JSON file remains a read-only import source."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Iterable, Iterator

from m3u8_core import DownloadHistoryStore, DownloadRecord, HISTORY_RECORD_LIMIT


class TaskStore:
    """Persist batches atomically and update only the active row during downloads."""

    def __init__(self, legacy_path: Path, limit: int = HISTORY_RECORD_LIMIT) -> None:
        self.path = legacy_path.with_suffix(".sqlite3")
        self.limit = max(10, limit)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction(initialize=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise OSError("任务数据库版本过高，请使用新版下载器。")
            if version == 0:
                db.execute(
                    "CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT NOT NULL, "
                    "updated REAL NOT NULL, metadata TEXT NOT NULL)"
                )
                db.execute("CREATE INDEX task_status ON tasks(status, updated DESC)")
                legacy = DownloadHistoryStore(legacy_path, self.limit)
                if legacy_path.exists() or legacy.backup_path.exists():
                    self._write(db, legacy.load(strict=True))
                db.execute("PRAGMA user_version=1")

    @contextmanager
    def _transaction(self, *, initialize: bool = False, write: bool = True) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self.path, timeout=2.0)) as db, db:
                if initialize:
                    db.execute("PRAGMA journal_mode=WAL")
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error as exc:
            raise OSError("无法读写本地任务记录，请检查磁盘空间和目录权限。") from exc

    @staticmethod
    def _write(db: sqlite3.Connection, records: Iterable[DownloadRecord]) -> None:
        def rows():
            for record in records:
                clean = DownloadRecord.from_dict(asdict(record))
                if not clean.record_id:
                    raise ValueError("Missing task ID")
                yield clean.record_id, clean.status, clean.updated_at, json.dumps(asdict(clean), ensure_ascii=False)

        db.executemany(
            "INSERT INTO tasks(id,status,updated,metadata) VALUES(?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
            "updated=excluded.updated, metadata=excluded.metadata", rows(),
        )

    def _prune(self, db: sqlite3.Connection) -> None:
        db.execute(
            "DELETE FROM tasks WHERE id IN (SELECT id FROM tasks WHERE status IN ('completed','skipped') "
            "ORDER BY updated DESC, rowid DESC LIMIT -1 OFFSET ?)", (self.limit,),
        )

    @staticmethod
    def _read(db: sqlite3.Connection) -> list[DownloadRecord]:
        rows = db.execute("SELECT id, metadata FROM tasks ORDER BY updated DESC, rowid")
        records = []
        try:
            for record_id, metadata in rows:
                payload = json.loads(metadata)
                if not isinstance(payload, dict) or payload.get("record_id") != record_id:
                    raise ValueError("Invalid task metadata")
                records.append(DownloadRecord.from_dict(payload))
        except (ValueError, TypeError, OverflowError) as exc:
            raise OSError("任务记录已损坏，请检查本地数据库或恢复备份。") from exc
        return records

    def load(self) -> list[DownloadRecord]:
        with self._transaction(write=False) as db:
            return self._read(db)

    def upsert(self, record: DownloadRecord) -> None:
        self.save_changes([record])

    def save_changes(self, records: list[DownloadRecord]) -> None:
        with self._transaction() as db:
            self._write(db, records)
            if any(row.status in {"completed", "skipped"} for row in records):
                self._prune(db)

    def upsert_many(self, records: Iterable[DownloadRecord]) -> list[DownloadRecord]:
        with self._transaction() as db:
            self._write(db, records)
            self._prune(db)
            return self._read(db)

    def clear_completed(self) -> list[DownloadRecord]:
        with self._transaction() as db:
            db.execute("DELETE FROM tasks WHERE status IN ('completed','skipped')")
            return self._read(db)

    def interrupted(self) -> list[DownloadRecord]:
        return self.project(self.load())

    @staticmethod
    def project(records: list[DownloadRecord], active_ids: set[str] | None = None) -> list[DownloadRecord]:
        """Project unfinished runs locally; opening another window must not rewrite a running task."""
        return [
            replace(record, status="interrupted")
            if record.status in {"queued", "preparing", "downloading", "paused"}
            and (not active_ids or record.record_id not in active_ids) else record
            for record in records
        ]
