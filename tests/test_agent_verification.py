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
                "replacement": "淀粉肠",
                "issue": "疑似同音误听为淀粉肠",
                "suggestion": "改为「淀粉肠」",
            }
        ],
    }, ensure_ascii=False)
    raw_text = "今天吃了电粉肠，味道还不错。"
    # Deliberately introduce two fabricated numerals absent from raw_text while leaving "电粉肠" unfixed.
    final_text = "今天花了 38 元买了 12 根电粉肠，味道还不错。"
    with mock.patch("engine.agent_client._chat", return_value=fake_reply):
        result = verify_transcript(raw_text, final_text, settings, title="街头小吃")
    assert result.verdict == "warning"
    assert result.score <= 74
    assert any(item["category"] == "fabrication" for item in result.issues)
    assert any(
        item["category"] == "homophone" and item["timestamp"] == "00:12" and item["replacement"] == "淀粉肠"
        for item in result.issues
    )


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


def test_verify_transcript_filters_already_fixed_raw_homophones_and_upgrades_verdict():
    settings = {"agent_billing_mode": "byok", "agent_api_key": "sk-test", "agent_model": "deepseek-flash"}
    raw_text = "清扫落页的时候顺手买了电粉肠。"
    final_text = "# 街头见闻\n\n清扫落叶的时候顺手买了淀粉肠。\n"

    # Case 1: Model erroneously flags raw-ASR homophones that final_text already fixed.
    all_fixed_reply = json.dumps({
        "verdict": "warning",
        "score": 82,
        "summary": "原始转写存在 2 处同音错词。",
        "issues": [
            {
                "severity": "medium",
                "category": "homophone",
                "timestamp": "00:02",
                "quote": "落页",
                "replacement": "落叶",
                "issue": "原转写同音错字，应为落叶",
                "suggestion": "改为「落叶」",
            },
            {
                "severity": "low",
                "category": "homophone",
                "timestamp": "00:06",
                "quote": "电粉肠",
                "replacement": "淀粉肠",
                "issue": "整理稿已改为「淀粉肠」",
                "suggestion": "保留整理稿修正",
            },
        ],
    }, ensure_ascii=False)
    with mock.patch("engine.agent_client._chat", return_value=all_fixed_reply):
        res = verify_transcript(raw_text, final_text, settings, title="街头见闻")
    assert res.verdict == "pass"
    assert res.score >= 90
    assert res.issues == ()
    assert res.prompt_version == "verify-v2"

    # Case 2: Mixed issues — drop fixed raw error, keep unfixed final error and mistranslation warning.
    final_with_bug = "# 街头见闻\n\n清扫落叶的时候顺手买了直直木，不是淀粉肠。\n"
    mixed_reply = json.dumps({
        "verdict": "warning",
        "score": 76,
        "summary": "发现 3 处问题。",
        "issues": [
            {
                "severity": "low",
                "category": "homophone",
                "timestamp": "00:02",
                "quote": "落页",
                "replacement": "落叶",
                "issue": "原转写误听为落页",
                "suggestion": "改为「落叶」",
            },
            {
                "severity": "medium",
                "category": "homophone",
                "timestamp": "00:08",
                "quote": "直直木",
                "replacement": "植脂末",
                "issue": "整理稿中仍保留疑似同音错词直直木",
                "suggestion": "改为「植脂末」",
            },
            {
                "severity": "high",
                "category": "homophone",
                "timestamp": "00:09",
                "quote": "电粉肠",
                "replacement": "",
                "issue": "整理稿误改为相反表述",
                "suggestion": "对照原音频核对",
            },
        ],
    }, ensure_ascii=False)
    with mock.patch("engine.agent_client._chat", return_value=mixed_reply):
        mixed = verify_transcript(raw_text, final_with_bug, settings, title="街头见闻")
    assert mixed.verdict == "warning"
    assert len(mixed.issues) == 2
    assert mixed.issues[0]["quote"] == "直直木" and mixed.issues[0]["replacement"] == "植脂末"
    assert "误改" in mixed.issues[1]["issue"]


def test_byok_deepseek_flash_enables_subtitle_vision_automatically():
    from engine.agent_client import _vision_capable

    assert _vision_capable({
        "agent_billing_mode": "byok",
        "agent_provider": "deepseek",
        "agent_model": "deepseek-flash",
        "agent_vision_model": "",
    }) is True
    assert _vision_capable({
        "agent_billing_mode": "byok",
        "agent_provider": "deepseek",
        "agent_model": "DeepSeek-Flash",
        "agent_vision_model": "",
    }) is True
    assert _vision_capable({
        "agent_billing_mode": "byok",
        "agent_provider": "deepseek",
        "agent_model": "deepseek-chat",
        "agent_vision_model": "",
    }) is False


def test_resolve_verify_issue_apply_dismiss_and_strip_doubt_section(tmp_path):
    _store, controller, bridge, job_id, _raw_path, final_path, _notifier, _beeper = _make_done_job(tmp_path)
    try:
        final_path.write_text(
            "# 示例\n\n今天买了电粉肠，又聊了直直木的问题。\n\n## 存疑\n\n"
            "- 「？」电粉肠 [00:03]（推测：淀粉肠）\n"
            "- 「？」直直木 [00:08]（推测：植脂末）\n",
            encoding="utf-8",
        )
        manifest = controller.queue.get_manifest(job_id)
        manifest.update({
            "verify_status": "done",
            "verify_verdict": "warning",
            "verify_score": 78,
            "verify_summary": "发现 2 处同音错词。",
            "verify_issues": [
                {
                    "severity": "medium",
                    "category": "homophone",
                    "timestamp": "00:03",
                    "quote": "电粉肠",
                    "replacement": "淀粉肠",
                    "issue": "疑似同音错词",
                    "suggestion": "改为「淀粉肠」",
                },
                {
                    "severity": "low",
                    "category": "homophone",
                    "timestamp": "00:08",
                    "quote": "直直木",
                    "replacement": "植脂末",
                    "issue": "疑似同音错词",
                    "suggestion": "改为「植脂末」",
                },
            ],
        })
        controller.queue.replace_manifest(manifest)

        reader = bridge.get_reader(f"job:{job_id}", tab="final")
        assert reader["has_doubt_section"] is True

        # 1) Apply first replacement: replaces body text, prunes matching doubt bullet, keeps remaining doubt.
        applied = bridge.resolve_verify_issue(f"job:{job_id}", 0, "apply")
        assert applied["ok"] is True
        assert applied["replaced_count"] == 1
        assert applied["issue_count"] == 1
        assert applied["has_doubt_section"] is True
        disk_text = final_path.read_text(encoding="utf-8")
        assert "今天买了淀粉肠，又聊了直直木的问题。" in disk_text
        assert "电粉肠" not in disk_text
        assert "- 「？」直直木 [00:08]（推测：植脂末）" in disk_text

        # 2) Dismiss remaining issue: clears issue list and upgrades verdict to pass.
        dismissed = bridge.resolve_verify_issue(f"job:{job_id}", 0, "dismiss")
        assert dismissed["ok"] is True
        assert dismissed["verify_verdict"] == "pass"
        assert dismissed["verify_score"] >= 95
        assert dismissed["verify_issues"] == []

        # 3) Strip trailing ## 存疑 section cleanly without modifying prose.
        stripped = bridge.strip_doubt_section(f"job:{job_id}")
        assert stripped["ok"] is True and stripped["removed"] is True
        assert stripped["has_doubt_section"] is False
        clean_disk = final_path.read_text(encoding="utf-8")
        assert "今天买了淀粉肠，又聊了直直木的问题。" in clean_disk
        assert "## 存疑" not in clean_disk

        # 4) Repeating strip when no doubt section exists is an idempotent no-op.
        again = bridge.strip_doubt_section(f"job:{job_id}")
        assert again["ok"] is True and again["removed"] is False

        # 5) Applying a quote absent from body fails cleanly with quote_not_found.
        manifest2 = controller.queue.get_manifest(job_id)
        manifest2.update({
            "verify_verdict": "warning",
            "verify_issues": [{
                "severity": "medium", "category": "homophone", "timestamp": "",
                "quote": "不存在的词", "replacement": "目标词", "issue": "错词", "suggestion": "",
            }],
        })
        controller.queue.replace_manifest(manifest2)
        missing = bridge.resolve_verify_issue(f"job:{job_id}", 0, "apply")
        assert missing["ok"] is False and missing.get("code") == "quote_not_found"

        # 6) Dismiss all clears everything and upgrades to pass.
        cleared = bridge.resolve_verify_issue(f"job:{job_id}", -1, "dismiss_all")
        assert cleared["ok"] is True and cleared["verify_verdict"] == "pass" and cleared["issue_count"] == 0
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_record_document_open_persists_without_bumping_updated_at(tmp_path):
    _store, controller, bridge, job_id, _raw_path, _final_path, _notifier, _beeper = _make_done_job(tmp_path)
    try:
        before_updated = controller.queue.get_job(job_id)["updated_at"]
        docs0 = bridge.get_documents()
        assert docs0[0]["open_count"] == 0

        for expected in (1, 2, 3):
            res = bridge.record_document_open(f"job:{job_id}")
            assert res == {"ok": True, "task_id": f"job:{job_id}", "open_count": expected}

        # Opening a doc must NOT bump jobs.updated_at (would disrupt "最近更新" sort).
        assert controller.queue.get_job(job_id)["updated_at"] == before_updated
        assert bridge.get_documents()[0]["open_count"] == 3

        # Preserved across manifest metadata updates (e.g. verification).
        manifest = controller.queue.get_manifest(job_id)
        assert manifest["open_count"] == 3
        manifest["verify_summary"] = "ok"
        controller.queue.replace_manifest(manifest)
        assert bridge.get_documents()[0]["open_count"] == 3
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_verify_transcript_strips_doubt_section_and_uses_medium_reasoning():
    settings = {
        "agent_billing_mode": "byok",
        "agent_provider": "deepseek",
        "agent_base_url": "https://api.deepseek.com/v1",
        "agent_api_key": "sk-test",
        "agent_model": "deepseek-flash",
    }
    raw_text = "AI 让一个稿位变得更高效，很多岗位都要升级技能。"
    final_text = (
        "# 岗位变化\n\n"
        "AI 让一个稿位变得更高效，很多岗位都要升级技能。\n\n"
        "## 存疑\n\n"
        "- 「？」稿位 [0:01]（推测：岗位）\n"
    )
    fake_reply = json.dumps({"verdict": "pass", "score": 95, "summary": "一致。", "issues": []}, ensure_ascii=False)
    with mock.patch("engine.agent_client._chat", return_value=fake_reply) as chat:
        res = verify_transcript(raw_text, final_text, settings, title="岗位变化")
    assert res.prompt_version == "verify-v2"
    sent_user = chat.call_args.args[2][1]["content"]
    assert "## 存疑" not in sent_user
    assert "推测：岗位" not in sent_user
    assert chat.call_args.kwargs.get("reasoning_effort") == "medium"


def test_verify_transcript_full_coverage_runs_parallel_windows_without_sampling_blindspot():
    settings = {
        "agent_billing_mode": "byok",
        "agent_api_key": "sk-test",
        "agent_model": "deepseek-flash",
    }
    raw_part1 = "前段原话内容讨论语言世界与游戏价值。" * 250
    raw_part2 = "中段原话内容讨论想要踩中每一个古典的问题。" * 250
    raw_text = raw_part1 + raw_part2
    final_text = "# 长文\n\n" + raw_text

    def fake_chat(_settings, _key, messages, **_kwargs):
        body = messages[1]["content"]
        if "古典" in body:
            return json.dumps({
                "verdict": "warning", "score": 82, "summary": "中段有错词",
                "issues": [{
                    "severity": "medium", "category": "homophone", "timestamp": "12:00",
                    "quote": "每一个古典", "replacement": "每一个鼓点",
                    "issue": "古典疑为鼓点", "suggestion": "改为鼓点",
                }],
            }, ensure_ascii=False)
        return json.dumps({"verdict": "pass", "score": 96, "summary": "正常", "issues": []}, ensure_ascii=False)

    with mock.patch("engine.agent_client._chat", side_effect=fake_chat) as chat:
        res = verify_transcript(raw_text, final_text, settings, title="长文", full_coverage=True)
    assert chat.call_count >= 2
    assert "抽样" not in res.summary
    assert "全篇" in res.summary
    assert res.verdict == "warning"
    assert any(it["quote"] == "每一个古典" and it["replacement"] == "每一个鼓点" for it in res.issues)


def test_apply_agent_verification_auto_apply_fixes_mutates_body_and_upgrades_verdict(tmp_path):
    _store, controller, bridge, job_id, raw_path, final_path, _notifier, _beeper = _make_done_job(tmp_path)
    try:
        raw_path.write_text("想要踩中每一个古典是很难的。期待与你早日相见字幕志愿者 杨茜茜", encoding="utf-8")
        final_path.write_text(
            "# 示例\n\n想要踩中每一个古典是很难的。期待与你早日相见字幕志愿者 杨茜茜\n\n## 存疑\n\n"
            "- 「？」每一个古典 [00:02]（推测：每一个鼓点）\n",
            encoding="utf-8",
        )
        manifest = controller.queue.get_manifest(job_id)
        fake_reply = json.dumps({
            "verdict": "warning",
            "score": 76,
            "summary": "发现 2 处问题。",
            "issues": [
                {
                    "severity": "medium", "category": "homophone", "timestamp": "00:02",
                    "quote": "每一个古典", "replacement": "每一个鼓点",
                    "issue": "同音错词，应为每一个鼓点", "suggestion": "改为每一个鼓点",
                },
                {
                    "severity": "high", "category": "hallucination", "timestamp": "00:15",
                    "quote": "字幕志愿者 杨茜茜", "replacement": "",
                    "issue": "片尾字幕署名属非正文套话残留", "suggestion": "删除字幕署名",
                },
            ],
        }, ensure_ascii=False)
        with mock.patch("engine.agent_client._chat", return_value=fake_reply):
            updated = apply_agent_verification(
                manifest, dict(controller.settings), write_manifest_file=False, auto_apply_fixes=True,
            )
        assert updated["verify_status"] == "done"
        assert updated["verify_verdict"] == "pass"
        assert updated["verify_score"] >= 92
        assert updated["verify_auto_fixed_count"] == 2
        assert updated["verify_issues"] == []
        disk_text = final_path.read_text(encoding="utf-8")
        assert "每一个鼓点" in disk_text and "每一个古典" not in disk_text
        assert "字幕志愿者 杨茜茜" not in disk_text
        assert "## 存疑" not in disk_text
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_apply_agent_verification_uses_targeted_vision_when_replacement_missing(tmp_path):
    _store, controller, bridge, job_id, raw_path, final_path, _notifier, _beeper = _make_done_job(tmp_path)
    try:
        video_file = tmp_path / "sample.mp4"
        video_file.write_bytes(b"fake-mp4")
        seg_path = raw_path.with_name("sample_segments.json")
        seg_path.write_text(
            json.dumps([
                {"start": 10.0, "end": 14.0, "text": "今天我们评测地普赛克的新版本"},
            ], ensure_ascii=False),
            encoding="utf-8",
        )
        raw_path.write_text("今天我们评测地普赛克的新版本", encoding="utf-8")
        final_path.write_text("# 评测\n\n今天我们评测地普赛克的新版本。\n", encoding="utf-8")

        manifest = controller.queue.get_manifest(job_id)
        manifest["source_path"] = str(video_file)
        manifest["segments_path"] = str(seg_path)
        manifest["duration_sec"] = 30.0

        verify_reply = json.dumps({
            "verdict": "warning",
            "score": 74,
            "summary": "发现 1 处疑似专名误听。",
            "issues": [
                {
                    "severity": "medium", "category": "homophone", "timestamp": "",
                    "quote": "地普赛克", "replacement": "",
                    "issue": "疑似英文模型名同音误听，缺少画面确认", "suggestion": "核对原视频字幕",
                },
            ],
        }, ensure_ascii=False)
        vision_reply = json.dumps({
            "resolutions": [
                {
                    "index": 1, "quote": "地普赛克", "decision": "replace",
                    "replacement": "DeepSeek", "confidence": "high",
                    "visible_text": "DeepSeek 新版本评测", "reason": "字幕明确写为 DeepSeek",
                },
            ],
        }, ensure_ascii=False)

        settings = {
            **controller.settings,
            "agent_billing_mode": "byok",
            "agent_provider": "mimo",
            "agent_model": "mimo-v2.6-flash",
            "agent_api_key": "test-key",
            "agent_vision_enabled": True,
        }
        learned: list[tuple[str, str]] = []
        fake_frames = [{"timestamp": 12.0, "data_url": "data:image/jpeg;base64,AAAA"}]
        with (
            mock.patch("engine.agent_client._chat", side_effect=[verify_reply, vision_reply]),
            mock.patch("engine.agent_client.extract_frame_data_urls", return_value=fake_frames) as ext,
        ):
            updated = apply_agent_verification(
                manifest, settings, write_manifest_file=False,
                auto_apply_fixes=True, learned_out=learned,
            )
        assert ext.called
        assert updated["verify_status"] == "done"
        assert updated["verify_verdict"] == "pass"
        assert updated["verify_auto_fixed_count"] == 1
        assert updated["verify_vision_used"] is True
        assert updated["verify_vision_frames"] == 1
        assert updated["verify_issues"] == []
        assert learned == [("地普赛克", "DeepSeek")]
        assert "DeepSeek" in final_path.read_text(encoding="utf-8")
    finally:
        bridge.close_postprocessing()
        controller.close()


def test_resolve_verify_issue_apply_learns_into_personal_glossary(tmp_path):
    _store, controller, bridge, job_id, raw_path, final_path, _notifier, _beeper = _make_done_job(tmp_path)
    try:
        final_path.write_text("# 标题\n\n这台机器装了英伟达显卡和地普赛克模型。\n", encoding="utf-8")
        manifest = controller.queue.get_manifest(job_id)
        manifest.update({
            "verify_status": "done",
            "verify_verdict": "warning",
            "verify_score": 78,
            "verify_summary": "1 处同音错词",
            "verify_issues": [{
                "severity": "medium", "category": "homophone", "timestamp": "00:05",
                "quote": "地普赛克", "replacement": "DeepSeek",
                "issue": "同音错词", "suggestion": "改为 DeepSeek",
            }],
        })
        controller.queue.replace_manifest(manifest)

        res = bridge.resolve_verify_issue(f"job:{job_id}", 0, "apply")
        assert res["ok"] is True
        glossary = controller.settings.get("asr_glossary") or []
        assert any(e["wrong"] == "地普赛克" and e["right"] == "DeepSeek" for e in glossary)
    finally:
        bridge.close_postprocessing()
        controller.close()
