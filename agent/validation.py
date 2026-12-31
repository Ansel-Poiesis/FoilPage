# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Local validation shared by the CLI and MCP tool handlers."""
from __future__ import annotations

import re
from typing import Any

from agent.client import AgentError
from engine.agent_protocol import AGENT_MAX_TEXT_BYTES, AGENT_MAX_CURSOR_CHARS


_TASK_ID = re.compile(r"^(?:job|dl):[a-f0-9]{12}$")
_DOC_TASK_ID = re.compile(r"^job:[a-f0-9]{12}$")
_REVISION = re.compile(r"^[a-f0-9]{64}$")


def task_id(value: str) -> str:
    if not isinstance(value, str) or not _TASK_ID.fullmatch(value):
        raise AgentError("invalid_argument", "任务 ID 必须是 job: 或 dl: 加 12 位小写十六进制")
    return value


def document_task_id(value: str) -> str:
    if not isinstance(value, str) or not _DOC_TASK_ID.fullmatch(value):
        raise AgentError("invalid_argument", "文稿任务 ID 必须是 job: 加 12 位小写十六进制")
    return value


def revision(value: str) -> str:
    if not isinstance(value, str) or not _REVISION.fullmatch(value):
        raise AgentError("invalid_argument", "请提供最近读取返回的 64 位 revision")
    return value


def tab(value: str) -> str:
    if value not in ("final", "raw"):
        raise AgentError("invalid_argument", "正文类型只能是 final 或 raw")
    return value


def read_options(tab_name: str, version_id: str = "") -> dict[str, str]:
    if tab_name not in ("final", "raw", "distill", "timeline"):
        raise AgentError("invalid_argument", "正文类型只能是 final、raw、distill 或 timeline")
    if version_id:
        if tab_name != "distill" or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", version_id):
            raise AgentError("invalid_argument", "精简稿版本标识无效")
        return {"tab": tab_name, "version_id": version_id}
    return {"tab": tab_name}


def text(value: str) -> str:
    if not isinstance(value, str):
        raise AgentError("invalid_argument", "正文必须是文本")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise AgentError("invalid_argument", "正文必须是有效 UTF-8") from None
    if size > AGENT_MAX_TEXT_BYTES:
        raise AgentError("request_too_large", "正文超过 2 MB，请缩短内容")
    return value


def listing(query: str, limit: int, cursor: str = "") -> dict[str, Any]:
    if not isinstance(query, str) or len(query) > 1000:
        raise AgentError("invalid_argument", "搜索文本须在 1000 字以内")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise AgentError("invalid_argument", "查询数量须在 1 到 200 之间")
    if (not isinstance(cursor, str) or len(cursor) > AGENT_MAX_CURSOR_CHARS
            or not re.fullmatch(r"[A-Za-z0-9_-]*", cursor)):
        raise AgentError("invalid_argument", "分页游标格式无效，请使用上一页返回的 next_cursor")
    return {"query": query, "limit": limit, **({"cursor": cursor} if cursor else {})}


def status(value: str) -> str:
    if not isinstance(value, str) or len(value) > 64 or any(ord(char) < 32 for char in value):
        raise AgentError("invalid_argument", "任务状态参数无效")
    return value


def metadata_changes(
    *, title: str | None = None, tags: list[str] | None = None, category: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if title is not None:
        if not isinstance(title, str) or not title.strip() or len(title) > 240:
            raise AgentError("invalid_argument", "标题须为 1 到 240 字的文本")
        result["title"] = title
    if category is not None:
        if not isinstance(category, str) or not category.strip() or len(category) > 40:
            raise AgentError("invalid_argument", "分类须为 1 到 40 字的文本")
        result["category"] = category
    if tags is not None:
        if not isinstance(tags, list) or len(tags) > 20 or any(
            not isinstance(value, str) or not value.strip() or len(value) > 24 for value in tags
        ):
            raise AgentError("invalid_argument", "最多可设置 20 个标签，每个标签为 1 到 24 字")
        result["tags"] = tags
    if not result:
        raise AgentError("invalid_argument", "请至少指定一个标题、标签或分类字段")
    return result


def prompt_text(value: str, *, max_length: int = 1000, required: bool = False) -> str:
    if not isinstance(value, str):
        raise AgentError("invalid_argument", "提示参数必须是文本")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise AgentError("invalid_argument", "提示参数必须是有效 UTF-8") from None
    cleaned = value.strip()
    if required and not cleaned:
        raise AgentError("invalid_argument", "提示参数不能为空")
    if len(cleaned) > max_length or any(ord(char) < 32 and char not in "\t\n\r" for char in cleaned):
        raise AgentError("invalid_argument", "提示参数超出长度限制或包含非法控制字符")
    return cleaned
