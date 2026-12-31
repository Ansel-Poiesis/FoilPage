# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Storage WAL/PRAGMA/index, DocumentIndex cancellation & long-audio diarization guard tests."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import threading
from pathlib import Path
from unittest import mock
import wave

import numpy as np

from app.controller import AppController
from app.document_search import DocumentIndex
from engine import diarization
from engine.download_store import DownloadStore
from engine.media_store import MediaStore
from engine.postprocess_store import PostprocessStore
from engine.queue_store import QueueStore
from engine.settings import SettingsStore
from test_agent_control import completed


def _plan_text(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> str:
    rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    return "\n".join(" ".join(str(cell) for cell in row) for row in rows)


def _synth_voice(duration_sec: float, sr: int, freqs: tuple[float, ...], seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(duration_sec * sr), dtype=np.float32) / float(sr)
    sig = np.zeros_like(t)
    for idx, f in enumerate(freqs):
        sig += (0.5 / (idx + 1)) * np.sin(2.0 * np.pi * f * t)
    sig += 0.015 * rng.standard_normal(sig.shape).astype(np.float32)
    return np.clip(sig, -1.0, 1.0)


def _write_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_four_sqlite_stores_enable_wal_normal_sync_and_memory_temp_store(tmp_path: Path) -> None:
    db = str(tmp_path / "library.db")
    with (
        closing(QueueStore(db)) as queue,
        closing(DownloadStore(db)) as downloads,
        closing(MediaStore(db)) as media,
        closing(PostprocessStore(db)) as postprocess,
    ):
        for name, store in (
            ("queue", queue),
            ("downloads", downloads),
            ("media", media),
            ("postprocess", postprocess),
        ):
            journal = str(store._conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            synchronous = int(store._conn.execute("PRAGMA synchronous").fetchone()[0])
            temp_store = int(store._conn.execute("PRAGMA temp_store").fetchone()[0])
            foreign_keys = int(store._conn.execute("PRAGMA foreign_keys").fetchone()[0])
            assert journal == "wal", name
            assert synchronous == 1, f"{name} expected synchronous=NORMAL(1), got {synchronous}"
            assert temp_store == 2, f"{name} expected temp_store=MEMORY(2), got {temp_store}"
            assert foreign_keys == 1, name


def test_download_store_url_order_query_uses_composite_index_without_temp_btree(tmp_path: Path) -> None:
    db = str(tmp_path / "downloads.db")
    with closing(DownloadStore(db)) as store:
        for idx in range(5):
            store.create(f"https://example.com/v/{idx % 2}", f"视频 {idx}", "youtube", {})
        plan = _plan_text(
            store._conn,
            "SELECT * FROM download_jobs WHERE url=? ORDER BY requested_at DESC, id DESC",
            ("https://example.com/v/0",),
        )
        assert "idx_download_jobs_url_req" in plan, plan
        assert "TEMP B-TREE" not in plan.upper(), plan

    # Drop the composite index to simulate an older v3 database and verify automatic migration restores it.
    with closing(sqlite3.connect(db)) as raw, raw:
        raw.execute("DROP INDEX IF EXISTS idx_download_jobs_url_req")

    with closing(DownloadStore(db)) as reopened:
        plan_after = _plan_text(
            reopened._conn,
            "SELECT * FROM download_jobs WHERE url=? ORDER BY requested_at DESC, id DESC",
            ("https://example.com/v/0",),
        )
        assert "idx_download_jobs_url_req" in plan_after, plan_after
        assert "TEMP B-TREE" not in plan_after.upper(), plan_after


def test_document_search_cancels_stale_disk_scan_on_new_generation_and_tracks_stats(tmp_path: Path) -> None:
    controller = AppController(SettingsStore(base_dir=tmp_path / "profile"))
    try:
        for i in range(12):
            body = f"第{i}篇文稿 " + ("目标词甲" if i == 11 else "普通正文") + (" 目标词乙" if i == 0 else "")
            completed(controller, f"{i:012x}", text=body)

        index = DocumentIndex()
        entered_second_read = threading.Event()
        release_first_scan = threading.Event()
        first_thread_id = threading.get_ident()
        first_reads = 0
        original_read = index._read

        def intercepted_read(row, path_value, root, live, **kwargs):
            nonlocal first_reads
            if threading.get_ident() == first_thread_id:
                first_reads += 1
                if first_reads == 2:
                    entered_second_read.set()
                    release_first_scan.wait(timeout=5.0)
            return original_read(row, path_value, root, live, **kwargs)

        index._read = intercepted_read

        newer_result: list[list[dict]] = []

        def run_newer_query():
            assert entered_second_read.wait(timeout=5.0)
            # Triggering a newer search bumps _search_generation before acquiring index.lock.
            # Release the paused first scan shortly after bumping generation via a helper thread.
            def release_after_bump():
                # Wait until _search_generation advances from 1 to 2.
                for _ in range(200):
                    if index._search_generation >= 2:
                        break
                    threading.Event().wait(0.005)
                release_first_scan.set()

            releaser = threading.Thread(target=release_after_bump, daemon=True)
            releaser.start()
            newer_result.append(index.search(controller, "目标词乙"))
            releaser.join(timeout=2.0)

        t2 = threading.Thread(target=run_newer_query, daemon=True)
        t2.start()
        stale_result = index.search(controller, "目标词甲")
        t2.join(timeout=10.0)

        assert stale_result == []
        assert first_reads < 12, f"stale scan should have yielded early, read {first_reads} files"
        assert len(newer_result) == 1 and len(newer_result[0]) == 1
        assert newer_result[0][0]["task_id"] == "job:000000000000"

        stats = index.stats()
        assert stats["generation"] >= 2
        assert stats["cancelled_searches"] >= 1
        assert stats["cache_misses"] >= 1

        # Second search on warm cache increments cache_hits.
        hits_before = stats["cache_hits"]
        again = index.search(controller, "目标词甲")
        assert len(again) == 1
        assert index.stats()["cache_hits"] > hits_before

        # Privacy moat: no secondary index database files created in data/output dirs.
        assert list((tmp_path / "profile").rglob("*search*.db")) == []
    finally:
        controller.close()


def test_diarization_wav_seek_streaming_avoids_full_pcm_read_and_keeps_accuracy(tmp_path: Path, monkeypatch) -> None:
    sr = 16000
    wav_path = tmp_path / "long_interview.wav"
    speaker_a = (130.0, 260.0, 390.0, 520.0)
    speaker_b = (1150.0, 2300.0, 3450.0, 4600.0)
    pattern = [0, 0, 1, 1, 0, 0, 1, 1]
    chunks = [_synth_voice(3.0, sr, speaker_a if who == 0 else speaker_b, seed=200 + i) for i, who in enumerate(pattern)]
    segments = [{"start": i * 3.0, "end": i * 3.0 + 2.8, "text": f"片段{i}"} for i in range(len(pattern))]
    _write_wav(wav_path, np.concatenate(chunks), sr=sr)

    # Lower the in-memory PCM threshold so the 24s WAV (~768 KB) exercises the seek-streaming path.
    monkeypatch.setattr(diarization, "_MAX_IN_MEMORY_PCM_BYTES", 32 * 1024)
    read_sizes: list[int] = []
    original_readframes = wave.Wave_read.readframes

    def tracked_readframes(self, nframes):
        read_sizes.append(nframes)
        return original_readframes(self, nframes)

    monkeypatch.setattr(wave.Wave_read, "readframes", tracked_readframes)

    annotated, count = diarization.diarize_segments(wav_path, segments)
    assert count == 2
    labels = [seg.get("speaker") for seg in annotated]
    assert set(labels) == {"说话人 A", "说话人 B"}
    assert labels[0] == labels[1] != labels[2] == labels[3]
    total_frames = int(len(pattern) * 3.0 * sr)
    assert read_sizes and max(read_sizes) < total_frames // 2

    # Direct _read_mono_wav call also enforces the _MAX_IN_MEMORY_PCM_BYTES ceiling.
    monkeypatch.setattr(diarization, "_MIN_AUDIO_SECONDS", 0.5)
    direct = diarization._read_mono_wav(wav_path)
    assert direct is not None
    assert direct[0].nbytes <= 32 * 1024


def test_diarization_long_compressed_audio_streams_in_bounded_chunks(tmp_path: Path, monkeypatch) -> None:
    m4a = tmp_path / "long_podcast.m4a"
    m4a.write_bytes(b"synthetic-long-m4a")
    sr = 16000
    speaker_a = (130.0, 260.0, 390.0, 520.0)
    speaker_b = (1150.0, 2300.0, 3450.0, 4600.0)
    pattern = [0, 0, 1, 1, 0, 0, 1, 1]
    pcm_bytes = (
        np.concatenate([_synth_voice(3.0, sr, speaker_a if who == 0 else speaker_b, seed=300 + i) for i, who in enumerate(pattern)])
        * 32767.0
    ).astype(np.int16).tobytes()
    segments = [{"start": i * 3.0, "end": i * 3.0 + 2.8, "text": f"播客{i}"} for i in range(len(pattern))]

    # Force streaming Popen path (> _MAX_FULL_DECODE_SECONDS) with small chunk size & odd-byte read splits.
    monkeypatch.setattr(diarization, "_MAX_FULL_DECODE_SECONDS", 15.0)
    monkeypatch.setattr(diarization, "_STREAM_CHUNK_SECONDS", 5.0)

    class FakeStdout:
        def __init__(self, data: bytes):
            self._data = data
            self._pos = 0
            self.closed = False
            self.reads: list[int] = []

        def read(self, n: int = -1) -> bytes:
            if self._pos >= len(self._data):
                return b""
            # Deliberately return odd byte count on first chunk to exercise remainder handling.
            step = min(n if n > 0 else len(self._data), len(self._data) - self._pos)
            if self._pos == 0 and step > 1001:
                step = 1001
            out = self._data[self._pos:self._pos + step]
            self._pos += step
            self.reads.append(len(out))
            return out

        def close(self) -> None:
            self.closed = True

    fake_stdout = FakeStdout(pcm_bytes)

    class FakeProc:
        def __init__(self):
            self.stdout = fake_stdout
            self._done = False

        def poll(self):
            return 0 if self._done else None

        def terminate(self):
            self._done = True

        def kill(self):
            self._done = True

        def wait(self, timeout=None):
            self._done = True
            return 0

    fake_proc = FakeProc()
    captured_cmds: list[list[str]] = []

    def fake_popen(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        return fake_proc

    with (
        mock.patch("engine.audio.get_ffmpeg", return_value="ffmpeg"),
        mock.patch("engine.diarization.subprocess.Popen", side_effect=fake_popen),
    ):
        annotated, count = diarization.diarize_segments(m4a, segments)

    assert count == 2
    assert set(seg.get("speaker") for seg in annotated) == {"说话人 A", "说话人 B"}
    assert fake_stdout.closed is True
    assert len(fake_stdout.reads) >= 4
    assert captured_cmds and "-t" in captured_cmds[0]
