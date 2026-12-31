# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Video excerpts from synthetic recordings only."""
import base64
from contextlib import closing
import json
from types import SimpleNamespace

from app import media_preview
from app.bridge import Bridge
from app.controller import AppController
from app.webview_api import WEBVIEW_API_METHODS
from engine.settings import SettingsStore
from test_transcript_replay import make_recording


def test_local_stills_save_only_original_ordered_cues_without_overwriting(tmp_path, monkeypatch):
    with closing(AppController(SettingsStore(base_dir=tmp_path))) as controller:
        bridge = Bridge(controller, SimpleNamespace(running=False), controller.settings_store,
                        lambda: None, lambda: None)
        task, source, raw, timeline = make_recording(controller, ".mp4")
        assert "transcript_excerpt" in WEBVIEW_API_METHODS
        assert "transcript_excerpt" not in bridge.agent_operations_facade()
        revision = bridge.get_reader(task, "raw")["replay"]["frame_revision"]
        assert revision == bridge.get_transcript_timeline(task)["replay"]["frame_revision"]
        sample = media_preview.extract_frame_data_urls
        points = []

        def capture(path, positions, **options):
            assert path == source and options["local_video_only"] is True
            points.append(positions)
            return sample(path, positions, **options)

        monkeypatch.setattr(media_preview, "extract_frame_data_urls", capture)
        frame = bridge.transcript_excerpt(task, revision, [1])
        assert points == [[1.5]]
        assert frame["ok"], frame
        item, = frame["entries"]
        assert item["text"] == "这里有声音。" and item["range"] == "00:01–00:02"
        assert base64.b64decode(item["image"].split(",")[1]).startswith(b"\xff\xd8")
        assert not bridge.media_preview_running()
        for invalid in (None, "", [], [0, 0], [True], [-1], [2], [0.2], list(range(13))):
            assert not bridge.transcript_excerpt(task, revision, invalid)["ok"]
        assert not bridge.transcript_excerpt(str(source), revision, [0])["ok"]
        rows = json.loads(timeline.read_text("utf-8"))
        rows[1]["text"] = "<script>bad()</script>"
        timeline.write_text(json.dumps(rows), "utf-8")
        assert bridge.transcript_excerpt(task, revision, [1])["code"] == "timeline_changed"
        raw.unlink()
        controller.media.clear_media()
        revision = bridge.get_transcript_timeline(task)["replay"]["frame_revision"]
        dest = tmp_path / "paper.html"
        monkeypatch.setattr(bridge, "pick_save_file", lambda _: {"ok": False, "cancelled": True})
        assert bridge.transcript_excerpt(task, revision, [1], True)["cancelled"]
        monkeypatch.setattr(bridge, "pick_save_file", lambda _: {"ok": True, "path": str(dest)})
        result = bridge.transcript_excerpt(task, revision, [1, 0], True)
        assert result["ok"] and result["count"] == 2, result
        assert points == [[1.5], [0.5, 1.5]]
        html = dest.read_text(encoding="utf-8")
        assert html.count("data:image/jpeg;base64,") == 2
        assert html.index("这里安静。") < html.index("&lt;script&gt;bad()")
        assert "default-src 'none'" in html and str(source) not in html and "<script>" not in html
        assert bridge.transcript_excerpt(task, revision, [0], True)["code"] == "file_exists"
        assert html == dest.read_text(encoding="utf-8")

        def change_timeline(_):
            rows[0]["text"] = "另一句。"
            timeline.write_text(json.dumps(rows), "utf-8")
            return {"ok": True, "path": str(tmp_path / "obsolete.html")}

        monkeypatch.setattr(bridge, "pick_save_file", change_timeline)
        assert bridge.transcript_excerpt(task, revision, [0], True)["code"] == "timeline_changed"
        assert not (tmp_path / "obsolete.html").exists()
        revision = bridge.get_transcript_timeline(task)["replay"]["frame_revision"]

        def replace_during_decode(path, positions, **options):
            frames = sample(path, positions, **options)
            source.write_bytes(b"x" * (source.stat().st_size + 1))
            return frames

        monkeypatch.setattr(media_preview, "extract_frame_data_urls", replace_during_decode)
        assert bridge.transcript_excerpt(task, revision, [0])["code"] == "source_changed"
        assert bridge.transcript_excerpt(task, revision, [0])["code"] == "source_changed"
        source.unlink()
        assert bridge.transcript_excerpt(task, revision, [0])["code"] == "missing_source"


def test_audio_has_no_excerpt_entry_and_restore_block_is_respected(tmp_path):
    with closing(AppController(SettingsStore(base_dir=tmp_path))) as controller:
        bridge = Bridge(controller, SimpleNamespace(running=False), controller.settings_store,
                        lambda: None, lambda: None)
        task, source, raw, timeline = make_recording(controller, ".wav")
        assert "frame_revision" not in bridge.get_reader(task, "raw")["replay"]
        assert "frame_revision" not in bridge.get_transcript_timeline(task)["replay"]
        assert not bridge.transcript_excerpt(task, "bad", [0])["ok"]
        controller._backup_restore_blocked = True
        assert bridge.transcript_excerpt(task, "bad", [0])["code"] == "recovery_required"
