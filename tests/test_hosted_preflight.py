# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Synthetic signed accounts and isolated desktop AI admission. No model or service traffic."""
from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.desktop_web import WebDesktopApp
from app.process_manager import WorkerProcessManager
from engine.agent_client import AgentError, AgentStage, agent_failure_metadata
from test_beta_access import fixture_account, grant
from test_bridge_subscription_contract import _redeem_bridge

HEALTH = {"ok": True, "service": "shengjian-payment", "agent_relay": {
    "configured": True, "stage_protocol": "v1", "model": "fixture",
    "models": [{"model": "fixture", "label": "Fixture", "cost_multiplier": 1}],
}}


def desktop(tmp_path, **claims):
    claims.setdefault("beta", grant(active=False))
    settings, _ = fixture_account(tmp_path, now=time.time(), **claims)
    settings.update(agent_enabled=True, agent_billing_mode="hosted")
    bridge, controller = _redeem_bridge(tmp_path, settings)
    controller.queue = SimpleNamespace(
        get_job=lambda key: {"id": key, "status": "done", "title_enabled_snapshot": True, "title_status": "skipped"},
        get_manifest=lambda key: {"job_id": key, "raw_path": "fixture"},
    )
    controller.read_document_text = lambda key, tab: {"text": "本机模拟文稿" + key}
    return bridge


def response(request, **kwargs):
    assert request.full_url == "https://fixture.invalid/v1/health"
    assert request.get_method() == "GET" and request.data is None
    return io.BytesIO(json.dumps(HEALTH).encode())


@pytest.mark.parametrize(("method", "args"), [
    ("translate_text", ("job:a",)), ("distill_text", ("job:a",)),
    ("verify_transcript_text", ("job:a",)), ("batch_agent_translate", (["job:a"],)),
    ("retry_refinement_stage", ("job:a", "title")),
    ("synthesize_documents", (["job:a", "job:b"],)),
])
def test_first_hosted_action_checks_health_once_without_charging(tmp_path, method, args):
    bridge = desktop(tmp_path)
    bridge.controller.settings["title_optimization_enabled"] = True
    with patch("urllib.request.urlopen", side_effect=response) as get, \
         patch("threading.Thread.start") as start, patch.object(AgentStage, "_post") as paid:
        assert bridge.get_subscription_status()["hosted_agent_state"] == "service_unchecked"
        get.assert_not_called()
        result = getattr(bridge, method)(*args)
        assert result["ok"], result
        start.assert_called_once()
        assert bridge.get_subscription_status()["hosted_agent_ready"]
        bridge._prepare_hosted_service()
        get.assert_called_once()
        paid.assert_not_called()


@pytest.mark.parametrize(("claims", "reason"), [
    ({"plan_id": "free", "credit_balance": 0}, "subscription_required"),
    ({"credit_balance": 0}, "quota_exceeded"),
    ({"order_review": {"paused": True}}, "order_review_paused"),
])
def test_relay_health_never_substitutes_for_entitlement(tmp_path, claims, reason):
    bridge = desktop(tmp_path, **claims)
    bridge._subscription_service = HEALTH
    bridge._subscription_service_base = "https://fixture.invalid"
    with patch("urllib.request.urlopen") as get:
        result = bridge.distill_text("job:a")
        assert result["code"] == reason and not result["ok"]
        assert not bridge.get_subscription_status()["hosted_agent_ready"]
        get.assert_not_called()


def test_beta_with_zero_credits_can_run_and_a_removed_tier_is_not_replaced(tmp_path):
    bridge = desktop(tmp_path, beta=grant(), plan_id="free", credit_balance=0)
    bridge.controller.settings["agent_hosted_model"] = "retired"
    with patch("urllib.request.urlopen", side_effect=response), patch("threading.Thread.start") as start:
        assert bridge.translate_text("job:a")["code"] == "model_unavailable"
        assert bridge.controller.settings["agent_hosted_model"] == "retired"
        start.assert_not_called()
        bridge.controller.settings["agent_hosted_model"] = "fixture"
        assert bridge.translate_text("job:a")["ok"]


def test_single_model_health_keeps_its_rate_but_cannot_override_a_catalog(tmp_path):
    bridge = desktop(tmp_path)
    bridge.controller.settings["agent_hosted_model"] = "legacy"
    bridge._subscription_service_base = "https://fixture.invalid"
    relay = {"configured": True, "stage_protocol": "v1", "model": "legacy", "cost_multiplier": 3}
    bridge._subscription_service = {"agent_relay": relay}
    status = bridge.get_subscription_status()
    assert status["hosted_agent_ready"]
    assert status["hosted_agent_models"][0]["cost_multiplier"] == 3
    relay["models"] = [{"model": "new"}]
    assert bridge.get_subscription_status()["hosted_agent_state"] == "model_unavailable"


def test_cold_probe_retries_after_offline_and_cannot_change_the_selected_rate(tmp_path):
    bridge = desktop(tmp_path)
    with patch("urllib.request.urlopen", side_effect=OSError), patch("threading.Thread.start") as start:
        assert bridge.translate_text("job:a")["code"] == "service_unavailable"
        start.assert_not_called()

    def change(request, **kwargs):
        bridge.controller.settings["agent_hosted_model"] = "fixture"
        return response(request, **kwargs)

    with patch("urllib.request.urlopen", side_effect=change), patch("threading.Thread.start") as start:
        assert bridge.translate_text("job:a")["code"] == "selection_changed"
        start.assert_not_called()


def test_byok_and_guest_do_not_probe_or_require_cloud_health(tmp_path):
    bridge = desktop(tmp_path)
    bridge.controller.settings["account_login_token"] = ""
    with patch("urllib.request.urlopen") as get, patch("threading.Thread.start"):
        assert bridge.translate_text("job:a")["code"] == "login_required"
        bridge.controller.settings.update(agent_billing_mode="byok", agent_api_key="fixture-only")
        assert bridge.translate_text("job:a")["ok"]
        get.assert_not_called()


def test_worker_aborts_unexpected_model_before_chat_or_commit():
    settings = {"agent_billing_mode": "hosted", "agent_hosted_model": "selected"}
    calls = []

    def fake_post(action, payload):
        calls.append(action)
        return {"status": "pending", "model": "other", "request_id": "test", "receipt": "test"}

    stage = AgentStage(settings, "body", "合成文字", "fixture")
    stage.device = "fixture"
    with patch.object(stage, "_configure_hosted"), patch.object(stage, "_post", side_effect=fake_post):
        with pytest.raises(AgentError) as failure, stage:
            pytest.fail("An unselected model must never receive a chat")
    assert failure.value.code == "model_unavailable"
    assert calls == ["begin", "abort"]
    error = AgentError()
    error.code = "concurrency_limit"
    assert agent_failure_metadata(error, "title")["title_error_code"] == "concurrency_limit"


def test_worker_restarts_use_current_local_or_hosted_concurrency(tmp_path):
    app = WebDesktopApp.__new__(WebDesktopApp)
    settings = desktop(tmp_path).controller.settings
    app.settings_store = SimpleNamespace(load=lambda: settings.copy(), base_dir=tmp_path)
    manager = WorkerProcessManager(lambda: ["fixture", str(app._effective_concurrency()),
                                           str(app._effective_asr_concurrency())])
    child = Mock()
    child.poll.return_value = 0
    with patch("app.process_manager.subprocess.Popen", return_value=child) as spawn, patch("threading.Thread.start"):
        assert manager.start()
        assert spawn.call_args.args[0] == ["fixture", "2", "0"]
        settings.update(agent_enabled=False, worker_concurrency=7, asr_concurrency=3)
        assert manager.start()
        assert spawn.call_args.args[0] == ["fixture", "7", "3"]
        settings.update(title_optimization_enabled=True)
        assert manager.start()
        assert spawn.call_args.args[0] == ["fixture", "2", "3"]


def test_hosted_title_retry_only_commits_the_missing_stage(tmp_path):
    from app.agent_service import batch_apply_agent_translation
    from app.worker import Worker
    from engine.agent_client import AgentResult
    from engine.queue_store import QueueStore
    from test_agent_stages import _enqueue, _manifest

    queue = QueueStore(str(tmp_path / "queue.db"))
    _enqueue(queue, tmp_path)
    settings = dict(desktop(tmp_path).controller.settings, title_optimization_enabled=True)
    actions = []

    def post(stage, action, payload):
        actions.append((stage.stage, action))
        if action == "begin":
            return {"status": "pending", "model": "fixture", "request_id": stage.stage, "receipt": "fixture",
                    "charge": "credits", "units": 1}
        return {"status": "refunded" if action == "abort" else "succeeded"}

    def configure(stage):
        stage.device = "fixture"

    with patch.object(AgentStage, "_post", post), patch.object(AgentStage, "_configure_hosted", configure), \
         patch("run_engine.run", return_value=_manifest(tmp_path)), \
         patch("app.agent_service.rewrite_transcript", return_value=AgentResult("knowledge", "正文。", "fixture")), \
         patch("engine.title_optimizer.optimize_title", side_effect=[AgentError("fixture"), "成功补写标题"]):
        assert Worker(queue, worker_id="fixture", agent_settings=settings).step()
        assert queue.get_job("stages")["title_status"] == "skipped"
        assert actions == [("body", "begin"), ("title", "begin"), ("title", "abort"), ("body", "commit")]
        actions.clear()
        retry = dict(settings, _retry_refinement_stage="title")
        batch_apply_agent_translation(["stages"], queue, retry)
        assert queue.get_job("stages")["title_status"] == "done"
        assert actions == [("title", "begin"), ("title", "commit")]
        actions.clear()
        batch_apply_agent_translation(["stages"], queue, retry)
        assert actions == []


def test_task_lists_read_current_verification_without_per_job_queries(tmp_path):
    from app.controller import AppController
    from engine.queue_store import QueueStore
    from test_agent_stages import _enqueue, _manifest

    controller = AppController.__new__(AppController)
    controller.downloads = SimpleNamespace(list=lambda limit: [])
    controller.media = SimpleNamespace(list_media=lambda: [])
    queue = controller.queue = QueueStore(str(tmp_path / "queue.db"))
    _enqueue(queue, tmp_path)
    job = queue.claim_next("test")
    manifest = dict(_manifest(tmp_path), verify_status="skipped", verify_summary="fixture only")
    queue.save_manifest(manifest, worker_id="test", epoch=job["epoch"])
    assert controller.get_task_row("stages")["verify_status"] == "skipped"
    queue.replace_manifest(dict(manifest, verify_status="done"), postprocess_prefix="verify")
    for i in range(12):
        queue.enqueue({"id": "queued" + str(i), "source_path": str(tmp_path / f"{i}.mp4"),
                       "output_dir": str(tmp_path), "status": "queued", "whisper_model": "tiny",
                       "device": "cpu", "language": "zh", "content_mode": "raw",
                       "created_at": "2026-10-05T00:00:00", "updated_at": "2026-10-05T00:00:00"})
    statements = []
    queue._conn.set_trace_callback(statements.append)
    try:
        rows = controller.task_rows()
    finally:
        queue._conn.set_trace_callback(None)
    assert len(rows) == 13
    assert len([s for s in statements if s.lstrip().upper().startswith("SELECT")]) == 1
    assert [row["id"] for row in rows if row.get("verify_status") == "done"] == ["stages"]
    assert all("verify_summary" not in row for row in rows)
    assert controller.get_task_row("stages")["verify_status"] == "done"
    assert queue.get_jobs_by_ids(["stages"])["stages"]["verify_status"] == "done"
    assert queue.list_jobs("done")[0]["verify_status"] == "done"
    with queue._write_transaction():
        queue._conn.execute("UPDATE manifests SET metadata_json='{' WHERE job_id='stages'")
    assert not controller.get_task_row("stages").get("verify_status")
    assert len(controller.task_rows()) == 13
