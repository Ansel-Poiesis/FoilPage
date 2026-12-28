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
AUDIO_FIX_MODES = frozenset({"none", "auto", "mono_to_stereo", "loudnorm", "both"})
ASPECT_OVERRIDES = frozenset({"", "4:3", "16:9"})
HEALTH_REPORT_VERSION = 2
_CROP_RECT_RE = re.compile(r"^(\d{2,5}):(\d{2,5}):(\d{1,5}):(\d{1,5})$")
_LOSSLESS_CONTAINER_EXTS = frozenset({".mp4", ".m4v", ".mov"})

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
        "health_v": HEALTH_REPORT_VERSION,
        "detected": False,
        "kind": "none",
        "period_px": 0.0,
        "confidence": 0.0,
        "recommended_mode": "none",
        "detail": detail,
        "width": 0,
        "height": 0,
        "rotation_deg": 0,
        "hdr": {"detected": False, "transfer": "", "detail": ""},
        "black_bars": {"detected": False, "crop": "", "bar_ratio": 0.0},
        "audio": {
            "has_audio": False,
            "one_sided": False,
            "active_channel": "",
            "low_volume": False,
            "lufs": None,
            "rms_left": None,
            "rms_right": None,
        },
        "issues": [],
        "auto_repair_issues": [],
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
    has_audio = False
    hdr_detected = False
    hdr_transfer = ""
    hdr_detail = ""
    input_wh: tuple[int, int] | None = None
    output_wh: tuple[int, int] | None = None
    rotated_90 = False
    rotation_deg = 0
    for line in stderr.splitlines():
        low = line.lower()
        if "stream #" in low and "audio:" in low:
            has_audio = True
        if "video:" in low:
            m_wh = re.search(r",\s*(\d{2,5})x(\d{2,5})\b", line)
            if "wrapped_avframe" in low:
                if m_wh and output_wh is None:
                    output_wh = (int(m_wh.group(1)), int(m_wh.group(2)))
            elif input_wh is None:
                flagged = any(tok in low for tok in _FLAGGED_INTERLACE_TOKENS)
                if m_wh:
                    input_wh = (int(m_wh.group(1)), int(m_wh.group(2)))
                if "smpte2084" in low:
                    hdr_detected = True
                    hdr_transfer = "smpte2084"
                    hdr_detail = "PQ/HDR10"
                elif "arib-std-b67" in low:
                    hdr_detected = True
                    hdr_transfer = "arib-std-b67"
                    hdr_detail = "HLG"
                elif "bt2020" in low:
                    hdr_detected = True
                    hdr_transfer = "smpte2084"
                    hdr_detail = "BT.2020"
        elif "dovi configuration record" in low:
            hdr_detected = True
            if not hdr_transfer:
                hdr_transfer = "smpte2084"
            hdr_detail = "DolbyVision"
        elif "displaymatrix:" in low and "rotation" in low:
            m_rot = re.search(r"rotation of\s*([+-]?\d+(?:\.\d+)?)\s*degrees", low)
            if m_rot:
                raw_deg = float(m_rot.group(1))
                rotation_deg = int(round(raw_deg)) % 360
                deg = abs(raw_deg) % 180.0
                if abs(deg - 90.0) <= 5.0:
                    rotated_90 = True
        elif re.match(r"^\s*rotate\s*:\s*(90|180|270|-90|-180|-270)\s*$", low):
            m_r = re.search(r"(-?\d+)", low)
            if m_r:
                raw_deg = int(m_r.group(1))
                rotation_deg = raw_deg % 360
                if abs(raw_deg) % 180 == 90:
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
    crops: list[tuple[int, int, int, int]] = []
    for match in re.finditer(r"crop=(\d+):(\d+):(\d+):(\d+)", stderr):
        cw, ch, cx, cy = (int(match.group(i)) for i in range(1, 5))
        if cw > 0 and ch > 0:
            crops.append((cw, ch, cx, cy))
    return {
        "width": width,
        "height": height,
        "duration": duration,
        "flagged": flagged,
        "has_audio": has_audio,
        "hdr_detected": hdr_detected,
        "hdr_transfer": hdr_transfer,
        "hdr_detail": hdr_detail,
        "rotation_deg": rotation_deg,
        "crops": crops,
        "multi_interlaced": tff + bff,
        "multi_progressive": prog,
        "single_interlaced": stff + sbff,
        "single_progressive": sprog,
    }


def _evaluate_crop_union(
    crops: list[tuple[int, int, int, int]],
    width: int,
    height: int,
) -> tuple[str, float]:
    """Compute conservative bounding union of crop rects; return ``(crop_str, bar_ratio)``."""
    if not crops or width < 64 or height < 64:
        return "", 0.0
    x1 = width
    y1 = height
    x2 = 0
    y2 = 0
    valid = 0
    for cw, ch, cx, cy in crops:
        if cw < 32 or ch < 32:
            continue
        x1 = min(x1, max(0, cx))
        y1 = min(y1, max(0, cy))
        x2 = max(x2, min(width, cx + cw))
        y2 = max(y2, min(height, cy + ch))
        valid += 1
    if valid == 0 or x2 <= x1 or y2 <= y1:
        return "", 0.0
    # Round outward slightly to even boundaries so content edges are never clipped.
    x1 = (x1 // 2) * 2
    y1 = (y1 // 2) * 2
    cw = min(width - x1, ((x2 - x1 + 1) // 2) * 2)
    ch = min(height - y1, ((y2 - y1 + 1) // 2) * 2)
    cw = (cw // 2) * 2
    ch = (ch // 2) * 2
    if cw < max(64, int(width * 0.35)) or ch < max(64, int(height * 0.35)):
        return "", 0.0
    if (width - cw) < 16 and (height - ch) < 16:
        return "", 0.0
    bar_ratio = max(0.0, 1.0 - (cw * ch) / float(width * height))
    if bar_ratio < 0.12:
        return "", 0.0
    return f"{cw}:{ch}:{x1}:{y1}", round(bar_ratio, 3)


def _probe_black_bars(
    ffmpeg: str,
    path: Path,
    *,
    stage1_crops: list[tuple[int, int, int, int]],
    width: int,
    height: int,
    duration: float,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    crop_str, bar_ratio = _evaluate_crop_union(stage1_crops, width, height)
    if not crop_str:
        return {"detected": False, "crop": "", "bar_ratio": 0.0}
    combined = list(stage1_crops)
    rem = deadline - time.monotonic()
    if duration > 5.0 and rem > 1.5 and not (callable(cancel_check) and cancel_check()):
        ts = max(0.0, duration * 0.6)
        cmd = [
            ffmpeg, "-nostdin", "-hide_banner",
            "-ss", f"{ts:.2f}",
            "-i", str(path),
            "-vf", "cropdetect=limit=24:round=2:reset=0",
            "-frames:v", "8",
            "-an", "-f", "null", "-",
        ]
        rc, _out, err = _run_cancelable_capture(cmd, timeout=min(4.0, rem), cancel_check=cancel_check)
        if rc >= 0:
            text = err.decode("utf-8", errors="replace")
            for match in re.finditer(r"crop=(\d+):(\d+):(\d+):(\d+)", text):
                cw, ch, cx, cy = (int(match.group(i)) for i in range(1, 5))
                if cw > 0 and ch > 0:
                    combined.append((cw, ch, cx, cy))
        crop_str, bar_ratio = _evaluate_crop_union(combined, width, height)
        if not crop_str:
            return {"detected": False, "crop": "", "bar_ratio": 0.0}
    return {"detected": True, "crop": crop_str, "bar_ratio": bar_ratio}


def _parse_db_value(raw: str) -> float | None:
    text = raw.strip().lower()
    if not text:
        return None
    if "inf" in text:
        return -120.0 if text.startswith("-") else 0.0
    try:
        return float(text)
    except ValueError:
        return None


def _parse_audio_health_stderr(stderr: str) -> dict:
    lufs: float | None = None
    # ebur128 prints final integrated loudness inside Summary block at the end.
    for match in re.finditer(r"^\s*I:\s*([-+]?\d+(?:\.\d+)?)\s*LUFS", stderr, flags=re.MULTILINE):
        val = _parse_db_value(match.group(1))
        if val is not None:
            lufs = round(val, 1)
    ch_rms: dict[int, float] = {}
    current_ch: int | None = None
    overall_rms: float | None = None
    for line in stderr.splitlines():
        m_ch = re.search(r"Channel:\s*(\d+)", line)
        if m_ch:
            current_ch = int(m_ch.group(1))
            continue
        if "Overall" in line and "astats" in line:
            current_ch = 0
            continue
        m_rms = re.search(r"RMS level dB:\s*([-+\d.infINF]+)", line)
        if m_rms:
            val = _parse_db_value(m_rms.group(1))
            if val is not None:
                if current_ch and current_ch > 0:
                    ch_rms[current_ch] = round(val, 1)
                elif current_ch == 0:
                    overall_rms = round(val, 1)
    rms_left = ch_rms.get(1)
    rms_right = ch_rms.get(2)
    one_sided = False
    active_channel = ""
    if rms_left is not None and rms_right is not None:
        if rms_left >= -45.0 and rms_right <= -62.0 and (rms_left - rms_right) >= 20.0:
            one_sided = True
            active_channel = "left"
        elif rms_right >= -45.0 and rms_left <= -62.0 and (rms_right - rms_left) >= 20.0:
            one_sided = True
            active_channel = "right"
    active_rms = max(
        [v for v in (rms_left, rms_right, overall_rms) if v is not None],
        default=-120.0,
    )
    low_volume = bool(
        lufs is not None
        and -60.0 < lufs <= -26.0
        and active_rms > -60.0
    )
    return {
        "has_audio": True,
        "one_sided": one_sided,
        "active_channel": active_channel,
        "low_volume": low_volume,
        "lufs": lufs,
        "rms_left": rms_left,
        "rms_right": rms_right,
    }


def _probe_audio_health(
    ffmpeg: str,
    path: Path,
    *,
    duration: float,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    rem = deadline - time.monotonic()
    if rem <= 1.5 or (callable(cancel_check) and cancel_check()):
        return {
            "has_audio": True,
            "one_sided": False,
            "active_channel": "",
            "low_volume": False,
            "lufs": None,
            "rms_left": None,
            "rms_right": None,
        }
    seek = max(0.0, min(duration * 0.10, 5.0)) if duration > 8.0 else 0.0
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner",
        *(["-ss", f"{seek:.2f}"] if seek > 0.0 else []),
        "-t", "20",
        "-i", str(path),
        "-vn",
        "-af", "ebur128=framelog=quiet,astats=metadata=0:reset=0",
        "-f", "null", "-",
    ]
    rc, _out, err = _run_cancelable_capture(cmd, timeout=min(6.0, rem), cancel_check=cancel_check)
    if rc < 0:
        return {
            "has_audio": True,
            "one_sided": False,
            "active_channel": "",
            "low_volume": False,
            "lufs": None,
            "rms_left": None,
            "rms_right": None,
        }
    return _parse_audio_health_stderr(err.decode("utf-8", errors="replace"))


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
    timeout: float = 18.0,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    """Detect combing (native 2px / rescaled 2.5-9px), HDR washout, black bars, and audio faults.

    Returns a JSON-serializable report dict (backwards-compatible with combing fields)
    and never raises on corrupt media.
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

    deadline = time.monotonic() + max(4.0, float(timeout))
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
        "idet,cropdetect=limit=24:round=2:reset=0",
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

    width, height, duration = parsed["width"], parsed["height"], parsed["duration"]
    report = empty_combing_report("clean")
    report["width"] = width
    report["height"] = height
    report["rotation_deg"] = int(parsed.get("rotation_deg") or 0)
    report["hdr"] = {
        "detected": bool(parsed["hdr_detected"]),
        "transfer": str(parsed["hdr_transfer"]),
        "detail": str(parsed["hdr_detail"]),
    }

    # 1) Combing check: native interlaced (idet) first, then rescaled DFT scan.
    mi, mp = parsed["multi_interlaced"], parsed["multi_progressive"]
    si, sp = parsed["single_interlaced"], parsed["single_progressive"]
    if (
        parsed["flagged"]
        or (mi >= 6 and mi / max(1, mi + mp) >= 0.25)
        or (si >= 8 and si / max(1, si + sp) >= 0.30)
    ):
        report.update({
            "detected": True,
            "kind": "interlaced",
            "period_px": 2.0,
            "confidence": 0.95,
            "recommended_mode": "bwdif",
            "detail": f"idet m={mi}/{mp} s={si}/{sp} flag={parsed['flagged']}",
        })
    elif width >= 64 and height >= 96:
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
            if rem <= 2.5:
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
        if all_hits:
            best_cluster: tuple[float, int, int, float, float, float, int] | None = None
            for base_period in _CLUSTER_PERIODS:
                center = base_period * scale_y
                members = [h for h in all_hits if abs(h[0] - center) <= 0.45 * scale_y]
                if len(members) < 6:
                    continue
                frames_matching = sum(
                    1
                    for frame_list in per_frame_hits
                    if any(abs(h[0] - center) <= 0.45 * scale_y for h in frame_list)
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
                report["detail"] = f"unclustered:{len(all_hits)}"
            else:
                _, cnt, frames_matching, avg_period, avg_snr, avg_r2, moving_cnt = best_cluster
                multi_frame_ok = frames_matching >= 2 if frames_sampled >= 2 else cnt >= 10
                if any_video_motion:
                    motion_ok = moving_cnt >= 6 and (moving_cnt / cnt) >= 0.40
                else:
                    motion_ok = cnt >= 10 and avg_snr >= 28.0 and avg_r2 >= 0.48

                if cnt >= 10 and avg_snr >= 22.0 and avg_r2 >= 0.40 and multi_frame_ok and motion_ok:
                    report.update({
                        "detected": True,
                        "kind": "rescaled_combing",
                        "period_px": round(avg_period, 2),
                        "confidence": round(min(0.99, avg_snr / 45.0), 2),
                        "recommended_mode": "rescaled",
                        "detail": (
                            f"hits={cnt} frames={frames_matching}/{frames_sampled} "
                            f"snr={avg_snr:.1f} r2={avg_r2:.2f} mov={moving_cnt}"
                        ),
                    })
                else:
                    report["detail"] = f"below_threshold:hits={cnt},frames={frames_matching}/{frames_sampled}"
    else:
        report["detail"] = "too_small"

    # 2) Black bars check (confirm across 2 timestamps via union).
    if width >= 64 and height >= 64:
        report["black_bars"] = _probe_black_bars(
            ffmpeg,
            path,
            stage1_crops=parsed["crops"],
            width=width,
            height=height,
            duration=duration,
            deadline=deadline,
            cancel_check=cancel_check,
        )

    # 3) Audio health check (single-pass ebur128 + astats when audio stream exists).
    if parsed["has_audio"]:
        report["audio"] = _probe_audio_health(
            ffmpeg,
            path,
            duration=duration,
            deadline=deadline,
            cancel_check=cancel_check,
        )

    issues: list[str] = []
    auto_issues: list[str] = []
    if report["detected"]:
        issues.append("combing")
        auto_issues.append("combing")
    if report["hdr"]["detected"]:
        issues.append("hdr")
        auto_issues.append("hdr")
    if report["black_bars"]["detected"]:
        issues.append("black_bars")
    if report["audio"]["one_sided"]:
        issues.append("audio_one_sided")
        auto_issues.append("audio_one_sided")
    if report["audio"]["low_volume"]:
        issues.append("audio_low_volume")
        auto_issues.append("audio_low_volume")
    report["issues"] = issues
    report["auto_repair_issues"] = auto_issues
    return report


detect_video_health = detect_video_combing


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


def _sanitize_crop_rect(value: object) -> str:
    raw = str(value or "").strip()
    m = _CROP_RECT_RE.fullmatch(raw)
    if not m:
        return ""
    cw, ch, cx, cy = (int(m.group(i)) for i in range(1, 5))
    if cw < 32 or ch < 32:
        return ""
    return f"{cw}:{ch}:{cx}:{cy}"


def normalize_repair_options(raw: dict | None, *, health: dict | None = None) -> dict:
    """Normalize user or auto-detected video repair options into a strict schema."""
    src = raw if isinstance(raw, dict) else {}
    info = health if isinstance(health, dict) else {}

    decomb = bool(src.get("decomb"))
    decomb_mode = normalize_decomb_mode(src.get("decomb_mode") or src.get("mode") or "auto")
    try:
        decomb_period = max(0.0, min(16.0, float(src.get("decomb_period_px") or src.get("period_px") or 0.0)))
    except (TypeError, ValueError):
        decomb_period = 0.0
    if decomb and decomb_mode == "auto" and decomb_period <= 0.0:
        if info.get("detected") and info.get("kind") == "rescaled_combing":
            decomb_period = max(0.0, min(16.0, float(info.get("period_px") or 0.0)))

    hdr_to_sdr = bool(src.get("hdr_to_sdr"))
    raw_trc = str(src.get("hdr_transfer") or "").strip().lower()
    if raw_trc not in ("smpte2084", "arib-std-b67"):
        h_trc = str((info.get("hdr") or {}).get("transfer") or "").strip().lower()
        raw_trc = h_trc if h_trc in ("smpte2084", "arib-std-b67") else "smpte2084"

    crop_bars = bool(src.get("crop_bars"))
    crop_rect = _sanitize_crop_rect(src.get("crop_rect"))
    if crop_bars and not crop_rect:
        crop_rect = _sanitize_crop_rect((info.get("black_bars") or {}).get("crop"))
    if not crop_rect:
        crop_bars = False

    audio_one_sided = bool(src.get("audio_mono_fix"))
    audio_loudnorm = bool(src.get("audio_loudnorm"))
    raw_audio_fix = str(src.get("audio_fix") or "").strip().lower()
    if raw_audio_fix in AUDIO_FIX_MODES and raw_audio_fix != "none":
        if raw_audio_fix == "mono_to_stereo":
            audio_one_sided = True
        elif raw_audio_fix == "loudnorm":
            audio_loudnorm = True
        elif raw_audio_fix == "both":
            audio_one_sided = True
            audio_loudnorm = True
        elif raw_audio_fix == "auto":
            aud = info.get("audio") if isinstance(info.get("audio"), dict) else {}
            audio_one_sided = bool(aud.get("one_sided"))
            audio_loudnorm = bool(aud.get("low_volume"))
    audio_channel = str(src.get("audio_channel") or "").strip().lower()
    if audio_channel not in ("left", "right"):
        h_ch = str((info.get("audio") or {}).get("active_channel") or "").strip().lower()
        audio_channel = h_ch if h_ch in ("left", "right") else "left"

    if audio_one_sided and audio_loudnorm:
        audio_fix = "both"
    elif audio_one_sided:
        audio_fix = "mono_to_stereo"
    elif audio_loudnorm:
        audio_fix = "loudnorm"
    else:
        audio_fix = "none"

    try:
        rot_int = int(src.get("rotate") or 0) % 360
    except (TypeError, ValueError):
        rot_int = 0
    rotate = rot_int if rot_int in (0, 90, 180, 270) else 0
    flip_h = bool(src.get("flip_h"))
    aspect = str(src.get("aspect") or "").strip()
    if aspect not in ASPECT_OVERRIDES:
        aspect = ""

    return {
        "decomb": decomb,
        "decomb_mode": decomb_mode,
        "decomb_period_px": round(decomb_period, 2),
        "hdr_to_sdr": hdr_to_sdr,
        "hdr_transfer": raw_trc if hdr_to_sdr else "",
        "crop_bars": crop_bars,
        "crop_rect": crop_rect if crop_bars else "",
        "audio_fix": audio_fix,
        "audio_mono_fix": audio_one_sided,
        "audio_loudnorm": audio_loudnorm,
        "audio_channel": audio_channel if audio_one_sided else "",
        "rotate": rotate,
        "flip_h": flip_h,
        "aspect": aspect,
    }


def has_any_repair(options: dict) -> bool:
    return bool(
        options.get("decomb")
        or options.get("hdr_to_sdr")
        or (options.get("crop_bars") and options.get("crop_rect"))
        or options.get("audio_fix", "none") != "none"
        or int(options.get("rotate") or 0) in (90, 180, 270)
        or options.get("flip_h")
        or bool(options.get("aspect"))
    )


def auto_repair_options_from_health(health: dict) -> dict:
    """Build deterministic auto-repair options (never auto-crops black bars)."""
    if not isinstance(health, dict):
        return normalize_repair_options({})
    auto_issues = set(health.get("auto_repair_issues") or ())
    if not auto_issues and health.get("detected"):
        auto_issues.add("combing")
    raw: dict = {}
    if "combing" in auto_issues:
        raw["decomb"] = True
        raw["decomb_mode"] = "auto"
        if health.get("kind") == "rescaled_combing":
            raw["decomb_period_px"] = float(health.get("period_px") or 0.0)
    if "hdr" in auto_issues:
        raw["hdr_to_sdr"] = True
        raw["hdr_transfer"] = str((health.get("hdr") or {}).get("transfer") or "smpte2084")
    if "audio_one_sided" in auto_issues:
        raw["audio_mono_fix"] = True
        raw["audio_channel"] = str((health.get("audio") or {}).get("active_channel") or "left")
    if "audio_low_volume" in auto_issues:
        raw["audio_loudnorm"] = True
    return normalize_repair_options(raw, health=health)


def build_repair_plan(
    options: dict,
    *,
    source_suffix: str = ".mp4",
    max_long_edge: int = 0,
    existing_rotation: int = 0,
) -> dict:
    """Build a single-pass FFmpeg repair plan, preferring lossless copy when possible."""
    opts = normalize_repair_options(options)
    if not has_any_repair(opts):
        return {
            "mode": "noop",
            "vf": "",
            "af": "",
            "video_copy": True,
            "audio_copy": True,
            "display_rotation": None,
            "aspect": "",
            "cache_tag": "noop",
            "suffix": "-已修复",
            "display_tag": "（已修复）",
        }

    only_decomb = (
        opts["decomb"]
        and not opts["hdr_to_sdr"]
        and not opts["crop_bars"]
        and opts["audio_fix"] == "none"
        and opts["rotate"] == 0
        and not opts["flip_h"]
        and not opts["aspect"]
    )
    suffix = "-去横纹" if only_decomb else "-已修复"
    display_tag = "（去横纹）" if only_decomb else "（已修复）"

    # Build audio filter chain when requested.
    af_parts: list[str] = []
    if opts["audio_mono_fix"]:
        ch_tok = "c1" if opts["audio_channel"] == "right" else "c0"
        af_parts.append(f"pan=stereo|c0={ch_tok}|c1={ch_tok}")
    if opts["audio_loudnorm"]:
        af_parts.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    af = ",".join(af_parts)

    has_pixel_video = bool(opts["decomb"] or opts["hdr_to_sdr"] or opts["crop_bars"] or opts["flip_h"])
    has_geometry_meta = bool(opts["rotate"] in (90, 180, 270) or opts["aspect"])
    mp4_like = str(source_suffix or ".mp4").lower() in _LOSSLESS_CONTAINER_EXTS

    tag_parts: list[str] = []
    if opts["decomb"]:
        tag_parts.append(f"dc-{decomb_cache_tag(opts['decomb_mode'], opts['decomb_period_px'])}")
    if opts["hdr_to_sdr"]:
        tag_parts.append(f"hdr-{opts['hdr_transfer']}")
    if opts["crop_bars"]:
        tag_parts.append(f"crop-{opts['crop_rect'].replace(':', 'x')}")
    if opts["audio_fix"] != "none":
        tag_parts.append(f"aud-{opts['audio_fix']}-{opts['audio_channel'] or 'all'}")
    if opts["rotate"]:
        tag_parts.append(f"rot{opts['rotate']}")
    if opts["flip_h"]:
        tag_parts.append("fliph")
    if opts["aspect"]:
        tag_parts.append(f"dar-{opts['aspect'].replace(':', 'x')}")
    cache_tag = "_".join(tag_parts)

    # Case 1: Audio-only repair -> lossless -c:v copy (ultra-fast, zero video degradation).
    if af and not has_pixel_video and not has_geometry_meta and mp4_like:
        return {
            "mode": "audio_only",
            "vf": "",
            "af": af,
            "video_copy": True,
            "audio_copy": False,
            "display_rotation": None,
            "aspect": "",
            "cache_tag": cache_tag,
            "suffix": suffix,
            "display_tag": display_tag,
        }

    # Case 2: Pure container metadata repair (rotate/aspect) on unrotated MP4/MOV -> lossless -c copy!
    if has_geometry_meta and not has_pixel_video and not af and mp4_like and int(existing_rotation or 0) % 360 == 0:
        # FFmpeg -display_rotation is counter-clockwise; user rotate is clockwise.
        disp_rot = ((360 - opts["rotate"]) % 360) if opts["rotate"] in (90, 180, 270) else None
        return {
            "mode": "metadata_copy",
            "vf": "",
            "af": "",
            "video_copy": True,
            "audio_copy": True,
            "display_rotation": disp_rot,
            "aspect": opts["aspect"],
            "cache_tag": cache_tag,
            "suffix": suffix,
            "display_tag": display_tag,
        }

    # Case 3: Single-pass video (+ optional audio) filter graph in optimal optical order.
    vf_parts: list[str] = []
    decomb_eff = ""
    decomb_rad = 0
    if opts["decomb"]:
        decomb_eff, decomb_rad = resolve_decomb_plan(opts["decomb_mode"], opts["decomb_period_px"])
        if decomb_eff == "bwdif":
            vf_parts.append("bwdif=mode=0:parity=-1:deint=0")

    if opts["hdr_to_sdr"]:
        trc = opts["hdr_transfer"] or "smpte2084"
        vf_parts.append(
            f"setparams=color_primaries=bt2020:color_trc={trc}:colorspace=bt2020nc:range=tv,"
            f"zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            f"tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
        )

    if opts["decomb"] and decomb_eff == "rescaled":
        chroma_radius = max(1, decomb_rad // 2)
        vf_parts.append("format=yuv420p")
        vf_parts.append(f"avgblur=sizeX=1:sizeY={decomb_rad}:planes=1")
        vf_parts.append(f"avgblur=sizeX=1:sizeY={chroma_radius}:planes=6")
        vf_parts.append("unsharp=3:3:0.30:3:3:0.0")

    if opts["crop_bars"] and opts["crop_rect"]:
        vf_parts.append(f"crop={opts['crop_rect']}")

    if opts["rotate"] == 90:
        vf_parts.append("transpose=1")
    elif opts["rotate"] == 180:
        vf_parts.append("hflip,vflip")
    elif opts["rotate"] == 270:
        vf_parts.append("transpose=2")

    if opts["flip_h"]:
        vf_parts.append("hflip")

    if max_long_edge > 0:
        edge = max(240, int(max_long_edge))
        vf_parts.append(f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease")

    vf_parts.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
    if opts["aspect"] == "4:3":
        vf_parts.append("setdar=4/3")
    elif opts["aspect"] == "16:9":
        vf_parts.append("setdar=16/9")

    return {
        "mode": "transcode",
        "vf": ",".join(vf_parts),
        "af": af,
        "video_copy": False,
        "audio_copy": not bool(af),
        "display_rotation": None,
        "aspect": opts["aspect"],
        "cache_tag": cache_tag,
        "suffix": suffix,
        "display_tag": display_tag,
    }
