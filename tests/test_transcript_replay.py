# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Local speech playback from isolated generated audio and video files."""
import base64
from contextlib import closing
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import wave

import pytest

from app.bridge import Bridge
from app.controller import AppController
from app.transcript_replay import replay_info, timeline_path, valid_interval
from app.webview_api import WEBVIEW_API_METHODS
from engine.audio import get_ffmpeg
from engine.settings import SettingsStore


def make_recording(controller, suffix):
    source = Path(controller.settings["download_dir"]) / ("本地测试" + suffix)
    wav_path = source.with_suffix(".wav")
    with wave.open(str(wav_path), "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\x00" * 24000 + b"\x20\x18" * 24000)
    if suffix == ".mp4":
        subprocess.run([
            get_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:d=2",
            "-i", str(wav_path), "-c:v", "mpeg4", "-c:a", "aac", str(source),
        ], check=True, timeout=12)
    media = controller.import_files([str(source)])[0].item
    job_id = controller.enqueue_media([media["id"]]).created[0]
    job = controller.queue.claim_next("fixture")
    out = Path(job["output_dir"]) / job_id
    out.mkdir(parents=True, exist_ok=True)
    raw, final, timeline = out / "a_raw.md", out / "a.md", out / "a_segments.json"
    raw.write_text("这里安静。 这里有声音。", encoding="utf-8")
    final.write_text("整理过的文稿", encoding="utf-8")
    timeline.write_text(json.dumps([
        {"start": 0, "end": 1, "text": "这里安静。"},
        {"start": 1, "end": 2, "text": "这里有声音。"},
    ]), encoding="utf-8")
    controller.queue.save_manifest({
        "job_id": job_id, "source_path": str(source), "source_sha256": media["content_sha256"],
        "backend": "local", "model": "tiny", "language": "zh", "duration_sec": 2.0,
        "raw_path": str(raw), "final_path": str(final), "segments_path": str(timeline),
        "content_mode": "raw", "prompt_version": "v1", "created_at": job["created_at"],
    }, worker_id="fixture")
    return "job:" + job_id, source, raw, timeline


@pytest.mark.parametrize("suffix", [".wav", ".mp4"])
def test_reader_replays_only_the_requested_audio_from_a_registered_file(tmp_path, suffix):
    with closing(AppController(SettingsStore(base_dir=tmp_path))) as controller:
        bridge = Bridge(controller, SimpleNamespace(running=False), controller.settings_store,
                        lambda: None, lambda: None)
        task, source, raw, timeline = make_recording(controller, suffix)
        assert "get_transcript_clip" in WEBVIEW_API_METHODS
        assert "get_transcript_clip" not in bridge.agent_operations_facade()
        assert bridge.get_reader(task, "raw")["replay"]["cues"] == [[0, 1, 5], [1, 2, 6]]
        assert not bridge.get_reader(task, "final")["replay"]
        assert not bridge.media_preview_running()
        for start in (0.2, 1.2):
            result = bridge.get_transcript_clip(task, start, start + 0.4)
            assert result["ok"], result.get("code")
            assert set(result) == {"ok", "audio", "duration"}
            with wave.open(io.BytesIO(base64.b64decode(result["audio"]))) as wav:
                assert wav.getnchannels() == 1 and wav.getsampwidth() == 2
                assert wav.getnframes() / wav.getframerate() == pytest.approx(0.4, abs=0.01)
                assert any(wav.readframes(wav.getnframes())) == (start > 1)
        assert not bridge.media_preview_running()
        assert not bridge.get_transcript_clip(str(source), 0, 1)["ok"]
        assert not bridge.get_transcript_clip("job:" + str(source), 0, 1)["ok"]
        assert not bridge.get_transcript_clip(task, 0, 180)["ok"]
        assert not bridge.get_transcript_clip(task, 4, 5)["ok"]
        controller._backup_restore_blocked = True
        assert bridge.get_transcript_clip(task, 0, 1)["code"] == "recovery_required"
        controller._backup_restore_blocked = False
        raw.write_text("改写过的原文", encoding="utf-8")
        assert bridge.get_reader(task, "raw")["replay"]["code"] == "unaligned"
        timeline.unlink()
        assert bridge.get_reader(task, "raw")["replay"]["code"] == "no_timeline"
        source.write_bytes(b"unrelated")
        assert bridge.get_transcript_clip(task, 0, 1)["code"] == "source_changed"
        source.unlink()
        assert bridge.get_reader(task, "raw")["replay"]["code"] == "missing_source"
        assert bridge.get_transcript_clip(task, 0, 1)["code"] == "missing_source"


def test_readonly_timeline_survives_process_cleanup_without_restoring_media_rows(tmp_path, monkeypatch):
    with closing(AppController(SettingsStore(base_dir=tmp_path))) as controller:
        bridge = Bridge(controller, SimpleNamespace(running=False), controller.settings_store,
                        lambda: None, lambda: None)
        task, source, raw, timeline = make_recording(controller, ".wav")
        original = timeline.read_bytes()
        raw.unlink()
        controller.media.clear_media()
        assert "get_transcript_timeline" in WEBVIEW_API_METHODS
        assert bridge.get_documents()[0]["has_replay_timeline"]
        assert not bridge.get_documents()[0]["has_raw"]
        result = bridge.get_transcript_timeline(task)
        assert result["ok"] and result["readonly"] and result["revision"] is None
        assert result["text"] == "这里安静。\n这里有声音。"
        assert result["replay"]["cues"] == [[0, 1, 5], [1, 2, 6]]
        assert bridge.get_transcript_clip(task, 1, 1.5)["ok"]
        assert not raw.exists() and timeline.read_bytes() == original
        assert not controller.media.list_media()
        assert not bridge.get_transcript_timeline(str(source))["ok"]
        real_manifest = controller.queue.get_manifest(task[4:])
        for override in ({"job_id":"wrong"}, {"source_path":str(tmp_path / "other.wav")},
                         {"source_sha256":""}, {"source_sha256":"1"*64}):
            with monkeypatch.context() as patch:
                patch.setattr(bridge, "_get_manifest_safe", lambda _: {**real_manifest, **override})
                assert not bridge.get_transcript_clip(task, 0, 0.5)["ok"]
        source.write_bytes(b"x" * source.stat().st_size)
        assert bridge.get_transcript_clip(task, 0, 0.5)["code"] == "source_changed"
        source.unlink()
        reread = bridge.get_transcript_timeline(task)
        assert reread["text"] == result["text"] and reread["replay"]["code"] == "missing_source"
        timeline.unlink()
        assert not bridge.get_documents()[0]["has_replay_timeline"]
        assert bridge.get_transcript_timeline(task)["code"] == "no_timeline"


def test_timeline_accepts_only_current_or_registered_job_outputs(tmp_path):
    root = tmp_path / "output"
    root.mkdir()
    task = {"id":"abcdef123456", "output_dir":str(tmp_path / "old")}
    old = tmp_path / "old" / task["id"] / "a_segments.json"
    old.parent.mkdir(parents=True)
    old.write_text("[]", encoding="utf-8")
    outside = tmp_path / "other_segments.json"
    outside.write_text("[]", encoding="utf-8")
    assert timeline_path(task, {"segments_path":str(outside)}, str(root)) is None
    assert timeline_path(task, {"segments_path":str(old)}, str(root)) == old
    assert timeline_path({**task, "raw_path":str(old.with_name("a_raw.md"))}, {}, str(root)) == old


@pytest.mark.parametrize("start,end", [
    (None, 2), ("1", 3), (False, 3), (-2, 2), (0, 0), (1, 0.1),
    (0, float("nan")), (0, float("inf")), (0, 91), (700000, 700001),
])
def test_invalid_timecodes_are_never_guessed(tmp_path, start, end):
    assert not valid_interval(start, end)
    timeline = tmp_path / "a_segments.json"
    timeline.write_text(json.dumps([{"text": "声", "start": start, "end": end}]), encoding="utf-8")
    assert replay_info({"source_path": __file__}, {}, "声", timeline)["code"] == "no_timeline"


def test_segments_preserve_utf16_offsets_and_reject_unreliable_data(tmp_path, monkeypatch):
    task = {"source_path": __file__}
    timeline = tmp_path / "a_segments.json"
    rows = [{"start": 1, "end": 2, "text": "聲音🎵 "}, {"start": 3, "end": 4, "text": "A B"}]
    timeline.write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr("engine.text.convert_to_simplified", lambda s: s.replace("聲", "声"))
    assert replay_info(task, {}, "声音🎵\nA B", timeline)["cues"] == [[1, 2, 4], [3, 4, 2]]
    assert replay_info(task, {}, "声音🎵 AB?", timeline)["code"] == "unaligned"
    assert replay_info(task, {"duration_sec": 2}, "声音🎵 A B", timeline)["code"] == "no_timeline"
    timeline.write_text(json.dumps(rows[::-1]), encoding="utf-8")
    assert replay_info(task, {}, "A B声音🎵", timeline)["code"] == "no_timeline"
    timeline.write_text("{", encoding="utf-8")
    assert replay_info(task, {}, "A B声音🎵", timeline)["code"] == "no_timeline"
