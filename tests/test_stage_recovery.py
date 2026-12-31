# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Preserve completed stages and check explicit retry boundaries in an isolated library."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.agent_service import batch_apply_agent_translation
from app.bridge import Bridge
from app.controller import AppController
from app.download_coordinator import DownloadCoordinator
from app.worker import Worker
from engine.contracts import EngineError
from engine.download_store import DownloadStateError
from engine.settings import SettingsStore
from test_text_output_deletion import _complete


@pytest.fixture
def fixture(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "profile")
    with closing(AppController(store)) as controller:
        coordinator = DownloadCoordinator(controller)
        bridge = Bridge(controller, SimpleNamespace(running=False), store, lambda: None, lambda: None)
        try:
            yield controller, coordinator, bridge
        finally:
            coordinator.stop()


def test_requeue_and_retranscribe_preserve_skip_ids_across_controllers(fixture, tmp_path):
    first, _, _ = fixture
    source = tmp_path / "speech.wav"
    source.write_bytes(b"synthetic")
    media_id = first.import_files([str(source)])[0].item["id"]
    previous = first.enqueue_media([media_id]).created[0]
    first.cancel_jobs([previous])
    with closing(AppController(first.settings_store)) as second:
        fresh = second.retranscribe_jobs([previous, previous], mode="raw")
        assert len(fresh.created) == 1 and fresh.skipped == [previous]
        assert first.requeue_jobs([previous]) == []
        assert first.enqueue_media([media_id]).skipped == [media_id]
        assert first.retranscribe_jobs([previous]).skipped == [previous]
        assert [row["id"] for row in first.queue.list_jobs("queued")] == fresh.created
        second.cancel_jobs(fresh.created)
        assert first.requeue_jobs([previous]) == [previous]


def test_model_wait_groups_new_siblings_and_preserves_their_explicit_choice(fixture, tmp_path):
    from model_cache_fixture import create_model_cache

    controller, _, bridge = fixture
    root = tmp_path / "cache"
    controller.save_settings({"model_dir": str(root), "whisper_model": "small"})
    media = []
    for index in range(2):
        source = tmp_path / f"speech-{index}.wav"
        source.write_bytes(f"synthetic-{index}".encode())
        media.append(controller.import_files([str(source)])[0].item["id"])
    ids = controller.enqueue_media(media).created
    assert len(ids) == 2
    # A different model was already selected before these older jobs ran.
    create_model_cache(root, "tiny")
    controller.save_settings({"whisper_model": "tiny"})
    runner = Worker(controller.queue, settings_store=controller.settings_store)
    with patch("run_engine.run", side_effect=EngineError("model_missing", "missing")) as run:
        assert runner.step()
        assert not runner.step()
        assert run.call_count == 1
    rows = bridge.get_tasks()
    assert {row["task_id"] for row in rows} == {"job:" + job for job in ids}
    assert all(row["status"] == "queued" and row["error_details"]["code"] == "model_missing"
               and row["error_details"]["model"] == "small" for row in rows)
    assert all(controller.queue.get_job(job)["attempts"] == 0 for job in ids)
    assert controller.queue.waiting_models() == [("small", "tiny")]
    create_model_cache(root, "small")
    assert runner._claim_next("resumed")["whisper_model"] == "small"
    assert controller.queue.claim_next("peer")["whisper_model"] == "small"
    assert not controller.queue.waiting_models()


def failed_download(fixture, code="no_speech", *, legacy=False, content=b"local video"):
    controller, coordinator, _ = fixture
    dl = coordinator.submit("https://www.bilibili.com/video/BV1stages", title="本地素材",
                            options={"transcribe_after_download":True, "client_request_id":"fixture-stages-00000001"})
    source = Path(controller.settings["download_dir"]) / "fixture.mp4"
    source.write_bytes(content)
    media = controller.import_files([str(source)])[0].item
    job = controller.enqueue_media([media["id"]]).created[0]
    for status in ("resolving", "downloading"):
        coordinator.store.transition(dl["id"], status)
    coordinator.store.transition(dl["id"], "imported", downloaded_path=str(source), media_id=media["id"],
                                 options={**dl["options"], "download_content_sha256":media["content_sha256"]})
    coordinator.store.transition(dl["id"], "queued", job_id=job)
    assert controller.queue.claim_next("demo")["id"] == job
    controller.queue.update_status(job, "failed", {"code":code, "message":"本地识别失败"}, worker_id="demo")
    if legacy:
        coordinator.store.transition(dl["id"], "failed", error={"code":code, "message":"失败", "retryable":True})
    else:
        coordinator.refresh_linked_jobs(dl["id"])
    return dl["id"], job, source


@pytest.mark.parametrize("code", ["no_speech", "suspected_noise", "repetitive_hallucination", "unexpected"])
def test_failed_asr_keeps_download_receipt_and_keep_action_is_durable(fixture, code):
    controller, coordinator, bridge = fixture
    dl, job, source = failed_download(fixture, code)
    item = coordinator.get(dl)
    assert item["status"] == "done" and item["transcription_error"]
    assert controller.downloads.get(dl)["downloaded_path"] == str(source)
    row, = bridge.get_tasks()
    assert row["task_id"] == "job:" + job and row["download_saved"] and row["can_keep_download"]
    assert row["platform"] == "bilibili" and row["error_details"]["code"] == code
    result = bridge.resolve_failed_transcription("job:" + job, "keep")
    assert result == {"ok":True, "task_id":"dl:" + dl}
    assert not bridge.resolve_failed_transcription("job:" + job, "retry")["ok"]
    assert controller.queue.get_job(job)["archived"]
    assert controller.queue.get_job(job)["error"]["code"] == code
    item = controller.downloads.get(dl)
    assert item["status"] == "done" and not item["options"]["transcribe_after_download"] and not item["job_id"]
    assert controller.downloads.accepted_transcription_intent("fixture-stages-00000001", item)
    with closing(AppController(controller.settings_store)) as reopened:
        row, = reopened.task_rows()
        assert row["kind"] == "download" and row["task_id"] == dl
        assert len(reopened.queue.list_jobs()) == 1
        assert source.read_bytes() == b"local video"


def test_retry_legacy_failure_is_atomic_single_flight_and_never_calls_paid_stages(fixture):
    controller, coordinator, bridge = fixture
    dl, job, source = failed_download(fixture, legacy=True)
    with pytest.raises(DownloadStateError):
        coordinator.retry(dl)
    with patch("engine.queue_store.QueueStore._insert_queued", side_effect=sqlite3.OperationalError("fixture")):
        assert not bridge.resolve_failed_transcription("job:" + job, "retry")["ok"]
    assert not controller.queue.get_job(job)["archived"]
    assert controller.downloads.get(dl)["job_id"] == job
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: bridge.resolve_failed_transcription("job:" + job, "retry"), range(2)))
    assert sum(r["ok"] for r in results) == 1
    queued = next(r["task_id"][4:] for r in results if r["ok"])
    item = controller.downloads.get(dl)
    assert item["status"] == "queued" and item["job_id"] == queued and not item["error"]
    assert controller.queue.get_job(queued)["body_enabled_override"] is False
    assert len(controller.downloads.list()) == 1 and len(controller.queue.list_jobs()) == 2
    out = Path(controller.settings["output_dir"]) / queued
    out.mkdir()
    raw = out / "fixture_raw.md"
    raw.write_text("本地转写", encoding="utf-8")
    result = {"job_id":queued, "source_path":str(source), "source_sha256":None, "backend":"local",
              "model":"tiny", "language":"zh", "duration_sec":1.0, "content_mode":"raw",
              "raw_path":str(raw), "final_path":str(raw), "created_at":"2026-01-01T00:00:00", "prompt_version":"v1"}
    settings = {"agent_enabled":True, "title_optimization_enabled":True, "agent_verify_enabled":True}
    with (patch("run_engine.run", return_value=result) as asr,
          patch("app.agent_service.apply_agent_translation") as body,
          patch("app.agent_service.apply_title_optimization") as title,
          patch("app.agent_service.apply_agent_verification") as verify):
        assert Worker(controller.queue, worker_id="fixture", agent_settings=settings).step()
        asr.assert_called_once()
        body.assert_not_called()
        title.assert_not_called()
        verify.assert_not_called()
    assert controller.queue.get_job(queued)["status"] == "done"
    assert coordinator.get(dl)["status"] == "done"
    assert source.read_bytes() == b"local video"


def test_missing_or_replaced_media_is_never_accepted_or_removed(fixture):
    controller, coordinator, bridge = fixture
    dl, job, source = failed_download(fixture)
    source.write_bytes(b"other video")
    for action in ("keep", "retry"):
        assert not bridge.resolve_failed_transcription("job:" + job, action)["ok"]
    Worker._delete_downloaded_source(str(source), controller.settings)
    assert source.read_bytes() == b"other video"
    source.unlink()
    coordinator.store.transition(dl, "done", downloaded_path=None)
    row, = bridge.get_tasks()
    assert row["platform"] == "bilibili" and row["download_saved"] is False
    assert not row["can_keep_download"]
    assert not bridge.resolve_failed_transcription("job:" + job, "retry")["ok"]
    assert not controller.queue.get_job(job)["archived"]


def test_large_replacement_with_matching_size_and_mtime_is_never_retried_or_deleted(fixture):
    controller, _, bridge = fixture
    size = 8 * 1024 * 1024 + 1
    _, job, source = failed_download(fixture, content=b"x" * size)
    before = source.stat()
    source.write_bytes(b"z" * size)
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    for action in ("keep", "retry"):
        assert not bridge.resolve_failed_transcription("job:" + job, action)["ok"]
    Worker._delete_downloaded_source(str(source), controller.settings)
    assert source.is_file()
    assert not controller.queue.get_job(job)["archived"]


def test_cleanup_respects_local_imports_inside_the_download_folder_and_last_transcript(fixture):
    controller, _, _ = fixture
    _, _, owned = failed_download(fixture)
    original = owned.with_name("imported.mp4")
    original.write_bytes(b"original file")
    controller.import_files([str(original)])
    Worker._delete_downloaded_source(str(original), controller.settings)
    assert original.is_file()
    Worker._delete_downloaded_source(str(owned), controller.settings)
    assert not owned.exists()
    raw = Path(controller.settings["output_dir"]) / "only_raw.md"
    raw.write_text("唯一原稿", encoding="utf-8")
    Worker._delete_process_files({"raw_path":str(raw), "final_path":str(raw.with_name("missing.md"))})
    assert raw.is_file()
    final = raw.with_name("empty.md")
    final.write_text("  ", encoding="utf-8-sig")
    Worker._delete_process_files({"raw_path": str(raw), "final_path": str(final)})
    assert raw.is_file()


def test_invalid_title_target_does_not_start_billable_request(tmp_path):
    from app.agent_service import apply_title_optimization
    raw = tmp_path / "sample_raw.md"
    raw.write_text("本地原稿", encoding="utf-8")
    manifest = {"raw_path": str(raw), "final_path": str(tmp_path / "missing.md")}
    with patch("engine.title_optimizer.optimize_title") as request:
        result = apply_title_optimization(manifest, {"title_optimization_enabled": True}, write_manifest_file=False)
        assert result["title_status"] == "skipped"
        request.assert_not_called()


def test_only_unprocessed_asr_copy_can_stand_in_for_missing_raw(tmp_path):
    from app.agent_service import _raw_transcript_text
    raw, final = tmp_path / "sample_raw.md", tmp_path / "sample.md"
    final.write_text("原始文稿", encoding="utf-8")
    manifest = {"raw_path": str(raw), "final_path": str(final), "content_mode": "raw", "body_status": "pending"}
    assert _raw_transcript_text(manifest, None) == "原始文稿"
    with pytest.raises(FileNotFoundError):
        _raw_transcript_text({**manifest, "content_mode": "article"}, None)
    final.rename(tmp_path / "other.md")
    with pytest.raises(FileNotFoundError):
        _raw_transcript_text({**manifest, "final_path": str(tmp_path / "other.md")}, None)


def test_cleanup_preserves_other_work_and_original_audio(tmp_path):
    raw, final = tmp_path / "sample_raw.md", tmp_path / "sample.md"
    original, note, other = tmp_path / "sample.wav", tmp_path / "notes.md", tmp_path / "other.wav"
    for file in (raw, final, original, note, other):
        file.write_text("fixture", encoding="utf-8")
    Worker._delete_process_files({"raw_path": str(raw), "final_path": str(final), "source_path": str(original)})
    assert all(file.exists() for file in (raw, final, original, note, other))


def test_title_success_after_body_failure_keeps_source(fixture):
    controller, _, _ = fixture
    job, *_ = _complete(controller)
    settings = {"title_optimization_enabled": True, "delete_source_after_translation": True, "agent_billing_mode": "byok"}
    with (patch("app.agent_service.apply_agent_translation", side_effect=RuntimeError),
          patch("app.agent_service.apply_title_optimization", side_effect=lambda m, *a, **k: {**m, "title_status": "done"}) as title,
          patch("app.worker.Worker._delete_downloaded_source") as delete):
        assert batch_apply_agent_translation([job], controller.queue, settings, delete_source=True)["failed"] == 1
        title.assert_called_once()
        delete.assert_not_called()


@pytest.mark.parametrize("stage,kept", [("body","title"), ("title","body")])
def test_explicit_refinement_retries_only_the_failed_stage_and_preserves_billing(fixture, stage, kept):
    controller, _, bridge = fixture
    job, _, _, manifest = _complete(controller)
    manifest.update(body_enabled_snapshot=True, title_enabled_snapshot=True)
    manifest.update({stage+"_status":"skipped", stage+"_error_code":"agent_failed", stage+"_error":"处理未完成",
                     kept+"_status":"done", kept+"_usage_units":7, kept+"_request_count":1})
    controller.queue.replace_manifest(manifest)
    row, = bridge.get_tasks()
    assert row["retry_stage"] == stage and row["readable_tab"] == "raw"
    assert row["error_details"]["diagnostic"]["transcript_preserved"]
    assert not bridge.retry_refinement_stage("job:" + job, kept)["ok"]
    settings = {"_retry_refinement_stage":stage, "agent_enabled":True, "title_optimization_enabled":True,
                "agent_verify_enabled":True, "agent_billing_mode":"byok", "delete_source_after_translation":True}
    selected = Mock(side_effect=lambda data, *_a, **_k: {**data, stage+"_status":"done"})
    other = Mock(side_effect=AssertionError("completed stage must not run again"))
    with (patch("app.agent_service.apply_agent_translation", selected if stage == "body" else other),
          patch("app.agent_service.apply_title_optimization", selected if stage == "title" else other),
          patch("app.agent_service.apply_agent_verification", other),
          patch("app.worker.Worker._delete_downloaded_source") as delete):
        assert batch_apply_agent_translation([job], controller.queue, settings, delete_source=True)["done"] == 1
        assert delete.call_count == int(stage == "body")
        assert batch_apply_agent_translation([job], controller.queue, settings)["skipped"] == 1
        selected.assert_called_once()
        other.assert_not_called()
    updated = controller.queue.get_manifest(job)
    assert updated[kept + "_usage_units"] == 7 and updated[kept + "_request_count"] == 1
    assert not bridge.get_tasks()[0]["retry_stage"]
    assert Path(updated["raw_path"]).is_file()
