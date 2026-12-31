# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from app.bridge import Bridge
from engine.queue_store import QueueStore

SOURCE = {"id": "job:fixture", "tab": "distill", "versionId": "v1", "version": 1,
          "title": "车票", "translationView": "off", "index": 3, "anchor": "字迹", "text": "字迹渐淡。"}


def bridge(store):
    obj = Bridge.__new__(Bridge)
    obj.controller = SimpleNamespace(queue=store)
    return obj


def test_clips_are_independent_of_the_document_and_follow_library_snapshots(tmp_path):
    path = str(tmp_path / "library.db")
    backup = str(tmp_path / "snapshot.db")
    with closing(QueueStore(path)) as store:
        client = bridge(store)
        version = store._conn.execute("PRAGMA user_version").fetchone()[0]
        assert client.list_library_clips() == {"ok": True, "clips": []}
        assert not store._conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_clips'").fetchone()
        created = client.add_library_clip(SOURCE)
        assert created["ok"] and created["created"]
        uid = created["clip"]["clipId"]
        edited = client.update_library_clip(uid, 1, " 旧物 ", "两段\n札记")["clip"]
        assert edited["revision"] == 2
        assert edited["topic"] == "旧物" and edited["note"] == "两段\n札记"
        duplicate = client.add_library_clip({**SOURCE, "title": "新标题", "version": 4})
        assert not duplicate["created"] and duplicate["clip"] == edited
        other = client.add_library_clip({**SOURCE, "versionId": "v2"})["clip"]
        assert other["clipId"] != uid
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == version
        with closing(sqlite3.connect(backup)) as snapshot:
            store._conn.backup(snapshot)
    for target in [path, backup]:
        with closing(QueueStore(target)) as reopened:
            assert bridge(reopened).list_library_clips()["clips"] == [edited, other]


def test_stale_edits_and_removals_cannot_destroy_notes_or_readded_clips(tmp_path):
    path = str(tmp_path / "library.db")
    with closing(QueueStore(path)) as first, closing(QueueStore(path)) as second:
        a, b = bridge(first), bridge(second)
        uid = a.add_library_clip(SOURCE)["clip"]["clipId"]
        assert b.add_library_clip(SOURCE)["created"] is False
        assert b.update_library_clip(uid, 1, "留存", "笔记")["ok"]
        assert a.update_library_clip(uid, 1, "", "")["code"] == "revision_conflict"
        assert a.remove_library_clip(uid, 1)["code"] == "revision_conflict"
        assert a.list_library_clips()["clips"][0]["note"] == "笔记"
        assert b.remove_library_clip(uid, 2)["ok"]
        assert a.list_library_clips()["clips"] == []
        assert a.add_library_clip(SOURCE)["clip"]["clipId"] != uid
        assert b.remove_library_clip(uid, 1)["code"] == "revision_conflict"


@pytest.mark.parametrize("bad", [{"text": ""}, {"tab": "unknown"}, {"index": True}, {"note": "injected"},
                                 {"title": None}, {"text": "x" * 100001}, {"text": "\0"}])
def test_invalid_input_rejected_before_write(bad):
    with closing(QueueStore()) as store:
        client = bridge(store)
        assert client.add_library_clip({**SOURCE, **bad})["code"] == "invalid_clip"
        assert client.update_library_clip(1, 1, "x" * 81, "")["code"] == "invalid_clip"
        assert client.remove_library_clip(True, 1)["code"] == "invalid_clip"
        assert client.list_library_clips()["clips"] == []


def test_read_only_errors_are_not_reported_as_saved():
    with closing(QueueStore()) as store:
        client = bridge(store)
        item = client.add_library_clip(SOURCE)["clip"]
        store._conn.execute("PRAGMA query_only=ON")
        assert client.update_library_clip(item["clipId"], 1, "", "new")["code"] == "clips_unavailable"
        assert client.remove_library_clip(item["clipId"], 1)["code"] == "clips_unavailable"
        assert client.list_library_clips()["clips"] == [item]
