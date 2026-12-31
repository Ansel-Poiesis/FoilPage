# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Registered-video actions against real isolated SQLite/file stores."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.bridge import Bridge
from app.controller import AppController
from app.download_coordinator import DownloadCoordinator
from app.local_api import public_download_job
from engine.settings import SettingsStore


@pytest.fixture
def app(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    bridge = Bridge(controller, Mock(), store, lambda: None, lambda: None)
    yield controller, bridge
    bridge.close_media_preview()
    controller.close()


def video(controller, root, content=b"fixture-video"):
    root.mkdir(parents=True, exist_ok=True)
    path = root / "video.mp4"
    path.write_bytes(content)
    item = controller.media.import_file(str(path)).item
    return path, item


def download(controller, path, item, *, options=None):
    row = controller.downloads.create("https://www.bilibili.com/video/BV1fixture", "video", "bilibili", options or {})
    controller.downloads.transition(row["id"], "resolving")
    controller.downloads.transition(row["id"], "downloading")
    controller.downloads.transition(row["id"], "imported", downloaded_path=str(path), media_id=item["id"])
    return controller.downloads.transition(row["id"], "done")


def test_imported_source_is_preserved_and_location_uses_registered_id(app, tmp_path, monkeypatch):
    controller, bridge = app
    path, item = video(controller, tmp_path / "original")
    opened = []
    monkeypatch.setattr(bridge, "open_path", lambda value: opened.append(value) or {"ok": True})
    assert bridge.open_video_location(item["id"])["ok"]
    assert opened == [str(path)]
    assert not bridge.open_video_location(str(path))["ok"]
    assert bridge.get_downloaded_videos()["items"][0]["delete_label"] == "从视频库移除"
    assert bridge.delete_video(item["id"])["ok"]
    assert path.exists()
    assert bridge.get_downloaded_videos()["items"] == []


def test_managed_download_deletes_file_and_detaches_download_record(app):
    controller, bridge = app
    path, item = video(controller, Path(controller.settings["download_dir"]))
    row = download(controller, path, item)
    result = bridge.delete_video(item["id"])
    assert result["ok"] and result["message"] == "视频已删除"
    assert not path.exists() and result["items"] == []
    assert controller.downloads.get(row["id"])["media_id"] is None
    assert controller.downloads.get(row["id"])["downloaded_path"] is None
    assert not controller.queue_download_for_transcription(row["id"]).created


def test_active_job_prevents_delete_and_keeps_source_and_record(app, tmp_path):
    controller, bridge = app
    path, item = video(controller, tmp_path / "original")
    queued = controller.enqueue_media([item["id"]])
    assert queued.created
    assert bridge.get_downloaded_videos()["items"][0]["deletable"] is False
    assert not bridge.delete_video(item["id"])["ok"]
    assert path.exists() and controller.media.get_media(item["id"])


def test_missing_record_can_be_removed_but_changed_file_is_preserved(app):
    controller, bridge = app
    path, item = video(controller, Path(controller.settings["download_dir"]))
    download(controller, path, item)
    path.write_bytes(b"replacement-user-content")
    assert not bridge.delete_video(item["id"])["ok"]
    assert path.read_bytes() == b"replacement-user-content"
    path.unlink()
    assert bridge.get_downloaded_videos()["items"][0]["delete_label"] == "移除记录"
    assert bridge.delete_video(item["id"])["ok"]


def test_save_directory_applies_to_new_jobs_preserves_queued_destination_and_private_root(app, tmp_path):
    controller, bridge = app
    coordinator = DownloadCoordinator(controller)
    old = coordinator.submit("https://www.bilibili.com/video/BV1old")
    folder = tmp_path / "chosen folder"
    window = Mock()
    window.create_file_dialog.return_value = [str(folder)]
    bridge._window = lambda: window
    result = bridge.pick_setting_dir("download_dir")
    assert result["ok"] and Path(controller.settings["download_dir"]) == folder
    new = coordinator.submit("https://www.bilibili.com/video/BV1new")
    assert new["options"]["managed_download_root"] == str(folder.resolve())
    assert old["options"]["managed_download_root"] != new["options"]["managed_download_root"]
    assert "managed_download_root" not in public_download_job(new)["options"]
    # A downloaded file remains managed even after its folder is changed.
    path, item = video(controller, Path(old["options"]["managed_download_root"]))
    download(controller, path, item, options=old["options"])
    assert bridge.delete_video(item["id"])["ok"] and not path.exists()


def test_folder_picker_cancel_leaves_setting_unchanged(app):
    controller, bridge = app
    previous = controller.settings["download_dir"]
    window = Mock()
    window.create_file_dialog.return_value = None
    bridge._window = lambda: window
    assert bridge.pick_setting_dir("download_dir")["cancelled"]
    assert controller.settings["download_dir"] == previous


def test_reimported_replacement_does_not_inherit_download_file_ownership(app):
    controller, bridge = app
    path, item = video(controller, Path(controller.settings["download_dir"]))
    row = download(controller, path, item)
    path.write_bytes(b"new-user-video")
    replacement = controller.import_files([str(path)])[0].item
    assert replacement["id"] == item["id"]
    assert replacement["original_content_sha256"] != replacement["content_sha256"]
    assert bridge.get_downloaded_videos()["items"][0]["delete_label"] == "从视频库移除"
    assert bridge.delete_video(item["id"])["ok"]
    assert path.read_bytes() == b"new-user-video"
    # Restart recovery must respect an intentional library removal.
    controller._recover_one_download(controller.downloads.get(row["id"]))
    assert controller.media.list_media() == []


def test_inflight_download_cannot_be_deleted_before_enqueue(app):
    controller, bridge = app
    path, item = video(controller, Path(controller.settings["download_dir"]))
    row = controller.downloads.create("https://www.bilibili.com/video/BV1flight", "video", "bilibili", {})
    for state in ("resolving", "downloading"):
        controller.downloads.transition(row["id"], state)
    controller.downloads.transition(row["id"], "imported", downloaded_path=str(path), media_id=item["id"])
    assert not bridge.delete_video(item["id"])["ok"]
    assert path.exists()


def test_preview_disappearance_does_not_fail_whole_video_library(app, tmp_path, monkeypatch):
    controller, bridge = app
    _, item = video(controller, tmp_path / "original")
    monkeypatch.setattr(bridge._preview_server(), "thumbnail_url", Mock(side_effect=FileNotFoundError()))
    data = bridge.get_downloaded_videos()
    assert data["ok"] and data["items"][0]["id"] == item["id"]
    assert data["items"][0]["available"] is False


def test_browser_download_uses_managed_copy_in_chosen_folder(app, tmp_path, monkeypatch):
    controller, bridge = app
    controller.save_settings({"download_dir": str(tmp_path / "chosen")})
    coordinator = DownloadCoordinator(controller)
    source, _ = video(controller, tmp_path / "chrome" / "FoilPage")
    # Remove test registration before exercising the browser ingestion path.
    controller.media.clear_media()
    monkeypatch.setattr("app.download_coordinator.validate_media_streams", lambda *a: None)
    row = controller.downloads.create("https://www.bilibili.com/video/BV1browser", "video", "bilibili",
        {"mode": "browser", "transcribe_after_download": False, "managed_download_root": str(tmp_path / "chosen")})
    coordinator.store.transition(row["id"], "resolving")
    coordinator.store.transition(row["id"], "awaiting_browser")
    result = coordinator.submit_local_file(str(source), transcribe=False, download_id=row["id"], validate_media=True)
    managed = Path(result["path"])
    assert managed.parent == tmp_path / "chosen" and managed.read_bytes() == source.read_bytes()
    assert bridge.delete_video(result["media_id"])["ok"]
    assert not managed.exists() and source.exists()


def test_cancel_during_browser_validation_never_imports_or_enqueues(app, tmp_path, monkeypatch):
    controller, bridge = app
    source, _ = video(controller, tmp_path / "chrome" / "声笺")
    controller.media.clear_media()
    coordinator = DownloadCoordinator(controller)
    row = controller.downloads.create("https://www.bilibili.com/video/BV1cancel", "video", "bilibili", {"mode": "browser"})
    for status in ("resolving", "awaiting_browser"):
        coordinator.store.transition(row["id"], status)
    def validate(*_):
        coordinator.store.request_cancel(row["id"])
    monkeypatch.setattr("app.download_coordinator.validate_media_streams", validate)
    result = coordinator.submit_local_file(str(source), transcribe=True, download_id=row["id"], validate_media=True)
    assert result["job_id"] is None and controller.queue.list_jobs() == []
    assert controller.media.list_media() == [] and source.exists()


def test_remove_missing_videos_cleans_only_missing_records_and_preserves_jobs(app, tmp_path):
    controller, bridge = app
    live_path, live_item = video(controller, tmp_path / "live", content=b"live-video-bytes")
    gone_path, gone_item = video(controller, tmp_path / "gone", content=b"gone-video-bytes")
    enq = controller.enqueue_media([gone_item["id"]])
    job = controller.queue.claim_next("missing-fixture")
    assert job is not None and job["id"] == enq.created[0]
    raw_file = tmp_path / "out" / "done_raw.md"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_text("已转写文稿", encoding="utf-8")
    controller.queue.save_manifest(
        {
            "job_id": job["id"], "source_path": job["source_path"], "source_sha256": "gone-sha",
            "backend": "local", "model": "tiny", "language": "zh", "duration_sec": 5.0,
            "raw_path": str(raw_file), "final_path": str(raw_file),
            "content_mode": "raw", "prompt_version": "v1", "created_at": job["created_at"],
            "source_title": "已转写文稿",
        },
        worker_id="missing-fixture",
    )
    gone_path.unlink()
    res = bridge.remove_missing_videos()
    assert res["ok"] is True and res["removed"] == 1 and res["skipped"] == 0
    assert [entry["id"] for entry in res["items"]] == [live_item["id"]]
    assert live_path.exists()
    assert controller.queue.get_job(job["id"]) is not None


def test_relink_video_and_transcribe_video(app, tmp_path):
    controller, bridge = app
    orig_path, item = video(controller, tmp_path / "src", content=b"clip-video-bytes")
    relocated = tmp_path / "moved" / "clip.mp4"
    relocated.parent.mkdir(parents=True, exist_ok=True)
    relocated.write_bytes(orig_path.read_bytes())
    orig_path.unlink()
    relinked = bridge.relink_video(item["id"], str(relocated))
    assert relinked["ok"] is True and relinked["new_path"] == str(relocated.resolve())
    assert relinked["items"][0]["available"] is True
    # Guest mode allows local video transcription without cloud login.
    queued = bridge.transcribe_video(item["id"])
    assert queued["ok"] is True, queued
    assert len(queued["created"]) == 1


def test_batch_transcribe_and_batch_delete_videos(app, tmp_path):
    controller, bridge = app
    _, item_a = video(controller, tmp_path / "a", content=b"video-a")
    _, item_b = video(controller, tmp_path / "b", content=b"video-b")
    _, item_c = video(controller, tmp_path / "c", content=b"video-c")
    res = bridge.batch_transcribe_videos([item_a["id"], item_b["id"], "missing-id"])
    assert res["ok"] is True and len(res["created"]) == 2 and res["failed"] == 1
    # Active (pending) videos are protected from deletion while idle video c is deleted.
    del_res = bridge.batch_delete_videos([item_a["id"], item_c["id"]])
    assert del_res["ok"] is True and del_res["removed"] == 1 and del_res["skipped"] == 1
    remaining_ids = {entry["id"] for entry in bridge.get_downloaded_videos()["items"]}
    assert remaining_ids == {item_a["id"], item_b["id"]}


def test_export_documents_zip_markdown_and_plain_text(app, tmp_path):
    import zipfile

    controller, bridge = app
    _, item = video(controller, tmp_path / "exp", content=b"video-export")
    enq = controller.enqueue_media([item["id"]])
    job = controller.queue.claim_next("export-fixture")
    assert job is not None and job["id"] == enq.created[0]
    out_dir = Path(controller.settings["output_dir"]) / job["id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    final_file = out_dir / "doc_final.md"
    distill_file = out_dir / "doc_distill.md"
    final_file.write_text("# 一级标题\n\n这是**加粗**和[链接](https://example.com)正文。\n", encoding="utf-8")
    distill_file.write_text("## 精华要点\n- 第一条\n- 第二条\n", encoding="utf-8")
    controller.queue.save_manifest(
        {
            "job_id": job["id"], "source_path": job["source_path"], "source_sha256": "exp-sha",
            "backend": "local", "model": "tiny", "language": "zh", "duration_sec": 12.0,
            "raw_path": str(final_file), "final_path": str(final_file),
            "distill_path": str(distill_file), "distill_mode": "essence",
            "content_mode": "raw", "prompt_version": "v1", "created_at": job["created_at"],
            "source_title": "测试导出文稿",
        },
        worker_id="export-fixture",
    )
    md_zip = tmp_path / "export_md.zip"
    res_md = bridge.export_documents_zip([f"job:{job['id']}"], str(md_zip), plain_text=False)
    assert res_md["ok"] is True and res_md["count"] == 2
    with zipfile.ZipFile(md_zip) as zf:
        names = set(zf.namelist())
        assert "测试导出文稿.md" in names and "测试导出文稿_精简稿.md" in names
        assert "**加粗**" in zf.read("测试导出文稿.md").decode("utf-8")

    txt_zip = tmp_path / "export_txt.zip"
    res_txt = bridge.export_documents_zip([], str(txt_zip), plain_text=True)
    assert res_txt["ok"] is True and res_txt["count"] == 2
    with zipfile.ZipFile(txt_zip) as zf:
        plain = zf.read("测试导出文稿.txt").decode("utf-8")
        assert "**" not in plain and "# " not in plain
        assert "一级标题" in plain and "加粗" in plain and "链接" in plain


def test_download_and_launch_update_guards_untrusted_url_and_sha_mismatch(app, monkeypatch):
    import io
    import urllib.request

    _, bridge = app
    bad_host = bridge.download_and_launch_update("https://evil.example/FoilPage-Setup-1.0.0.exe")
    assert bad_host["ok"] is False and "受信任" in bad_host["error"]
    bad_ext = bridge.download_and_launch_update(
        "https://github.com/Ansel-Poiesis/FoilPage/releases/download/v0.1.8/script.bat"
    )
    assert bad_ext["ok"] is False

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=45: _FakeResp(b"fake-installer-bytes"))
    mismatch = bridge.download_and_launch_update(
        "https://github.com/Ansel-Poiesis/FoilPage/releases/download/v0.1.8/FoilPage-Setup-0.1.8.exe",
        expected_sha256="0" * 64,
    )
    assert mismatch["ok"] is False and "SHA-256" in mismatch["error"]


def test_large_video_delete_skips_full_hash_when_stat_unchanged_and_batch_rebuilds_once(app, monkeypatch):
    import engine.media_store as media_store_mod

    controller, bridge = app
    dl_dir = Path(controller.settings["download_dir"])
    dl_dir.mkdir(parents=True, exist_ok=True)
    # 1) Untouched >8 MiB managed video skips full SHA-256 read on delete.
    big = dl_dir / "big_video.mp4"
    big.write_bytes(b"\x00" * (9 * 1024 * 1024))
    item = controller.media.import_file(str(big)).item
    download(controller, big, item)

    hash_calls = []
    real_sha = media_store_mod._sha256
    monkeypatch.setattr(media_store_mod, "_sha256", lambda p, **k: hash_calls.append(p) or real_sha(p, **k))
    res = bridge.delete_video(item["id"])
    assert res["ok"] is True and not big.exists()
    assert hash_calls == [], "unchanged >8 MiB video must not re-hash entire file before unlink"

    # 2) Modified >8 MiB video (different size) is immediately refused and preserved.
    big2 = dl_dir / "big_video2.mp4"
    big2.write_bytes(b"\x01" * (9 * 1024 * 1024))
    item2 = controller.media.import_file(str(big2)).item
    download(controller, big2, item2)
    big2.write_bytes(b"\x02" * (9 * 1024 * 1024 + 128))
    hash_calls.clear()
    refused = bridge.delete_video(item2["id"])
    assert refused["ok"] is False and big2.exists()
    assert hash_calls == [], "size mismatch should reject via stat without full hash read"

    # 3) batch_delete_videos rebuilds catalog once instead of per item.
    ids = []
    for i in range(4):
        p = dl_dir / f"batch_{i}.mp4"
        p.write_bytes(f"batch-video-{i}".encode())
        m = controller.media.import_file(str(p)).item
        download(controller, p, m)
        ids.append(m["id"])
    build_calls = []
    real_build = bridge._build_downloaded_videos_locked
    monkeypatch.setattr(
        bridge, "_build_downloaded_videos_locked",
        lambda **kw: build_calls.append(kw) or real_build(**kw),
    )
    batch_res = bridge.batch_delete_videos(ids)
    assert batch_res["ok"] is True and batch_res["removed"] == 4
    assert len(build_calls) == 1 and build_calls[0].get("skip_scan") is True
