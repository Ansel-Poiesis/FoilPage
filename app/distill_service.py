# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Secondary AI text distillation (essence extraction & target-length rewrite).

Produces a standalone Markdown artifact beside the job's outputs without
overwriting the original edited draft (``final_path``) or raw transcript
(``raw_path``). Source resolution never depends on the original video file:
``raw_path`` -> ``segments_path`` -> ``final_path``.

Billing reuses the existing ``body`` AgentStage (both hosted credits and BYOK
work out of the box without changing the remote Worker allowlist).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Mapping

from engine.agent_client import (
    AgentError,
    AgentStage,
    _check_cancel,
    chat_completion,
    settle_agent_stages,  # noqa: F401 - re-exported for bridge_postprocess
)

DISTILL_PROMPT_VERSION = "distill-v1"
VALID_DISTILL_MODES = frozenset({"essence", "rewrite_length"})
MIN_TARGET_CHARS = 100
MAX_TARGET_CHARS = 10000
MAX_DISTILL_VERSIONS = 8
_SINGLE_PASS_MAX_CHARS = 12000
_CHUNK_CHARS = 5500

_STYLE_HINTS = {
    "emotional_copy": "文风偏向有画面感、细腻克制的情感与叙事表达，避免鸡汤口号。",
    "consulting": "文风偏向结构清晰、结论先行的专业咨询与分析表达，逻辑严密。",
    "knowledge": "文风偏向通俗凝练、干货密集的知识科普与教程表达，直击原理与方法。",
}


def distill_path(base_path: Path, run_id: str = "") -> Path:
    stem = base_path.stem.removesuffix("_raw")
    if run_id:
        if not re.fullmatch(r"[a-f0-9]{24}|[a-f0-9]{32}", run_id):
            raise ValueError("提炼运行标识无效")
        return base_path.parent / f"{stem}_精简.{run_id}.md"
    return base_path.parent / f"{stem}_精简.md"


def count_effective_chars(markdown: str) -> int:
    """Count readable characters in Markdown output excluding formatting markers."""
    body = re.sub(r"\A\s*# [^\n]+\n*", "", str(markdown or ""))
    body = re.sub(r"[#*_`>\[\]\(\)\-\s]+", "", body)
    return len(body)


def normalize_distill_versions(manifest: Mapping[str, object]) -> list[dict]:
    """Return existing distill version entries, synthesizing one from legacy single-file fields."""
    raw_list = manifest.get("distill_versions")
    versions: list[dict] = []
    seen_runs: set[str] = set()
    if isinstance(raw_list, list):
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            run_id = str(entry.get("run_id") or "").strip()
            path_str = str(entry.get("path") or "").strip()
            if not run_id or not path_str or run_id in seen_runs:
                continue
            if not Path(path_str).expanduser().is_file():
                continue
            seen_runs.add(run_id)
            raw_target = entry.get("target_chars", 0)
            target_chars = raw_target if isinstance(raw_target, int) and not isinstance(raw_target, bool) else (
                int(str(raw_target)) if str(raw_target).isdigit() else 0
            )
            raw_actual = entry.get("actual_chars", 0)
            actual_chars = raw_actual if isinstance(raw_actual, int) and not isinstance(raw_actual, bool) else 0
            versions.append({
                "run_id": run_id,
                "mode": str(entry.get("mode") or "essence"),
                "target_chars": max(0, target_chars),
                "actual_chars": max(0, actual_chars),
                "profile": str(entry.get("profile") or ""),
                "instruction": str(entry.get("instruction") or "")[:300],
                "path": path_str,
                "source_tab": str(entry.get("source_tab") or ""),
                "created_at": str(entry.get("created_at") or ""),
            })
    if not versions and manifest.get("distill_status") == "done":
        legacy_path = str(manifest.get("distill_path") or "").strip()
        if legacy_path and Path(legacy_path).expanduser().is_file():
            legacy_run = str(manifest.get("distill_run_id") or "legacy").strip() or "legacy"
            raw_target = str(manifest.get("distill_target_chars") or "")
            raw_actual = manifest.get("distill_actual_chars")
            actual_chars = raw_actual if isinstance(raw_actual, int) and not isinstance(raw_actual, bool) else 0
            if actual_chars <= 0:
                try:
                    actual_chars = count_effective_chars(Path(legacy_path).expanduser().read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    actual_chars = 0
            versions.append({
                "run_id": legacy_run,
                "mode": str(manifest.get("distill_mode") or "essence"),
                "target_chars": int(raw_target) if raw_target.isdigit() else 0,
                "actual_chars": actual_chars,
                "profile": str(manifest.get("distill_profile") or ""),
                "instruction": str(manifest.get("distill_instruction") or "")[:300],
                "path": legacy_path,
                "source_tab": str(manifest.get("distill_source_tab") or ""),
                "created_at": str(manifest.get("distill_created_at") or manifest.get("created_at") or ""),
            })
    return versions[:MAX_DISTILL_VERSIONS]


def prune_overflow_distill_files(
    previous_manifest: Mapping[str, object],
    kept_versions: list[dict],
) -> None:
    """Remove only distill files evicted beyond MAX_DISTILL_VERSIONS."""
    kept_paths = {str(Path(str(entry.get("path") or "")).expanduser()) for entry in kept_versions if entry.get("path")}
    base_raw = str(previous_manifest.get("raw_path") or previous_manifest.get("final_path") or "")
    if not base_raw:
        return
    base = Path(base_raw).expanduser()
    if not base.is_absolute():
        return
    candidates: list[tuple[str, str]] = []
    if isinstance(previous_manifest.get("distill_versions"), list):
        for entry in previous_manifest["distill_versions"]:
            if isinstance(entry, dict) and entry.get("run_id") and entry.get("path"):
                candidates.append((str(entry["run_id"]), str(entry["path"])))
    elif previous_manifest.get("distill_run_id") and previous_manifest.get("distill_path"):
        candidates.append((str(previous_manifest["distill_run_id"]), str(previous_manifest["distill_path"])))
    for run_id, path_str in candidates:
        if not re.fullmatch(r"[a-f0-9]{24}|[a-f0-9]{32}", run_id):
            continue
        candidate = Path(path_str).expanduser()
        if str(candidate) in kept_paths:
            continue
        expected = distill_path(base, run_id)
        if candidate == expected and candidate.resolve().parent == base.resolve().parent and not candidate.is_symlink():
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass


def discard_distill(manifest: Mapping[str, object]) -> None:
    """Remove only this run's generated distill artifact, never unrelated files."""
    run_id = str(manifest.get("distill_run_id") or "")
    if not re.fullmatch(r"[a-f0-9]{24}|[a-f0-9]{32}", run_id):
        return
    base_raw = str(manifest.get("raw_path") or manifest.get("final_path") or "")
    if not base_raw:
        return
    base = Path(base_raw).expanduser()
    if not base.is_absolute():
        return
    expected = distill_path(base, run_id)
    candidate = Path(str(manifest.get("distill_path") or "")).expanduser()
    if candidate == expected and candidate.resolve().parent == base.resolve().parent and not candidate.is_symlink():
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def _resolve_source_text(manifest: Mapping[str, object]) -> tuple[str, str, Path]:
    """Read source text without requiring the original media file.

    Priority: ``raw_path`` -> ``segments_path`` -> ``final_path``.
    """
    raw_value = str(manifest.get("raw_path") or "").strip()
    if raw_value:
        raw_file = Path(raw_value).expanduser()
        if raw_file.is_file():
            try:
                text = raw_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                raise AgentError("原始转写文本读取失败") from None
            if text:
                return "raw", text, raw_file

    segments_value = str(manifest.get("segments_path") or "").strip()
    if segments_value:
        seg_file = Path(segments_value).expanduser()
        if seg_file.is_file():
            try:
                items = json.loads(seg_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeError):
                items = None
            if isinstance(items, list):
                parts = [str(item.get("text") or "").strip() for item in items if isinstance(item, dict) and str(item.get("text") or "").strip()]
                if parts:
                    sep = "" if str(manifest.get("language") or "") in ("zh", "ja", "ko") else " "
                    rebuilt = re.sub(r"\s+", " ", sep.join(parts)).strip() if sep else "".join(parts).strip()
                    if rebuilt:
                        base = Path(raw_value).expanduser() if raw_value else seg_file
                        return "segments", rebuilt, base

    final_value = str(manifest.get("final_path") or "").strip()
    if final_value:
        final_file = Path(final_value).expanduser()
        if final_file.is_file():
            try:
                text = final_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                raise AgentError("整理稿文本读取失败") from None
            if text:
                base = Path(raw_value).expanduser() if raw_value else final_file
                return "final", text, base

    raise AgentError("未找到可用于提炼或改写的文本")


def _resolve_style_prompt(settings: Mapping[str, object], profile: str) -> str:
    value = str(profile or "").strip()
    if not value or value == "auto":
        return ""
    if value in _STYLE_HINTS:
        return _STYLE_HINTS[value]
    if value.startswith("custom:"):
        custom_id = value.removeprefix("custom:")
        profiles = settings.get("agent_custom_profiles")
        if isinstance(profiles, list):
            for entry in profiles:
                if isinstance(entry, dict) and str(entry.get("id") or "") == custom_id:
                    prompt = str(entry.get("system_prompt") or entry.get("prompt") or "").strip()
                    if prompt:
                        return f"遵循以下写作风格要求：\n{prompt[:1500]}"
    return ""


def _split_chunks(text: str, limit: int = _CHUNK_CHARS) -> list[str]:
    if len(text) <= limit:
        return [text]
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if len(para) > limit:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(para), limit):
                chunks.append(para[start : start + limit])
            continue
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) > limit and current:
            chunks.append(current)
            current = para
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [text[:limit]]


def _essence_prompts(title: str, instruction: str) -> tuple[str, str]:
    system = (
        "你是高密度中文信息编辑，擅长从音视频转写稿中提炼精华与核心重点。\n"
        "输出要求（使用简洁规范的 Markdown）：\n"
        "1. 开头用 `## 核心结论` 给出 1–2 句直击主旨的核心总结。\n"
        "2. 接着用 `## 关键要点` 输出 3–6 条结构化重点，每条以 `- **小标题**：具体内容` 展开，"
        "保留原文真实论据、数字、案例与限定条件，严禁编造或脑补原文没有的事实。\n"
        "3. 若原文包含金句、方法步骤或明确建议，在末尾补充 `## 金句与行动项`（1–3 条）；原文没有则省略，不要硬凑。\n"
        "4. 直接输出 Markdown 正文，不写开场白、不写“好的/以下是摘要”、不用代码围栏包裹。"
    )
    user_parts = []
    if title:
        user_parts.append(f"文稿标题：{title}")
    if instruction:
        user_parts.append(f"用户补充要求：{instruction}")
    user_parts.append("请基于以下原文提炼精华：")
    return system, "\n".join(user_parts)


def _rewrite_length_prompts(
    title: str, target_chars: int, style_hint: str, instruction: str
) -> tuple[str, str]:
    low = max(80, int(round(target_chars * 0.85)))
    high = int(round(target_chars * 1.15))
    lines = [
        f"你是专业的中文内容改写编辑，请将给定素材重写为一篇约 {target_chars} 字（建议控制在 {low}–{high} 字之间）的完整中文 Markdown 文章。",
        "核心要求：",
        "1. 严格忠实于原文的核心观点、事实、数据与案例，不得虚构原文未提及的数据或结论。",
        "2. 去除口水话、寒暄与机械重复，根据目标字数合理取舍细节：篇幅短时保留主干与最有力论据，篇幅长时保持流畅层次与清晰小标题。",
        "3. 语言自然、有节奏、可直接阅读或发布；适当使用二级标题和关键句加粗增强可读性。",
        "4. 直接输出 Markdown 正文，不写开场白或字数统计说明，不用代码围栏包裹。",
    ]
    if style_hint:
        lines.append(style_hint)
    system = "\n".join(lines)
    user_parts = []
    if title:
        user_parts.append(f"原稿标题：{title}")
    user_parts.append(f"目标字数：约 {target_chars} 字")
    if instruction:
        user_parts.append(f"用户补充要求：{instruction}")
    user_parts.append("请基于以下素材完成改写：")
    return system, "\n".join(user_parts)


def _condense_long_source(
    settings: Mapping[str, object], text: str, title: str, cancel_check
) -> str:
    chunks = _split_chunks(text, _CHUNK_CHARS)
    notes: list[str] = []
    system = (
        "你是资料速记员。请将这段转写片段压缩为忠实、紧凑的事实要点笔记（约原文 25%–35% 长度），"
        "必须保留全部关键观点、具体数字、案例名称、因果关系和反转观点，不得编造或遗漏主干。"
        "直接输出要点，不要寒暄。"
    )
    for idx, chunk in enumerate(chunks, 1):
        _check_cancel(cancel_check)
        reply = chat_completion(
            settings,
            [
                {"role": "system", "content": system},
                {"role": "user", "content": f"标题：{title or '未命名'}\n分段 {idx}/{len(chunks)}：\n\n{chunk}"},
            ],
            cancel_check=cancel_check,
        )
        cleaned = str(reply or "").strip()
        if cleaned:
            notes.append(f"【片段 {idx}】\n{cleaned}")
    if not notes:
        raise AgentError("长文本提炼未返回有效内容")
    return "\n\n".join(notes)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", delete=False,
        dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp",
    ) as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
        temp_path = Path(stream.name)
    try:
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def _strip_code_fence(reply: str) -> str:
    text = str(reply or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return text


def distill_article(
    manifest: Mapping[str, object],
    settings: Mapping[str, object],
    *,
    mode: str = "essence",
    target_chars: int = 0,
    profile: str = "",
    instruction: str = "",
    selection: str | None = None,
) -> dict:
    """Distill or rewrite a completed document into an independent Markdown tab."""
    if mode not in VALID_DISTILL_MODES:
        raise AgentError("AI 提炼/改写模式无效")
    resolved_chars = 0
    if mode == "rewrite_length":
        try:
            resolved_chars = int(target_chars)
        except (TypeError, ValueError):
            raise AgentError("目标字数必须是整数") from None
        if resolved_chars < MIN_TARGET_CHARS or resolved_chars > MAX_TARGET_CHARS:
            raise AgentError(f"目标字数需在 {MIN_TARGET_CHARS}–{MAX_TARGET_CHARS} 字之间")
    clean_instruction = str(instruction or "").strip()[:300]
    clean_profile = str(profile or "").strip()
    source_tab, source_text, base_path = _resolve_source_text(manifest)
    # Keep the source revision for the publish check. Only the chosen text
    # enters the model request and usage accounting in selection mode.
    if selection is not None:
        source_input = selection.strip()
        if not source_input:
            raise AgentError("请重新选择要提炼的文字")
        title = ""
    else:
        source_input = source_text
        title = str(manifest.get("source_title") or manifest.get("original_source_title") or "").strip()

    effective = dict(settings)
    operation_id = str(effective.get("_agent_operation_id") or uuid.uuid4().hex)
    run_id = str(effective.get("_distill_run_id") or uuid.uuid4().hex)
    cancel_check = effective.get("_cancel_check")
    source_revision = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    checkpoint = effective.get("_distill_checkpoint")
    if checkpoint:
        checkpoint(
            source_revision=source_revision,
            source_tab=source_tab,
            mode=mode,
            target_chars=resolved_chars,
            profile=clean_profile,
            prompt_version=DISTILL_PROMPT_VERSION,
        )

    stage = AgentStage(effective, "body", source_input, operation_id, cancel_check=cancel_check)
    output_file = distill_path(base_path, run_id)
    try:
        with stage:
            stage_settings = stage.settings
            if checkpoint:
                checkpoint(model=stage.model, billing_mode=stage.mode)
            _check_cancel(cancel_check)
            working_source = source_input
            if len(working_source) > _SINGLE_PASS_MAX_CHARS:
                working_source = _condense_long_source(stage_settings, working_source, title, cancel_check)
            _check_cancel(cancel_check)
            if mode == "essence":
                system_prompt, user_prefix = _essence_prompts(title, clean_instruction)
            else:
                style_hint = _resolve_style_prompt(stage_settings, clean_profile)
                system_prompt, user_prefix = _rewrite_length_prompts(
                    title, resolved_chars, style_hint, clean_instruction
                )
            reply = chat_completion(
                stage_settings,
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"{user_prefix}\n\n{working_source}"},
                ],
                cancel_check=cancel_check,
            )
            markdown = _strip_code_fence(reply)
            if not markdown:
                raise AgentError("AI 未返回有效正文，请重试")
            if title and not markdown.lstrip().startswith("# "):
                markdown = f"# {title}\n\n{markdown}"
            _atomic_write_text(output_file, markdown.rstrip() + "\n")
    except Exception:
        output_file.unlink(missing_ok=True)
        raise

    created_at = datetime.now().isoformat(timespec="seconds")
    actual_chars = count_effective_chars(markdown)
    new_entry = {
        "run_id": run_id,
        "mode": mode,
        "target_chars": resolved_chars,
        "actual_chars": actual_chars,
        "profile": clean_profile,
        "instruction": clean_instruction,
        "path": str(output_file),
        "source_tab": "selection" if selection is not None else source_tab,
        "created_at": created_at,
    }
    previous_versions = [v for v in normalize_distill_versions(manifest) if v.get("run_id") != run_id]
    all_versions = [new_entry, *previous_versions][:MAX_DISTILL_VERSIONS]

    updated = dict(manifest)
    updated.update({
        "distill_status": "done",
        "distill_mode": mode,
        "distill_target_chars": str(resolved_chars) if resolved_chars else "",
        "distill_actual_chars": actual_chars,
        "distill_profile": clean_profile,
        "distill_instruction": clean_instruction,
        "distill_created_at": created_at,
        "distill_path": str(output_file),
        "distill_run_id": run_id,
        "distill_source_tab": source_tab,
        "distill_source_revision": source_revision,
        "distill_prompt_version": DISTILL_PROMPT_VERSION,
        "distill_versions": all_versions,
        "distill_error": "",
    })
    return updated
