# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Personal excerpts in the current library. No cascading delete from source documents."""
from __future__ import annotations

import hashlib
import json
import sqlite3

from engine.queue_store import QueueStore

# QueueStore owns the library schema version, WAL connection, lock and transaction.
# This independent, additive table travels with the standard library.db snapshot.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS library_clips (
    clipId INTEGER PRIMARY KEY AUTOINCREMENT,
    identity TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    topic TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1
)
"""
_LIMITS = {"id": 512, "title": 4096, "versionId": 512, "anchor": 96, "text": 100_000}
_CONFLICT = {"ok": False, "code": "revision_conflict"}
_INVALID = {"ok": False, "code": "invalid_clip"}
_UNAVAILABLE = {"ok": False, "code": "clips_unavailable"}


def _valid_index(value, minimum=0):
    return type(value) is int and minimum <= value <= 2**53 - 1


def _valid_text(value, limit):
    return isinstance(value, str) and len(value) <= limit and "\x00" not in value


def _valid_source(source):
    return (isinstance(source, dict)
            and source.keys() == {*_LIMITS, "tab", "translationView", "version", "index"}
            and all(_valid_text(source[k], size) for k, size in _LIMITS.items())
            and all(source[k].strip() for k in ("id", "title", "text", "anchor"))
            and source["tab"] in ("raw", "timeline", "final", "distill")
            and source["translationView"] in ("off", "replace", "page")
            and _valid_index(source["version"]) and _valid_index(source["index"]))


def _clip(row):
    source = json.loads(row["source"])
    if not _valid_source(source):
        raise ValueError("Invalid clip source")
    return {**source, "clipId": row["clipId"], "revision": row["revision"],
            "topic": row["topic"], "note": row["note"]}


def list_clips(store: QueueStore) -> dict:
    try:
        with store._lock:
            if not store._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_clips'"
            ).fetchone():
                return {"ok": True, "clips": []}
            rows = store._conn.execute("SELECT * FROM library_clips ORDER BY clipId").fetchall()
        return {"ok": True, "clips": [_clip(row) for row in rows]}
    except (sqlite3.Error, ValueError, IndexError):
        return _UNAVAILABLE


def add_clip(store: QueueStore, source: dict) -> dict:
    if not _valid_source(source):
        return _INVALID
    # A title change or a new distillation does not change an already saved excerpt.
    keys = ("id", "tab", "translationView", "versionId", "index", "text")
    identity = hashlib.sha256(json.dumps([source[k] for k in keys]).encode()).hexdigest()
    try:
        with store._write_transaction():
            db = store._conn
            db.execute(_SCHEMA)
            inserted = db.execute(
                "INSERT INTO library_clips(identity, source) VALUES (?, ?) ON CONFLICT(identity) DO NOTHING",
                (identity, json.dumps(source, ensure_ascii=False)),
            ).rowcount
            clip = _clip(db.execute("SELECT * FROM library_clips WHERE identity=?", (identity,)).fetchone())
        return {"ok": True, "clip": clip, "created": bool(inserted)}
    except (sqlite3.Error, ValueError, IndexError):
        return _UNAVAILABLE


def update_clip(store: QueueStore, clip_id: int, revision: int, topic: str, note: str) -> dict:
    if not (_valid_index(clip_id, 1) and _valid_index(revision, 1)
            and _valid_text(topic, 80) and _valid_text(note, 10_000)):
        return _INVALID
    try:
        with store._write_transaction():
            db = store._conn
            updated = db.execute(
                "UPDATE library_clips SET topic=?, note=?, revision=revision+1 WHERE clipId=? AND revision=?",
                (topic.strip(), note.strip(), clip_id, revision),
            )
            if not updated.rowcount:
                return _CONFLICT
            clip = _clip(db.execute("SELECT * FROM library_clips WHERE clipId=?", (clip_id,)).fetchone())
        return {"ok": True, "clip": clip}
    except (sqlite3.Error, ValueError, IndexError):
        return _UNAVAILABLE


def remove_clip(store: QueueStore, clip_id: int, revision: int) -> dict:
    if not (_valid_index(clip_id, 1) and _valid_index(revision, 1)):
        return _INVALID
    try:
        with store._write_transaction():
            removed = store._conn.execute(
                "DELETE FROM library_clips WHERE clipId=? AND revision=?", (clip_id, revision)
            )
            return {"ok": True} if removed.rowcount else _CONFLICT
    except sqlite3.Error:
        return _UNAVAILABLE
