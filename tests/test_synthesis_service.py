# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for cross-document synthesis, batch corpus archiving, and Bridge/MCP wiring."""
from __future__ import annotations

import time
from unittest import mock

import pytest

from app.bridge import Bridge
from app.controller import AppController
from app.synthesis_service import synthesize_documents
from engine.settings import SettingsStore
from test_queue_store import _job, _manifest


def _seed_done_doc(controller: AppController, out_root, job_id: str, title: str, body: str) -> None:
    job_dir = out_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    raw_path = job_dir / f"{job_id}_raw.md"
    final_path = job_dir / f"{job_id}_文章.md"
    raw_path.write_text(body, encoding="utf-8")
    final_path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
    job = _job(job_id)
    job["source_title"] = title
    job["output_dir"] = str(out_root)
    controller.queue.enqueue(job)
    controller.queue.claim_next("worker-test")
    manifest = _manifest(job_id)
    manifest.update({
        "raw_path": str(raw_path),
        "final_path": str(final_path),
        "source_title": title,
        "verify_verdict": "pass",
        "verify_score": 95,
    })
    controller.queue.save_manifest(manifest, worker_id="worker-test")


def test_synthesize_documents_modes_and_validation():
    docs = [
        {"task_id": "job:a", "title": "视频甲", "tags": ["AI"], "duration_sec": 120, "text": "观点一：算力成本每年下降 50%。"},
        {"task_id": "job:b", "title": "视频乙", "tab": "raw", "tags": ["工程"], "duration_sec": 180, "text": "观点二：推理延迟更影响体验。"},
    ]
    settings = {"agent_billing_mode": "byok", "agent_api_key": "test-key", "agent_model": "test-model"}

    with pytest.raises(ValueError, match="至少需要 2"):
        synthesize_documents([docs[0]], settings)
    with pytest.raises(ValueError, match="最多支持 10"):
        synthesize_documents(docs * 6, settings)
    with pytest.raises(ValueError, match="不支持"):
        synthesize_documents(docs, settings, mode="unknown")
    with pytest.raises(ValueError, match="具体问题"):
        synthesize_documents(docs, settings, mode="qa", question="")

    captured: list[list[dict]] = []

    def fake_chat(_settings, messages, **_kwargs):
        captured.append(messages)
        return "# 算力与延迟跨篇对比\n\n## 核心共识\n\n《视频甲》与《视频乙》均关注推理效率。"

    with mock.patch("app.synthesis_service.chat_completion", side_effect=fake_chat):
        res = synthesize_documents(docs, settings, mode="compare")
    assert res["mode"] == "compare"
    assert res["doc_count"] == 2
    assert res["title"] == "算力与延迟跨篇对比"
    assert res["source_titles"] == ["视频甲", "视频乙"]
    assert res["source_refs"] == [
        {"id": "job:a", "title": "视频甲", "tab": "final"},
        {"id": "job:b", "title": "视频乙", "tab": "raw"},
    ]
    assert "【资料 1】《视频甲》" in captured[0][1]["content"]
    assert "【资料 2】《视频乙》" in captured[0][1]["content"]

    with mock.patch("app.synthesis_service.chat_completion", return_value="## 回答\n\n仅根据《视频甲》，成本每年下降 50%。"):
        qa_res = synthesize_documents(docs, settings, mode="qa", question="成本降幅多少？")
    assert qa_res["markdown"].startswith("# 跨篇联合问答（2 篇）")
    assert "50%" in qa_res["markdown"]


def test_bridge_batch_archive_and_async_synthesis_roundtrip(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    bridge = Bridge(controller, None, store, lambda: None, lambda: None)
    try:
        out_root = tmp_path / "data" / "output"
        _seed_done_doc(controller, out_root, "aaaa1111bbbb", "测试视频一", "第一篇正文内容。")
        _seed_done_doc(controller, out_root, "cccc2222dddd", "测试视频二", "第二篇正文内容。")

        # Batch archive requires configured directory first.
        unconf = bridge.batch_archive_to_corpus(["job:aaaa1111bbbb", "job:cccc2222dddd"])
        assert unconf["ok"] is False
        assert unconf["code"] == "archive_dir_unconfigured"

        archive_dir = tmp_path / "corpus_out"
        controller.save_settings({
            "knowledge_archive_dir": str(archive_dir),
            "agent_api_key": "test-key",
            "agent_model": "test-model",
        })

        batch_res = bridge.batch_archive_to_corpus(["job:aaaa1111bbbb", "job:cccc2222dddd"])
        assert batch_res["ok"] is True
        assert batch_res["archived"] == 2
        assert batch_res["failed"] == 0
        assert len(list(archive_dir.glob("*.md"))) == 2

        with mock.patch(
            "app.synthesis_service.chat_completion",
            return_value="# 两篇对比报告\n\n## 核心共识\n\n《测试视频一》与《测试视频二》一致。",
        ):
            started = bridge.synthesize_documents(
                ["job:aaaa1111bbbb", "job:cccc2222dddd"], mode="brief", question="聚焦核心结论",
            )
            assert started["ok"] is True
            assert started["count"] == 2
            deadline = time.monotonic() + 5.0
            status = bridge.get_synthesis_status()
            while status.get("running") and time.monotonic() < deadline:
                time.sleep(0.05)
                status = bridge.get_synthesis_status()

        assert status["status"] == "done"
        assert status["title"] == "两篇对比报告"
        assert "测试视频一" in status["markdown"]

        saved_synth = bridge.archive_synthesis_to_corpus(
            status["title"], status["markdown"], status["source_titles"],
        )
        assert saved_synth["ok"] is True
        synth_file = archive_dir / saved_synth["filename"]
        assert synth_file.is_file()
        assert 'tags: ["联合提炼"]' in synth_file.read_text(encoding="utf-8")
    finally:
        bridge.close_postprocessing()
        controller.close()
