# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Small, bounded video-frame sampler for visual transcript verification.

Frames are extracted locally with the same ffmpeg binary used by the ASR
pipeline and returned as data URLs.  Nothing is written to the project or sent
over the network by this module; the caller decides whether to include the
frames in a multimodal request.
"""
from __future__ import annotations

import base64
import re
import subprocess
from pathlib import Path
from typing import Mapping, Sequence

from .audio import get_ffmpeg


DEFAULT_FRAME_COUNT = 6
MAX_FRAME_COUNT = 12
MAX_FRAME_BYTES = 2_000_000
LOCAL_MEDIA_INPUT = (
    "-protocol_whitelist", "file,pipe", "-format_whitelist",
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,ogg,aac,flac,avi,asf,flv,mpeg,mpegts",
)

_TIME_TOKEN_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")


def _parse_single_time(token: str) -> float | None:
    match = _TIME_TOKEN_RE.match(token.strip())
    if match is None:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    if minutes >= 60 and match.group(1) is not None:
        return None
    if seconds >= 60:
        return None
    return float(hours * 3600 + minutes * 60 + seconds)


def parse_locator_seconds(locator: str) -> tuple[float, float] | None:
    """Parse ``m:ss``, ``mm:ss``, ``h:mm:ss`` or ``start-end`` locator into seconds."""
    text = str(locator or "").strip().strip("[]").strip()
    if not text:
        return None
    if "-" in text:
        parts = text.split("-", 1)
        start = _parse_single_time(parts[0])
        end = _parse_single_time(parts[1])
        if start is None or end is None:
            return None
        if end < start:
            start, end = end, start
        return (start, end)
    point = _parse_single_time(text)
    return (point, point) if point is not None else None


def build_targeted_timestamps(
    targets: Sequence[tuple[float, float]],
    duration_sec: float = 0.0,
    *,
    max_frames: int = 10,
) -> list[tuple[int, float]]:
    """Build bounded ``(target_index, timestamp_sec)`` extraction plan for doubts.

    Up to 3 targets get 3 frames each; 4–5 targets get 2 frames each. Every target
    receives at least 1 frame before extra budget is distributed round-robin.
    """
    valid_targets = list(targets)
    if not valid_targets:
        return []
    cap = max(1, min(int(max_frames), MAX_FRAME_COUNT))
    n = len(valid_targets)
    base_per = 3 if n <= 3 else 2
    if n * base_per > cap:
        base_per = max(1, cap // n)
    counts = [base_per for _ in range(n)]
    # Ensure total never exceeds cap; when n > cap, only the first cap targets get 1 frame.
    if n > cap:
        counts = [1 if i < cap else 0 for i in range(n)]
    else:
        used = sum(counts)
        idx = 0
        while used < cap and any(c < 3 for c in counts):
            if counts[idx] < 3:
                counts[idx] += 1
                used += 1
            idx = (idx + 1) % n
            if idx == 0 and all(c >= 3 for c in counts):
                break

    duration = max(0.0, float(duration_sec or 0.0))
    upper = max(0.0, duration - 0.05) if duration > 0 else None

    def _clamp(ts: float) -> float:
        value = max(0.0, float(ts))
        if upper is not None:
            value = min(value, upper)
        return round(value, 3)

    plan: list[tuple[int, float]] = []
    seen_global: list[float] = []
    for target_idx, (raw_start, raw_end) in enumerate(valid_targets):
        k = counts[target_idx]
        if k <= 0:
            continue
        start = max(0.0, float(raw_start))
        end = max(start, float(raw_end))
        span = end - start
        if span <= 4.0:
            mid = (start + end) / 2.0
            if k >= 3:
                raw_points = [mid - 0.6, mid, mid + 0.6]
            elif k == 2:
                raw_points = [mid - 0.35, mid + 0.35]
            else:
                raw_points = [mid]
        else:
            raw_points = [start + span * ((i + 1) / (k + 1)) for i in range(k)]

        local_kept: list[float] = []
        for pt in raw_points:
            ts = _clamp(pt)
            if any(abs(ts - prev) < 0.25 for prev in local_kept):
                continue
            local_kept.append(ts)
            if any(abs(ts - prev) < 0.25 for prev in seen_global):
                continue
            seen_global.append(ts)
            plan.append((target_idx, ts))
            if len(plan) >= cap:
                return plan
    return plan


def sample_timestamps(
    duration_sec: float,
    segments: Sequence[Mapping[str, object]] | None = None,
    *,
    count: int = DEFAULT_FRAME_COUNT,
) -> list[float]:
    """Return stable timestamps that cover the video without over-sampling.

    When ASR segments are available, choose segment midpoints spread across
    the source.  This puts subtitles in the frame more often than sampling the
    exact beginning/end of a clip, while keeping the request bounded.
    """
    count = max(1, min(int(count), MAX_FRAME_COUNT))
    duration = max(0.0, float(duration_sec or 0.0))
    candidates: list[float] = []
    for segment in segments or ():
        try:
            start = max(0.0, float(segment.get("start", 0.0)))
            end = max(start, float(segment.get("end", start)))
        except (TypeError, ValueError, AttributeError):
            continue
        text = str(segment.get("text") or "").strip()
        if text:
            candidates.append((start + end) / 2.0)
    if candidates:
        if len(candidates) > count:
            step = len(candidates) / count
            candidates = [candidates[min(len(candidates) - 1, int(i * step))] for i in range(count)]
    elif duration > 0:
        # Keep a small margin so a fade-in/fade-out frame is not the only
        # evidence sent to the visual model.
        margin = min(1.0, duration * 0.05)
        span = max(0.0, duration - margin * 2)
        candidates = [margin + span * ((i + 0.5) / count) for i in range(count)]
    else:
        candidates = [0.0]
    result: list[float] = []
    for value in candidates:
        value = max(0.0, min(value, duration if duration > 0 else value))
        if not result or abs(value - result[-1]) > 0.05:
            result.append(round(value, 3))
    return result[:count]


def extract_frame_data_urls(
    source_path: str | Path,
    timestamps: Sequence[float],
    *,
    ffmpeg_path: str = "",
    timeout_sec: float = 20.0,
    max_width: int = 1280,
    max_height: int | None = None,
    quality: int = 5,
    local_video_only: bool = False,
) -> list[dict[str, object]]:
    """Extract JPEG frames and return ``[{timestamp, data_url}]`` records.

    A single failed timestamp is skipped so a damaged frame or a short clip
    does not discard the whole transcript.  The method is intentionally
    fail-soft because visual review is an enhancement after local ASR.
    """
    source = Path(source_path).expanduser()
    if not source.is_file():
        return []
    try:
        ffmpeg = get_ffmpeg(ffmpeg_path)
    except Exception:
        return []
    width = max(64, int(max_width))
    q_value = max(2, min(31, int(quality)))
    if max_height is not None:
        height = max(64, int(max_height))
        scale_filter = (
            "yadif=mode=0:parity=-1:deint=1,"
            f"scale=w='min({width},iw)':h='min({height},ih)'"
            ":force_original_aspect_ratio=decrease:force_divisible_by=2"
        )
    else:
        scale_filter = f"yadif=mode=0:parity=-1:deint=1,scale={width}:-2"
    frames: list[dict[str, object]] = []
    for raw_timestamp in timestamps[:MAX_FRAME_COUNT]:
        try:
            timestamp = max(0.0, float(raw_timestamp))
        except (TypeError, ValueError):
            continue
        command = [
            ffmpeg,
            "-hide_banner", "-loglevel", "error",
            *(["-nostdin", "-threads", "1", *LOCAL_MEDIA_INPUT] if local_video_only else []),
            "-ss", f"{timestamp:.3f}",
            "-i", str(source),
            *(["-map", "0:V:0"] if local_video_only else []),
            "-frames:v", "1",
            "-vf", scale_filter,
            "-q:v", str(q_value),
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "pipe:1",
        ]
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(1.0, float(timeout_sec)),
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            continue
        data = completed.stdout or b""
        if completed.returncode != 0 or not data or len(data) > MAX_FRAME_BYTES:
            continue
        frames.append({
            "timestamp": timestamp,
            "data_url": "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"),
        })
    return frames
