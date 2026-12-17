# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""The CLI and MCP propagate read-only history selectors; write scope stays fixed."""
import asyncio

import pytest

from agent import cli
from agent.client import AgentError
from agent.validation import read_options, tab

TASK = "job:123456abcdef"
VERSION = "c" * 24


class Recorder:
    def call(self, method, params):
        return {"method": method, "params": params}


def test_read_selectors_do_not_grant_write_access():
    assert read_options("distill", VERSION) == {"tab": "distill", "version_id": VERSION}
    assert read_options("timeline") == {"tab": "timeline"}
    for readonly in ("distill", "timeline"):
        with pytest.raises(AgentError):
            tab(readonly)
    for name, version in [("raw", VERSION), ("distill", "../file"), ("distill", "a" * 129), ("source", "")]:
        with pytest.raises(AgentError):
            read_options(name, version)


def test_history_cli_forwards_only_document_id_and_version(monkeypatch, capsys):
    import json
    monkeypatch.setattr(cli.AgentClient, "from_data_dir", lambda *args, **kwargs: Recorder())
    assert cli.main(["documents", "read", TASK, "--tab", "distill", "--version-id", VERSION]) == 0
    assert json.loads(capsys.readouterr().out)["result"] == {
        "method": "documents.read", "params": {"task_id": TASK, "tab": "distill", "version_id": VERSION}}


def test_history_mcp_accepts_search_version_in_read_only_mode():
    pytest.importorskip("mcp", reason="MCP tests run in the isolated Agent environment")
    from mcp import Client
    from agent.mcp_server import build_server

    async def run():
        args = {"task_id": TASK, "tab": "distill", "version_id": VERSION}
        async with Client(build_server(Recorder(), read_only=True)) as client:
            reply = await client.call_tool("read_document", args)
            assert not reply.is_error
            assert reply.structured_content == {"method": "documents.read", "params": args}
            timeline = {"task_id": TASK, "tab": "timeline"}
            reply = await client.call_tool("read_document", timeline)
            assert not reply.is_error
            assert reply.structured_content == {"method": "documents.read", "params": timeline}
    asyncio.run(run())
