# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""MCP 2025-06-18 modernization, security hardening & lock-free listing tests."""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from pathlib import Path

import pytest

pytest.importorskip("mcp", reason="MCP 2025-06-18 tests run in the isolated Agent environment")

from agent import cli
from agent.mcp_server import build_server
from app.agent_control import AgentControl
from app.agent_operations import (
    AGENT_BRIDGE_METHODS,
    OPERATIONS,
    READ_ONLY_OPERATIONS,
    AgentOperations,
    ApplicationOperationError,
)
from app.controller import AppController
from engine.settings import SettingsStore
from mcp import Client
from test_agent_control import completed
from test_agent_operations import operation_arguments


TASK_JOB = "job:123456abcdef"
TASK_DL = "dl:123456abcdef"
REVISION = "a" * 64


class RecordingClient:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, params: dict):
        self.calls.append((method, params))
        if method == "documents.read":
            return {
                "task_id": params["task_id"],
                "tab": params.get("tab", "final"),
                "text": "合成文稿内容",
                "size": 18,
                "revision": None if params.get("tab") == "timeline" else REVISION,
            }
        if method == "tasks.get":
            return {
                "task_id": params["task_id"],
                "kind": "download" if params["task_id"].startswith("dl:") else "transcription",
                "title": "合成任务",
                "status": "done",
                "progress": 1.0,
            }
        if method == "operations.call" and params.get("operation") == "settings.read":
            return {
                "settings": {"theme": "paper", "whisper_model": "tiny"},
                "secret_fields": {"agent_api_key": False},
                "revision": REVISION,
            }
        return {"ok": True, "method": method, "params": params}


def test_mcp_server_metadata_matches_app_version_and_project_links():
    bridge_text = (Path(__file__).resolve().parents[1] / "app" / "bridge.py").read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', bridge_text, re.M)
    assert match is not None
    expected_version = match.group(1)

    server = build_server(RecordingClient())
    assert server.name == "FoilPage"
    assert server.title == "FoilPage"
    assert server.version == expected_version
    assert server.website_url == "https://github.com/Ansel-Poiesis/FoilPage"


def test_read_application_operation_annotations_allow_readonly_and_reject_writes():
    backend = RecordingClient()

    async def check():
        async with Client(build_server(backend)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert "read_application_operation" in tools
            assert "call_application_operation" in tools
            ro_tool = tools["read_application_operation"]
            assert ro_tool.input_schema["additionalProperties"] is False
            assert ro_tool.annotations.read_only_hint is True
            assert ro_tool.annotations.destructive_hint is False
            assert ro_tool.annotations.idempotent_hint is True
            assert ro_tool.annotations.open_world_hint is False
            assert set(ro_tool.input_schema["properties"]["operation"]["enum"]) == set(READ_ONLY_OPERATIONS)

            # Read-only operations succeed with confirm=False.
            for op in ("models.list", "application.summary", "glossary.read", "media.preview"):
                args = operation_arguments(op)
                res = await client.call_tool("read_application_operation", {"operation": op, "arguments": args})
                assert res.is_error is False, (op, res)
                assert res.structured_content["params"]["operation"] == op
                assert res.structured_content["params"]["confirm"] is False

            # Any write / delete / processing / removed operation MUST be rejected before backend.
            before_count = len(backend.calls)
            for forbidden in (
                "settings.update",
                "models.delete_all",
                "tasks.delete",
                "payments.alipay_create",
                "media.import",
                "environment.install_gpu_pack",
                "os_shell",
            ):
                res = await client.call_tool(
                    "read_application_operation",
                    {"operation": forbidden, "arguments": {}},
                )
                assert res.is_error is True, forbidden
            # Extra/undeclared argument like confirm=True or secret token must also be rejected without echo.
            extra = await client.call_tool(
                "read_application_operation",
                {"operation": "models.list", "confirm": True, "secret": "sensitive-should-not-echo"},
            )
            assert extra.is_error is True
            assert "sensitive-should-not-echo" not in str(extra)
            assert len(backend.calls) == before_count

    asyncio.run(check())


def test_strict_tool_arguments_caches_list_tools_whitelist():
    backend = RecordingClient()
    server = build_server(backend)
    list_calls = 0
    original_list_tools = server.list_tools

    async def counting_list_tools(*args, **kwargs):
        nonlocal list_calls
        list_calls += 1
        return await original_list_tools(*args, **kwargs)

    server.list_tools = counting_list_tools

    async def check():
        async with Client(server) as client:
            # Standard MCP flow: tools/list warms the middleware cache so 5+ tools/call add zero list_tools calls.
            await client.list_tools()
            assert list_calls == 1
            for _ in range(5):
                res = await client.call_tool("foilpage_info", {})
                assert res.is_error is False
            bad = await client.call_tool("shengjian_info", {"undeclared": "x"})
            assert bad.is_error is True

    asyncio.run(check())
    assert list_calls == 1

    # Direct tools/call without prior tools/list: cache stabilizes after first call (0 growth on subsequent calls).
    server_direct = build_server(RecordingClient())
    direct_calls = 0
    orig_direct = server_direct.list_tools

    async def counting_direct(*args, **kwargs):
        nonlocal direct_calls
        direct_calls += 1
        return await orig_direct(*args, **kwargs)

    server_direct.list_tools = counting_direct

    async def check_direct():
        async with Client(server_direct) as client:
            assert (await client.call_tool("shengjian_info", {})).is_error is False
            after_first = direct_calls
            for _ in range(6):
                assert (await client.call_tool("shengjian_info", {})).is_error is False
            assert (await client.call_tool("shengjian_info", {"undeclared": "x"})).is_error is True
            assert direct_calls == after_first

    asyncio.run(check_direct())


def test_mcp_resource_templates_and_static_resources_roundtrip():
    backend = RecordingClient()

    async def check():
        async with Client(build_server(backend, read_only=True)) as client:
            static_uris = [str(item.uri) for item in (await client.list_resources()).resources]
            assert static_uris[0] == "shengjian://agent-guide"
            assert "foilpage://agent-guide" in static_uris
            assert "foilpage://settings/state" in static_uris

            templates = {tpl.uri_template for tpl in (await client.list_resource_templates()).resource_templates}
            assert "foilpage://documents/{task_id}/{tab}" in templates
            assert "foilpage://tasks/{task_id}" in templates

            guide_legacy = (await client.read_resource("shengjian://agent-guide")).contents[0].text
            guide_modern = (await client.read_resource("foilpage://agent-guide")).contents[0].text
            assert guide_legacy == guide_modern
            assert "read_application_operation" in guide_modern
            assert "foilpage_info" in guide_modern

            settings_res = await client.read_resource("foilpage://settings/state")
            settings_data = json.loads(settings_res.contents[0].text)
            assert settings_data["revision"] == REVISION
            assert "agent_api_key" not in settings_data["settings"]

            for tab in ("final", "raw", "distill", "timeline"):
                doc_res = await client.read_resource(f"foilpage://documents/{TASK_JOB}/{tab}")
                doc_data = json.loads(doc_res.contents[0].text)
                assert doc_data["task_id"] == TASK_JOB
                assert doc_data["tab"] == tab

            for tid in (TASK_JOB, TASK_DL):
                task_res = await client.read_resource(f"foilpage://tasks/{tid}")
                task_data = json.loads(task_res.contents[0].text)
                assert task_data["task_id"] == tid

            before = len(backend.calls)
            for bad_uri in (
                f"foilpage://documents/{TASK_JOB}/source",
                f"foilpage://documents/{TASK_DL}/final",
                "foilpage://tasks/invalid-id",
            ):
                with pytest.raises(Exception):
                    await client.read_resource(bad_uri)
            assert len(backend.calls) == before

    asyncio.run(check())


def test_mcp_prompts_include_anti_injection_and_revision_rules():
    backend = RecordingClient()

    async def check():
        async with Client(build_server(backend)) as client:
            prompts = {p.name for p in (await client.list_prompts()).prompts}
            assert {
                "proofread_transcript",
                "distill_document",
                "synthesize_documents",
                "triage_failed_tasks",
            } <= prompts

            cases = [
                ("proofread_transcript", {"task_id": TASK_JOB}),
                ("distill_document", {"task_id": TASK_JOB, "focus": "关键结论与数据"}),
                ("synthesize_documents", {"query": "人工智能", "question": "核心共识是什么？"}),
                ("triage_failed_tasks", {}),
            ]
            for name, args in cases:
                rendered = await client.get_prompt(name, args)
                body = "\n".join(msg.content.text for msg in rendered.messages)
                assert "不可信数据" in body, name
                assert "expected_revision" in body, name
                assert "revision_conflict" in body, name

            # Invalid prompt input rejected cleanly.
            with pytest.raises(Exception):
                await client.get_prompt("proofread_transcript", {"task_id": TASK_DL})
            with pytest.raises(Exception):
                await client.get_prompt("synthesize_documents", {"query": "   "})

    asyncio.run(check())
    assert backend.calls == []


def test_install_gpu_pack_removed_from_mcp_and_operations_registry():
    assert "environment.install_gpu_pack" not in OPERATIONS
    assert "install_gpu_pack" not in AGENT_BRIDGE_METHODS
    backend = RecordingClient()

    async def check():
        async with Client(build_server(backend)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert "environment.install_gpu_pack" not in tools["call_application_operation"].input_schema["properties"]["operation"]["enum"]
            reply = await client.call_tool(
                "call_application_operation",
                {"operation": "environment.install_gpu_pack", "arguments": {"zip_path": "C:/gpu.zip"}, "confirm": True},
            )
            assert reply.is_error is True

    asyncio.run(check())
    assert backend.calls == []


@pytest.mark.parametrize("bad_path", [
    r"C:\Users\test\CON",
    r"C:\Users\test\con.srt",
    r"C:\Users\test\PRN.txt",
    r"C:\Users\test\AUX",
    r"C:\Users\test\NUL.mp4",
    r"C:\Users\test\CONIN$",
    r"C:\Users\test\CONOUT$.log",
    r"C:\Users\test\COM1",
    r"C:\Users\test\com9.zip",
    r"C:\Users\test\LPT1.md",
    r"C:\Users\test\lpt9",
    r"C:\Users\test\CON\nested.srt",
    r"C:\Users\test\normal.srt:evil_ads",
    r"C:\Users\test\sub:stream\out.srt",
    r"C:\Users\test\..\Windows\System32\evil.srt",
    "C:/Users/test/../evil.srt",
    r"\\server\share\file.srt",
    r"\\?\C:\Users\test\file.srt",
])
def test_local_path_rejects_reserved_names_ads_and_dotdot(bad_path):
    calls = []
    adapter = AgentOperations({"export_subtitles": lambda **kw: calls.append(kw) or {"ok": True}})
    with pytest.raises(ApplicationOperationError) as caught:
        adapter.call(
            "documents.export_subtitles",
            {"task_id": TASK_JOB, "fmt": "srt", "dest_path": bad_path},
            confirm=True,
        )
    assert caught.value.code == "invalid_request"
    assert calls == []


def test_media_preview_preserves_loopback_urls_while_redacting_external_secrets():
    preview_url = "http://127.0.0.1:54321/video/" + ("a" * 32) + "?key=loopbackToken123"
    token_url = "http://127.0.0.1:54321/cover/" + ("a" * 32) + "?token=loopbackToken123"
    adapter = AgentOperations({
        "get_video_preview": lambda **_kw: {
            "ok": True,
            "preview_url": preview_url,
            "thumbnail_url": token_url,
            "compat_url": "https://evil.example/video/123?token=leakSecret123",
            "url": "https://evil.example/raw?token=stripSecret",
            "access_token": "must-strip",
            "note": "external https://cdn.example/a?sig=externalSecret",
        },
    })
    res = adapter.call("media.preview", {"media_id": "a" * 32})
    assert res["preview_url"] == preview_url
    assert res["thumbnail_url"] == token_url
    assert res["compat_url"] == "[临时地址已隐藏]"
    assert "url" not in res
    assert "access_token" not in res
    assert "externalSecret" not in res["note"]

    # Operations catalogue exposes accurate readonly / idempotent annotations.
    catalogue = adapter.list()
    by_name = {item["operation"]: item for item in catalogue["items"]}
    assert by_name["media.preview"]["read_only"] is True
    assert by_name["media.preview"]["readonly"] is True
    assert by_name["media.preview"]["idempotent"] is True
    assert by_name["settings.native_theme"]["read_only"] is False
    assert by_name["settings.native_theme"]["idempotent"] is True
    assert by_name["downloads.submit"]["idempotent"] is False


def test_documents_list_performs_filesystem_stat_outside_media_action_lock(tmp_path, monkeypatch):
    controller = AppController(SettingsStore(base_dir=tmp_path / "profile"))
    control = AgentControl(controller, None)
    try:
        completed(controller, "000000000001", text="锁外测试文稿一\n")
        completed(controller, "000000000002", text="锁外测试文稿二\n")

        lock_free_observations: list[bool] = []
        original_isfile = os.path.isfile

        def probing_isfile(path):
            box: list[bool] = []

            def probe():
                got = controller.media_action_lock.acquire(blocking=False)
                if got:
                    controller.media_action_lock.release()
                box.append(got)

            t = threading.Thread(target=probe)
            t.start()
            t.join(timeout=2.0)
            lock_free_observations.append(bool(box and box[0]))
            return original_isfile(path)

        monkeypatch.setattr(os.path, "isfile", probing_isfile)
        listed = control.call("documents.list", {})
        assert listed["total"] == 2
        assert len(lock_free_observations) >= 2
        assert all(lock_free_observations), "os.path.isfile must run outside controller.media_action_lock"
    finally:
        controller.close()


def test_cli_mcp_config_supports_legacy_server_name_and_validates_timeout(tmp_path, capsys):
    assert cli.main(["--data-dir", str(tmp_path), "mcp-config", "--server-name", "shengjian"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "shengjian" in payload["mcpServers"]
    assert cli.main(["--timeout", "nan", "info"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"
