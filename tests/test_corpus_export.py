# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for one-click YAML-frontmatter corpus archiving."""
from __future__ import annotations

import pytest

from app.bridge import Bridge
from app.controller import AppController
from app.corpus_export import export_document_to_corpus
from engine.settings import SettingsStore
from test_queue_store import _job, _manifest


def test_export_document_to_corpus_frontmatter_and_idempotency(tmp_path):
    target_dir = tmp_path / "corpus"
    first = export_document_to_corpus(
        target_dir,
        title="AI 模型对比: 2026/深度解析?",
        markdown="# AI 模型对比\n\n正文内容。",
        metadata={
            "job_id": "job123456",
            "created_at": "2026-12-25T10:00:00",
            "source_title": "原始视频标题",
            "source_url": "https://example.com/watch?v=1",
            "duration_sec": 125.4,
            "tags": ["AI", "评测"],
            "verify_verdict": "pass",
            "verify_score": 96,
            "speaker_count": 2,
        },
    )
    assert first.is_file()
    assert first.name.startswith("2026-12-25-")
    assert ":" not in first.name and "?" not in first.name
    content = first.read_text(encoding="utf-8")
    assert content.startswith("---\n")
    assert 'foilpage_job_id: "job123456"' in content
    assert 'tags: ["AI", "评测"]' in content
    assert "speaker_count: 2" in content
    assert "verify_score: 96" in content
    assert "# AI 模型对比\n\n正文内容。" in content

    # Re-exporting the same job_id overwrites idempotently instead of creating duplicates.
    second = export_document_to_corpus(
        target_dir,
        title="AI 模型对比: 2026/深度解析?",
        markdown="# AI 模型对比\n\n更新后的正文。",
        metadata={"job_id": "job123456", "created_at": "2026-12-25T10:00:00"},
    )
    assert second == first
    assert "更新后的正文。" in second.read_text(encoding="utf-8")

    # Different job_id with identical title gets a deterministic disambiguating suffix.
    other = export_document_to_corpus(
        target_dir,
        title="AI 模型对比: 2026/深度解析?",
        markdown="# 另一篇正文",
        metadata={"job_id": "job999999", "created_at": "2026-12-25T10:00:00"},
    )
    assert other != first
    assert other.is_file()
    assert "job999" in other.name

    with pytest.raises(ValueError, match="尚未配置"):
        export_document_to_corpus("", title="demo", markdown="body")


def test_bridge_archive_document_to_corpus_unconfigured_and_success(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    bridge = Bridge(controller, None, store, lambda: None, lambda: None)
    try:
        out_dir = tmp_path / "data" / "output" / "arch1"
        out_dir.mkdir(parents=True, exist_ok=True)
        raw_path = out_dir / "demo_raw.md"
        final_path = out_dir / "demo_文章.md"
        raw_path.write_text("原始口播文本", encoding="utf-8")
        final_path.write_text("# 归档测试\n\n整理后的正文内容。", encoding="utf-8")

        job = _job("arch1")
        job["source_title"] = "归档测试"
        job["output_dir"] = str(tmp_path / "data" / "output")
        controller.queue.enqueue(job)
        controller.queue.claim_next("worker-1")
        manifest = _manifest("arch1")
        manifest.update({
            "raw_path": str(raw_path),
            "final_path": str(final_path),
            "source_title": "归档测试",
            "verify_verdict": "pass",
            "verify_score": 94,
        })
        controller.queue.save_manifest(manifest, worker_id="worker-1")

        unconfigured = bridge.archive_document_to_corpus("job:arch1")
        assert unconfigured["ok"] is False
        assert unconfigured["code"] == "archive_dir_unconfigured"

        archive_dir = tmp_path / "my_corpus"
        controller.save_settings({"knowledge_archive_dir": str(archive_dir)})
        archived = bridge.archive_document_to_corpus("job:arch1")
        assert archived["ok"] is True
        exported_file = archive_dir / archived["filename"]
        assert exported_file.is_file()
        assert 'foilpage_job_id: "arch1"' in exported_file.read_text(encoding="utf-8")
    finally:
        bridge.close_postprocessing()
        controller.close()
