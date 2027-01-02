# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Pack and legacy coexistence on synthetic accounts, no customer or provider access."""
from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from app.agent_service import apply_agent_translation, apply_agent_verification, apply_title_optimization, batch_apply_agent_translation
from app.bridge import _public_alipay_contract
from app.translation_service import translate_article
from app.worker import Worker
from engine.agent_client import AgentError, AgentResult, AgentStage, VerificationResult, settle_agent_stages
from engine.queue_store import QueueStore
from engine.subscription import status
from engine.usage import estimate_pack_units
from engine.validate import ContractValidationError
from test_agent_stages import _enqueue, _manifest
from test_alipay_payment_bridge import ORDER, order
from test_beta_access import fixture_account, grant
from test_hosted_preflight import HEALTH, desktop


def hosted(tmp_path, **patches):
    claims = {"billing_version": 2, "credit_pack_balance": 50.5, "plan_id": "free",
              "credit_balance": 0, "beta": grant(active=False), **patches}
    settings, signed = fixture_account(tmp_path, now=time.time(), **claims)
    settings.update(agent_billing_mode="hosted", _agent_device_id=signed["device_id"],
                    title_optimization_enabled=True, _agent_operation_id="combined")
    return settings


def test_frozen_legacy_balance_is_visible_but_only_pack_is_available(tmp_path):
    bridge = desktop(tmp_path, plan_id="free", credit_balance=250, billing_version=2, credit_pack_balance=0.5)
    bridge._subscription_service = HEALTH
    bridge._subscription_service_base = "https://fixture.invalid"
    bridge._subscription_service_checked = time.monotonic()
    current = bridge.get_subscription_status()
    assert current["billing_version"] == current["max_concurrency"] == 2
    assert current["active"] is False and current["credit_balance"] == 0
    assert current["legacy_credit_balance"] == 250
    assert current["agent_usage_remaining"] == current["credit_pack_balance"] == 0.5
    assert current["hosted_agent_ready"] is True
    with patch("threading.Thread.start") as start:
        assert bridge.translate_text("job:a")["ok"]
        start.assert_called_once()


@pytest.mark.parametrize("beta", [True, False])
def test_pack_keeps_old_advanced_concurrency_and_beta_separate(tmp_path, beta):
    settings = hosted(tmp_path, plan_id="advanced", max_concurrency=4, credit_balance=19, beta=grant(active=beta))
    current = status(settings, device_id=settings["_agent_device_id"])
    assert current["max_concurrency"] == 4 and current["unlimited_credits"] is beta
    assert current["active"] and current["credit_balance"] == 19
    assert current["credit_pack_balance"] == 50.5 and current["agent_usage_remaining"] == 69.5
    settings["subscription_expires_at"] = "2020-01-01T00:00:00Z"
    expired = status(settings, device_id=settings["_agent_device_id"])
    assert expired["max_concurrency"] == 2 and not expired["active"]
    assert expired["legacy_credit_balance"] == 19 and expired["agent_usage_remaining"] == 50.5


def test_paused_credits_remain_visible_but_spending_stops(tmp_path):
    bridge = desktop(tmp_path, billing_version=2, credit_pack_balance=125.3,
                     order_review={"paused": True}, beta=grant())
    current = bridge.get_subscription_status()
    assert current["hosted_agent_state"] == "order_review_paused"
    assert current["legacy_credit_balance"] == 498 and current["credit_pack_balance"] == 125.3
    assert not current["unlimited_credits"] and current["agent_usage_remaining"] == 0


@pytest.mark.parametrize("amount", [True, -1, "0.5", 0.51, None, float("inf"), float("nan")])
def test_invalid_pack_claim_cannot_grant_or_change_pricing(tmp_path, amount):
    settings = hosted(tmp_path, credit_pack_balance=amount)
    settings.update(credit_pack_balance=9999, billing_version=2)
    current = status(settings, device_id=settings["_agent_device_id"])
    assert current["billing_version"] == 1 and not current["license_verified"]
    assert not current["credit_pack_balance"] and current["max_concurrency"] == 1


@pytest.mark.parametrize("field", ["account_login_token", "account_user_id", "license_token", "_agent_device_id"])
def test_pack_requires_a_live_account_and_device(tmp_path, field):
    settings = hosted(tmp_path)
    settings[field] = ""
    current = status(settings, device_id=settings["_agent_device_id"])
    assert not current["credit_pack_balance"] and current["billing_version"] == 1


LIGHT = {"id": "alipay-light-once-v1", "plan_id": "light", "product_kind": "credit_pack",
         "period": "once", "months": 0, "credits": 100, "currency": "CNY", "amount_minor": 600, "amount": "6.00"}
REGULAR = {**LIGHT, "id": "alipay-regular-once-v1", "plan_id": "regular", "credits": 500,
           "amount_minor": 2400, "amount": "24.00"}


def catalog(*offers):
    return {"ok": True, "provider": "alipay_page_pay", "billing_version": 2, "configured": True,
            "enabled": True, "processing_enabled": True, "max_order_amount_minor": 3000,
            "catalog": [{"id": quote["plan_id"], "purchasable": True,
                         "offers": [{**quote, "purchasable": True, "status": "ready", "internal": "hidden"}]}
                        for quote in offers]}


def test_signed_version_routes_new_checkout_and_mixed_history(tmp_path):
    bridge = desktop(tmp_path, plan_id="free", credit_balance=0, billing_version=2, credit_pack_balance=0)
    pack_order = order(snapshot=LIGHT, status="credited")
    bridge._account_request = Mock(return_value={**catalog(LIGHT, REGULAR), "order": pack_order,
                                               "orders": [pack_order, order(order_id="f" * 32)]})
    assert not bridge.create_alipay_order("standard", "month", "old-quote-001")["ok"]
    bridge._account_request.assert_not_called()
    config = bridge.get_alipay_payment_config()
    assert config["ok"] and config["billing_version"] == 2 and "hidden" not in json.dumps(config)
    assert [p["offers"][0]["amount"] for p in config["catalog"]] == ["6.00", "24.00"]
    assert bridge.create_alipay_order("light", "once", "pack-quote-001")["order"]["snapshot"] == LIGHT
    assert [o["snapshot"]["period"] for o in bridge.list_alipay_orders()["orders"]] == ["once", "month"]
    assert bridge.get_alipay_order(ORDER)["ok"] and bridge.query_alipay_order(ORDER)["ok"]
    calls = bridge._account_request.call_args_list
    assert [call.args[1] for call in calls] == [
        "/v2/alipay/orders/" + path for path in ("config", "create", "list", "status", "query")]
    assert bridge.get_subscription_status()["credit_pack_balance"] == 0  # orders never grant local credit
    bridge._account_request.return_value = {**catalog(LIGHT), "billing_version": 1}
    assert not bridge.get_alipay_payment_config()["ok"]


def test_unsafe_pack_quotes_and_partner_limits_do_not_enable_checkout(tmp_path):
    for patch_fields in ({"amount": "5.99"}, {"amount": "7.00", "amount_minor": 700}, {"credits": 99},
                         {"credits": True}, {"months": 1}, {"id": REGULAR["id"]}, {"plan_id": []}):
        assert not _public_alipay_contract(catalog({**LIGHT, **patch_fields}))["catalog"]
    assert not _public_alipay_contract(catalog(LIGHT, LIGHT))["catalog"]
    limit = _public_alipay_contract({**catalog(LIGHT, REGULAR), "max_order_amount_minor": 800})
    assert [p["purchasable"] for p in limit["catalog"]] == [True, False]
    public = _public_alipay_contract({**catalog(LIGHT), "enabled": False})
    assert public["billing_version"] == 2 and not public["catalog"][0]["purchasable"]
    bridge = desktop(tmp_path)
    bridge._account_request = Mock()
    assert not bridge.create_alipay_order("light", "once", "stale-client-001")["ok"]
    bridge._account_request.assert_not_called()


@pytest.mark.parametrize("text,body,title", [
    ("短", 0.5, 0.5), ("字" * 1000, 0.5, 0.5), ("📝" * 1001, 0.6, 0.6),
    ("\ufeff  " + "甲" * 500 + "\r\n" + "乙" * 499 + "\t", 0.5, 0.5),
    ("字" * 2001, 1.1, 1), ("字" * 7500, 3.8, 1), ("字" * 9000, 4.5, 1),
], ids=["minimum", "1000", "emoji", "newlines", "title-cap", "verify-dual", "verify-single"])
def test_pack_quote_matches_service_boundaries(text, body, title):
    assert estimate_pack_units(text) == body
    assert estimate_pack_units(text, "title") == title


def reservation(units=0.5, charge="pack", limit=3):
    return {"status": "pending", "request_id": "fake", "receipt": "fake",
            "model": "qwen-plus", "charge": charge, "units": units, "call_limit": limit}


def test_real_body_and_title_share_raw_operation_even_at_zero_remaining(tmp_path):
    settings = hosted(tmp_path, credit_pack_balance=0.5)
    settings["_agent_stage_settlements"] = []
    manifest = _manifest(tmp_path)
    result = AgentResult("knowledge", "# 原标题\n\n校对稿", "qwen-plus")
    with patch.object(AgentStage, "_post", side_effect=[reservation(), reservation(0, "included"),
                                                       {"status": "succeeded"}, {"status": "succeeded"}]) as post, \
         patch("app.agent_service.rewrite_transcript", return_value=result), \
         patch("engine.title_optimizer.optimize_title", return_value="新标题"):
        article = apply_agent_translation(manifest, settings, write_manifest_file=False)
        refreshed = hosted(tmp_path, credit_pack_balance=0)
        refreshed["_agent_stage_settlements"] = settings["_agent_stage_settlements"]
        titled = apply_title_optimization(article, refreshed, write_manifest_file=False)
        assert titled["title_status"] == "done" and titled["title_usage_units"] == 0
        meta = settle_agent_stages(settings["_agent_stage_settlements"], success=True)
    assert meta["body_usage_units"] == 0.5 and meta["title_usage_units"] == 0
    assert [call.args[0] for call in post.call_args_list] == ["begin", "begin", "commit", "commit"]
    body, title = [call.args[1] for call in post.call_args_list[:2]]
    assert body.pop("include_title") is True
    assert body["stage"] == "body" and title == {**body, "stage": "title"}
    assert body["billing_version"] == 2 and body["input_text"] == Path(manifest["raw_path"]).read_text("utf8")


def test_included_title_rejects_a_late_downgrade_to_a_paid_legacy_request(tmp_path):
    settings = hosted(tmp_path)
    settings["_agent_stage_settlements"] = []
    with patch.object(AgentStage, "_post", side_effect=[reservation(), reservation(1, "credits"),
                                                       {"status": "refunded"}, {"status": "succeeded"}]) as post:
        with AgentStage(settings, "body", "同稿", "same", include_title=True):
            pass
        settings["license_token"] = ""
        with pytest.raises(AgentError), AgentStage(settings, "title", "同稿", "same"):
            pytest.fail("bundled title must never fall back to a charge")
        assert post.call_args_list[1].args[1]["billing_version"] == 2
        assert settle_agent_stages(settings["_agent_stage_settlements"], success=True)["body_usage_units"] == 0.5
    assert [call.args[0] for call in post.call_args_list] == ["begin", "begin", "abort", "commit"]


def test_fidelity_rejection_releases_pack_before_replacing_an_article(tmp_path):
    settings = hosted(tmp_path)
    manifest = _manifest(tmp_path)
    prior = tmp_path / "published.md"
    prior.write_text("既有稿件", encoding="utf8")
    manifest["final_path"] = str(prior)
    fallback = AgentResult("knowledge", "已回退", "qwen-plus", fidelity_fallback=True)
    with patch.object(AgentStage, "_post", side_effect=[reservation(), {"status": "refunded"}]) as post, \
         patch("app.agent_service.rewrite_transcript", return_value=fallback):
        with pytest.raises(AgentError) as error:
            apply_agent_translation(manifest, settings, write_manifest_file=False)
        assert error.value.code == "fidelity_fallback" and error.value.stage_metadata["body_usage_units"] == 0
        skipped = apply_title_optimization(manifest, {**settings, "_agent_body_failed": True}, write_manifest_file=False)
        assert skipped["title_status"] == "skipped" and skipped["title_usage_units"] == 0
    assert [call.args[0] for call in post.call_args_list] == ["begin", "abort"]
    assert prior.read_text(encoding="utf8") == "既有稿件"


def test_worker_failed_pack_has_no_title_or_verification_charge_and_body_retry_is_independent(tmp_path):
    settings = hosted(tmp_path)
    settings.update(agent_enabled=True, agent_verify_enabled=True)
    queue = QueueStore(str(tmp_path / "worker.db"))
    _enqueue(queue, tmp_path)
    fallback = AgentResult("knowledge", "已回退", "qwen-plus", fidelity_fallback=True)
    draft = AgentResult("knowledge", "整理完成", "qwen-plus")
    try:
        with patch.object(AgentStage, "_post", side_effect=[reservation(), {"status": "refunded"},
                                                           reservation(), {"status": "succeeded"}]) as post, \
             patch("run_engine.run", return_value=_manifest(tmp_path)), \
             patch("app.agent_service.rewrite_transcript", side_effect=[fallback, draft]):
            assert Worker(queue, worker_id="fixture", agent_settings=settings).step()
            job = queue.get_job("stages")
            assert job["body_status"] == job["title_status"] == "skipped"
            assert job["body_usage_units"] == job["title_usage_units"] == 0
            assert [c.args[0] for c in post.call_args_list] == ["begin", "abort"]
            assert post.call_args_list[0].args[1]["include_title"] is True
            retry = {**settings, "_retry_refinement_stage": "body"}
            assert batch_apply_agent_translation(["stages"], queue, retry)["done"] == 1
            assert [c.args[0] for c in post.call_args_list] == ["begin", "abort", "begin", "commit"]
            assert "include_title" not in post.call_args_list[2].args[1]
            assert queue.get_job("stages")["body_usage_units"] == 0.5
    finally:
        queue.close()


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_title_still_charges_a_separate_whole_credit(tmp_path, version):
    settings = hosted(tmp_path, billing_version=version, plan_id="standard", credit_balance=3)
    with patch.object(AgentStage, "_post", side_effect=[reservation(1, "credits"), {"status": "succeeded"}]) as post:
        with AgentStage(settings, "title", "稿件", "legacy") as stage:
            assert stage.metadata()["title_usage_units"] == 1
    assert post.call_args_list[0].args[1].get("billing_version", 1) == version


@pytest.mark.parametrize("units", [True, 0.51, 1, "0.5"])
def test_malformed_or_overpriced_reservation_aborts_before_chat(tmp_path, units):
    with patch.object(AgentStage, "_post", side_effect=[reservation(units), {"status": "refunded"}]) as post:
        with pytest.raises(AgentError), AgentStage(hosted(tmp_path), "body", "短", "bad-units"):
            pytest.fail("bad quote reached generation")
    assert [call.args[0] for call in post.call_args_list] == ["begin", "abort"]


@pytest.mark.parametrize("dual,limit,units", [(True, 7500, 3.8), (False, 9000, 4.5)])
def test_verification_excerpt_includes_markers_inside_billing_cap(tmp_path, dual, limit, units):
    manifest = _manifest(tmp_path)
    Path(manifest["raw_path"]).write_text("中" * 20000, encoding="utf8")
    final = tmp_path / "article.md"
    if dual:
        final.write_text("稿" * 20000, encoding="utf8")
    manifest["final_path"] = str(final)
    with patch.object(AgentStage, "_post", side_effect=[reservation(units), {"status": "succeeded"}]) as post, \
         patch("app.agent_service.verify_transcript", return_value=VerificationResult("pass", 95, "一致")):
        apply_agent_verification(manifest, hosted(tmp_path), write_manifest_file=False)
    payload = post.call_args_list[0].args[1]
    assert payload["action"] == "verify" and payload["billing_version"] == 2
    assert len(payload["input_text"]) == limit and "末尾节选" in payload["input_text"]
    assert post.call_args_list[-1].args[0] == "commit"


@pytest.mark.parametrize("count,expected_calls,code", [
    (25, 0, "hosted_input_too_long"), (13, 1, "translation_segment_mismatch"), (1, 2, "translation_segment_mismatch"),
])
def test_translation_protects_remaining_batch_slots_before_retry(tmp_path, count, expected_calls, code):
    manifest = _manifest(tmp_path)
    Path(manifest["raw_path"]).write_text("\n\n".join(["文稿"] * count), encoding="utf8")
    with patch.object(AgentStage, "_post", side_effect=[reservation(limit=2), {"status": "refunded"}]) as post, \
         patch("app.translation_service.chat_completion", return_value='{"translations":[]}') as chat:
        with pytest.raises(AgentError) as error:
            translate_article(manifest, hosted(tmp_path))
    assert error.value.code == code and chat.call_count == expected_calls
    assert [call.args[0] for call in post.call_args_list] == ["begin", "abort"]


def test_fractional_settlement_round_trip_does_not_relax_request_count_types(tmp_path):
    stages = [AgentStage(hosted(tmp_path), "body", "稿", f"op{i}") for i in range(2)]
    for stage, units in zip(stages, (0.6, 0.7)):
        stage.units, stage.charge, stage.request_count = units, "pack", 1
        stage._post = Mock(return_value={"status": "succeeded"})
    meta = settle_agent_stages(stages, success=True)
    assert meta["body_usage_units"] == 1.3 and type(meta["body_request_count"]) is int
    store = QueueStore(str(tmp_path / "queue.db"))
    try:
        _enqueue(store, tmp_path)
        store.claim_next("fixture")
        store.set_stage_metadata("stages", meta, worker_id="fixture")
        assert store.get_job("stages")["body_usage_units"] == 1.3
        for bad in ({"body_usage_units": 0.55}, {"body_request_count": 1.5}):
            with pytest.raises(ContractValidationError):
                store.set_stage_metadata("stages", bad, worker_id="fixture")
    finally:
        store.close()
