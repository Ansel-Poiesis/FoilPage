# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Export finished Markdown articles with clean YAML frontmatter to a user corpus directory."""
from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Mapping

from engine.library_location import (
    has_link_or_reparse_ancestor,
    is_link_or_reparse,
    is_unc_or_device_path,
    is_windows_reserved_name,
    validate_storage_path,
)

_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_JOB_ID_FRONTMATTER_RE = re.compile(r"(?m)^foilpage_job_id:\s*[\"']?([^\"'\r\n]+)[\"']?\s*$")


def _yaml_scalar(value: object) -> str:
    text = " ".join(str(value or "").replace("\x00", "").split()).strip()
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _safe_stem(title: str, fallback: str = "FoilPage-文档") -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub(" ", str(title or "")).strip(" .")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > 64:
        cleaned = cleaned[:64].rstrip(" .-_")
    if cleaned and (Path(cleaned).is_reserved() or is_windows_reserved_name(cleaned)):
        cleaned = f"_{cleaned}"
    return cleaned or fallback


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _same_job_id(path: Path, job_id: str) -> bool:
    if not job_id or is_link_or_reparse(path) or not path.is_file():
        return False
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:1200]
    except OSError:
        return False
    match = _JOB_ID_FRONTMATTER_RE.search(head)
    return bool(match and match.group(1).strip() == job_id)


def export_document_to_corpus(
    target_dir: str | Path,
    *,
    title: str,
    markdown: str,
    metadata: Mapping[str, object] | None = None,
) -> Path:
    """Write a frontmatter-enriched Markdown document into ``target_dir`` atomically."""
    raw_dir = str(target_dir or "").strip()
    if not raw_dir:
        raise ValueError("尚未配置语料归档目录")
    if is_unc_or_device_path(raw_dir) or "\x00" in raw_dir:
        raise ValueError("语料归档目录不支持网络共享或非法路径")
    raw_path = Path(raw_dir).expanduser()
    if has_link_or_reparse_ancestor(raw_path):
        raise ValueError("语料归档目录不支持符号链接或重解析点")
    validated = validate_storage_path(raw_path)
    if has_link_or_reparse_ancestor(validated):
        raise ValueError("语料归档目录不支持符号链接或重解析点")
    validated.mkdir(parents=True, exist_ok=True)

    meta = dict(metadata or {})
    job_id = str(meta.get("job_id") or meta.get("foilpage_job_id") or "").strip()
    created_at = str(meta.get("created_at") or "").strip()
    date_prefix = created_at[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created_at[:10]) else datetime.now().strftime("%Y-%m-%d")
    safe_title = _safe_stem(title or str(meta.get("source_title") or ""))

    candidate = validated / f"{date_prefix}-{safe_title}.md"
    if candidate.exists() and not _same_job_id(candidate, job_id):
        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "", job_id)
        suffix = safe_id[:6] if safe_id else datetime.now().strftime("%H%M%S")
        candidate = validated / f"{date_prefix}-{safe_title}-{suffix}.md"
        idx = 2
        while candidate.exists() and not _same_job_id(candidate, job_id):
            candidate = validated / f"{date_prefix}-{safe_title}-{suffix}-{idx}.md"
            idx += 1
    if not candidate.resolve().is_relative_to(validated.resolve()):
        raise ValueError("语料归档文件路径非法")

    tags_raw = meta.get("tags") or meta.get("agent_tags") or []
    tags = [str(t).strip() for t in tags_raw if isinstance(t, str) and str(t).strip()][:10]
    duration_sec = meta.get("duration_sec")
    try:
        dur_val = round(float(duration_sec), 1) if duration_sec is not None else 0.0
    except (TypeError, ValueError):
        dur_val = 0.0
    verify_score = meta.get("verify_score")
    score_val = int(verify_score) if isinstance(verify_score, int) and not isinstance(verify_score, bool) else 0
    speaker_count = meta.get("speaker_count")
    spk_val = int(speaker_count) if isinstance(speaker_count, int) and not isinstance(speaker_count, bool) and speaker_count >= 1 else 1

    fm_lines = [
        "---",
        f"title: {_yaml_scalar(title or safe_title)}",
        f"created_at: {_yaml_scalar(created_at or datetime.now().isoformat(timespec='seconds'))}",
        f"exported_at: {_yaml_scalar(datetime.now().isoformat(timespec='seconds'))}",
    ]
    source_title = str(meta.get("original_source_title") or meta.get("source_title") or "").strip()
    if source_title:
        fm_lines.append(f"source_title: {_yaml_scalar(source_title)}")
    source_url = str(meta.get("source_url") or "").strip()
    if source_url:
        fm_lines.append(f"source_url: {_yaml_scalar(source_url)}")
    if dur_val > 0:
        fm_lines.append(f"duration_sec: {dur_val}")
    if tags:
        fm_lines.append("tags: [" + ", ".join(_yaml_scalar(t) for t in tags) + "]")
    else:
        fm_lines.append("tags: []")
    verdict = str(meta.get("verify_verdict") or "").strip()
    if verdict:
        fm_lines.append(f"verify_verdict: {_yaml_scalar(verdict)}")
    if score_val > 0:
        fm_lines.append(f"verify_score: {score_val}")
    if spk_val > 1:
        fm_lines.append(f"speaker_count: {spk_val}")
    if job_id:
        fm_lines.append(f"foilpage_job_id: {_yaml_scalar(job_id)}")
    fm_lines.append("---")

    body = str(markdown or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    content = "\n".join(fm_lines) + "\n\n" + body + "\n"
    if is_link_or_reparse(candidate):
        raise ValueError("语料归档目标文件不支持符号链接或重解析点")
    _atomic_write_text(candidate, content)
    return candidate
