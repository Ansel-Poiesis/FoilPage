# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""字幕导出纯函数（资产化第一刀：SRT/VTT）与软字幕锚点提取。

数据源是转写时保留的带时间轴分段（``TranscriptionResult.segments``，
落盘为任务目录的 ``*_segments.json``）。本模块同时提供本地同目录/内嵌
软字幕发现与清洗，作为专有名词拼写锚点，不读写无关目录、不依赖 GUI。
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path
from typing import Sequence

from .audio import get_ffmpeg
from .contracts import SubtitleSegment

_MIN_SEGMENT_SECONDS = 0.5
_MAX_GAP_SECONDS = 0.8
_SHORT_TEXT_CHARS = 12
_MAX_LINE_CHARS = 80


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).strip()


def _is_cjk(ch: str) -> bool:
    return bool(ch) and "\u4e00" <= ch <= "\u9fff"


def _join_text(a: str, b: str) -> str:
    """合并两段文本：中日韩相邻直接拼接，其余语言补空格。"""
    if not a:
        return b
    if not b:
        return a
    if _is_cjk(a[-1]) and _is_cjk(b[0]):
        return a + b
    return a + " " + b


def merge_segments(
    segments: Sequence[SubtitleSegment],
    *,
    min_seconds: float = _MIN_SEGMENT_SECONDS,
    max_gap: float = _MAX_GAP_SECONDS,
    short_chars: int = _SHORT_TEXT_CHARS,
    max_chars: int = _MAX_LINE_CHARS,
) -> list[SubtitleSegment]:
    """把过碎的时间轴合并成可读字幕行。

    规则（对中文口语转写友好）：
    - 与下一段间隔 <= max_gap 且累计文本仍短，或本段时长太短时并入下一段；
    - 合并结果单行不超过 max_chars，避免超长行。
    """
    if not segments:
        return []
    merged: list[SubtitleSegment] = []
    current = dict(segments[0])
    for next_seg in segments[1:]:
        text = _clean_text(str(current.get("text") or ""))
        next_text = _clean_text(str(next_seg.get("text") or ""))
        cur_speaker = _clean_text(str(current.get("speaker") or ""))
        next_speaker = _clean_text(str(next_seg.get("speaker") or ""))
        start = float(current.get("start") or 0.0)
        end = float(current.get("end") or start)
        n_start = float(next_seg.get("start") or end)
        n_end = float(next_seg.get("end") or n_start)
        gap = max(0.0, n_start - end)
        duration = max(0.0, end - start)
        merged_len = len(text) + len(next_text)
        if (
            cur_speaker == next_speaker
            and gap <= max_gap
            and merged_len <= max_chars
            and (len(text) < short_chars or duration < min_seconds)
        ):
            updated: dict[str, object] = {
                "start": start,
                "end": max(end, n_end),
                "text": _join_text(text, next_text),
            }
            if cur_speaker:
                updated["speaker"] = cur_speaker
            current = updated
        else:
            merged.append(_normalize(current))
            current = dict(next_seg)
    merged.append(_normalize(current))
    return merged


def _finite_seconds(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if value is None or value == "":
        return 0.0
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return max(0.0, parsed)


def _normalize(segment: dict) -> SubtitleSegment:
    raw_start = _finite_seconds(segment.get("start"))
    start = raw_start if raw_start is not None else 0.0
    raw_end = _finite_seconds(segment.get("end"))
    end = max(start, raw_end if raw_end is not None else start)
    normalized: SubtitleSegment = SubtitleSegment(
        start=round(start, 3),
        end=round(end, 3),
        text=_clean_text(str(segment.get("text") or "")),
    )
    speaker = _clean_text(str(segment.get("speaker") or ""))
    if speaker:
        normalized["speaker"] = speaker
    return normalized


def format_srt_timestamp(seconds: float) -> str:
    """SRT 时间戳：HH:MM:SS,mmm（毫秒用逗号）。"""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_vtt_timestamp(seconds: float) -> str:
    """VTT 时间戳：HH:MM:SS.mmm（毫秒用点）。"""
    return format_srt_timestamp(seconds).replace(",", ".")


def _should_prefix_speakers(rows: Sequence[SubtitleSegment], include_speakers: bool) -> bool:
    if not include_speakers:
        return False
    distinct = {
        str(seg.get("speaker") or "").strip()
        for seg in rows
        if str(seg.get("speaker") or "").strip()
    }
    return len(distinct) >= 2


def _cue_text(seg: SubtitleSegment, show_speakers: bool) -> str:
    speaker = str(seg.get("speaker") or "").strip() if show_speakers else ""
    if speaker:
        return f"[{speaker}] {seg['text']}"
    return seg["text"]


def segments_to_srt(
    segments: Sequence[SubtitleSegment],
    *,
    include_speakers: bool = True,
) -> str:
    rows = merge_segments(segments)
    if not rows:
        raise ValueError("无字幕段可导出")
    show_speakers = _should_prefix_speakers(rows, include_speakers)
    lines: list[str] = []
    for index, seg in enumerate(rows, start=1):
        lines.append(str(index))
        lines.append(
            f"{format_srt_timestamp(seg['start'])} --> "
            f"{format_srt_timestamp(seg['end'])}"
        )
        lines.append(_cue_text(seg, show_speakers))
        lines.append("")
    return "\n".join(lines)


def segments_to_vtt(
    segments: Sequence[SubtitleSegment],
    *,
    include_speakers: bool = True,
) -> str:
    rows = merge_segments(segments)
    if not rows:
        raise ValueError("无字幕段可导出")
    show_speakers = _should_prefix_speakers(rows, include_speakers)
    lines: list[str] = ["WEBVTT", ""]
    for seg in rows:
        lines.append(
            f"{format_vtt_timestamp(seg['start'])} --> "
            f"{format_vtt_timestamp(seg['end'])}"
        )
        lines.append(_cue_text(seg, show_speakers))
        lines.append("")
    return "\n".join(lines)


def build_subtitles(
    segments: Sequence[SubtitleSegment],
    fmt: str,
    *,
    include_speakers: bool = True,
) -> tuple[str, str]:
    """按格式生成字幕文本与扩展名。fmt: 'srt' | 'vtt'。"""
    fmt = (fmt or "").lower().lstrip(".")
    if fmt == "srt":
        return segments_to_srt(segments, include_speakers=include_speakers), "srt"
    if fmt == "vtt":
        return segments_to_vtt(segments, include_speakers=include_speakers), "vtt"
    raise ValueError(f"不支持的字幕格式: {fmt!r}")


def load_segments_file(path: str | Path) -> list[SubtitleSegment]:
    """读取落盘的 ``*_segments.json``，容忍缺失或异常时间轴字段。"""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list):
        raise ValueError("字幕数据格式非法：应为列表")
    rows: list[SubtitleSegment] = []
    for item in raw:
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        start = _finite_seconds(item.get("start"))
        end = _finite_seconds(item.get("end")) if item.get("end") is not None else start
        if start is None or end is None:
            continue
        rows.append(_normalize({**item, "start": start, "end": end}))
    return rows


# ------------------------------------------------------------------ 软字幕锚点

_SUBTITLE_EXTS = (".srt", ".vtt", ".ass")
_LANG_PRIORITY = (
    ".zh-hans", ".zh-cn", ".zh_cn", ".zh", ".chs", ".sc",
    "",
    ".zh-hant", ".zh-tw", ".cht",
    ".en", ".en-us", ".en-gb",
)
_SRT_INDEX_RE = re.compile(r"^\d+$")
_TIMECODE_RE = re.compile(
    r"^\d{1,2}:\d{2}:\d{2}[.,]\d{2,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[.,]\d{2,3}"
    r"|^\d{1,2}:\d{2}[.,]\d{2,3}\s*-->\s*\d{1,2}:\d{2}[.,]\d{2,3}"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ASS_TAG_RE = re.compile(r"\{[^}]*\}")
_ASCII_TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9._+-]{1,24}|\d+(?:\.\d+)?[A-Za-z]{1,4}\b")
_CN_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,8}")
_TERM_NOISE = frozenset({
    "webvtt", "kind", "captions", "language", "align", "position", "line",
    "font", "color", "http", "https", "www", "com", "srt", "vtt", "ass",
})


def _language_rank(suffix_tail: str) -> int:
    low = suffix_tail.casefold()
    for idx, tag in enumerate(_LANG_PRIORITY):
        if low == tag:
            return idx
    return len(_LANG_PRIORITY) + 1


def find_sidecar_subtitle(source_path: str | Path) -> Path | None:
    """Locate the highest-priority sidecar subtitle file beside ``source_path``."""
    src = Path(source_path).expanduser()
    parent = src.parent
    if not parent.is_dir():
        return None
    stem = src.stem
    if not stem:
        return None
    candidates: list[tuple[int, int, Path]] = []
    try:
        entries = list(parent.iterdir())
    except OSError:
        return None
    stem_cf = stem.casefold()
    for entry in entries:
        if not entry.is_file() or entry.is_symlink():
            continue
        ext = entry.suffix.casefold()
        if ext not in _SUBTITLE_EXTS:
            continue
        name_without_ext = entry.stem
        if not name_without_ext.casefold().startswith(stem_cf):
            continue
        tail = name_without_ext[len(stem):]
        if tail and not tail.startswith("."):
            continue
        candidates.append((_language_rank(tail), _SUBTITLE_EXTS.index(ext), entry))
    if not candidates:
        return None
    candidates.sort(key=lambda row: (row[0], row[1], row[2].name.casefold()))
    return candidates[0][2]


def extract_embedded_subtitles(
    source_path: str | Path,
    *,
    ffmpeg_path: str = "",
    timeout_sec: float = 15.0,
) -> str:
    """Extract the first embedded soft subtitle track via FFmpeg, fail-soft to ``""``."""
    src = Path(source_path).expanduser()
    if not src.is_file():
        return ""
    if src.suffix.casefold() in {".mp3", ".wav", ".flac", ".aac", ".ogg", ".opus", ".m4a"}:
        return ""
    try:
        ffmpeg = get_ffmpeg(ffmpeg_path)
    except Exception:
        return ""
    cmd = [
        ffmpeg,
        "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-map", "0:s:0",
        "-f", "srt",
        "pipe:1",
    ]
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(2.0, float(timeout_sec)),
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0 or not completed.stdout:
        return ""
    return completed.stdout.decode("utf-8", errors="replace")


def parse_subtitle_text(raw: str, *, max_chars: int = 4000) -> str:
    """Strip SRT/VTT/ASS timing and markup, deduplicating consecutive lines."""
    text = str(raw or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return ""
    is_ass = "[Events]" in text or "Dialogue:" in text
    lines: list[str] = []
    in_header = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            in_header = False
            continue
        if is_ass:
            if not line.startswith("Dialogue:"):
                continue
            parts = line.split(",", 9)
            if len(parts) < 10:
                continue
            line = parts[9].replace("\\N", " ").replace("\\n", " ")
        else:
            if line.upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
                in_header = True
                continue
            if in_header and ":" in line and "-->" not in line:
                continue
            if _SRT_INDEX_RE.fullmatch(line) or _TIMECODE_RE.match(line):
                continue
        line = _ASS_TAG_RE.sub("", line)
        line = _HTML_TAG_RE.sub("", line)
        line = " ".join(line.split()).strip()
        if not line:
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)

    joined = "\n".join(lines).strip()
    limit = max(200, int(max_chars))
    if len(joined) <= limit:
        return joined
    head = int(limit * 0.65)
    tail = limit - head - 8
    return joined[:head].rstrip() + "\n……\n" + joined[-tail:].lstrip()


def extract_subtitle_anchor_terms(sub_text: str, *, max_terms: int = 30) -> list[str]:
    """Extract high-signal English/model/proper-noun terms from cleaned subtitle text."""
    text = str(sub_text or "").strip()
    if not text:
        return []
    counts: dict[str, tuple[str, int]] = {}
    for match in _ASCII_TERM_RE.finditer(text):
        tok = match.group(0).strip(" .,_+-")
        key = tok.casefold()
        if len(tok) < 2 or key in _TERM_NOISE:
            continue
        prev = counts.get(key)
        counts[key] = (prev[0] if prev else tok, (prev[1] if prev else 0) + 1)

    ranked_ascii = sorted(
        counts.values(),
        key=lambda kv: (-kv[1], -len(kv[0]), kv[0].casefold()),
    )
    terms: list[str] = [tok for tok, _ in ranked_ascii[:max_terms]]
    if len(terms) < max_terms:
        cn_counts: dict[str, int] = {}
        for match in _CN_TOKEN_RE.finditer(text):
            word = match.group(0)
            if 2 <= len(word) <= 6:
                cn_counts[word] = cn_counts.get(word, 0) + 1
        recurring = [w for w, c in sorted(cn_counts.items(), key=lambda kv: (-kv[1], -len(kv[0]))) if c >= 2]
        for w in recurring:
            if len(terms) >= max_terms:
                break
            terms.append(w)
    return terms[:max_terms]


def extract_subtitle_anchor(
    source_path: str | Path,
    *,
    ffmpeg_path: str = "",
    max_chars: int = 4000,
) -> tuple[str, list[str]]:
    """Extract cleaned subtitle text and proper-noun anchor terms, fail-soft."""
    raw = ""
    sidecar = find_sidecar_subtitle(source_path)
    if sidecar is not None:
        try:
            raw = sidecar.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            raw = ""
    if not raw.strip():
        raw = extract_embedded_subtitles(source_path, ffmpeg_path=ffmpeg_path)
    if not raw.strip():
        return "", []
    cleaned = parse_subtitle_text(raw, max_chars=max_chars)
    if not cleaned:
        return "", []
    terms = extract_subtitle_anchor_terms(cleaned)
    return cleaned, terms
