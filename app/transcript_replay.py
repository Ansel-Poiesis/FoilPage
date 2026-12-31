# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Map an unedited transcript to its actual ASR cues without interpolating words."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path


MAX_CLIP_SECONDS = 90
MAX_POSITION = 7 * 24 * 3600


def valid_interval(start, end) -> bool:
    return (all(type(n) in (int, float) and 0 <= n <= MAX_POSITION and math.isfinite(n)
                for n in (start, end)) and 0 < end - start <= MAX_CLIP_SECONDS)


def _compact(text: str) -> str:
    return "".join(text.split())


def timeline_path(task: dict, manifest: dict, output_dir: str) -> Path | None:
    """Only use subtitle sidecars registered with this job or derived from its raw filename."""
    from app.controller import AppController

    try:
        raw = task.get("raw_path") or manifest.get("raw_path")
        candidates = []
        if raw:
            raw = Path(raw).expanduser()
            candidates.append(raw.with_name(raw.stem.removesuffix("_raw") + "_segments.json"))
        if manifest.get("segments_path"):
            registered = Path(manifest["segments_path"]).expanduser()
            if registered not in candidates:
                candidates.append(registered)
        for path in candidates:
            if (not path.is_absolute() or not path.name.endswith("_segments.json")
                    or path.is_symlink()):
                continue
            if AppController.is_available_job_output(task, path, output_dir):
                return path
    except (OSError, ValueError, TypeError, RuntimeError, KeyError):
        pass
    return None


def load_transcript_timeline(path: Path, duration=None) -> tuple[str, list]:
    """Read the ASR source directly, independent of any deleted/edited Markdown."""
    if not path or path.is_symlink() or path.stat().st_size > 8_000_000:
        raise ValueError("Timeline unavailable")
    try:
        segments = json.loads(path.read_text(encoding="utf-8-sig"))
    except RecursionError as exc:
        raise ValueError("Invalid timeline") from exc
    if not isinstance(segments, list) or not 0 < len(segments) <= 20000:
        raise ValueError("Invalid timeline")
    if not (type(duration) in (int, float) and 0 < duration <= MAX_POSITION):
        duration = None
    parts, cues = [], []
    for row in segments:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise ValueError("Invalid segment")
        start, end = row.get("start"), row.get("end")
        if (not valid_interval(start, end) or (duration and start >= duration)
                or (cues and start < cues[-1][0])):
            raise ValueError("Invalid timing")
        part = " ".join(row["text"].split())
        if not part or "\0" in part:
            raise ValueError("Invalid segment")
        parts.append(part)
        cues.append([start, min(end, duration) if duration else end, len(_compact(part).encode("utf-16-le")) // 2])
    text = "\n".join(parts)
    if len(text) > 2_000_000:
        raise ValueError("Timeline too large")
    return text, cues


def frame_revision(task: dict, manifest: dict, text: str, cues: list) -> dict:
    """Bind excerpt selection to the original video and exact ASR timeline."""
    from engine.media_store import is_video_file

    if not is_video_file(Path(task["source_path"])):
        return {}
    snapshot = (task.get("id"), manifest.get("source_sha256"), text, cues)
    return {"frame_revision": hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()}


def replay_info(task: dict, manifest: dict, text: str | None, timeline: Path | None) -> dict:
    """Return only validated time bounds and compact UTF-16 lengths to the reader."""
    duration = manifest.get("duration_sec")
    if not (type(duration) in (int, float) and 0 < duration <= MAX_POSITION):
        duration = None
    base = {"duration": duration}
    try:
        if not task.get("source_path") or not Path(task["source_path"]).is_file():
            return {**base, "code": "missing_source"}
        if text is None:
            return {**base, "code": "source_only"}
        if not timeline or not text or len(text) > 2_000_000:
            return {**base, "code": "no_timeline"}
        source, cues = load_transcript_timeline(timeline, duration)
        revision = frame_revision(task, manifest, source, cues)

        # ASR writes original segments but the desktop may simplify the raw
        # article. Convert only when needed and keep boundaries unambiguous.
        expected = _compact(text)
        if _compact(source) != expected:
            from engine.text import convert_to_simplified
            parts = [_compact(s) for s in convert_to_simplified(source).split("\n")]
            if len(parts) != len(cues) or "".join(parts) != expected:
                return {**base, "code": "unaligned"}
            for cue, part in zip(cues, parts):
                cue[2] = len(part.encode("utf-16-le")) // 2
        return {**base, "code": "ready", "cues": cues, **revision}
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
        return {**base, "code": "no_timeline"}
