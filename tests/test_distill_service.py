# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Secondary AI distillation (essence extraction & target-length rewrite) tests."""
from __future__ import annotations

import time
from pathlib import Path
from unittest import mock

from account_auth_fixtures import grant_account
from app.bridge import Bridge
from app.controller import AppController
from app.distill_service import distill_article
from engine.settings import SettingsStore


def _make_done_job(tmp_path: Path, *, include_raw: bool = True, include_final: bool = True):
    store = SettingsStore(base_dir=tmp_path / "data")
    grant_account(store, store.base_dir)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    store.update(
        output_dir=str(out_dir),
        agent_enabled=True,
        agent_billing_mode="byok",
        agent_api_key="sk-fixture-key",
        agent_model="gpt-4o-mini",
    )
    controller = AppController(store)
    video_path = tmp_path / "removed.mp4"
    video_path.write_bytes(b"fake-video-content")
    item = controller.media.import_file(str(video_path)).item
    enq = controller.enqueue_media([item["id"]])
    job = controller.queue.claim_next("distill-fixture")
    assert job is not None and job["id"] == enq.created[0]
    # Remove source video immediately to verify distill works without original video.
    video_path.unlink()

    job_dir = out_dir / "示例演讲"
    job_dir.mkdir(parents=True, exist_ok=True)
    raw_path = job_dir / "示例演讲_raw.md"
    final_path = job_dir / "示例演讲.md"
    raw_path.write_text("今天讲三个核心观点：第一成本下降 40%，第二效率翻倍，第三长期复利。", encoding="utf-8")
    if include_final:
        final_path.write_text("# 示例演讲\n\n完整整理稿原文内容，保留不能被覆盖。", encoding="utf-8")
    manifest = {
        "job_id": job["id"],
        "source_path": job["source_path"],
        "source_sha256": "distill-fixture-sha",
        "backend": "local",
        "model": "tiny",
        "language": "zh",
        "duration_sec": 12.0,
        "raw_path": str(raw_path),
        "final_path": str(final_path) if include_final else "",
        "content_mode": "raw",
        "prompt_version": "v1",
        "created_at": job["created_at"],
        "source_title": "示例演讲",
        "original_source_title": "示例演讲",
    }
    controller.queue.save_manifest(manifest, worker_id="distill-fixture")
    if not include_raw:
        raw_path.unlink()
    bridge = Bridge(controller, mock.Mock(), store, lambda: None, lambda: None)
    return store, controller, bridge, job["id"], raw_path, final_path


def test_distill_essence_and_rewrite_length_preserve_original_and_allow_editing(tmp_path):
    _store, controller, bridge, job_id, _raw_path, final_path = _make_done_job(tmp_path)
    try:
        original_final = final_path.read_text(encoding="utf-8")
        with mock.patch("app.distill_service.chat_completion", return_value="## 核心结论\n\n成本下降 40% 且效率翻倍。\n\n## 关键要点\n\n- **成本**：下降 40%"):
            res = bridge.distill_text(f"job:{job_id}", mode="essence")
            assert res["ok"] is True and res["started"] is True
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = bridge.get_distill_status(f"job:{job_id}")
                if not status.get("running") and status.get("status") == "done":
                    break
                time.sleep(0.05)
            assert status["status"] == "done" and status["has_distill"] is True
        # Original edited article must remain untouched.
        assert final_path.read_text(encoding="utf-8") == original_final

        docs = bridge.get_documents()
        assert docs[0]["has_distill"] is True and docs[0]["distill_mode"] == "essence"

        read = bridge.get_reader(f"job:{job_id}", tab="distill")
        assert read["ok"] is True and "核心结论" in read["text"] and read["revision"]

        saved = bridge.update_reader_text(f"job:{job_id}", "distill", "# 示例演讲\n\n手动微调精简稿\n", read["revision"])
        assert saved["ok"] is True
        assert "手动微调精简稿" in bridge.get_reader(f"job:{job_id}", tab="distill")["text"]

        # Rewrite to target word count works and replaces previous distill file without touching final_path.
        captured_prompts = []

        def fake_chat(_settings, messages, **_kwargs):
            captured_prompts.append(messages)
            return "## 800 字重写\n\n改写后的精简文章。"

        with mock.patch("app.distill_service.chat_completion", side_effect=fake_chat):
            res2 = bridge.distill_text(f"job:{job_id}", mode="rewrite_length", target_chars=800, profile="knowledge", instruction="突出数据")
            assert res2["ok"] is True
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = bridge.get_distill_status(f"job:{job_id}")
                if not status.get("running") and status.get("run_id") == res2["run_id"]:
                    break
                time.sleep(0.05)
            assert status["status"] == "done" and status["mode"] == "rewrite_length" and status["target_chars"] == 800
        assert "800 字" in captured_prompts[0][0]["content"]
        assert "突出数据" in captured_prompts[0][1]["content"]
        assert final_path.read_text(encoding="utf-8") == original_final

        # Multi-version history keeps both versions readable and cleans all of them on text deletion.
        latest_read = bridge.get_reader(f"job:{job_id}", tab="distill")
        assert latest_read["ok"] is True
        versions = latest_read.get("distill_versions") or []
        assert len(versions) == 2
        assert versions[0]["mode"] == "rewrite_length" and versions[1]["mode"] == "essence"
        older_read = bridge.get_reader(f"job:{job_id}", tab="distill", version_id=versions[1]["run_id"])
        assert older_read["ok"] is True and "手动微调精简稿" in older_read["text"]
        # Missing explicit history IDs must never select or modify the newest file.
        missing = bridge.get_reader(f"job:{job_id}", tab="distill", version_id="removed")
        assert missing["ok"] is False and missing["code"] == "version_missing"
        assert not bridge.update_reader_text(f"job:{job_id}", "distill", "不可写入", version_id="removed")["ok"]
        for entry in versions:
            selected = bridge.get_reader(job_id, "distill", version_id=entry["run_id"])
            changed = selected["text"] + "本版修订"
            assert bridge.update_reader_text(job_id, "distill", changed, selected["revision"], entry["run_id"])["ok"]
            assert bridge.get_reader(job_id, "distill", version_id=entry["run_id"])["text"] == changed
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_distill_falls_back_to_final_when_raw_deleted_and_validates_target_chars(tmp_path):
    _store, controller, bridge, job_id, _raw_path, _final_path = _make_done_job(tmp_path, include_raw=False, include_final=True)
    try:
        bad = bridge.distill_text(f"job:{job_id}", mode="rewrite_length", target_chars=20)
        assert bad["ok"] is False and "100" in bad["error"]

        manifest = controller.queue.get_manifest(job_id)
        settings = dict(controller.settings)
        with mock.patch("app.distill_service.chat_completion", return_value="## 核心结论\n\n来自整理稿降级提炼。"):
            updated = distill_article(manifest, settings, mode="essence")
        assert updated["distill_source_tab"] == "final"
        assert Path(updated["distill_path"]).is_file()
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_selection_distill_only_sends_excerpt_and_preserves_full_source(tmp_path):
    _store, controller, bridge, job_id, raw_path, final_path = _make_done_job(tmp_path)
    try:
        original = (raw_path.read_bytes(), final_path.read_bytes())
        with mock.patch("app.distill_service.chat_completion", return_value="## 选段摘要") as chat:
            assert not bridge.distill_text(job_id, selection="  ")["ok"]
            chat.assert_not_called()
            excerpt = "第一成本下降 40%"
            assert bridge.distill_text(job_id, selection=excerpt)["ok"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and bridge.get_distill_status(job_id)["running"]:
                time.sleep(0.05)
            assert bridge.get_distill_status(job_id)["status"] == "done"
            chat.assert_called_once()
            prompt = chat.call_args.args[1][-1]["content"]
            assert prompt.endswith(excerpt) and "第二效率翻倍" not in prompt
            assert "示例演讲" not in prompt and "完整整理稿原文内容" not in prompt
            data = bridge.get_reader("job:" + job_id, "distill")
            assert data["distill_source_tab"] == data["distill_versions"][0]["source_tab"] == "selection"
            assert (raw_path.read_bytes(), final_path.read_bytes()) == original
    finally:
        bridge.close_postprocessing()
        controller.close()
