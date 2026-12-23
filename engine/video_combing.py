# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Detection and FFmpeg filter construction for video interlacing / combing artifacts.

Handles two distinct real-world artifact classes:
1. Native interlaced combing (flagged TFF/BFF or baked 2px scanline pitch) -> ``bwdif``.
2. Vertically-rescaled baked combing (e.g. 480i/576i upscaled to 720p/1080p before
   progressive re-encoding, creating wider 2.5-9.0px horizontal stripes where standard
   1px odd/even ``bwdif`` has almost zero effect) -> period-matched vertical box null
   (``avgblur`` on Y only with ``sizeX=1``) + light edge-restoring ``unsharp``.

Normal progressive videos return ``detected=False`` so automatic paths skip them cleanly
with zero re-encoding overhead or quality loss.
"""
from __future__ import annotations

import logging
import math
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .audio import get_ffmpeg

log = logging.getLogger(__name__)

DECOMB_MODES = frozenset({"auto", "bwdif", "rescaled"})
VIDEO_COMBING_POLICIES = frozenset({"auto_repair", "detect_only", "manual"})

_FLAGGED_INTERLACE_TOKENS = (
    "top first",
    "bottom first",
    "top coded first",
    "bottom coded first",
    ", tff",
    ", bff",
)

# Candidate vertical periods (px) for narrow-column DFT scan: 2.5 .. 11.5 step 0.25.
# Searching beyond 9.0 lets us reject monotonic low-frequency scene rolloff cleanly.
_SCAN_PERIODS: tuple[float, ...] = tuple(p4 / 4.0 for p4 in range(10, 47))
_CLUSTER_PERIODS: tuple[float, ...] = tuple(p4 / 4.0 for p4 in range(10, 37))  # 2.5 .. 9.0
_WIN_HEIGHT = 48
_WIN_STRIDE = 24
_DIFF_LEN = _WIN_HEIGHT - 1

_DFT_BASIS: tuple[tuple[tuple[float, ...], tuple[float, ...]], ...] = tuple(
    (
        tuple(math.cos(2.0 * math.pi * k / period) for k in range(_DIFF_LEN)),
        tuple(math.sin(2.0 * math.pi * k / period) for k in range(_DIFF_LEN)),
    )
    for period in _SCAN_PERIODS
)


def empty_combing_report(detail: str = "") -> dict:
    return {
        "detected": False,
        "kind": "none",
        "period_px": 0.0,
        "confidence": 0.0,
        "recommended_mode": "none",
        "detail": detail,
    }


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_cancelable_capture(
    cmd: list[str],
    *,
    timeout: float,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, bytes, bytes]:
    """Run short FFmpeg probe with cooperative cancel_check and bounded timeout."""
    if callable(cancel_check) and cancel_check():
        return -1, b"", b""
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_creationflags(),
        )
    except (OSError, subprocess.SubprocessError):
        return -1, b"", b""
    deadline = time.monotonic() + max(1.0, float(timeout))
    try:
        while True:
            if callable(cancel_check) and cancel_check():
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1.5)
                    except Exception:
                        pass
                return -1, b"", b""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1.5)
                    except Exception:
                        pass
                return -1, b"", b""
            try:
                out, err = proc.communicate(timeout=min(0.25, remaining))
                return int(proc.returncode or 0), out or b"", err or b""
            except subprocess.TimeoutExpired:
                continue
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            pass
        return -1, b"", b""


def _parse_idet_stderr(stderr: str, duration_hint: float = 0.0) -> dict:
    width = 0
    height = 0
    duration = max(0.0, float(duration_hint or 0.0))
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if m_dur and duration <= 0.0:
        duration = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
    flagged = False
    input_wh: tuple[int, int] | None = None
    output_wh: tuple[int, int] | None = None
    rotated_90 = False
    for line in stderr.splitlines():
        low = line.lower()
        if "video:" in low:
            m_wh = re.search(r",\s*(\d{2,5})x(\d{2,5})\b", line)
            if "wrapped_avframe" in low:
                if m_wh and output_wh is None:
                    output_wh = (int(m_wh.group(1)), int(m_wh.group(2)))
            elif input_wh is None:
                flagged = any(tok in low for tok in _FLAGGED_INTERLACE_TOKENS)
                if m_wh:
                    input_wh = (int(m_wh.group(1)), int(m_wh.group(2)))
        elif "displaymatrix:" in low and "rotation" in low:
            m_rot = re.search(r"rotation of\s*([+-]?\d+(?:\.\d+)?)\s*degrees", low)
            if m_rot:
                deg = abs(float(m_rot.group(1))) % 180.0
                if abs(deg - 90.0) <= 5.0:
                    rotated_90 = True
        elif re.match(r"^\s*rotate\s*:\s*(90|270|-90|-270)\s*$", low):
            rotated_90 = True
    if output_wh is not None:
        width, height = output_wh
    elif input_wh is not None:
        width, height = (input_wh[1], input_wh[0]) if rotated_90 else input_wh
    tff = bff = prog = 0
    for match in re.finditer(
        r"Multi frame detection:\s*TFF:\s*(\d+)\s*BFF:\s*(\d+)\s*Progressive:\s*(\d+)",
        stderr,
    ):
        tff, bff, prog = int(match.group(1)), int(match.group(2)), int(match.group(3))
    stff = sbff = sprog = 0
    for match in re.finditer(
        r"Single frame detection:\s*TFF:\s*(\d+)\s*BFF:\s*(\d+)\s*Progressive:\s*(\d+)",
        stderr,
    ):
        stff, sbff, sprog = int(match.group(1)), int(match.group(2)), int(match.group(3))
    return {
        "width": width,
        "height": height,
        "duration": duration,
        "flagged": flagged,
        "multi_interlaced": tff + bff,
        "multi_progressive": prog,
        "single_interlaced": stff + sbff,
        "single_progressive": sprog,
    }


def _scan_frame_pair_for_rescaled_combing(
    f0: bytes,
    f1: bytes | None,
    width: int,
    height: int,
    scale_y: float,
) -> tuple[list[tuple[float, float, float, float]], bool]:
    """Scan narrow vertical columns for multi-cycle periodic horizontal combing."""
    frame_bytes = width * height
    has_global_motion = False
    if f1 is not None and len(f1) >= frame_bytes:
        stride = max(1, frame_bytes // 2000)
        samples = range(0, frame_bytes, stride)
        gdiff = sum(abs(f1[i] - f0[i]) for i in samples) / max(1, len(samples))
        if gdiff >= 0.8:
            has_global_motion = True

    y_lo = int(height * 0.08)
    y_hi = int(height * 0.92)
    if y_hi - y_lo < _WIN_HEIGHT:
        return [], has_global_motion

    n_cols = min(28, max(8, width // 6))
    xs = [int(width * (i + 0.5) / n_cols) for i in range(n_cols)]
    hits: list[tuple[float, float, float, float]] = []
    n = _DIFF_LEN

    for x in xs:
        x0 = max(0, x - 1)
        x1 = min(width, x + 2)
        span = max(1, x1 - x0)
        col = [sum(f0[y * width + x0 : y * width + x1]) / span for y in range(y_lo, y_hi)]
        col1 = (
            [sum(f1[y * width + x0 : y * width + x1]) / span for y in range(y_lo, y_hi)]
            if f1 is not None and len(f1) >= frame_bytes
            else None
        )
        col_len = len(col)
        for off in range(0, col_len - _WIN_HEIGHT + 1, _WIN_STRIDE):
            seg = col[off : off + _WIN_HEIGHT]
            diff = [seg[i + 1] - seg[i] for i in range(n)]
            norm = sum(v * v for v in diff)
            if norm / n < 22.0:
                continue
            motion = 0.0
            if col1 is not None:
                seg1 = col1[off : off + _WIN_HEIGHT]
                motion = sum(abs(seg1[i] - seg[i]) for i in range(_WIN_HEIGHT)) / _WIN_HEIGHT

            best_idx = 0
            best_pow = 0.0
            pows: list[float] = []
            for idx, (cs, sn) in enumerate(_DFT_BASIS):
                re_s = 0.0
                im_s = 0.0
                for k in range(n):
                    v = diff[k]
                    re_s += v * cs[k]
                    im_s += v * sn[k]
                pw = (re_s * re_s + im_s * im_s) / (n * n)
                pows.append(pw)
                if pw > best_pow:
                    best_pow = pw
                    best_idx = idx

            best_period = _SCAN_PERIODS[best_idx]
            if best_period > 9.0:
                continue
            tail_pow = max(pows[-4:])
            if best_pow < tail_pow * 2.2:
                continue
            sorted_p = sorted(pows)
            med_p = sorted_p[len(sorted_p) // 2]
            snr = best_pow / max(0.05, med_p)
            if snr < 16.0:
                continue

            lag1 = max(1, int(round(best_period / 2.0)))
            lag2 = max(2, int(round(best_period)))
            lag3 = max(3, int(round(best_period * 1.5)))
            r1 = sum(diff[i] * diff[i + lag1] for i in range(n - lag1)) / max(1e-6, norm)
            if r1 > -0.35:
                continue
            r2 = sum(diff[i] * diff[i + lag2] for i in range(n - lag2)) / max(1e-6, norm)
            if r2 < 0.35:
                continue
            r3 = (
                sum(diff[i] * diff[i + lag3] for i in range(n - lag3)) / max(1e-6, norm)
                if lag3 < n - 4
                else 0.0
            )
            if r3 > -0.20:
                continue
            hits.append((best_period * scale_y, snr, r2, motion))
    return hits, has_global_motion


def detect_video_combing(
    source: str | Path,
    *,
    ffmpeg_path: str = "",
    duration_sec: float = 0.0,
    timeout: float = 12.0,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    """Detect native interlacing (2px) or rescaled baked horizontal combing (2.5-9px).

    Returns a JSON-serializable report dict and never raises on corrupt media.
    """
    path = Path(source).expanduser()
    if not path.is_file():
        return empty_combing_report("missing_file")
    if callable(cancel_check) and cancel_check():
        return empty_combing_report("cancelled")
    try:
        ffmpeg = get_ffmpeg(ffmpeg_path)
    except Exception:
        return empty_combing_report("ffmpeg_missing")

    deadline = time.monotonic() + max(3.0, float(timeout))
    dur_hint = max(0.0, float(duration_sec or 0.0))
    seek = max(0.0, min(dur_hint * 0.15, 15.0)) if dur_hint > 5.0 else 0.0
    cmd_idet = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        *(["-ss", f"{seek:.2f}"] if seek > 0.0 else []),
        "-i",
        str(path),
        "-vf",
        "idet",
        "-frames:v",
        "30",
        "-an",
        "-f",
        "null",
        "-",
    ]
    rc, _out, err_bytes = _run_cancelable_capture(
        cmd_idet,
        timeout=min(8.0, max(2.0, deadline - time.monotonic())),
        cancel_check=cancel_check,
    )
    if rc < 0:
        return empty_combing_report("probe_aborted")
    stderr = err_bytes.decode("utf-8", errors="replace")
    parsed = _parse_idet_stderr(stderr, duration_hint=dur_hint)

    mi, mp = parsed["multi_interlaced"], parsed["multi_progressive"]
    si, sp = parsed["single_interlaced"], parsed["single_progressive"]
    if (
        parsed["flagged"]
        or (mi >= 6 and mi / max(1, mi + mp) >= 0.25)
        or (si >= 8 and si / max(1, si + sp) >= 0.30)
    ):
        return {
            "detected": True,
            "kind": "interlaced",
            "period_px": 2.0,
            "confidence": 0.95,
            "recommended_mode": "bwdif",
            "detail": f"idet m={mi}/{mp} s={si}/{sp} flag={parsed['flagged']}",
        }

    width, height, duration = parsed["width"], parsed["height"], parsed["duration"]
    if width < 64 or height < 96:
        return empty_combing_report("too_small")

    scale_y = 1.0
    sample_h = height
    if sample_h > 2160:
        scale_y = sample_h / 2160.0
        sample_h = 2160
    sample_w = min(width, 240)
    stamps = [duration * 0.2, duration * 0.5, duration * 0.8] if duration > 3.5 else [0.0]

    per_frame_hits: list[list[tuple[float, float, float, float]]] = []
    any_video_motion = False
    frame_bytes = sample_w * sample_h

    for ts in stamps:
        if callable(cancel_check) and cancel_check():
            return empty_combing_report("cancelled")
        rem = deadline - time.monotonic()
        if rem <= 1.0:
            break
        cmd_frame = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            *(["-ss", f"{ts:.2f}"] if ts > 0.0 else []),
            "-i",
            str(path),
            "-vf",
            f"scale={sample_w}:{sample_h}:flags=fast_bilinear",
            "-frames:v",
            "2",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "pipe:1",
        ]
        rc_f, raw, _ = _run_cancelable_capture(cmd_frame, timeout=min(5.0, rem), cancel_check=cancel_check)
        if rc_f != 0 or len(raw) < frame_bytes:
            continue
        f0 = raw[:frame_bytes]
        f1 = raw[frame_bytes : 2 * frame_bytes] if len(raw) >= 2 * frame_bytes else None
        fhits, gmov = _scan_frame_pair_for_rescaled_combing(f0, f1, sample_w, sample_h, scale_y)
        if gmov:
            any_video_motion = True
        per_frame_hits.append(fhits)

    frames_sampled = len(per_frame_hits)
    all_hits = [hit for frame_list in per_frame_hits for hit in frame_list]
    if not all_hits:
        return empty_combing_report("clean")

    best_cluster: tuple[float, int, int, float, float, float, int] | None = None
    for base_period in _CLUSTER_PERIODS:
        center = base_period * scale_y
        members = [h for h in all_hits if abs(h[0] - center) <= 0.45 * scale_y]
        if len(members) < 6:
            continue
        frames_matching = sum(
            1 for frame_list in per_frame_hits if any(abs(h[0] - center) <= 0.45 * scale_y for h in frame_list)
        )
        weight_sum = sum(m[1] for m in members)
        avg_period = sum(m[0] * m[1] for m in members) / max(1e-6, weight_sum)
        avg_snr = weight_sum / len(members)
        avg_r2 = sum(m[2] for m in members) / len(members)
        moving_cnt = sum(1 for m in members if m[3] >= 1.5)
        score = len(members) * avg_snr
        candidate = (score, len(members), frames_matching, avg_period, avg_snr, avg_r2, moving_cnt)
        if best_cluster is None or candidate[0] > best_cluster[0]:
            best_cluster = candidate

    if best_cluster is None:
        return empty_combing_report(f"unclustered:{len(all_hits)}")

    _, cnt, frames_matching, avg_period, avg_snr, avg_r2, moving_cnt = best_cluster
    multi_frame_ok = frames_matching >= 2 if frames_sampled >= 2 else cnt >= 10
    if any_video_motion:
        motion_ok = moving_cnt >= 6 and (moving_cnt / cnt) >= 0.40
    else:
        motion_ok = cnt >= 10 and avg_snr >= 28.0 and avg_r2 >= 0.48

    if cnt >= 10 and avg_snr >= 22.0 and avg_r2 >= 0.40 and multi_frame_ok and motion_ok:
        return {
            "detected": True,
            "kind": "rescaled_combing",
            "period_px": round(avg_period, 2),
            "confidence": round(min(0.99, avg_snr / 45.0), 2),
            "recommended_mode": "rescaled",
            "detail": f"hits={cnt} frames={frames_matching}/{frames_sampled} snr={avg_snr:.1f} r2={avg_r2:.2f} mov={moving_cnt}",
        }
    return empty_combing_report(f"below_threshold:hits={cnt},frames={frames_matching}/{frames_sampled}")


def normalize_decomb_mode(mode: object) -> str:
    raw = str(mode or "auto").strip().lower()
    if raw in ("standard", "bwdif", "interlaced"):
        return "bwdif"
    if raw in ("strong", "rescaled", "rescaled_combing"):
        return "rescaled"
    return "auto"


def rescaled_blur_radius(period_px: float) -> int:
    """Choose vertical box-filter radius placing its spectral null on ``period_px``."""
    period = float(period_px or 0.0)
    if period <= 0.0:
        return 2
    return max(1, min(6, int(round((period - 1.0) / 2.0))))


def resolve_decomb_plan(mode: object = "auto", period_px: float = 0.0) -> tuple[str, int]:
    """Return ``(effective_mode, blur_radius)`` where effective_mode is 'bwdif' or 'rescaled'."""
    norm = normalize_decomb_mode(mode)
    period = max(0.0, float(period_px or 0.0))
    if norm == "rescaled" or (norm == "auto" and period >= 2.45):
        return "rescaled", rescaled_blur_radius(period)
    return "bwdif", 0


def build_decomb_vf(
    *,
    mode: str = "auto",
    period_px: float = 0.0,
    max_long_edge: int = 0,
) -> str:
    """Build FFmpeg ``-vf`` chain for native bwdif or period-matched rescaled de-combing."""
    effective, radius = resolve_decomb_plan(mode, period_px)
    parts: list[str] = []
    if effective == "rescaled":
        # Match luma and 4:2:0 half-height chroma vertical box nulls separately
        # so stripes vanish cleanly without 2x vertical color bleeding.
        chroma_radius = max(1, radius // 2)
        parts.append("format=yuv420p")
        parts.append(f"avgblur=sizeX=1:sizeY={radius}:planes=1")
        parts.append(f"avgblur=sizeX=1:sizeY={chroma_radius}:planes=6")
        parts.append("unsharp=3:3:0.30:3:3:0.0")
    else:
        parts.append("bwdif=mode=0:parity=-1:deint=0")
    if max_long_edge > 0:
        edge = max(240, int(max_long_edge))
        parts.append(f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease")
    parts.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
    return ",".join(parts)


def decomb_cache_tag(mode: str = "auto", period_px: float = 0.0) -> str:
    effective, radius = resolve_decomb_plan(mode, period_px)
    return f"rescaled-r{radius}" if effective == "rescaled" else "bwdif"
