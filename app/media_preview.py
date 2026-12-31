# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Session-scoped loopback playback of registered local media only."""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from engine.audio import get_ffmpeg, is_audio_file
from engine.library_location import has_link_or_reparse_ancestor, is_unc_or_device_path
from engine.video_combing import (
    HEALTH_REPORT_VERSION,
    build_decomb_vf,
    build_repair_plan,
    decomb_cache_tag,
    detect_video_combing,
    empty_combing_report,
    has_any_repair,
    normalize_decomb_mode,
    normalize_repair_options,
)
from engine.video_frames import LOCAL_MEDIA_INPUT, extract_frame_data_urls
from engine.media_store import MediaStoreError

log = logging.getLogger(__name__)

_COMPAT_REQUIRED_EXTS = frozenset({
    ".mkv", ".avi", ".flv", ".wmv", ".mov", ".ts", ".m2ts", ".mts", ".rmvb", ".vob", ".3gp",
})
_COMPAT_REQUIRED_FOURCCS = frozenset({
    b"hvc1", b"hev1", b"dvh1", b"dvhe", b"mp4v", b"mp2v", b"mjpg", b"vp31",
    b"apch", b"apcn", b"apcs", b"apco", b"ap4h", b"vc-1", b"wmv3",
})
_COMPAT_REQUIRED_AVC_PROFILES = frozenset({110, 122, 244})  # High 10-bit / 4:2:2 / 4:4:4
_MP4_CONTAINER_BOXES = frozenset({b"moov", b"trak", b"mdia", b"minf", b"stbl"})
_MIME_OVERRIDES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_COMPAT_MAX_FILES = 20
_COMPAT_MAX_BYTES = 512 * 1024 * 1024
_COVER_MAX_FILES = 300
_COVER_PRUNE_EVERY_WRITES = 32
_COVER_PRUNE_INTERVAL_SEC = 60.0
_COMBING_INDEX_MAX_ENTRIES = 500
_STDLIB_SUBPROCESS_RUN = subprocess.run


class CombingIndexCache:
    """Bounded persistent JSON cache of per-file combing detection results."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._loaded = False
        self._entries: dict[str, dict] = {}

    @staticmethod
    def _file_key(media_id: str, source: Path) -> str | None:
        try:
            st = source.stat()
        except OSError:
            return None
        return f"{media_id}:{st.st_size}:{st.st_mtime_ns}"

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            if not self.path.is_file():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cleaned: dict[str, dict] = {}
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("detected"), bool):
                        cleaned[k] = v
                self._entries = cleaned
        except (OSError, ValueError, TypeError):
            self._entries = {}

    def _flush_locked(self) -> None:
        if len(self._entries) > _COMBING_INDEX_MAX_ENTRIES:
            ordered = sorted(
                self._entries.items(),
                key=lambda kv: float(kv[1].get("checked_at") or 0.0),
            )
            self._entries = dict(ordered[-_COMBING_INDEX_MAX_ENTRIES:])
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.parent / f".combing-index.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                tmp.write_text(json.dumps(self._entries, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass

    def get(self, media_id: str, source: Path) -> dict | None:
        key = self._file_key(media_id, source)
        if not key:
            return None
        with self._lock:
            self._ensure_loaded()
            entry = self._entries.get(key)
            return dict(entry) if entry is not None else None

    def get_by_id_prefix(self, media_id: str) -> dict | None:
        """Fast memory-only lookup for listing without re-statting unchanged entries."""
        prefix = f"{media_id}:"
        with self._lock:
            self._ensure_loaded()
            best: dict | None = None
            best_ts = -1.0
            for k, v in self._entries.items():
                if k.startswith(prefix):
                    ts = float(v.get("checked_at") or 0.0)
                    if ts >= best_ts:
                        best_ts = ts
                        best = v
            return dict(best) if best is not None else None

    def put(self, media_id: str, source: Path, report: dict) -> dict | None:
        key = self._file_key(media_id, source)
        if not key:
            return None
        hdr = report.get("hdr") if isinstance(report.get("hdr"), dict) else {}
        bars = report.get("black_bars") if isinstance(report.get("black_bars"), dict) else {}
        aud = report.get("audio") if isinstance(report.get("audio"), dict) else {}
        raw_issues = report.get("issues") if isinstance(report.get("issues"), list) else []
        raw_auto = report.get("auto_repair_issues") if isinstance(report.get("auto_repair_issues"), list) else []
        record = {
            "health_v": int(report.get("health_v") or HEALTH_REPORT_VERSION),
            "detected": bool(report.get("detected")),
            "kind": str(report.get("kind") or "none"),
            "period_px": round(float(report.get("period_px") or 0.0), 2),
            "confidence": round(float(report.get("confidence") or 0.0), 2),
            "recommended_mode": str(report.get("recommended_mode") or "none"),
            "detail": str(report.get("detail") or "")[:160],
            "width": int(report.get("width") or 0),
            "height": int(report.get("height") or 0),
            "rotation_deg": int(report.get("rotation_deg") or 0),
            "hdr": {
                "detected": bool(hdr.get("detected")),
                "transfer": str(hdr.get("transfer") or ""),
                "detail": str(hdr.get("detail") or "")[:40],
            },
            "black_bars": {
                "detected": bool(bars.get("detected")),
                "crop": str(bars.get("crop") or ""),
                "bar_ratio": round(float(bars.get("bar_ratio") or 0.0), 3),
            },
            "audio": {
                "has_audio": bool(aud.get("has_audio")),
                "one_sided": bool(aud.get("one_sided")),
                "active_channel": str(aud.get("active_channel") or ""),
                "low_volume": bool(aud.get("low_volume")),
                "lufs": aud.get("lufs"),
                "rms_left": aud.get("rms_left"),
                "rms_right": aud.get("rms_right"),
            },
            "issues": [str(x) for x in raw_issues[:8]],
            "auto_repair_issues": [str(x) for x in raw_auto[:8]],
            "checked_at": round(time.time(), 3),
        }
        if report.get("derived_from_repair") or report.get("source_media_id"):
            record["derived_from_repair"] = True
            source_mid = str(report.get("source_media_id") or "").strip()
            if source_mid:
                record["source_media_id"] = source_mid[:64]
            rep_label = str(report.get("repair_label") or "").strip()
            if rep_label:
                record["repair_label"] = rep_label[:32]
            raw_actions = report.get("repair_actions") if isinstance(report.get("repair_actions"), list) else []
            if raw_actions:
                record["repair_actions"] = [str(x) for x in raw_actions[:8]]
        with self._lock:
            self._ensure_loaded()
            prefix = f"{media_id}:"
            for old_key in [k for k in self._entries if k.startswith(prefix) and k != key]:
                self._entries.pop(old_key, None)
            self._entries[key] = record
            self._flush_locked()
            return dict(record)

    def evict(self, media_id: str) -> None:
        prefix = f"{media_id}:"
        with self._lock:
            self._ensure_loaded()
            removed = [k for k in self._entries if k.startswith(prefix)]
            if not removed:
                return
            for k in removed:
                self._entries.pop(k, None)
            self._flush_locked()

    def prune_missing(self, valid_media_ids: set[str] | frozenset[str]) -> int:
        """Drop stale cache rows whose media_id is no longer in library.db."""
        valid = {str(mid) for mid in valid_media_ids}
        with self._lock:
            self._ensure_loaded()
            stale = [k for k in self._entries if k.split(":", 1)[0] not in valid]
            if not stale:
                return 0
            for k in stale:
                self._entries.pop(k, None)
            self._flush_locked()
            return len(stale)


def _iter_mp4_boxes(buf: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size, box_type = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack_from(">Q", buf, pos + 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        yield box_type, pos + header, pos + size
        pos += size


def _read_moov_bytes(path: Path, max_moov_bytes: int = 16 * 1024 * 1024) -> bytes | None:
    """Seek across top-level MP4 boxes to read only the `moov` atom."""
    try:
        file_size = path.stat().st_size
        if file_size < 16:
            return None
        with path.open("rb") as fh:
            pos = 0
            while pos + 8 <= file_size:
                fh.seek(pos)
                head = fh.read(16)
                if len(head) < 8:
                    break
                size, box_type = struct.unpack_from(">I4s", head, 0)
                header = 8
                if size == 1:
                    if len(head) < 16:
                        break
                    size = struct.unpack_from(">Q", head, 8)[0]
                    header = 16
                elif size == 0:
                    size = file_size - pos
                if size < header or pos + size > file_size:
                    break
                if box_type == b"moov":
                    payload_len = size - header
                    if payload_len <= 0 or payload_len > max_moov_bytes:
                        return None
                    fh.seek(pos + header)
                    return fh.read(payload_len)
                pos += size
    except OSError:
        return None
    return None


def _parse_video_trak(moov: bytes, start: int, end: int) -> dict | None:
    is_video = False
    rotated = False
    width = 0
    height = 0
    codec = ""
    needs_compat = False
    reason = ""

    for btype, bstart, bend in _iter_mp4_boxes(moov, start, end):
        if btype == b"tkhd" and bend - bstart >= 84:
            version = moov[bstart]
            matrix_off = bstart + (52 if version == 1 else 40)
            if matrix_off + 20 <= bend:
                a, b, _u, c, d = struct.unpack_from(">iiiii", moov, matrix_off)
                if a == 0 and d == 0 and (b != 0 or c != 0):
                    rotated = True
        elif btype == b"mdia":
            for mtype, mstart, mend in _iter_mp4_boxes(moov, bstart, bend):
                if mtype == b"hdlr" and mend - mstart >= 12:
                    if moov[mstart + 8 : mstart + 12] == b"vide":
                        is_video = True
                elif mtype == b"minf":
                    for itype, istart, iend in _iter_mp4_boxes(moov, mstart, mend):
                        if itype != b"stbl":
                            continue
                        for stype, sstart, send in _iter_mp4_boxes(moov, istart, iend):
                            if stype != b"stsd" or send - sstart < 16:
                                continue
                            entry_pos = sstart + 8
                            if entry_pos + 8 > send:
                                continue
                            esize, fourcc = struct.unpack_from(">I4s", moov, entry_pos)
                            eend = min(send, entry_pos + esize) if esize >= 8 else send
                            codec = fourcc.decode("ascii", "replace")
                            if entry_pos + 36 <= eend:
                                width, height = struct.unpack_from(">HH", moov, entry_pos + 32)
                            if fourcc in _COMPAT_REQUIRED_FOURCCS:
                                needs_compat = True
                                reason = f"codec:{codec}"
                            elif fourcc in (b"avc1", b"avc3") and entry_pos + 86 < eend:
                                for ctype, cstart, cend in _iter_mp4_boxes(moov, entry_pos + 86, eend):
                                    if ctype == b"avcC" and cend - cstart >= 2:
                                        profile_idc = moov[cstart + 1]
                                        if profile_idc in _COMPAT_REQUIRED_AVC_PROFILES:
                                            needs_compat = True
                                            reason = f"avc_profile:{profile_idc}"
                                        break
    if not is_video:
        return None
    if rotated and width and height:
        width, height = height, width
    return {"needs_compat": needs_compat, "codec": codec, "reason": reason, "width": width, "height": height}


def inspect_video_playback(path: Path) -> dict:
    """Inspect container & codec quickly to detect WebView2-incompatible videos (e.g. HEVC)."""
    suffix = path.suffix.lower()
    if suffix in _COMPAT_REQUIRED_EXTS:
        return {"needs_compat": True, "codec": "", "reason": f"container:{suffix.lstrip('.')}", "width": 0, "height": 0}
    if suffix not in (".mp4", ".m4v"):
        return {"needs_compat": False, "codec": "", "reason": "", "width": 0, "height": 0}
    moov = _read_moov_bytes(path)
    if not moov:
        return {"needs_compat": False, "codec": "", "reason": "", "width": 0, "height": 0}
    for btype, bstart, bend in _iter_mp4_boxes(moov, 0, len(moov)):
        if btype == b"trak":
            parsed = _parse_video_trak(moov, bstart, bend)
            if parsed is not None:
                return parsed
    return {"needs_compat": False, "codec": "", "reason": "", "width": 0, "height": 0}


def byte_range(value: str, size: int) -> tuple[int, int]:
    """Accept one RFC 9110 byte range, including suffix/open-ended requests."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
    if not match or not size or not any(match.groups()):
        raise ValueError("invalid range")
    first, last = match.groups()
    if first:
        start, end = int(first), min(int(last) if last else size - 1, size - 1)
    else:
        count = int(last)
        if count <= 0:
            raise ValueError("invalid suffix")
        start, end = max(0, size - count), size - 1
    if start >= size or start > end:
        raise ValueError("unsatisfiable range")
    return start, end


class _ExclusiveLoopbackHttpServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class MediaPreviewServer:
    """Do not expose the extension token, filesystem paths, or arbitrary files."""

    def __init__(
        self,
        media_store,
        cache_dir: Path,
        *,
        ffmpeg_path: str = "",
        on_playback_activity=None,
    ) -> None:
        self.media = media_store
        self.cache_dir = Path(cache_dir)
        self.compat_cache_dir = self.cache_dir.parent / "video-compat"
        self.combing_cache = CombingIndexCache(self.cache_dir.parent / "combing-index.json")
        self.ffmpeg_path = ffmpeg_path
        self._on_playback_activity = on_playback_activity
        self._token = secrets.token_urlsafe(32)
        self._lock = threading.RLock()
        self._covers: dict[str, threading.Lock] = {}
        self._compat_locks: dict[str, threading.Lock] = {}
        self._combing_locks: dict[str, threading.Lock] = {}
        self._probe_cache: dict[str, dict] = {}
        self._decode_slots = threading.BoundedSemaphore(2)
        self._failed_covers: set[str] = set()
        self._failed_compat: set[str] = set()
        self._media_fingerprints: dict[str, set[str]] = {}
        self._media_compat_fingerprints: dict[str, set[str]] = {}
        self._nvenc_available: bool | None = None
        self._compat_thread_state = threading.local()
        self._active_video_streams = 0
        self._last_video_activity = 0.0
        self._last_activity_notify = 0.0
        # TASK-8.17 工作台平台封面 / TASK-8.18 图集网格：仅登记桌面下载落位
        # 的图片文件（id → 文件列表），handler 只按登记表取路径，不解析任何
        # 用户输入的文件名。
        self._task_covers: dict[str, list[Path]] = {}
        self._stop_event = threading.Event()
        self._covers_written_since_prune = 0
        self._last_cover_prune_at = 0.0
        self._server = None

    def _note_video_activity(self) -> None:
        now = time.monotonic()
        should_notify = False
        cb = self._on_playback_activity
        with self._lock:
            self._last_video_activity = now
            if callable(cb) and (now - self._last_activity_notify) >= 30.0:
                self._last_activity_notify = now
                should_notify = True
        if should_notify and callable(cb):
            try:
                cb()
            except Exception:
                pass

    def is_playback_active(self, *, grace_seconds: float = 90.0) -> bool:
        """True while streaming/transcoding video or within grace window of last range read."""
        with self._lock:
            if self._server is None:
                return False
            if self._active_video_streams > 0:
                return True
            if self._last_video_activity <= 0.0:
                return False
            return (time.monotonic() - self._last_video_activity) <= max(5.0, float(grace_seconds))

    @property
    def running(self) -> bool:
        with self._lock:
            return self._server is not None

    def _source(self, media_id: str, *, allow_audio: bool = False):
        if not re.fullmatch(r"[a-f0-9]{12,64}", media_id):
            raise FileNotFoundError
        try:
            item = self.media.get_media(media_id)
        except (KeyError, ValueError, LookupError, MediaStoreError):
            raise FileNotFoundError from None
        raw_source = str(item.get("source_path") or "").strip()
        if not raw_source or "\x00" in raw_source or is_unc_or_device_path(raw_source):
            raise FileNotFoundError
        path = Path(raw_source)
        if item["media_type"] != "video" and not (allow_audio and item["media_type"] == "audio"):
            raise FileNotFoundError
        if has_link_or_reparse_ancestor(path) or not path.is_file():
            raise FileNotFoundError
        return item, path

    def _transcript_source(self, media_id: str, expected_hash: str, registered_source: Path | None):
        from engine.media_store import MEDIA_EXTS, media_file_matches_record

        if media_id:
            item, path = self._source(media_id, allow_audio=True)
        else:
            # Some old jobs outlive their media-library row. Authorize only
            # the original job path with a complete manifest SHA-256 check.
            path = registered_source
            if (
                not path
                or is_unc_or_device_path(path)
                or has_link_or_reparse_ancestor(path)
                or not path.is_file()
                or not re.fullmatch(r"[a-f0-9]{64}", expected_hash or "")
            ):
                return None, "missing_source"
            item = {"content_sha256": expected_hash}
        if ((registered_source and path != registered_source) or not path.is_absolute() or path.suffix.lower() not in MEDIA_EXTS
                or (expected_hash and item.get("content_sha256") != expected_hash)
                or not media_file_matches_record(path, item)):
            return None, "source_changed"
        return path, None

    def transcript_frames(self, media_id: str, expected_hash: str, registered_source: Path, timestamps: list) -> dict:
        from engine.media_store import is_video_file

        if not self._decode_slots.acquire(timeout=1):
            return {"ok": False, "code": "busy"}
        try:
            path, error = self._transcript_source(media_id, expected_hash, registered_source)
            if error:
                return {"ok": False, "code": error}
            if not is_video_file(path):
                return {"ok": False, "code": "no_video"}
            original = path.stat()
            frames = extract_frame_data_urls(path, timestamps, ffmpeg_path=self.ffmpeg_path, max_height=960,
                                             timeout_sec=8, local_video_only=True)
            current = path.stat()
            if (has_link_or_reparse_ancestor(path) or not os.path.samestat(original, current)
                    or (original.st_size, original.st_mtime_ns) != (current.st_size, current.st_mtime_ns)):
                return {"ok": False, "code": "source_changed"}
            if len(frames) != len(timestamps):
                return {"ok": False, "code": "no_frame"}
            return {"ok": True, "frames": [row["data_url"] for row in frames]}
        finally:
            self._decode_slots.release()

    def transcript_clip(self, media_id: str, expected_hash: str, start: float, end: float,
                        *, registered_source: Path | None = None) -> dict:
        """Decode only the requested audio, never publish the source or a permanent clip."""
        import base64
        import io
        import wave
        from app.transcript_replay import valid_interval

        if not valid_interval(start, end):
            return {"ok": False, "code": "invalid_interval"}
        if not self._decode_slots.acquire(timeout=1):
            return {"ok": False, "code": "busy"}
        try:
            path, error = self._transcript_source(media_id, expected_hash, registered_source)
            if error:
                return {"ok": False, "code": error}
            # WebView2 cannot decode every input container. A small mono WAV
            # also stops exactly at the clip boundary, even in a background tab.
            rate = 24000
            # Mirror run_engine: PyAV reads audio stream 0 for direct inputs,
            # while video extraction uses FFmpeg's automatic audio selection.
            track = ["-map", "0:a:0"] if is_audio_file(str(path)) else []
            result = subprocess.run([
                get_ffmpeg(self.ffmpeg_path), "-nostdin", "-v", "error", "-threads", "1",
                *LOCAL_MEDIA_INPUT,
                "-ss", f"{start:.6f}", "-i", str(path), "-t", f"{end - start:.6f}",
                *track, "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1",
            ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode or not result.stdout:
                return {"ok": False, "code": "unplayable"}
            output = io.BytesIO()
            with wave.open(output, "wb") as wav:
                wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                wav.writeframes(result.stdout)
            return {"ok": True, "audio": base64.b64encode(output.getvalue()).decode("ascii"),
                    "duration": len(result.stdout) / (2 * rate)}
        finally:
            self._decode_slots.release()

    def start(self) -> None:
        with self._lock:
            if self._server:
                return
            self._stop_event.clear()
            owner = self

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    pass  # URLs carry session capabilities; never log them.

                def do_HEAD(self):
                    self._serve(head=True)

                def do_GET(self):
                    self._serve(head=False)

                def _serve(self, *, head: bool):
                    parsed = urlsplit(self.path)
                    match = re.fullmatch(r"/(video|cover|taskcover)/([a-f0-9]{12,64})", parsed.path)
                    token = parse_qs(parsed.query).get("key", [""])[0]
                    # Reject requests routed through DNS rebinding. Only an
                    # opaque session capability handed to this UI can play.
                    expected_host = f"127.0.0.1:{self.server.server_address[1]}"
                    if self.headers.get("Host", "") != expected_host or not secrets.compare_digest(token, owner._token):
                        self.send_error(403)
                        return
                    if not match:
                        self.send_error(404)
                        return
                    is_video_req = match[1] == "video"
                    if is_video_req:
                        with owner._lock:
                            owner._active_video_streams += 1
                        owner._note_video_activity()
                    try:
                        try:
                            if match[1] == "taskcover":
                                with owner._lock:
                                    registered = list(owner._task_covers.get(match[2]) or ())
                                index = parse_qs(parsed.query).get("i", ["0"])[0]
                                path = registered[int(index)] if index.isdigit() and int(index) < len(registered) else None
                            else:
                                item, source = owner._source(match[2])
                                query = parse_qs(parsed.query)
                                if match[1] == "cover":
                                    path = owner.cover(item, source)
                                elif query.get("repair", [""])[0] == "1":
                                    raw_period = query.get("period", ["0"])[0]
                                    try:
                                        period_px = max(0.0, min(16.0, float(raw_period)))
                                    except (TypeError, ValueError):
                                        period_px = 0.0
                                    repair_opts = {
                                        "decomb": query.get("decomb", ["0"])[0] == "1",
                                        "decomb_mode": query.get("mode", ["auto"])[0],
                                        "decomb_period_px": period_px,
                                        "hdr_to_sdr": query.get("hdr", ["0"])[0] == "1",
                                        "hdr_transfer": query.get("hdr_trc", [""])[0],
                                        "crop_bars": bool(query.get("crop", [""])[0]),
                                        "crop_rect": query.get("crop", [""])[0],
                                        "audio_mono_fix": query.get("audio_mono", ["0"])[0] == "1",
                                        "audio_channel": query.get("audio_ch", [""])[0],
                                        "audio_loudnorm": query.get("audio_loud", ["0"])[0] == "1",
                                    }
                                    path = owner.repair_video(item, source, repair_opts)
                                elif query.get("decomb", [""])[0] == "1":
                                    mode = normalize_decomb_mode(query.get("mode", ["auto"])[0])
                                    raw_period = query.get("period", ["0"])[0]
                                    try:
                                        period_px = max(0.0, min(16.0, float(raw_period)))
                                    except (TypeError, ValueError):
                                        period_px = 0.0
                                    path = owner.decomb_video(item, source, mode=mode, period_px=period_px)
                                elif query.get("compat", [""])[0] == "1":
                                    path = owner.compat_video(item, source)
                                else:
                                    path = source
                            if path is None or is_unc_or_device_path(path) or has_link_or_reparse_ancestor(path):
                                raise FileNotFoundError
                            # Open before headers. A missing/relocated source must
                            # not leave a seemingly successful empty video response.
                            stream = path.open("rb")
                        except (OSError, ValueError, LookupError):
                            self.send_error(404)
                            return
                        with stream:
                            size = os.fstat(stream.fileno()).st_size
                            start, end = 0, size - 1
                            ranged = bool(self.headers.get("Range"))
                            try:
                                if ranged:
                                    start, end = byte_range(self.headers["Range"], size)
                            except ValueError:
                                self.send_response(416)
                                self.send_header("Content-Range", f"bytes */{size}")
                                self.send_header("Content-Length", "0")
                                self.end_headers()
                                return
                            self.send_response(206 if ranged else 200)
                            content_type = _MIME_OVERRIDES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                            self.send_header("Content-Type", content_type)
                            self.send_header("Accept-Ranges", "bytes")
                            self.send_header("Content-Length", str(max(0, end - start + 1)))
                            self.send_header("Cache-Control", "private, no-store")
                            self.send_header("X-Content-Type-Options", "nosniff")
                            self.send_header("Referrer-Policy", "no-referrer")
                            if ranged:
                                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                            self.end_headers()
                            if head:
                                return
                            stream.seek(start)
                            remaining = end - start + 1
                            try:
                                while remaining > 0:
                                    chunk = stream.read(min(256 * 1024, remaining))
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)
                                    remaining -= len(chunk)
                            except (BrokenPipeError, ConnectionResetError):
                                pass
                    finally:
                        if is_video_req:
                            with owner._lock:
                                owner._active_video_streams = max(0, owner._active_video_streams - 1)
                            owner._note_video_activity()

            server = _ExclusiveLoopbackHttpServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
            self._server = server
            threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 2.0},
                name="local-video-preview",
                daemon=True,
            ).start()

    def _inspect_cached(self, item, source: Path) -> dict:
        try:
            stat = source.stat()
        except OSError:
            return {"needs_compat": False, "codec": "", "reason": "", "width": 0, "height": 0}
        key = f"{item['id']}:{stat.st_size}:{stat.st_mtime_ns}"
        with self._lock:
            cached = self._probe_cache.get(key)
        if cached is not None:
            return cached
        info = inspect_video_playback(source)
        with self._lock:
            if len(self._probe_cache) >= 512:
                self._probe_cache.pop(next(iter(self._probe_cache)))
            self._probe_cache[key] = info
        return info

    def thumbnail_url(self, media_id: str) -> str:
        self._source(media_id)
        return self._media_urls(media_id)["thumbnail_url"]

    def thumbnail_url_for_verified_video(self, media_id: str) -> str:
        """Issue a cover URL without re-querying SQLite or re-statting a verified video."""
        if not re.fullmatch(r"[a-f0-9]{12,64}", media_id):
            raise FileNotFoundError
        return self._media_urls(media_id)["thumbnail_url"]

    def urls(self, media_id: str) -> dict:
        item, source = self._source(media_id)
        info = self._inspect_cached(item, source)
        combing = self.combing_cache.get(str(item["id"]), source)
        payload = self._media_urls(media_id)
        payload.update({
            "needs_compat": bool(info.get("needs_compat")),
            "video_codec": str(info.get("codec") or ""),
            "combing": combing,
            "health": combing,
        })
        if info.get("width") and info.get("height"):
            payload["width"] = int(info["width"])
            payload["height"] = int(info["height"])
        return payload

    def _media_urls(self, media_id: str) -> dict:
        server = self._server
        if server is None:
            self.start()
            server = self._server
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        return {
            "preview_url": f"{base}/video/{media_id}?key={self._token}",
            "compat_url": f"{base}/video/{media_id}?key={self._token}&compat=1",
            "decomb_url": f"{base}/video/{media_id}?key={self._token}&decomb=1",
            "repair_url": f"{base}/video/{media_id}?key={self._token}&repair=1",
            "thumbnail_url": f"{base}/cover/{media_id}?key={self._token}",
        }

    def combing_status(self, media_id: str, source: Path | None = None) -> dict | None:
        if source is not None:
            return self.combing_cache.get(str(media_id), source)
        return self.combing_cache.get_by_id_prefix(str(media_id))

    def detect_combing(self, item: dict, source: Path, *, force: bool = False) -> dict:
        media_id = str(item["id"])
        if not force:
            cached = self.combing_cache.get(media_id, source)
            if cached is not None and int(cached.get("health_v") or 1) >= HEALTH_REPORT_VERSION:
                return cached
        if self._stop_event.is_set():
            return empty_combing_report("stopped")
        with self._lock:
            if media_id not in self._combing_locks and len(self._combing_locks) >= 256:
                self._combing_locks.pop(next(iter(self._combing_locks)))
            lock = self._combing_locks.setdefault(media_id, threading.Lock())
        with lock:
            if not force:
                cached = self.combing_cache.get(media_id, source)
                if cached is not None and int(cached.get("health_v") or 1) >= HEALTH_REPORT_VERSION:
                    return cached
            with self._decode_slots:
                if self._stop_event.is_set():
                    return empty_combing_report("stopped")
                report = detect_video_combing(
                    source,
                    ffmpeg_path=self.ffmpeg_path,
                    duration_sec=float(item.get("duration_sec") or 0.0),
                    cancel_check=self._stop_event.is_set,
                )
            if self._stop_event.is_set() or report.get("detail") in ("cancelled", "probe_aborted", "ffmpeg_missing"):
                return report
            stored = self.combing_cache.put(media_id, source, report)
            return stored if stored is not None else report

    def _register_task_files(self, download_id: str, paths: list[Path]) -> tuple[str, int]:
        if not re.fullmatch(r"[a-f0-9]{12,64}", download_id):
            raise FileNotFoundError
        covers = [
            Path(path)
            for path in paths
            if not is_unc_or_device_path(path)
            and not has_link_or_reparse_ancestor(Path(path))
            and Path(path).is_file()
        ]
        if not covers:
            raise FileNotFoundError
        with self._lock:
            self._task_covers[download_id] = covers
            # 会话内登记表有界：工作台一次最多展示数百任务。
            while len(self._task_covers) > 600:
                self._task_covers.pop(next(iter(self._task_covers)))
        self.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}", len(covers)

    def task_cover_url(self, download_id: str, path: Path) -> str:
        """Register a task cover file (bridge-verified) and return its URL.

        路径只能来自下载库的 cover_path（桌面自己落位的文件）；这里只做
        存在性复核与登记，handler 侧无文件名解析。
        """
        base, _ = self._register_task_files(download_id, [path])
        return f"{base}/taskcover/{download_id}?key={self._token}"

    def gallery_image_urls(self, download_id: str, paths: list[Path]) -> list[str]:
        """图集网格（TASK-8.18）：登记已落盘图片并返回带序号的 token URL。"""
        base, count = self._register_task_files(download_id, paths)
        return [
            f"{base}/taskcover/{download_id}?key={self._token}&i={index}"
            for index in range(count)
        ]

    def cover(self, item, source: Path) -> Path | None:
        stat = source.stat()
        fingerprint = hashlib.sha256(f"v2:{item['id']}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()
        target = self.cache_dir / f"{fingerprint}.jpg"
        with self._lock:
            if fingerprint not in self._covers and len(self._covers) >= 512:
                self._covers.pop(next(iter(self._covers)))
            lock = self._covers.setdefault(fingerprint, threading.Lock())
            self._media_fingerprints.setdefault(str(item["id"]), set()).add(fingerprint)
        with lock:
            if target.is_file():
                return target
            if fingerprint in self._failed_covers:
                return None
            with self._decode_slots:
                # 缩略图仅用于视频墙卡片（列宽 ~240–320px），限制在 480×720 内，
                # 避免竖屏 1280×2276 封面在 WebView2 GPU/渲染进程里占 ~11MB/张。
                # 若时长未知，优先跳过 0s 片头黑帧采样 0.8s，极短片再回退 0.0s。
                dur = float(item.get("duration_sec") or 0.0)
                cover_ts = min(1.0, dur * 0.05) if dur > 0.0 else 0.8
                frames = extract_frame_data_urls(
                    source,
                    [cover_ts],
                    ffmpeg_path=self.ffmpeg_path,
                    timeout_sec=10,
                    max_width=480,
                    max_height=720,
                    quality=6,
                )
                if not frames and cover_ts > 0.0:
                    frames = extract_frame_data_urls(
                        source,
                        [0.0],
                        ffmpeg_path=self.ffmpeg_path,
                        timeout_sec=10,
                        max_width=480,
                        max_height=720,
                        quality=6,
                    )
            if not frames:
                with self._lock:
                    if len(self._failed_covers) >= 512:
                        self._failed_covers.clear()
                    self._failed_covers.add(fingerprint)
                return None
            import base64
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(str(frames[0]["data_url"]).split(",", 1)[1])
            tmp_target = self.cache_dir / f".{fingerprint}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                tmp_target.write_bytes(data)
                os.replace(tmp_target, target)
            finally:
                try:
                    tmp_target.unlink(missing_ok=True)
                except OSError:
                    pass
            self._prune_covers()
            return target

    def _prune_covers(self, *, force: bool = False) -> int:
        """Keep the cover cache bounded while throttling directory scans."""
        now = time.monotonic()
        with self._lock:
            if not force:
                self._covers_written_since_prune += 1
                due_count = self._covers_written_since_prune >= _COVER_PRUNE_EVERY_WRITES
                due_time = (
                    self._last_cover_prune_at == 0.0
                    or (now - self._last_cover_prune_at) >= _COVER_PRUNE_INTERVAL_SEC
                )
                if not (due_count or due_time):
                    return 0
            self._covers_written_since_prune = 0
            self._last_cover_prune_at = now
        if not self.cache_dir.is_dir():
            return 0
        entries: list[tuple[float, Path]] = []
        for entry in self.cache_dir.glob("*.jpg"):
            if not re.fullmatch(r"[a-f0-9]{64}\.jpg", entry.name):
                continue
            try:
                entries.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
        if len(entries) <= _COVER_MAX_FILES:
            return 0
        entries.sort(key=lambda item: item[0])
        evicted_fps: set[str] = set()
        for _, old in entries[:-_COVER_MAX_FILES]:
            try:
                old.unlink(missing_ok=True)
                evicted_fps.add(old.stem)
            except OSError:
                continue
        if evicted_fps:
            with self._lock:
                for fp in evicted_fps:
                    self._covers.pop(fp, None)
                empty_media_ids: list[str] = []
                for media_id, fps in self._media_fingerprints.items():
                    fps.difference_update(evicted_fps)
                    if not fps:
                        empty_media_ids.append(media_id)
                for media_id in empty_media_ids:
                    self._media_fingerprints.pop(media_id, None)
        return len(evicted_fps)

    def _prune_compat_cache(self, keep: Path | None = None) -> None:
        if not self.compat_cache_dir.is_dir():
            return
        files = []
        for entry in self.compat_cache_dir.glob("*.mp4"):
            if not re.fullmatch(r"[a-f0-9]{64}\.mp4", entry.name):
                continue
            try:
                st = entry.stat()
                files.append((st.st_mtime, st.st_size, entry))
            except OSError:
                continue
        files.sort(key=lambda item: item[0])
        total_bytes = sum(size for _, size, _ in files)
        while files and (len(files) > _COMPAT_MAX_FILES or total_bytes > _COMPAT_MAX_BYTES):
            _, size, victim = files.pop(0)
            if keep is not None and victim == keep:
                continue
            try:
                victim.unlink(missing_ok=True)
            except OSError:
                continue
            total_bytes -= size

    def _run_compat_ffmpeg(
        self,
        ffmpeg: str,
        source: Path,
        target: Path,
        *,
        use_nvenc: bool,
        vf_override: str = "",
        af_override: str = "",
        video_copy: bool = False,
    ) -> bool:
        self._compat_thread_state.outcome = "failed"
        if self._stop_event.is_set():
            self._compat_thread_state.outcome = "cancelled"
            return False
        if video_copy and not vf_override:
            video_args = ["-c:v", "copy"]
        else:
            # 预览转码上限 1440px 长边：兼顾桌面高分屏清晰度与 4K HEVC 首播转码速度（实测 4K 40s ~5s）。
            # yadif deint=1 仅对带隔行标记的帧做反交错，正常逐行片零损耗，避免缩放把隔行拉丝焊死。
            vf = vf_override or (
                "yadif=mode=0:parity=-1:deint=1,"
                "scale='min(1440,iw)':'min(1440,ih)':force_original_aspect_ratio=decrease,"
                "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            )
            encoder = (
                ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "vbr", "-cq", "24"]
                if use_nvenc
                else ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23"]
            )
            video_args = ["-vf", vf, *encoder, "-pix_fmt", "yuv420p"]
        audio_args = (
            ["-af", af_override, "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
            if af_override
            else ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
        )
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source),
            "-map", "0:v:0",
            "-map", "0:a:0?",
            *video_args,
            *audio_args,
            "-movflags", "+faststart",
            "-f", "mp4",
            str(target),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        if subprocess.run is not _STDLIB_SUBPROCESS_RUN:
            # Preserve test doubles that monkeypatch app.media_preview.subprocess.run.
            kwargs: dict = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.PIPE,
                "timeout": 240,
            }
            if os.name == "nt":
                kwargs["creationflags"] = creationflags
            try:
                proc = subprocess.run(cmd, **kwargs)
                ok = proc.returncode == 0 and target.is_file() and target.stat().st_size > 0
                self._compat_thread_state.outcome = "ok" if ok else "failed"
                return ok
            except subprocess.TimeoutExpired:
                self._compat_thread_state.outcome = "timeout"
                return False
            except (OSError, subprocess.SubprocessError):
                self._compat_thread_state.outcome = "failed"
                return False
        with tempfile.TemporaryFile() as stderr_file:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                    creationflags=creationflags,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("preview transcode spawn failed (%s): %s", source.name, exc)
                self._compat_thread_state.outcome = "failed"
                return False
            deadline = time.monotonic() + 240.0
            try:
                while True:
                    stopped = self._stop_event.is_set()
                    timed_out = time.monotonic() >= deadline
                    if stopped or timed_out:
                        self._compat_thread_state.outcome = "cancelled" if stopped else "timeout"
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except OSError:
                                pass
                            try:
                                proc.wait(timeout=2.0)
                            except Exception:
                                pass
                        try:
                            target.unlink(missing_ok=True)
                        except OSError:
                            pass
                        if timed_out and not stopped:
                            log.warning("preview transcode timed out (240s): %s", source.name)
                        return False
                    try:
                        returncode = proc.wait(timeout=0.15)
                        ok = returncode == 0 and target.is_file() and target.stat().st_size > 0
                        if ok:
                            self._compat_thread_state.outcome = "ok"
                            return True
                        self._compat_thread_state.outcome = "failed"
                        stderr_file.seek(0)
                        err_txt = stderr_file.read(1024).decode("utf-8", errors="replace").strip()
                        if err_txt and not use_nvenc:
                            log.warning("preview transcode failed (%s): %s", source.name, err_txt[:300])
                        return False
                    except subprocess.TimeoutExpired:
                        continue
            except (OSError, subprocess.SubprocessError) as exc:
                self._compat_thread_state.outcome = "failed"
                log.warning("preview transcode error (%s): %s", source.name, exc)
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                return False

    def _transcode_preview_cached(
        self,
        fingerprint: str,
        source: Path,
        *,
        vf_override: str = "",
        af_override: str = "",
        video_copy: bool = False,
        media_id: str = "",
    ) -> Path | None:
        target = self.compat_cache_dir / f"{fingerprint}.mp4"
        with self._lock:
            if fingerprint not in self._compat_locks and len(self._compat_locks) >= 256:
                self._compat_locks.pop(next(iter(self._compat_locks)))
            lock = self._compat_locks.setdefault(fingerprint, threading.Lock())
            if media_id:
                self._media_compat_fingerprints.setdefault(media_id, set()).add(fingerprint)
        with lock:
            if target.is_file() and target.stat().st_size > 0:
                try:
                    os.utime(target, None)
                except OSError:
                    pass
                return target
            if fingerprint in self._failed_compat:
                return None
            try:
                ffmpeg = get_ffmpeg(self.ffmpeg_path)
            except Exception:
                return None
            self.compat_cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_target = self.compat_cache_dir / f"{fingerprint}.{os.getpid()}.{threading.get_ident()}.tmp"
            ok = False
            transient_failure = False
            try:
                with self._decode_slots:
                    if self._stop_event.is_set():
                        return None
                    extra_kwargs: dict = {}
                    if vf_override:
                        extra_kwargs["vf_override"] = vf_override
                    if af_override:
                        extra_kwargs["af_override"] = af_override
                    if video_copy:
                        self._compat_thread_state.outcome = "failed"
                        ok = self._run_compat_ffmpeg(
                            ffmpeg, source, tmp_target, use_nvenc=False, video_copy=True, **extra_kwargs,
                        )
                        if not ok:
                            try:
                                tmp_target.unlink(missing_ok=True)
                            except OSError:
                                pass
                            outcome = getattr(self._compat_thread_state, "outcome", "failed")
                            if self._stop_event.is_set() or outcome == "cancelled":
                                return None
                            if outcome == "timeout":
                                transient_failure = True
                    if not ok and not transient_failure and not self._stop_event.is_set() and self._nvenc_available is not False:
                        self._compat_thread_state.outcome = "failed"
                        ok = self._run_compat_ffmpeg(ffmpeg, source, tmp_target, use_nvenc=True, **extra_kwargs)
                        outcome = getattr(self._compat_thread_state, "outcome", "failed")
                        if ok:
                            self._nvenc_available = True
                        else:
                            try:
                                tmp_target.unlink(missing_ok=True)
                            except OSError:
                                pass
                            if self._stop_event.is_set() or outcome == "cancelled":
                                return None
                            if outcome == "timeout":
                                transient_failure = True
                            elif self._nvenc_available is None:
                                self._nvenc_available = False
                    if not ok and not transient_failure and not self._stop_event.is_set():
                        self._compat_thread_state.outcome = "failed"
                        ok = self._run_compat_ffmpeg(ffmpeg, source, tmp_target, use_nvenc=False, **extra_kwargs)
                        outcome = getattr(self._compat_thread_state, "outcome", "failed")
                        if not ok and outcome in ("timeout", "cancelled"):
                            transient_failure = True
                if ok and not self._stop_event.is_set():
                    os.replace(tmp_target, target)
                    self._prune_compat_cache(keep=target)
                    return target
                if self._stop_event.is_set() or transient_failure:
                    return None
            except OSError:
                ok = False
            finally:
                try:
                    tmp_target.unlink(missing_ok=True)
                except OSError:
                    pass
            with self._lock:
                if len(self._failed_compat) >= 256:
                    self._failed_compat.clear()
                self._failed_compat.add(fingerprint)
            return None

    def compat_video(self, item, source: Path) -> Path | None:
        """On-demand H.264/yuv420p MP4 transcode cache for HEVC/non-WebView2 codecs."""
        stat = source.stat()
        fingerprint = hashlib.sha256(
            f"compat-v3:{item['id']}:{stat.st_size}:{stat.st_mtime_ns}".encode(),
        ).hexdigest()
        return self._transcode_preview_cached(fingerprint, source, media_id=str(item["id"]))

    def decomb_video(
        self,
        item,
        source: Path,
        *,
        mode: str = "auto",
        period_px: float = 0.0,
    ) -> Path | None:
        """On-demand de-combed H.264 preview stream (supports native and rescaled combing)."""
        stat = source.stat()
        norm_mode = normalize_decomb_mode(mode)
        resolved_period = max(0.0, float(period_px or 0.0))
        if norm_mode == "auto" and resolved_period <= 0.0:
            report = self.detect_combing(item, source)
            if report.get("detected") and report.get("kind") == "rescaled_combing":
                resolved_period = float(report.get("period_px") or 0.0)
        tag = decomb_cache_tag(norm_mode, resolved_period)
        vf = build_decomb_vf(mode=norm_mode, period_px=resolved_period, max_long_edge=1440)
        fingerprint = hashlib.sha256(
            f"decomb-v2:{tag}:{item['id']}:{stat.st_size}:{stat.st_mtime_ns}".encode(),
        ).hexdigest()
        return self._transcode_preview_cached(fingerprint, source, vf_override=vf, media_id=str(item["id"]))

    def repair_video(self, item, source: Path, options: dict | None) -> Path | None:
        """On-demand single-pass preview stream for combined decomb/HDR/crop/audio repair."""
        stat = source.stat()
        health = self.combing_cache.get(str(item["id"]), source)
        raw = dict(options) if isinstance(options, dict) else {}
        if (
            (raw.get("decomb") and not raw.get("decomb_period_px"))
            or (raw.get("crop_bars") and not raw.get("crop_rect"))
            or (raw.get("hdr_to_sdr") and not raw.get("hdr_transfer"))
            or (raw.get("audio_mono_fix") and not raw.get("audio_channel"))
        ) and (health is None or int(health.get("health_v") or 1) < HEALTH_REPORT_VERSION):
            health = self.detect_combing(item, source)
        norm = normalize_repair_options(raw, health=health)
        if not has_any_repair(norm):
            return source
        # Geometry (rotate/flip/aspect) is previewed zero-latency in CSS; keep backend stream pixel/audio only.
        stream_opts = {**norm, "rotate": 0, "flip_h": False, "aspect": ""}
        if not has_any_repair(stream_opts):
            return source
        info = self._inspect_cached(item, source)
        plan = build_repair_plan(
            stream_opts,
            source_suffix=source.suffix,
            max_long_edge=1440,
        )
        # If video needs compat decoding anyway (HEVC/10-bit/MKV), never copy incompatible video codec!
        allow_vcopy = bool(plan["video_copy"] and not info.get("needs_compat"))
        fingerprint = hashlib.sha256(
            f"repair-v1:{plan['cache_tag']}:{int(allow_vcopy)}:{item['id']}:{stat.st_size}:{stat.st_mtime_ns}".encode(),
        ).hexdigest()
        return self._transcode_preview_cached(
            fingerprint,
            source,
            vf_override=plan["vf"],
            af_override=plan["af"],
            video_copy=allow_vcopy,
            media_id=str(item["id"]),
        )

    def evict(self, media_id: str) -> None:
        key_id = str(media_id)
        prefix = f"{key_id}:"
        self.combing_cache.evict(key_id)
        compat_fps: set[str] = set()
        with self._lock:
            for key in [k for k in self._probe_cache if k.startswith(prefix)]:
                self._probe_cache.pop(key, None)
            self._combing_locks.pop(key_id, None)
            for fp in self._media_fingerprints.pop(key_id, ()):
                self._covers.pop(fp, None)
                self._failed_covers.discard(fp)
            compat_fps = set(self._media_compat_fingerprints.pop(key_id, ()))
            for fp in compat_fps:
                self._failed_compat.discard(fp)
                lk = self._compat_locks.get(fp)
                if lk is not None and not lk.locked():
                    self._compat_locks.pop(fp, None)
            self._covers.pop(key_id, None)
            self._failed_covers.discard(key_id)
        for fp in compat_fps:
            try:
                (self.compat_cache_dir / f"{fp}.mp4").unlink(missing_ok=True)
            except OSError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            server, self._server = self._server, None
            self._task_covers.clear()
            self._covers.clear()
            self._media_fingerprints.clear()
            self._media_compat_fingerprints.clear()
            self._compat_locks.clear()
            self._combing_locks.clear()
            self._probe_cache.clear()
            self._failed_covers.clear()
            self._failed_compat.clear()
            self._active_video_streams = 0
            self._last_video_activity = 0.0
        if server:
            server.shutdown()
            server.server_close()


_DEINT_NVENC_AVAILABLE: bool | None = None
_DEINT_NVENC_LOCK = threading.Lock()


def deinterlace_video_file(
    source: Path,
    target: Path,
    *,
    ffmpeg_path: str = "",
    use_nvenc: bool = True,
    timeout: int | None = None,
    duration_sec: float = 0.0,
    cancel_check=None,
    mode: str = "auto",
    period_px: float | None = None,
) -> bool:
    """Create a de-combed MP4 copy (fixes native interlaced and rescaled baked combing).

    Never modifies ``source``; writes atomically to a sibling temp file and
    replaces ``target`` only on clean FFmpeg exit.
    """
    global _DEINT_NVENC_AVAILABLE
    source = Path(source).expanduser()
    target = Path(target).expanduser()
    if not source.is_file():
        return False
    if callable(cancel_check) and cancel_check():
        return False
    try:
        ffmpeg = get_ffmpeg(ffmpeg_path)
    except Exception:
        log.warning("deinterlace_video_file: ffmpeg unavailable for %s", source.name)
        return False

    norm_mode = normalize_decomb_mode(mode)
    resolved_period = 0.0 if period_px is None else max(0.0, float(period_px))
    if norm_mode == "auto" and period_px is None:
        report = detect_video_combing(
            source,
            ffmpeg_path=ffmpeg,
            duration_sec=float(duration_sec or 0.0),
            cancel_check=cancel_check,
        )
        if callable(cancel_check) and cancel_check():
            return False
        if report.get("detected") and report.get("kind") == "rescaled_combing":
            resolved_period = float(report.get("period_px") or 0.0)

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.parent / f".deinterlace-{target.stem[:40]}.{os.getpid()}.{threading.get_ident()}.tmp"
    vf = build_decomb_vf(mode=norm_mode, period_px=resolved_period)
    if timeout is None:
        dur = max(0.0, float(duration_sec or 0.0))
        limit = max(600, min(3600, int(dur * 2.5))) if dur > 0.0 else 600
    else:
        limit = max(30, int(timeout))
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    last_stderr = ""

    def _attempt(nvenc: bool, copy_audio: bool) -> str:
        """Return 'ok', 'failed', 'timeout', or 'cancelled'."""
        nonlocal last_stderr
        encoder = (
            ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "19"]
            if nvenc
            else ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]
        )
        audio_args = ["-c:a", "copy"] if copy_audio else ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source),
            "-map", "0:v:0",
            "-map", "0:a:0?",
            "-vf", vf,
            *encoder,
            "-pix_fmt", "yuv420p",
            *audio_args,
            "-movflags", "+faststart",
            "-f", "mp4",
            str(tmp_target),
        ]
        with tempfile.TemporaryFile() as stderr_file:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                    creationflags=creationflags,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                last_stderr = str(exc)
                return "failed"
            deadline = time.monotonic() + limit
            try:
                while proc.poll() is None:
                    if callable(cancel_check) and cancel_check():
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                        return "cancelled"
                    if time.monotonic() >= deadline:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                        return "timeout"
                    time.sleep(0.15)
                if proc.returncode == 0 and tmp_target.is_file() and tmp_target.stat().st_size > 0:
                    return "ok"
                stderr_file.seek(0)
                last_stderr = stderr_file.read(2048).decode("utf-8", errors="replace").strip()
                return "failed"
            except (OSError, subprocess.SubprocessError) as exc:
                last_stderr = str(exc)
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
                return "failed"

    ok = False
    try:
        try_nvenc = use_nvenc
        if try_nvenc:
            with _DEINT_NVENC_LOCK:
                if _DEINT_NVENC_AVAILABLE is False:
                    try_nvenc = False
        attempts = (
            [(True, True), (True, False), (False, True), (False, False)]
            if try_nvenc
            else [(False, True), (False, False)]
        )
        nvenc_failed_all = try_nvenc
        for nvenc_flag, copy_audio_flag in attempts:
            try:
                tmp_target.unlink(missing_ok=True)
            except OSError:
                pass
            status = _attempt(nvenc_flag, copy_audio_flag)
            if status == "ok":
                if nvenc_flag:
                    nvenc_failed_all = False
                    with _DEINT_NVENC_LOCK:
                        _DEINT_NVENC_AVAILABLE = True
                ok = True
                break
            if status in ("cancelled", "timeout"):
                nvenc_failed_all = False
                if status == "timeout":
                    log.warning("deinterlace_video_file timed out (%ss): %s", limit, source.name)
                break
        if not ok and try_nvenc and nvenc_failed_all:
            with _DEINT_NVENC_LOCK:
                _DEINT_NVENC_AVAILABLE = False
        if ok:
            os.replace(tmp_target, target)
            return True
        if last_stderr:
            log.warning("deinterlace_video_file failed (%s, vf=%s): %s", source.name, vf, last_stderr[:400])
        return False
    except OSError as exc:
        log.warning("deinterlace_video_file os error (%s): %s", source.name, exc)
        return False
    finally:
        try:
            tmp_target.unlink(missing_ok=True)
        except OSError:
            pass


def repair_video_file(
    source: Path,
    target: Path,
    *,
    options: dict,
    ffmpeg_path: str = "",
    use_nvenc: bool = True,
    timeout: int | None = None,
    duration_sec: float = 0.0,
    existing_rotation: int = 0,
    cancel_check=None,
) -> bool:
    """Single-pass video/audio repair copy export (never mutates ``source``).

    Supports lossless container metadata copy (rotate/aspect), lossless video copy
    for audio-only fixes (one-sided mono/loudnorm), and single-pass NVENC/x264
    transcode for pixel filters (decomb, HDR->SDR, black-bar crop, flip).
    """
    global _DEINT_NVENC_AVAILABLE
    source = Path(source).expanduser()
    target = Path(target).expanduser()
    if not source.is_file():
        return False
    if callable(cancel_check) and cancel_check():
        return False
    try:
        ffmpeg = get_ffmpeg(ffmpeg_path)
    except Exception:
        log.warning("repair_video_file: ffmpeg unavailable for %s", source.name)
        return False

    plan = build_repair_plan(
        options,
        source_suffix=source.suffix,
        max_long_edge=0,
        existing_rotation=existing_rotation,
    )
    if plan["mode"] == "noop":
        return False

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.parent / f".repair-{target.stem[:40]}.{os.getpid()}.{threading.get_ident()}.tmp"
    if timeout is None:
        dur = max(0.0, float(duration_sec or 0.0))
        limit = max(600, min(3600, int(dur * 2.5))) if dur > 0.0 else 600
    else:
        limit = max(30, int(timeout))
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    last_stderr = ""

    def _run_cmd(cmd: list[str]) -> str:
        nonlocal last_stderr
        with tempfile.TemporaryFile() as stderr_file:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                    creationflags=creationflags,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                last_stderr = str(exc)
                return "failed"
            deadline = time.monotonic() + limit
            try:
                while proc.poll() is None:
                    if callable(cancel_check) and cancel_check():
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                        return "cancelled"
                    if time.monotonic() >= deadline:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                        return "timeout"
                    time.sleep(0.15)
                if proc.returncode == 0 and tmp_target.is_file() and tmp_target.stat().st_size > 0:
                    return "ok"
                stderr_file.seek(0)
                last_stderr = stderr_file.read(2048).decode("utf-8", errors="replace").strip()
                return "failed"
            except (OSError, subprocess.SubprocessError) as exc:
                last_stderr = str(exc)
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
                return "failed"

    ok = False
    try:
        # Mode 1: Lossless container metadata copy (rotate / aspect only on MP4/MOV).
        if plan["mode"] == "metadata_copy":
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
            if plan["display_rotation"] is not None:
                cmd += ["-display_rotation", str(plan["display_rotation"])]
            cmd += ["-i", str(source), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"]
            if plan["aspect"]:
                cmd += ["-aspect", plan["aspect"]]
            cmd += ["-movflags", "+faststart", "-f", "mp4", str(tmp_target)]
            status = _run_cmd(cmd)
            if status == "ok":
                os.replace(tmp_target, target)
                return True
            if status in ("cancelled", "timeout"):
                return False
            # Fall back to clean pixel transcode if stream copy rejected by container.
            plan = build_repair_plan(options, source_suffix=".mkv", max_long_edge=0, existing_rotation=existing_rotation)

        # Mode 2: Lossless video copy for audio-only repair (mono->stereo / loudnorm).
        if plan["mode"] == "audio_only":
            cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(source),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-c:v", "copy",
                "-af", plan["af"],
                "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                "-movflags", "+faststart", "-f", "mp4",
                str(tmp_target),
            ]
            status = _run_cmd(cmd)
            if status == "ok":
                os.replace(tmp_target, target)
                return True
            if status in ("cancelled", "timeout"):
                return False
            # Fall back to transcode if video codec cannot be stream-copied into MP4.
            plan = build_repair_plan(options, source_suffix=".mkv", max_long_edge=0, existing_rotation=existing_rotation)

        # Mode 3: Single-pass video (+ optional audio) filter transcode.
        try_nvenc = use_nvenc
        if try_nvenc:
            with _DEINT_NVENC_LOCK:
                if _DEINT_NVENC_AVAILABLE is False:
                    try_nvenc = False
        has_af = bool(plan["af"])
        if has_af:
            attempts = [(True, False), (False, False)] if try_nvenc else [(False, False)]
        else:
            attempts = (
                [(True, True), (True, False), (False, True), (False, False)]
                if try_nvenc
                else [(False, True), (False, False)]
            )
        nvenc_failed_all = try_nvenc
        for nvenc_flag, copy_audio_flag in attempts:
            try:
                tmp_target.unlink(missing_ok=True)
            except OSError:
                pass
            encoder = (
                ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "19"]
                if nvenc_flag
                else ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]
            )
            if has_af:
                audio_args = ["-af", plan["af"], "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
            elif copy_audio_flag:
                audio_args = ["-c:a", "copy"]
            else:
                audio_args = ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
            cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(source),
                "-map", "0:v:0",
                "-map", "0:a:0?",
                *(["-vf", plan["vf"]] if plan["vf"] else []),
                *encoder,
                "-pix_fmt", "yuv420p",
                *audio_args,
                "-movflags", "+faststart",
                "-f", "mp4",
                str(tmp_target),
            ]
            status = _run_cmd(cmd)
            if status == "ok":
                if nvenc_flag:
                    nvenc_failed_all = False
                    with _DEINT_NVENC_LOCK:
                        _DEINT_NVENC_AVAILABLE = True
                ok = True
                break
            if status in ("cancelled", "timeout"):
                nvenc_failed_all = False
                if status == "timeout":
                    log.warning("repair_video_file timed out (%ss): %s", limit, source.name)
                break
        if not ok and try_nvenc and nvenc_failed_all:
            with _DEINT_NVENC_LOCK:
                _DEINT_NVENC_AVAILABLE = False
        if ok:
            os.replace(tmp_target, target)
            return True
        if last_stderr:
            log.warning("repair_video_file failed (%s, tag=%s): %s", source.name, plan["cache_tag"], last_stderr[:400])
        return False
    except OSError as exc:
        log.warning("repair_video_file os error (%s): %s", source.name, exc)
        return False
    finally:
        try:
            tmp_target.unlink(missing_ok=True)
        except OSError:
            pass
