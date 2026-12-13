# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Agent secondary transcription verification tests."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from account_auth_fixtures import grant_account
from app.agent_service import apply_agent_verification
from app.bridge import Bridge
from app.controller import AppController
from engine.agent_client import verify_transcript
from engine.settings import SettingsStore


def _make_done_job(tmp_path: Path):
    store = SettingsStore(base_dir=tmp_path / "data")
    grant_account(store, store.base_dir)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    store.update(
        output_dir=str(out_dir),
        agent_enabled=True,
        agent_verify_enabled=True,
        agent_billing_mode="byok",
        agent_api_key="sk-verify-fixture",
        agent_model="gpt-4o-mini",
    )
    controller = AppController(store)
    video_path = tmp_path / "sample.mp4"
    video_path.write_bytes(b"fake-video")
    item = controller.media.import_file(str(video_path)).item
    enq = controller.enqueue_media([item["id"]])
    job = controller.queue.claim_next("verify-fixture")
    assert job is not None and job["id"] == enq.created[0]

    job_dir = out_dir / job["id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    raw_path = job_dir / "示例_raw.md"
    final_path = job_dir / "示例.md"
    raw_path.write_text("今天我们讨论语音转写的准确率问题，实测延迟约 200 毫秒。", encoding="utf-8")
    final_path.write_text("# 示例\n\n今天我们讨论语音转写的准确率问题，实测延迟约 200 毫秒。", encoding="utf-8")
    manifest = {
        "job_id": job["id"],
        "source_path": job["source_path"],
        "source_sha256": "verify-fixture-sha",
        "backend": "local",
        "model": "tiny",
        "language": "zh",
        "duration_sec": 18.0,
        "raw_path": str(raw_path),
        "final_path": str(final_path),
        "content_mode": "article",
        "prompt_version": "agent-v6-dense-paragraph-bold",
        "created_at": job["created_at"],
        "source_title": "示例",
        "original_source_title": "示例",
    }
    controller.queue.save_manifest(manifest, worker_id="verify-fixture")
    notifier = mock.Mock(return_value=True)
    beeper = mock.Mock()
    bridge = Bridge(controller, mock.Mock(), store, lambda: None, lambda: None, notifier=notifier, beeper=beeper)
    return store, controller, bridge, job["id"], raw_path, final_path, notifier, beeper


@pytest.mark.parametrize("last", ["verify", "distill"])
def test_concurrent_verify_and_distill_keep_both_results(tmp_path, last):
    _, controller, bridge, job_id, *_ = _make_done_job(tmp_path)
    waiting, resume = threading.Event(), threading.Event()

    def reply(kind, value):
        if kind == last:
            waiting.set()
            assert resume.wait(5)
        return value

    starts = {"verify": bridge.verify_transcript_text, "distill": bridge.distill_text}
    try:
        with (
            mock.patch("engine.agent_client._chat", side_effect=lambda *a, **kw: reply(
                "verify", json.dumps({"verdict": "pass", "score": 95, "summary": "一致", "issues": []})
            )),
            mock.patch("app.distill_service.chat_completion", side_effect=lambda *a, **kw: reply(
                "distill", "## 结论\n\n实测延迟约 200 毫秒。"
            )),
        ):
            assert starts[last](job_id)["ok"]
            assert waiting.wait(5)
            assert starts["verify" if last == "distill" else "distill"](job_id)["ok"]
            bridge._postprocess_threads[-1].join(3)
            assert not bridge._postprocess_threads[-1].is_alive()
            resume.set()
            bridge._postprocess_threads[0].join(3)
        assert bridge.get_distill_status(job_id)["status"] == "done"
        assert bridge.get_verify_status(job_id)["status"] == "done"
        assert bridge.get_reader(job_id, "distill")["ok"]
        assert bridge.get_reader(job_id, "final")["verify_verdict"] == "pass"
    finally:
        resume.set()
        bridge.close_postprocessing()
        controller.close()


def test_verify_transcript_normalizes_issues_and_enforces_fabrication_floor():
    settings = {"agent_billing_mode": "byok", "agent_api_key": "sk-test", "agent_model": "gpt-4o-mini"}
    fake_reply = json.dumps({
        "verdict": "pass",
        "score": 96,
        "summary": "整体流畅。",
        "issues": [
            {
                "severity": "medium",
                "category": "homophone",
                "timestamp": "00:12",
                "quote": "电粉肠",
                "issue": "疑似同音误听为淀粉肠",
                "suggestion": "改为「淀粉肠」",
            }
        ],
    }, ensure_ascii=False)
    raw_text = "今天吃了电粉肠，味道还不错。"
    # Deliberately introduce two fabricated numerals absent from raw_text.
    final_text = "今天花了 38 元买了 12 根淀粉肠，味道还不错。"
    with mock.patch("engine.agent_client._chat", return_value=fake_reply):
        result = verify_transcript(raw_text, final_text, settings, title="街头小吃")
    assert result.verdict == "warning"
    assert result.score <= 74
    assert any(item["category"] == "fabrication" for item in result.issues)
    assert any(item["category"] == "homophone" and item["timestamp"] == "00:12" for item in result.issues)


def test_verify_transcript_bridge_persists_report_and_emits_notification(tmp_path):
    _store, controller, bridge, job_id, _raw_path, final_path, notifier, beeper = _make_done_job(tmp_path)
    try:
        before_final = final_path.read_text(encoding="utf-8")
        fake_reply = json.dumps({
            "verdict": "warning",
            "score": 78,
            "summary": "发现 1 处疑似同音错词，建议复核。",
            "issues": [
                {
                    "severity": "medium",
                    "category": "homophone",
                    "timestamp": "00:08",
                    "quote": "准确律",
                    "issue": "同音错字，应为准确率",
                    "suggestion": "改为「准确率」",
                }
            ],
        }, ensure_ascii=False)
        with mock.patch("engine.agent_client._chat", return_value=fake_reply):
            started = bridge.verify_transcript_text(f"job:{job_id}")
            assert started["ok"] is True and started["started"] is True
            deadline = time.monotonic() + 5
            status = {}
            while time.monotonic() < deadline:
                status = bridge.get_verify_status(f"job:{job_id}")
                if not status.get("running") and status.get("status") == "done":
                    break
                time.sleep(0.05)
        assert status["status"] == "done" and status["verdict"] == "warning" and status["score"] == 78
        assert final_path.read_text(encoding="utf-8") == before_final
        docs = bridge.get_documents()
        assert docs[0]["verify_status"] == "done" and docs[0]["verify_verdict"] == "warning"
        assert docs[0]["verify_issue_count"] == 1
        reader = bridge.get_reader(f"job:{job_id}", tab="final")
        assert reader["verify_status"] == "done" and len(reader["verify_issues"]) == 1
        assert notifier.call_count == 1
        assert beeper.call_args[0][0] == "success"
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_apply_agent_verification_degrades_gracefully_on_provider_failure(tmp_path):
    _store, controller, bridge, job_id, _raw_path, final_path, _notifier, _beeper = _make_done_job(tmp_path)
    try:
        manifest = controller.queue.get_manifest(job_id)
        before_final = final_path.read_text(encoding="utf-8")
        with mock.patch("engine.agent_client._chat", side_effect=RuntimeError("network down https://secret.example?token=xyz")):
            updated = apply_agent_verification(manifest, dict(controller.settings))
        assert updated["verify_status"] == "skipped"
        assert updated["verify_error"]
        assert "token=xyz" not in updated["verify_error"]
        assert updated.get("verify_error_code")
        assert final_path.read_text(encoding="utf-8") == before_final
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_verification_defaults_billing_isolation_sampling_and_recovery(tmp_path):
    from app.distill_service import _resolve_style_prompt
    from engine.agent_client import AgentStage, settle_agent_stages
    from engine.postprocess_store import PostprocessStore
    from engine.settings import SettingsStore

    # 1) Default must be opt-in (False) so users are never billed silently.
    assert SettingsStore(base_dir=tmp_path / "defaults").defaults()["agent_verify_enabled"] is False

    # 2) Billing settlement uses separate verify_* metadata prefix without clobbering body_*.
    hosted = {"agent_billing_mode": "hosted"}
    body_stage = AgentStage(hosted, "body", "raw text", "op-body", metadata_prefix="body")
    body_stage.units = 3
    body_stage.request_count = 2
    body_stage.charge = "credits"
    body_stage._post = mock.Mock(return_value={"status": "committed"})
    verify_stage = AgentStage(hosted, "body", "raw text", "op-verify", metadata_prefix="verify")
    verify_stage.units = 1
    verify_stage.request_count = 1
    verify_stage.charge = "credits"
    verify_stage._post = mock.Mock(return_value={"status": "committed"})
    meta = settle_agent_stages([body_stage, verify_stage], success=True)
    assert meta["body_usage_units"] == 3
    assert meta["body_request_count"] == 2
    assert meta["verify_usage_units"] == 1
    assert meta["verify_request_count"] == 1
    assert meta["body_billing_mode"] == "hosted"
    assert meta["verify_billing_mode"] == "hosted"

    # 3) Long transcripts (>7500 chars) disclose head/middle/tail sampling in summary.
    long_raw = "测试段落内容。" * 1400  # ~9800 chars
    fake_reply = json.dumps({"verdict": "pass", "score": 95, "summary": "内容一致。", "issues": []}, ensure_ascii=False)
    settings = {"agent_billing_mode": "byok", "agent_api_key": "sk-test", "agent_model": "gpt-4o-mini"}
    with mock.patch("engine.agent_client._chat", return_value=fake_reply):
        res = verify_transcript(long_raw, long_raw, settings, title="长视频")
    assert "长文已按头中尾抽样核验" in res.summary

    # 4) PostprocessStore.interrupt_running() marks both distill and verify rows failed with error text.
    pp = PostprocessStore(str(tmp_path / "pp.db"))
    try:
        pp.start("distill", "job1", {"task_id": "job1"})
        pp.start("verify", "job2", {"task_id": "job2"})
        pp.interrupt_running()
        d_row = pp.latest("distill", "job1")
        v_row = pp.latest("verify", "job2")
        assert d_row["status"] == "failed" and d_row["error"]
        assert v_row["status"] == "failed" and v_row["error"]
    finally:
        pp.close()

    # 5) distill_service reads custom profile system_prompt field (Settings UI schema).
    custom_settings = {
        "agent_custom_profiles": [
            {"id": "p1", "name": "我的风格", "system_prompt": "严格使用条列式输出", "enabled": True}
        ]
    }
    assert "严格使用条列式输出" in _resolve_style_prompt(custom_settings, "custom:p1")
