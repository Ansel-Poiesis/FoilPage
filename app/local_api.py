# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Authenticated loopback API used by the MV3 browser extension."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import math
import os
import re
import select
import secrets
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from app.controller import AppController
from app.agent_control import AgentControl, AgentControlError
from app.client_config import ClientConfigStore
from app.download_coordinator import DownloadCoordinator, douyin_recovery_video, matching_submission_receipt
from engine import service_http
from engine.download_store import DownloadNotFoundError, DownloadStateError, download_variant
from engine.downloader import DownloadAdapterError
from engine.library_location import (
    LibraryLocationError,
    has_link_or_reparse_ancestor,
    is_link_or_reparse,
    is_unc_or_device_path,
    is_windows_reserved_name,
    validate_storage_path,
)
from engine.media_store import AUDIO_EXTS, VIDEO_EXTS, MediaTypeError
from engine.account_access import AccountLoginRequired
from engine.agent_protocol import AGENT_MAX_BODY_BYTES, AGENT_PROTOCOL_VERSION, derive_agent_token
from engine.contracts import DOWNLOAD_QUALITIES

API_VERSION = "1"
log = logging.getLogger("shengjian.desktop")

_PROBE_INTERVAL = 15.0
_PROBE_RETRY = 2.0
_PROBE_TIMEOUT = 2.0
_PROBE_FAILURES = 3
_RECOVERY_COOLDOWN = 60.0

# 抖音分享短链（先生 2026-11-19「粘贴链接必败」）：短链没有页面捕获，
# 原样提交只会落详情解析墙。桌面先跟随重定向拿规范详情页 URL，扩展才有
# 机会按 videoId 复用/打开标签页取得签名候选。
_DOUYIN_SHARE_HOSTS = ("v.douyin.com", "www.iesdouyin.com", "iesdouyin.com")
_DOUYIN_SHARE_TIMEOUT_SECONDS = 8.0
_MAX_CONCURRENT_CONNECTIONS = 64
_MAX_EXTENSION_WS_CLIENTS = 16


def _allowed_douyin_redirect_url(candidate: str, *, resolve_dns: bool = False) -> bool:
    """Allow only HTTP(S) redirects targeting official Douyin domains with public IPs."""
    try:
        clean, _ = service_http.validate_public_http_url(
            candidate, allow_http=True, resolve_dns=resolve_dns,
        )
        parsed = urlsplit(clean)
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return (
        host in _DOUYIN_SHARE_HOSTS
        or host == "douyin.com"
        or host.endswith(".douyin.com")
    )


def _resolve_share_redirect(url: str) -> str:
    """Follow bounded short-link redirects with per-hop Douyin host + public IP allowlisting."""
    import urllib.request

    if not _allowed_douyin_redirect_url(url, resolve_dns=False):
        raise ValueError("share redirect target denied")
    request = urllib.request.Request(url, method="GET", headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
    })
    with service_http.open_response(
        request,
        timeout=_DOUYIN_SHARE_TIMEOUT_SECONDS,
        require_public_url=True,
        allow_http=True,
        max_redirects=5,
        redirect_validator=lambda target: _allowed_douyin_redirect_url(target, resolve_dns=False),
    ) as response:
        final = str(response.geturl())
        if not _allowed_douyin_redirect_url(final, resolve_dns=False):
            raise ValueError("share redirect target denied")
        return final


def canonicalize_douyin_share_url(url: str) -> str:
    """Return the canonical /video/ or /note/ URL for douyin share links.

    Non-share URLs pass through unchanged. Unresolvable share links raise a
    readable error: submitting the raw short link is a guaranteed resolver
    failure, so failing fast with guidance beats a wall error later.
    """
    try:
        parsed = urlsplit(str(url or ""))
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return str(url or "")
    if host not in _DOUYIN_SHARE_HOSTS:
        return str(url or "")
    if (
        parsed.scheme.lower() not in ("http", "https")
        or parsed.username
        or parsed.password
        or port not in (None, 80, 443)
    ):
        raise DownloadAdapterError(
            "douyin_share_unresolvable",
            "分享短链协议或端口不受支持：请使用官方 HTTPS 分享链接",
        )
    try:
        final = _resolve_share_redirect(str(url))
    except (OSError, ValueError, service_http.ServiceHttpError) as exc:
        raise DownloadAdapterError(
            "douyin_share_unresolvable",
            "分享短链无法解析：请打开该视频页面后用页面上的按钮下载",
        ) from exc
    match = re.search(r"/(?:video|note)/(\d{10,24})", final)
    if not match:
        raise DownloadAdapterError(
            "douyin_share_unresolvable",
            "分享短链未指向视频详情页：请打开该视频页面后用页面上的按钮下载",
        )
    kind = "note" if "/note/" in final else "video"
    return f"https://www.douyin.com/{kind}/{match.group(1)}"

_EXTENSION_MANIFEST_CACHE: dict[str, str] = {"version": "", "at": 0.0}


def _bundled_extension_latest() -> str:
    """安装目录扩展 manifest 版本（缓存 30s）：扩展据此自检并自动重载。"""
    now = time.time()
    if now - _EXTENSION_MANIFEST_CACHE["at"] < 30:
        return _EXTENSION_MANIFEST_CACHE["version"]
    import sys
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[1]
    version = ""
    try:
        manifest = json.loads((base / "browser-extension" / "manifest.json").read_text(encoding="utf-8"))
        version = str(manifest.get("version") or "")
    except (OSError, ValueError):
        version = ""
    _EXTENSION_MANIFEST_CACHE["version"] = version
    _EXTENSION_MANIFEST_CACHE["at"] = now
    return version


_EXTENSION_REVISION_CACHE: dict[str, object] = {"root": None, "revision": "", "signature": None, "at": 0.0}


def _extension_dir() -> Path:
    import sys
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "browser-extension"
    return Path(__file__).resolve().parents[1] / "browser-extension"


def _scan_extension_signature(root: Path) -> tuple[tuple[str, int, int], ...] | None:
    """Walk the extension tree with os.scandir (reusing Win32 FindNextFile stat)."""
    entries: list[tuple[str, int, int]] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    try:
        while stack:
            current, prefix = stack.pop()
            with os.scandir(current) as it:
                for item in it:
                    rel = f"{prefix}/{item.name}" if prefix else item.name
                    if item.is_dir(follow_symlinks=False):
                        stack.append((Path(item.path), rel))
                    elif item.is_file(follow_symlinks=False):
                        st = item.stat(follow_symlinks=False)
                        entries.append((rel, st.st_mtime_ns, st.st_size))
    except OSError:
        return None
    if not entries:
        return None
    entries.sort()
    return tuple(entries)


def _bundled_extension_revision() -> str:
    """安装目录扩展内容指纹（os.scandir 零额外 stat 签名缓存）：同版本号热修
    （先生 2026-11-18）不升版本号也能立即驱动扩展自重载；目录签名未变时永久
    复用上次内容摘要，零磁盘读取、零双层 SHA-256；目录不可读时返回空串。"""
    now = time.time()
    root = _extension_dir()
    signature = _scan_extension_signature(root)
    if (
        _EXTENSION_REVISION_CACHE.get("root") == root
        and signature is not None
        and _EXTENSION_REVISION_CACHE["signature"] == signature
    ):
        _EXTENSION_REVISION_CACHE["at"] = now
        return str(_EXTENSION_REVISION_CACHE["revision"])
    revision = ""
    if signature is not None:
        digest = hashlib.sha256()
        for relative, _, _ in signature:
            digest.update(relative.encode("utf-8"))
            try:
                digest.update(hashlib.sha256((root / relative).read_bytes()).digest())
            except OSError:
                digest.update(b"unreadable")
        revision = digest.hexdigest()[:16]
    _EXTENSION_REVISION_CACHE["root"] = root
    _EXTENSION_REVISION_CACHE["signature"] = signature
    _EXTENSION_REVISION_CACHE["revision"] = revision
    _EXTENSION_REVISION_CACHE["at"] = now
    return revision
# A validated one-shot Douyin session can contain up to 64 cookies of 4 KiB
# each. Keep the loopback request bounded while allowing that declared limit.
MAX_BODY_BYTES = 384 * 1024
EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")
PAIRING_WINDOW_SECONDS = 300
_CAPTURE_DIAGNOSTIC_REASONS = {
    "video_id_unrecognized",
    "main_world_missing",
    "extension_stale",
    "captured_video_mismatch",
    "detail_response_invalid_json",
    "detail_payload_unrecognized",
    "detail_media_url_rejected",
    "detail_response_without_media",
    "detail_response_unavailable",
    "detail_request_not_seen",
    "player_url_not_ready",
    # 按钮隐藏/移除留痕（先生 2026-10-19 起；2026-11-19 才被白名单放行
    # ——此前这类上报全部被 400 静默丢弃，日志里零条即此因）。
    "live_or_ad",
    "no_player_target",
    "invisible_container",
    "controls_overlap",
}
_CAPTURE_URL_SOURCES = {"", "player", "captured_media", "play_endpoint", "controls_sync", "offline_queue"}
_DOWNLOAD_FAILURE_PHASES = {
    "desktop_dispatch", "desktop_authorization", "extension_authorization",
    "local_api_submit", "browser_download_start", "browser_download_interrupted",
    "browser_download_import", "resolver_fallback",
}
_DOWNLOAD_FAILURE_CHANNELS = {
    "desktop_bridge", "browser_extension", "chrome.downloads", "local_api",
}


def _sanitize_capture_diagnostic(body: dict[str, Any]) -> dict[str, Any]:
    """Keep only bounded capture-stage facts; never persist user/page URLs or secrets."""
    outcome = body.get("outcome")
    reason = body.get("reason", "")
    url_source = body.get("url_source", "")
    if not isinstance(outcome, str) or outcome not in {
        "url_missing", "url_captured", "controls_hidden", "desktop_offline_queued",
    }:
        raise ValueError("采集诊断结果无效")
    if not isinstance(reason, str) or (reason and reason not in _CAPTURE_DIAGNOSTIC_REASONS):
        raise ValueError("采集诊断原因无效")
    if (outcome == "url_missing" and not reason) or (outcome == "url_captured" and reason):
        raise ValueError("采集诊断阶段不一致")
    if not isinstance(url_source, str) or url_source not in _CAPTURE_URL_SOURCES:
        raise ValueError("采集诊断来源无效")
    if (outcome == "url_missing" and url_source) or (outcome == "url_captured" and not url_source):
        raise ValueError("采集诊断地址来源不一致")
    # controls_hidden 带 reason＋固定来源；offline_queue 反之。此前这两类
    # 上报因 outcome 不被接受而整条丢弃（零留痕的根因）。
    if outcome == "controls_hidden" and (not reason or url_source != "controls_sync"):
        raise ValueError("采集诊断阶段不一致")
    if outcome == "desktop_offline_queued" and (reason or url_source != "offline_queue"):
        raise ValueError("采集诊断阶段不一致")

    def bounded_int(name: str, maximum: int) -> int:
        value = body.get(name, 0)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
            raise ValueError(f"采集诊断字段无效: {name}")
        return value

    def flag(name: str, *, nullable: bool = False) -> bool | None:
        value = body.get(name, False)
        if nullable and value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError(f"采集诊断字段无效: {name}")
        return value

    version = body.get("main_world_version", "")
    if not isinstance(version, str) or len(version) > 24 or (version and not re.fullmatch(r"\d+(?:\.\d+){1,3}", version)):
        raise ValueError("采集诊断扩展版本无效")
    # 签名年龄与刷新结果观测（先生 2026-11-18）：旧扩展缺省不影响。
    newest_age = body.get("newest_candidate_age_ms")
    if newest_age is not None and (isinstance(newest_age, bool) or not isinstance(newest_age, int)
                                   or not 0 <= newest_age <= 24 * 60 * 60 * 1000):
        raise ValueError("采集诊断候选年龄无效")
    raw_ages = body.get("candidate_ages_ms", [])
    if not isinstance(raw_ages, list) or len(raw_ages) > 8 or any(
        isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 24 * 60 * 60 * 1000
        for value in raw_ages
    ):
        raise ValueError("采集诊断候选年龄列表无效")
    refresh_outcome = body.get("capture_refresh", "")
    if not isinstance(refresh_outcome, str) or len(refresh_outcome) > 40:
        raise ValueError("采集诊断刷新结果无效")
    return {
        "outcome": outcome,
        "reason": reason,
        "elapsed_ms": bounded_int("elapsed_ms", 30000),
        "main_world_present": flag("main_world_present"),
        "main_world_stale": flag("main_world_stale"),
        "main_world_version": version,
        "detail_requests": bounded_int("detail_requests", 1000000),
        "detail_responses": bounded_int("detail_responses", 1000000),
        "detail_json_responses": bounded_int("detail_json_responses", 1000000),
        "detail_json_failures": bounded_int("detail_json_failures", 1000000),
        "media_items": bounded_int("media_items", 1000000),
        "response_aweme_nodes": bounded_int("response_aweme_nodes", 1000000),
        "response_video_nodes": bounded_int("response_video_nodes", 1000000),
        "response_play_addr_nodes": bounded_int("response_play_addr_nodes", 1000000),
        "response_url_candidates": bounded_int("response_url_candidates", 1000000),
        "response_https_candidates": bounded_int("response_https_candidates", 1000000),
        "response_allowed_urls": bounded_int("response_allowed_urls", 1000000),
        # 封面取证（2026-11-01）：扩展 1.3.7 起上送；旧扩展缺省 0 不影响。
        "response_cover_nodes": bounded_int("response_cover_nodes", 1000000),
        "response_cover_accepted": bounded_int("response_cover_accepted", 1000000),
        "captured_targets": bounded_int("captured_targets", 20),
        "target_captured": flag("target_captured"),
        "target_cover_held": flag("target_cover_held"),
        "unbound_capture": flag("unbound_capture"),
        "player_present": flag("player_present"),
        "player_ready_state": bounded_int("player_ready_state", 4),
        "player_paused": flag("player_paused", nullable=True),
        "url_source": url_source,
        "newest_candidate_age_ms": newest_age,
        "candidate_ages_ms": raw_ages,
        "capture_refresh": refresh_outcome,
    }


def _safe_failure_text(value: object, *, limit: int = 500) -> str:
    """Keep actionable error text while stripping URLs and credential-like values."""
    if not isinstance(value, str):
        return ""
    text = " ".join("".join(ch for ch in value if ch >= " " or ch in "\t\n").split())
    text = re.sub(r"https?://[^\s<>\"']+", "[URL 已脱敏]", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?i)(cookie|authorization|token|signature|x-bogus|mstoken|verifyfp)\s*[:=]\s*[^\s,;&]+",
        r"\1=[已脱敏]", text,
    )
    return text[:limit]


def _safe_failure_page_url(value: object) -> str:
    """Retain only a supported source-page URL, dropping tracking/signed queries."""
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("失败记录视频链接无效")
    try:
        parsed = urlsplit(value.strip())
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ValueError("失败记录视频链接无效") from exc
    domains = ("douyin.com", "bilibili.com", "b23.tv", "youtube.com", "youtu.be", "x.com", "twitter.com")
    if (
        parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password
        or port is not None
        or not any(host == domain or host.endswith("." + domain) for domain in domains)
    ):
        raise ValueError("失败记录只接受已支持平台的视频页链接")
    safe_netloc = host
    parsed_query = parse_qs(parsed.query)
    if host.endswith("youtube.com"):
        video_id = parsed_query.get("v", [""])[0]
        query = f"?v={video_id}" if re.fullmatch(r"[A-Za-z0-9_-]{6,}", video_id) else ""
    elif host == "bilibili.com" or host.endswith(".bilibili.com"):
        part = parsed_query.get("p", [""])[0].strip()
        query = f"?p={int(part)}" if part.isdigit() and int(part) > 1 else ""
    else:
        query = ""
    return urlsplit(f"https://{safe_netloc}{parsed.path}{query}").geturl()[:4096]


def _sanitize_download_failure(body: dict[str, Any]) -> dict[str, Any]:
    """Validate a failure report from the paired extension; never accept media URLs or cookies."""
    event_id = body.get("event_id", "")
    if not isinstance(event_id, str) or not re.fullmatch(r"[a-f0-9]{32}", event_id):
        raise ValueError("失败记录编号无效")
    task_id = body.get("task_id", "")
    if task_id and (not isinstance(task_id, str) or not re.fullmatch(r"[a-f0-9]{12}", task_id)):
        raise ValueError("下载任务编号无效")
    url = _safe_failure_page_url(body.get("url", ""))
    title = body.get("title", "")
    if not isinstance(title, str):
        raise ValueError("失败记录标题无效")
    phase = body.get("phase", "")
    if not isinstance(phase, str) or phase not in _DOWNLOAD_FAILURE_PHASES:
        raise ValueError("失败阶段无效")
    channel = body.get("channel", "browser_extension")
    if not isinstance(channel, str) or channel not in _DOWNLOAD_FAILURE_CHANNELS:
        raise ValueError("失败通道无效")
    code = body.get("code", "extension_error")
    if not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", code):
        raise ValueError("失败代码无效")
    message = _safe_failure_text(body.get("message", "")) or "扩展未能完成视频下载。"
    retryable = body.get("retryable", False)
    if not isinstance(retryable, bool):
        raise ValueError("重试标记无效")

    raw = body.get("diagnostic", {})
    if not isinstance(raw, dict):
        raise ValueError("失败诊断必须是对象")
    diagnostic: dict[str, Any] = {"event_id": event_id, "phase": phase, "channel": channel}
    int_fields = {
        "http_status": 599, "response_status": 599, "bytes_received": 2**53 - 1,
        "total_bytes": 2**53 - 1, "elapsed_ms": 300000, "candidate_count": 8,
        "attempt": 100,
    }
    for name, maximum in int_fields.items():
        value = raw.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > maximum:
            raise ValueError(f"失败诊断字段无效: {name}")
        if name in {"http_status", "response_status"} and value and value < 100:
            raise ValueError(f"失败诊断字段无效: {name}")
        diagnostic[name] = value
    for name in ("browser_error", "error_name", "resolver_code", "fallback_code", "extension_version"):
        value = raw.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError(f"失败诊断字段无效: {name}")
        diagnostic[name] = _safe_failure_text(value, limit=80)
    for name in ("browser_detail", "resolver_detail", "fallback_detail"):
        value = raw.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > 1000:
            raise ValueError(f"失败诊断字段无效: {name}")
        diagnostic[name] = _safe_failure_text(value, limit=500)

    return {
        "event_id": event_id,
        "task_id": task_id,
        "url": url,
        "title": title.strip()[:240],
        "phase": phase,
        "channel": channel,
        "code": code.lower(),
        "message": message,
        "retryable": retryable,
        "diagnostic": diagnostic,
    }


def public_download_job(item: dict) -> dict:
    data = dict(item)
    data["download_complete"] = bool(data.pop("downloaded_path", None))
    data.pop("cancel_requested", None)
    data["options"] = {key: value for key, value in (data.get("options") or {}).items() if key not in {"managed_download_root", "download_content_sha256", "desktop_page"}}
    return data


def _preflight_job(controller: AppController, item: dict) -> dict:
    """Report only presence, never paths or document contents."""
    data = public_download_job(item)
    linked = controller.queue.get_job(item["job_id"]) if item.get("job_id") else None
    # A media-library relocation may leave only the linked row's source.
    # Keep audio receipts distinct even if the URL also has a video variant.
    audio = download_variant(item.get("options") or {}) == "audio-only"
    allowed = AUDIO_EXTS if audio else VIDEO_EXTS | {".webm"}
    data["saved_available"] = False
    for value in (item.get("downloaded_path"), (linked or {}).get("source_path")):
        if not value:
            continue
        try:
            path = Path(value)
            if path.suffix.lower() in allowed and path.is_file():
                data["saved_available"] = True
                break
        except (OSError, ValueError):
            continue
    root = controller.settings.get("output_dir")
    data["document_available"] = bool(linked and linked.get("status") == "done" and root and any(
        path.suffix.lower() in {".md", ".txt"} and controller.is_available_job_output(linked, path, root)
        for key in ("final_path", "raw_path") if linked.get(key)
        for path in (Path(linked[key]),)
    ))
    return data


def _websocket_frame(payload: bytes, *, opcode: int = 0x1) -> bytes:
    """Encode a small, unmasked server-to-client WebSocket frame."""
    length = len(payload)
    if length < 126:
        header = bytes((0x80 | opcode, length))
    elif length <= 0xFFFF:
        header = bytes((0x80 | opcode, 126)) + length.to_bytes(2, "big")
    else:
        header = bytes((0x80 | opcode, 127)) + length.to_bytes(8, "big")
    return header + payload


def _read_websocket_client_frame(client: socket.socket) -> bytes | None:
    """Read one bounded, masked browser frame with a read timeout; None means close/bad."""
    previous_timeout = client.gettimeout()
    try:
        client.settimeout(5.0)

        def read_exact(length: int) -> bytes | None:
            chunks = bytearray()
            while len(chunks) < length:
                chunk = client.recv(length - len(chunks))
                if not chunk:
                    return None
                chunks.extend(chunk)
            return bytes(chunks)

        header = read_exact(2)
        if header is None:
            return None
        opcode = header[0] & 0x0F
        masked = bool(header[1] & 0x80)
        length = header[1] & 0x7F
        if length == 126:
            extended = read_exact(2)
            if extended is None:
                return None
            length = int.from_bytes(extended, "big")
        elif length == 127:
            extended = read_exact(8)
            if extended is None:
                return None
            length = int.from_bytes(extended, "big")
        if opcode == 0x8 or not masked or length > 4096:
            return None
        mask = read_exact(4)
        payload = read_exact(length)
        if mask is None or payload is None:
            return None
        return bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    except (OSError, TimeoutError):
        return None
    finally:
        try:
            client.settimeout(previous_timeout)
        except OSError:
            pass


class OriginPolicy:
    def __init__(self, origin: str = "", *, pin: Callable[[str], None] | None = None) -> None:
        self._origin = origin.strip()
        self._pin = pin or (lambda _origin: None)
        self.write_lock = threading.RLock()

    @property
    def origin(self) -> str:
        # Writers serialize and publish the immutable origin only after a
        # successful save. Health checks must not wait on media or disk I/O.
        return self._origin

    def allows_preflight(self, origin: str) -> bool:
        if not EXTENSION_ORIGIN.fullmatch(origin or ""):
            return False
        pinned = self.origin
        return not pinned or secrets.compare_digest(origin, pinned)

    def authorize(self, origin: str) -> bool:
        if not origin:
            return True
        if not EXTENSION_ORIGIN.fullmatch(origin):
            return False
        with self.write_lock:
            if self._origin:
                return secrets.compare_digest(origin, self._origin)
            self._pin(origin)
            self._origin = origin
            return True

    def replace(self, origin: str) -> None:
        if not EXTENSION_ORIGIN.fullmatch(origin):
            raise ValueError("扩展来源无效")
        with self.write_lock:
            self._pin(origin)
            self._origin = origin


class _LoopbackHttpServer(ThreadingHTTPServer):
    # The default backlog of five drops short concurrent extension/API bursts
    # on Windows before the authenticated handler gets to answer them.
    request_queue_size = 64
    # On Windows, SO_REUSEADDR lets two unrelated processes silently bind the
    # same 127.0.0.1:18765 port while traffic keeps routing to the first socket.
    # Enforce exclusive binding so port conflicts fail loudly and auto-recover.
    allow_reuse_address = False

    def __init__(self, *args, **kwargs):
        self.retired = threading.Event()
        self.probe_status = "checking"
        self._connection_slots = threading.BoundedSemaphore(_MAX_CONCURRENT_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address) -> None:
        if not self._connection_slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()

    def serve_forever(self, poll_interval: float = 1.0) -> None:
        # BaseServer.shutdown() waits for the accept loop. An unresponsive
        # loop must never block desktop exit or its own replacement.
        self.timeout = poll_interval
        while not self.retired.is_set():
            try:
                self.handle_request()
            except (OSError, ValueError):
                if not self.retired.is_set():
                    raise

    def shutdown(self) -> None:
        self.retired.set()

    def successor(self, handler):
        # Keep the exclusive listening socket and existing WebSocket sessions.
        # No bind gap, even on Windows with SO_EXCLUSIVEADDRUSE.
        replacement = type(self)(self.server_address, handler, bind_and_activate=False)
        replacement.socket.close()
        replacement.socket = self.socket.dup()
        replacement.server_name = self.server_name
        replacement.server_port = self.server_port
        return replacement

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class LocalApiServer:
    def _require_work_account(self) -> dict:
        # 2026-11-29：游客模式开放本地下载与浏览器扩展提交，不再强制要求云端账号登录。
        return {"required": False, "allowed": True, "guest": True}

    def __init__(
        self,
        controller: AppController,
        coordinator: DownloadCoordinator | None = None,
        *,
        host: str = "127.0.0.1",
        port: int | None = None,
        setup_callback: Callable[[], dict[str, Any]] | None = None,
        show_callback: Callable[..., None] | None = None,
        quit_callback: Callable[[], None] | None = None,
        desktop_login_callback: Callable[[str], dict] | None = None,
        agent_operations=None,
        app_version: str = "",
        watchdog_allowed: Callable[[], bool] | None = None,
        on_video_imported: Callable[[str], None] | None = None,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("本地 API 只能监听 127.0.0.1")
        self.controller = controller
        self.coordinator = coordinator or DownloadCoordinator(controller, on_video_imported=on_video_imported)
        self.host = host
        self.port = int(port if port is not None else controller.settings["local_api_port"])
        self.setup_callback = setup_callback or self._default_setup
        self.show_callback = show_callback
        self.quit_callback = quit_callback
        self.desktop_login_callback = desktop_login_callback
        self.token = controller.settings["local_api_token"]
        self.agent_token = derive_agent_token(self.token)
        self.agent_control = AgentControl(controller, self.coordinator, operations=agent_operations)
        self.origin_policy = OriginPolicy(
            controller.settings.get("extension_origin", ""), pin=self._pin_origin,
        )
        self.client_config = ClientConfigStore(
            controller.settings_store.base_dir,
            server_url=lambda: str(controller.settings.get("subscription_server_url") or ""),
            app_version=app_version,
        )
        # TASK-8.17：热切换配置注入协调器——covers_enabled 云开关在下载侧
        # 复核（提交侧的剥离在 /v1/downloads 处理器内）。
        self.coordinator.client_config = self.client_config
        self._lifecycle_lock = threading.Lock()
        self._start_requested = False
        self._server: _LoopbackHttpServer | None = None
        self._thread: threading.Thread | None = None
        self._watchdog_allowed = watchdog_allowed
        self._probe_in_progress = threading.Lock()
        self._retiring_listener: threading.Thread | None = None
        self._next_recovery = 0.0
        self._pairing_lock = threading.Lock()
        self._pairing_until = 0.0
        self._pairing_duration = 0
        self._pairing_version = 0
        self._extension_lock = threading.Lock()
        self._extension_clients: dict[socket.socket, threading.Lock] = {}
        self._max_extension_clients = _MAX_EXTENSION_WS_CLIENTS
        self._auth_fail_lock = threading.Lock()
        self._auth_failures: dict[str, list[float]] = {}
        self._auth_rate_limit = 30
        self._extension_auth_rate_limit = 60
        self._auth_rate_window = 60.0
        self._desktop_request_lock = threading.Lock()
        self._desktop_download_requests: dict[str, dict[str, Any]] = {}
        self.coordinator.dispatch_desktop_link = self._dispatch_desktop_link

    @property
    def address(self) -> tuple[str, int]:
        server = self._server
        if server:
            return server.server_address[:2]
        return self.host, self.port

    @property
    def running(self) -> bool:
        thread = self._thread
        return self._server is not None and thread is not None and thread.is_alive()

    @property
    def healthy(self) -> bool:
        """Include the queue consumer without disconnecting healthy HTTP/WS clients."""
        return self.running and self.watchdog_status in ("checking", "online")

    @property
    def watchdog_status(self) -> str:
        server = self._server
        if server is None or not self.running:
            return "recovering" if self._start_requested else "stopped"
        if getattr(self.coordinator, "worker_exited_unexpectedly", False):
            return "recovering"
        return server.probe_status if self._watchdog_allowed else "online"

    @staticmethod
    def _probe_listener(server: _LoopbackHttpServer) -> bool:
        # Use the extension's real endpoint, directly over loopback, without
        # credentials, redirects, proxy settings or access to the task queue.
        conn = http.client.HTTPConnection(*server.server_address[:2], timeout=_PROBE_TIMEOUT)
        try:
            conn.request("GET", "/health", headers={"X-FoilPage-Probe": "1"})
            with conn.getresponse() as response:
                if response.status != 200:
                    return False
                body = json.loads(response.read(128 * 1024))
                return (isinstance(body, dict) and body.get("ok") is True
                        and body.get("service") == "VideoToArticle" and body.get("api_version") == API_VERSION)
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            return False
        finally:
            conn.close()

    def _watch_listener(self, server: _LoopbackHttpServer) -> None:
        # Independent of the UI/SQLite polling loop. Network I/O is never
        # performed under a lifecycle lock. A late result belongs only to
        # the listener it was launched against.
        failures = 0
        delay = 0.0
        while not server.retired.wait(delay):
            delay = _PROBE_INTERVAL
            if not self._watchdog_allowed() or not self.running:
                failures = 0
                continue
            if self._probe_listener(server):
                if failures or server.probe_status == "recovering":
                    log.info("本地连接服务已恢复响应")
                failures = 0
                server.probe_status = "online"
                continue
            failures += 1
            server.probe_status = "unresponsive"
            if failures < _PROBE_FAILURES:
                delay = _PROBE_RETRY
                continue
            with self._lifecycle_lock:
                if self._server is not server or server.retired.is_set() or not self._start_requested:
                    return
                if not self._watchdog_allowed() or not self.running:
                    failures = 0
                    continue
                # Never accumulate stuck accept loops or repeatedly restart
                # on a process-wide fault that a new listener cannot resolve.
                if time.monotonic() < self._next_recovery or (
                        self._retiring_listener is not None and self._retiring_listener.is_alive()):
                    continue
                self._next_recovery = time.monotonic() + _RECOVERY_COOLDOWN
                try:
                    replacement = server.successor(self._handler_type())
                    replacement.probe_status = "recovering"
                    self._install_listener_locked(replacement)
                except (OSError, RuntimeError):
                    log.exception("本地连接服务更换监听线程失败，稍后重试")
                    continue
                log.warning("本地连接服务连续 %d 次无响应，已更换监听线程", failures)
                return

    def _install_listener_locked(self, server: _LoopbackHttpServer) -> None:
        previous, listener = self._server, self._thread
        thread = threading.Thread(target=server.serve_forever, name="local-browser-api", daemon=True)
        self._server, self._thread = server, thread
        try:
            thread.start()
            if self._watchdog_allowed is not None:
                threading.Thread(target=self._watch_listener, args=(server,),
                                 name="local-api-watchdog", daemon=True).start()
        except Exception:
            self._server, self._thread = previous, listener
            server.shutdown()
            server.server_close()
            raise
        if previous is not None:
            previous.shutdown()
            previous.server_close()
            self._retiring_listener = listener

    @property
    def pairing_active(self) -> bool:
        # The guard calls this with its own lock held. A pairing transaction
        # may be waiting for a media import whose enqueue callback needs that
        # same guard, so consider an in-progress transaction busy immediately.
        if not self._pairing_lock.acquire(blocking=False):
            return True
        try:
            return time.monotonic() < self._pairing_until
        finally:
            self._pairing_lock.release()

    @property
    def pairing_remaining_seconds(self) -> int:
        remaining = self._pairing_until - time.monotonic()
        if remaining <= 0:
            return 0
        cap = self._pairing_duration or PAIRING_WINDOW_SECONDS
        return min(cap, max(0, int(math.ceil(remaining))))

    @property
    def pairing_version(self) -> int:
        return int(self._pairing_version)

    @property
    def connected_extension_count(self) -> int:
        with self._extension_lock:
            return len(self._extension_clients)

    def begin_pairing(self, seconds: int = PAIRING_WINDOW_SECONDS) -> int:
        duration = max(1, min(int(seconds), PAIRING_WINDOW_SECONDS))
        with self._pairing_lock, self._extension_lock:
            if not self._start_requested:
                return 0
            self._pairing_duration = duration
            self._pairing_until = time.monotonic() + duration
        return duration

    def _claim_pairing(self, origin: str) -> bool:
        if not EXTENSION_ORIGIN.fullmatch(origin or ""):
            return False
        with self._pairing_lock:
            if time.monotonic() >= self._pairing_until:
                return False
            stale_clients = []
            # Match authorize()'s writer -> media order. Never hold the
            # client registry lock while waiting for an import: stop() needs
            # that lock to cancel the window and disconnect clients.
            with self.origin_policy.write_lock, self.controller.media_action_lock, self._extension_lock:
                if time.monotonic() >= self._pairing_until:
                    return False
                changed = self.origin_policy.origin != origin
                self.origin_policy.replace(origin)
                if changed:
                    stale_clients = list(self._extension_clients)
                    self._extension_clients.clear()
                self._pairing_until = 0.0
                self._pairing_version += 1
            self._close_extension_clients(stale_clients)
        return True

    def start(self, *, recover: bool = False) -> None:
        with self._lifecycle_lock:
            # A deliberate stop (including backup import) cancels automatic
            # recovery. A failed bind keeps the request so we can try again.
            if recover and not self._start_requested:
                return
            if self.running:
                if recover and self.coordinator.worker_exited_unexpectedly:
                    self.coordinator.start()
                return
            self._start_requested = True
            self._start_locked()

    def _start_locked(self) -> None:
        if self._server is not None:
            # serve_forever exited without releasing the listening socket.
            # Leave the downloader and any ongoing transfers intact.
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            self._thread = None
        handler = self._handler_type()
        # Bind before starting background work: a second instance/occupied port
        # must not leave an unowned downloader running after startup fails.
        server = _LoopbackHttpServer((self.host, self.port), handler)
        server.daemon_threads = True
        try:
            self.coordinator.start()
            self._install_listener_locked(server)
        except Exception:
            self._server = None
            self._thread = None
            server.server_close()
            self.coordinator.stop()
            raise
        self.client_config.start()

    def stop(self, timeout: float = 3.0) -> None:
        with self._lifecycle_lock:
            self._start_requested = False
            self._stop_locked(timeout)

    def _stop_locked(self, timeout: float) -> None:
        server = self._server
        self._server = None
        self.client_config.stop()
        with self._desktop_request_lock:
            pending = list(self._desktop_download_requests.values())
            self._desktop_download_requests.clear()
        for request in pending:
            request["result"] = {"ok": False, "code": "service_stopped", "error": "FoilPage 本地服务已停止"}
            request["event"].set()
        with self._extension_lock:
            # A deliberate stop (e.g. backup restore) revokes unused pairing
            # permission. Listener-only recovery never enters this path.
            self._pairing_until = 0.0
            clients = list(self._extension_clients)
            self._extension_clients.clear()
        self._close_extension_clients(clients)
        if server:
            if self._thread and self._thread.is_alive():
                server.shutdown()
            else:
                server.retired.set()
            server.server_close()
        if self._thread:
            self._thread.join(timeout=timeout)
            self._thread = None
        self.coordinator.stop(timeout=timeout)

    @staticmethod
    def _close_extension_clients(clients: list[socket.socket]) -> None:
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass

    def queue_douyin_link_from_desktop(
        self, url: str, *, title: str = "", transcribe: bool = True, quality: str = "",
    ) -> dict[str, Any]:
        """Acknowledge only after the desktop owns a durable, cancellable task."""
        self._require_work_account()
        options = {"transcribe_after_download": bool(transcribe), "browser_fallback": True,
                   "client_request_id": secrets.token_hex(16)}
        if quality:
            options["quality"] = quality
        return self.coordinator.submit(url, title=title, options=options, desktop_pending=True)

    def _desktop_pending(self, task_id: str, attempt: int | None = None) -> bool:
        item = self.controller.downloads.get(task_id)
        return bool(item and item["status"] == "awaiting_browser" and not item.get("cancel_requested")
                    and (item.get("error") or {}).get("code") == "desktop_pending"
                    and (attempt is None or item["error"]["diagnostic"]["dispatch_attempts"] == attempt))

    def _fail_desktop_link(self, task_id: str, code: str, message: str, attempt: int | None = None) -> dict | None:
        with self.controller.media_action_lock:
            if not self._desktop_pending(task_id, attempt):
                return self.controller.downloads.get(task_id)
            return self.controller.downloads.transition(
                task_id, "failed", expected_status="awaiting_browser",
                error={"code": code, "message": message, "retryable": False,
                       "diagnostic": {"phase": "desktop_authorization"}},
            )

    def _dispatch_desktop_link(self) -> None:
        """Runs on the existing local worker, never blocks for a browser response."""
        if (not self.running or not self.controller.settings.get("local_api_enabled", True)
                or (self._watchdog_allowed and not self._watchdog_allowed())):
            return
        with self._extension_lock:
            if not self._extension_clients:
                return
        store = self.controller.downloads
        with self._desktop_request_lock:
            for key, request in tuple(self._desktop_download_requests.items()):
                if not request.get("task_id"):
                    continue
                if request["status"] != "done" and self._desktop_pending(request["task_id"]):
                    # The extension's own page lookup is bounded. A lost reply
                    # cannot resurrect a cancelled request or block the next one.
                    if time.monotonic() - request["created_at"] < 75:
                        return
                self._desktop_download_requests.pop(key, None)
        item = store.next_desktop_link()
        if not item:
            return
        task_id = item["id"]
        if item["error"]["diagnostic"]["dispatch_attempts"] >= 3:
            self._fail_desktop_link(task_id, "browser_extension_timeout", "未收到浏览器授权，请检查扩展连接后恢复原任务。")
            return
        try:
            page = canonicalize_douyin_share_url(item["url"])
        except DownloadAdapterError as exc:
            self._fail_desktop_link(task_id, exc.code, str(exc))
            return
        if (not self.running or not self.controller.settings.get("local_api_enabled", True)
                or (self._watchdog_allowed and not self._watchdog_allowed())):
            return
        with self._extension_lock:
            if not self._extension_clients:
                return
        try:
            with self.controller.media_action_lock:
                item = store.dispatch_desktop_link(task_id, page)
        except (DownloadStateError, DownloadNotFoundError):
            return
        # The durable request id never changes. A separate, short-lived claim
        # id fences late responses from earlier connections.
        request_id = secrets.token_hex(16)
        pending = {
            "id": request_id, "task_id": task_id, "url": page, "title": item["title"],
            "attempt": item["error"]["diagnostic"]["dispatch_attempts"],
            "transcribe": item["options"]["transcribe_after_download"],
            "quality": item["options"]["quality"], "event": threading.Event(),
            "status": "waiting", "created_at": time.monotonic(),
        }
        with self._desktop_request_lock:
            if not self.running:
                return
            self._desktop_download_requests[request_id] = pending
        if not self._notify_extension_clients({
            "type": "desktop-douyin-download", "request_id": request_id,
            "url": page, "title": item["title"], "transcribe": pending["transcribe"],
        }, first_only=True):
            with self._desktop_request_lock:
                self._desktop_download_requests.pop(request_id, None)

    def submit_douyin_link_from_desktop(
        self, url: str, *, title: str = "", transcribe: bool = True,
        quality: str = "",
        timeout: float = 45.0,
    ) -> dict[str, Any]:
        """Ask the paired extension for a one-click, in-memory Douyin session."""
        try:
            self._require_work_account()
        except AccountLoginRequired as exc:
            raise DownloadAdapterError(exc.code, str(exc)) from None
        if not self.running:
            raise DownloadAdapterError("service_unavailable", "FoilPage 本地服务未运行")
        url = canonicalize_douyin_share_url(str(url)[:4096])
        request_id = secrets.token_hex(16)
        pending = {
            "id": request_id,
            "url": str(url)[:4096],
            "title": str(title or "").strip()[:240],
            "transcribe": bool(transcribe),
            "quality": str(quality or "").strip(),
            "event": threading.Event(),
            "result": None,
            "status": "waiting",
            "created_at": time.monotonic(),
        }
        with self._desktop_request_lock:
            # Stale requests should not survive a caller that was interrupted.
            cutoff = time.monotonic() - 90
            for old_id, old in tuple(self._desktop_download_requests.items()):
                if old["created_at"] < cutoff:
                    self._desktop_download_requests.pop(old_id, None)
            self._desktop_download_requests[request_id] = pending

        sent = self._notify_extension_clients({
            "type": "desktop-douyin-download",
            "request_id": request_id,
            "url": pending["url"],
            "title": pending["title"],
            "transcribe": pending["transcribe"],
        })
        deadline = pending["created_at"] + max(1.0, min(float(timeout), 90.0))
        if not sent and self.origin_policy.origin:
            # A paired extension may still be reconnecting after sleep. Its
            # registration already replays waiting requests using the same ID.
            pending["event"].wait(min(8.0, max(0.0, deadline - time.monotonic())))
        with self._desktop_request_lock:
            unavailable = not sent and pending["status"] == "waiting" and not pending["event"].is_set()
            if unavailable:
                self._desktop_download_requests.pop(request_id, None)
        if unavailable:
            failure = self._persist_desktop_download_failure(
                request_id, pending, "browser_extension_unavailable",
                "未发现已连接的 FoilPage 浏览器扩展。请打开已配对的 Chrome/Edge 后重试。",
                phase="desktop_dispatch",
            )
            error = DownloadAdapterError(
                "browser_extension_unavailable",
                "未发现已连接的 FoilPage 浏览器扩展。请打开已配对的 Chrome/Edge 后重试。",
            )
            if failure:
                error.download_id = failure.get("id", "")
            raise error
        if not pending["event"].wait(max(0.0, deadline - time.monotonic())):
            with self._desktop_request_lock:
                self._desktop_download_requests.pop(request_id, None)
            failure = self._persist_desktop_download_failure(
                request_id, pending, "browser_extension_timeout",
                "等待浏览器扩展授权超时；请确认扩展已连接并且已登录抖音。",
                phase="desktop_authorization",
            )
            error = DownloadAdapterError(
                "browser_extension_timeout",
                "等待浏览器授权超时。请确认已配对扩展可用、浏览器已登录抖音后重试。",
            )
            if failure:
                error.download_id = failure.get("id", "")
            raise error
        with self._desktop_request_lock:
            self._desktop_download_requests.pop(request_id, None)
        result = pending.get("result") or {}
        if not result.get("ok"):
            error = DownloadAdapterError(
                str(result.get("code") or "browser_extension_failed"),
                str(result.get("error") or "浏览器未能授权抖音下载"),
            )
            error.download_id = str((result.get("job") or {}).get("id") or "")
            raise error
        return result["job"]

    def _persist_desktop_download_failure(
        self,
        event_id: str,
        pending: dict[str, Any],
        code: str,
        message: str,
        *,
        phase: str,
        diagnostic: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Keep desktop-paste failures in task history, even before a job exists."""
        recorder = getattr(self.coordinator, "record_extension_failure", None)
        if not callable(recorder):
            return None
        try:
            return recorder(
                url=_safe_failure_page_url(pending.get("url", "")), title=pending.get("title", ""),
                event_id=event_id, phase=phase, channel="desktop_bridge",
                code=code, message=_safe_failure_text(message) or "桌面链接下载未能启动。",
                diagnostic=diagnostic or {}, retryable=False,
            )
        except Exception:
            import logging
            logging.getLogger("shengjian.desktop").exception(
                "desktop Douyin failure could not be persisted",
            )
            return None

    def request_douyin_recovery(self, download_id: str) -> dict:
        job = self.coordinator.request_douyin_recovery(download_id)
        self._notify_extension_clients({"type": "douyin-recovery", "task_id": job["id"]})
        return job

    def open_douyin_recovery_page(self, download_id: str) -> bool:
        return bool(self._notify_extension_clients(
            {"type": "open-douyin-recovery", "task_id": download_id}, first_only=True,
        ))

    def _notify_extension_clients(self, message: dict[str, Any], *, first_only: bool = False) -> int:
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        frame = _websocket_frame(payload)
        with self._extension_lock:
            clients = tuple(self._extension_clients.items())
        sent = 0
        for client, write_lock in clients:
            try:
                with write_lock:
                    client.sendall(frame)
                sent += 1
                if first_only:
                    break
            except OSError:
                self._remove_extension_client(client)
        return sent

    def _register_extension_client(self, client: socket.socket, origin: str) -> threading.Lock | None:
        write_lock = threading.Lock()
        with self._extension_lock:
            if origin != self.origin_policy.origin:
                return None
            if len(self._extension_clients) >= self._max_extension_clients:
                return None
            self._extension_clients[client] = write_lock
        with self._desktop_request_lock:
            pending = [item.copy() for item in self._desktop_download_requests.values()
                       if item["status"] == "waiting" and not item.get("task_id")]
        if self.controller.downloads.next_desktop_link():
            self.coordinator.wake()
        messages = [
            {
                "type": "desktop-douyin-download",
                "request_id": item["id"],
                "url": item["url"],
                "title": item["title"],
                "transcribe": item["transcribe"],
            } for item in pending
        ]
        # Only explicit, still-live requests are replayed. The paired browser
        # fetches authoritative state before accessing the matching page.
        messages.extend(
            {"type": "douyin-recovery", "task_id": job["id"]}
            for job in self.controller.downloads.list(("awaiting_browser",), limit=None)
            if (job.get("error") or {}).get("code") == "douyin_recovery"
        )
        for message in messages:
            try:
                frame = _websocket_frame(json.dumps(
                    message, ensure_ascii=False, separators=(",", ":"),
                ).encode("utf-8"))
                with write_lock:
                    client.sendall(frame)
            except OSError:
                self._remove_extension_client(client)
                break
        return write_lock

    def _remove_extension_client(self, client: socket.socket) -> None:
        with self._extension_lock:
            self._extension_clients.pop(client, None)
            if not self._extension_clients:
                # Reconnect should create a fresh claim immediately. Keep any
                # response already being processed and the durable task itself.
                with self._desktop_request_lock:
                    for key, request in tuple(self._desktop_download_requests.items()):
                        if request.get("task_id") and request["status"] in {"waiting", "claimed"}:
                            self._desktop_download_requests.pop(key, None)

    def _complete_desktop_download(
        self, request_id: str, body: dict[str, Any], *, failed: bool = False,
    ) -> dict[str, Any]:
        with self._desktop_request_lock:
            pending = self._desktop_download_requests.get(request_id)
            allowed_statuses = {"waiting", "claimed"} if failed else {"claimed"}
            if pending is None or pending["status"] not in allowed_statuses:
                raise DownloadNotFoundError(request_id)
            pending["status"] = "processing"

        if failed:
            code = body.get("code")
            messages = {
                "douyin_session_unavailable": "未取得抖音登录授权；请在已配对浏览器登录抖音后重试。",
                "extension_error": "浏览器扩展未能完成抖音授权，请刷新扩展后重试。",
            }
            safe_code = code if code in messages else "extension_error"
            detail = _safe_failure_text(body.get("detail", ""))
            phase = body.get("phase")
            if not isinstance(phase, str) or phase not in _DOWNLOAD_FAILURE_PHASES:
                phase = "desktop_authorization"
            failure_message = messages[safe_code]
            if detail and detail not in failure_message:
                failure_message = f"{failure_message} 扩展详情：{detail}"
            report = _sanitize_download_failure({
                "event_id": request_id,
                "url": pending["url"],
                "title": pending["title"],
                "phase": phase,
                "channel": "browser_extension",
                "code": safe_code,
                "message": failure_message,
                "retryable": False,
                "diagnostic": {
                    "error_name": str(body.get("error_name") or "")[:80],
                    "browser_detail": detail,
                    "extension_version": str(body.get("extension_version") or "")[:80],
                },
            })
            job = None
            recorder = getattr(self.coordinator, "record_extension_failure", None)
            if pending.get("task_id"):
                job = self._fail_desktop_link(pending["task_id"], safe_code, failure_message, pending["attempt"])
            elif callable(recorder):
                try:
                    job = recorder(**report)
                except Exception:
                    import logging
                    logging.getLogger("shengjian.desktop").exception(
                        "desktop extension failure could not be persisted",
                    )
            result = {
                "ok": False, "code": safe_code, "error": failure_message,
                **({"job": public_download_job(job)} if job else {}),
            }
            with self._desktop_request_lock:
                pending["result"] = result
                pending["status"] = "done"
                pending["event"].set()
            return result

        try:
            user_agent = body.get("user_agent", "")
            if not isinstance(user_agent, str):
                raise ValueError("浏览器信息无效")
            # 先生 2026-11-19：扩展可随回执带回新鲜媒体候选（粘贴链接流程
            # 自动开标签页捕获的签名地址），直下通道优先，解析墙仅兜底。
            media_url = body.get("media_url", "")
            if not isinstance(media_url, str):
                media_url = ""
            media_candidates = body.get("media_candidates")
            if not isinstance(media_candidates, list):
                media_candidates = None
            options = {
                "audio_only": False,
                "browser_fallback": True,
                "transcribe_after_download": pending["transcribe"],
                "language": "zh",
                "referer": pending["url"],
                "user_agent": user_agent[:512],
            }
            if pending.get("quality"):
                options["quality"] = pending["quality"]
            session = body.get("browser_session")
            if session == [] and (media_url or media_candidates):
                # Older extensions sent an empty array for direct media.
                session = None
            job = self.coordinator.submit(
                pending["url"], title=pending["title"], options=options,
                session_cookies=session, mode="local",
                media_url=media_url[:4096], media_candidates=media_candidates,
                **({"desktop_task_id": pending["task_id"], "desktop_attempt": pending["attempt"]}
                   if pending.get("task_id") else {}),
            )
            result = {"ok": True, "job": public_download_job(job)}
        except (DownloadAdapterError, DownloadStateError, ValueError) as exc:
            result = {
                "ok": False,
                "code": getattr(exc, "code", "invalid_request"),
                "error": str(exc)[:500],
            }
        except Exception:
            result = {"ok": False, "code": "internal_error", "error": "抖音下载任务未能创建"}
        finally:
            # Drop the request-body's references as soon as the coordinator has
            # copied validated cookies into its one-task transient session map.
            if isinstance(body.get("browser_session"), list):
                body["browser_session"].clear()
            body.pop("browser_session", None)
        with self._desktop_request_lock:
            pending["result"] = result
            pending["status"] = "done"
            pending["event"].set()
        return result

    def _claim_desktop_download(self, request_id: str) -> bool:
        with self._desktop_request_lock:
            pending = self._desktop_download_requests.get(request_id)
            if pending is None or pending["status"] != "waiting":
                return False
            if pending.get("task_id") and not self._desktop_pending(pending["task_id"]):
                return False
            pending["status"] = "claimed"
            pending["claimed_at"] = time.monotonic()
            return True

    def _pin_origin(self, origin: str) -> None:
        self.controller.save_settings({"extension_origin": origin})

    def _default_setup(self) -> dict[str, Any]:
        self.controller.save_settings({
            "launch_at_startup": True,
            "worker_auto_start": True,
            "worker_auto_restart": True,
        })
        return {
            "launch_at_startup": True,
            "background_mode": True,
            "worker_auto_start": True,
        }

    def _is_auth_rate_limited(self, bucket: str) -> bool:
        now = time.monotonic()
        cutoff = now - self._auth_rate_window
        limit = (
            min(self._auth_rate_limit, self._extension_auth_rate_limit)
            if bucket == "extension" and self._auth_rate_limit < 30
            else (self._extension_auth_rate_limit if bucket == "extension" else self._auth_rate_limit)
        )
        with self._auth_fail_lock:
            entries = [ts for ts in self._auth_failures.get(bucket, ()) if ts >= cutoff]
            self._auth_failures[bucket] = entries
            return len(entries) >= limit

    def _record_auth_failure(self, bucket: str) -> None:
        now = time.monotonic()
        cutoff = now - self._auth_rate_window
        with self._auth_fail_lock:
            entries = [ts for ts in self._auth_failures.get(bucket, ()) if ts >= cutoff]
            entries.append(now)
            self._auth_failures[bucket] = entries

    def _clear_auth_failures(self, bucket: str) -> None:
        with self._auth_fail_lock:
            self._auth_failures.pop(bucket, None)

    def _is_safe_custom_browser_file(self, candidate: Path, origin: str) -> bool:
        """Allow an extension's custom Chrome download root only outside app/system/link paths."""
        pinned = self.origin_policy.origin
        if not origin or not pinned or not EXTENSION_ORIGIN.fullmatch(origin) or not secrets.compare_digest(origin, pinned):
            return False
        if candidate.parent.name not in {"FoilPage", "声笺"}:
            return False
        if candidate.suffix.lower() not in {".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".wav", ".ogg"}:
            return False
        try:
            validate_storage_path(candidate)
        except LibraryLocationError:
            return False
        resolved = candidate.resolve()
        blocked_roots: list[Path] = []
        base_dir = getattr(self.controller.settings_store, "base_dir", None)
        if base_dir is not None:
            try:
                blocked_roots.append(Path(base_dir).expanduser().resolve())
            except OSError:
                pass
        out_dir = str(self.controller.settings.get("output_dir") or "").strip()
        if out_dir:
            try:
                blocked_roots.append(Path(out_dir).expanduser().resolve())
            except OSError:
                pass
        for env_key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            val = os.environ.get(env_key, "").strip()
            if val:
                try:
                    blocked_roots.append(Path(val).expanduser().resolve())
                except OSError:
                    pass
        if any(resolved == root or resolved.is_relative_to(root) for root in blocked_roots):
            return False
        return True

    def _handler_type(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            # "VideoToArticle" 是扩展 api.js 校验的握手协议标识（wire identifier），
            # 与磁盘品牌名无关；改名会拒绝所有未重载的旧扩展页面，保持不变。
            server_version = "VideoToArticleLocal/1"
            timeout = 10.0

            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(10.0)

            def log_message(self, _format: str, *_args) -> None:
                return

            def _valid_loopback_host(self) -> bool:
                hosts = self.headers.get_all("Host") or []
                if len(hosts) != 1:
                    return False
                port = owner.address[1]
                return hosts[0] in (f"127.0.0.1:{port}", f"localhost:{port}")

            def _single_origin(self) -> tuple[bool, str]:
                origins = self.headers.get_all("Origin") or []
                if len(origins) > 1:
                    return False, ""
                return True, origins[0] if origins else ""

            def _preflight_guard(self) -> bool:
                if not self._valid_loopback_host():
                    self._error(403, "host_denied", "仅接受本机地址访问")
                    return False
                ok_origin, _ = self._single_origin()
                if not ok_origin:
                    self._error(403, "origin_denied", "检测到多个 Origin 请求头")
                    return False
                return True

            def _desktop_login_origin(self) -> bool:
                origins = self.headers.get_all('Origin') or []
                allowed = ('https://foilpage.keeppoiesis.com',)
                return (len(origins) == 1 and origins[0] in allowed
                        and self.headers.get_all('Host') == [f'127.0.0.1:{owner.address[1]}']
                        and not urlsplit(self.path).query)

            def do_OPTIONS(self) -> None:
                if not self._preflight_guard():
                    return
                _, origin = self._single_origin()
                path = urlsplit(self.path).path
                if path == '/v1/desktop-login/proof':
                    if not self._desktop_login_origin():
                        self._error(403,'origin_denied','来源未授权')
                        return
                    self.send_response(204)
                    self._cors(origin)
                    self.send_header('Access-Control-Allow-Methods','POST, OPTIONS')
                    self.send_header('Access-Control-Allow-Headers','Content-Type')
                    self.send_header('Access-Control-Allow-Private-Network','true')
                    self.end_headers()
                    return
                if path == "/v1/agent/call":
                    self._error(403, "browser_denied", "Agent 接口仅供本机原生客户端使用")
                    return
                pairing_allowed = (
                    path == "/v1/pair" and EXTENSION_ORIGIN.fullmatch(origin or "")
                )
                if not pairing_allowed and not owner.origin_policy.allows_preflight(origin):
                    self._json(403, {"error": {"code": "origin_denied", "message": "扩展来源未授权"}})
                    return
                self.send_response(204)
                self._cors(origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Max-Age", "600")
                self.end_headers()

            def _health(self) -> None:
                # A blocked dependency must not accumulate a request thread
                # on each check. Ordinary extension traffic never waits here.
                probe = self.headers.get("X-FoilPage-Probe") == "1"
                if probe and not owner._probe_in_progress.acquire(blocking=False):
                    self._json(503, {"ok": False})
                    return
                try:
                    self._json(200, {
                        "ok": True, "service": "VideoToArticle",
                        "api_version": API_VERSION, "auth_required": True,
                        "configured": bool(owner.origin_policy.origin),
                        "extension_latest": _bundled_extension_latest(),
                        "extension_revision": _bundled_extension_revision(),
                        "client_config": owner.client_config.snapshot(),
                        "agent_control": {"protocol_version": AGENT_PROTOCOL_VERSION,
                                          "endpoint": "/v1/agent/call"},
                    })
                finally:
                    if probe:
                        owner._probe_in_progress.release()

            def do_GET(self) -> None:
                if not self._preflight_guard():
                    return
                path = urlsplit(self.path)
                if path.path == "/health":
                    self._health()
                    return
                if path.path == "/v1/extension-events":
                    self._extension_events()
                    return
                if not self._authorized():
                    return
                if path.path == "/v1/downloads":
                    query = parse_qs(path.query)
                    statuses = tuple(filter(None, query.get("status", [""])[0].split(",")))
                    try:
                        limit = int(query.get("limit", ["100"])[0])
                        if not 1 <= limit <= 500:
                            raise ValueError
                        # 扩展提交前预检（先生 2026-10-08）：URL 过滤下推至 SQLite，
                        # 避免历史超过 limit 条时漏判已有任务；测试桩不支持 url 参数时自动回退内存过滤。
                        url_filter = (query.get("url", [""])[0] or "").strip()
                        if url_filter:
                            try:
                                jobs = owner.coordinator.list(
                                    statuses=statuses or None, url=url_filter, limit=limit,
                                )
                            except TypeError:
                                from engine.downloader import normalize_platform_url
                                try:
                                    target_key = normalize_platform_url(url_filter)
                                except Exception:
                                    target_key = url_filter
                                raw_jobs = owner.coordinator.list(statuses=statuses or None, limit=500)
                                jobs = []
                                for item in raw_jobs:
                                    item_url = str(item.get("url") or "")
                                    try:
                                        item_key = normalize_platform_url(item_url)
                                    except Exception:
                                        item_key = item_url
                                    if item_key == target_key or item_url == url_filter:
                                        jobs.append(item)
                                jobs = jobs[:limit]
                        else:
                            jobs = owner.coordinator.list(statuses=statuses or None, limit=limit)
                    except ValueError:
                        self._error(400, "invalid_limit", "limit 必须是 1 到 500 的整数")
                        return
                    except DownloadStateError as exc:
                        self._error(400, "invalid_status", str(exc))
                        return
                    if url_filter:
                        quality = owner.controller.settings.get("download_quality")
                        self._json(200, {
                            "jobs": [_preflight_job(owner.controller, item) for item in jobs],
                            "download_quality": quality if quality in DOWNLOAD_QUALITIES else "best-available",
                        })
                    else:
                        self._json(200, {"jobs": [public_download_job(item) for item in jobs]})
                    return
                match = re.fullmatch(r"/v1/downloads/([a-f0-9]{12})(?:/(result))?", path.path)
                if match:
                    item = owner.coordinator.get(match.group(1))
                    if item is None:
                        self._error(404, "not_found", "下载任务不存在")
                        return
                    data = public_download_job(item)
                    if match.group(2):
                        data = {
                            "id": item["id"], "status": item["status"],
                            "media_id": item.get("media_id"), "job_id": item.get("job_id"),
                        }
                    self._json(200, {"job": data})
                    return
                self._error(404, "not_found", "接口不存在")

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                if path == "/v1/agent/call":
                    self._agent_call()
                    return
                if not self._preflight_guard():
                    return
                if path == '/v1/desktop-login/proof':
                    if not self._desktop_login_origin():
                        self._error(403,'origin_denied','来源未授权')
                        return
                    try:
                        lengths = self.headers.get_all('Content-Length',[])
                        if len(lengths)!=1 or not re.fullmatch(r'[0-9]{1,4}',lengths[0]) or int(lengths[0])>1024:
                            raise ValueError('body size')
                        body = self._agent_body()
                        if set(body) != {'request_id'} or not re.fullmatch(r'desktop-[a-f0-9]{64}',str(body['request_id'])):
                            raise ValueError('request')
                        result = owner.desktop_login_callback(body['request_id']) if owner.desktop_login_callback else {'ok':False}
                        self._json(200 if result.get('ok') else 409,result)
                    except (ValueError,AgentControlError):
                        self._error(400,'invalid_request','本机登录请求无效')
                    return
                if path == "/v1/show":
                    # 唤起窗口允许未配对调用（先生要求插件能唤起应用直达连接页）：
                    # 本机无 Origin 的调用（manage.ps1 等工具）只弹窗不带页面；
                    # 拒绝任意非扩展 HTTP/HTTPS 网页及 cross-site 跨站唤起；
                    # 带页面参数必须来自钉扎的浏览器扩展 Origin。
                    page = ""
                    _, origin = self._single_origin()
                    fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                    if origin and not EXTENSION_ORIGIN.fullmatch(origin):
                        self._error(403, "origin_denied", "禁止非扩展网页跨站唤起窗口")
                        return
                    if fetch_site == "cross-site":
                        self._error(403, "origin_denied", "禁止跨站唤起窗口")
                        return
                    try:
                        target = str(self._body().get("page") or "")
                    except Exception:
                        target = ""
                    if target.startswith(("document:", "download:")):
                        if not re.fullmatch(r"(?:document|download):[a-f0-9]{12}", target):
                            self._error(400, "invalid_request", "任务编号无效")
                            return
                        if not origin or origin != owner.origin_policy.origin:
                            self._error(403, "origin_denied", "请使用已配对的扩展")
                            return
                        if not self._authorized():
                            return
                        page = target
                    elif origin and EXTENSION_ORIGIN.fullmatch(origin):
                        page = target[:32]
                    if owner.show_callback is not None:
                        owner.show_callback(page)
                    self._json(200, {"shown": owner.show_callback is not None})
                    return
                if path == "/v1/pair":
                    if owner._is_auth_rate_limited("pair"):
                        self._error(429, "rate_limited", "配对尝试过于频繁，请稍后再试")
                        return
                    _, origin = self._single_origin()
                    if not owner._claim_pairing(origin):
                        owner._record_auth_failure("pair")
                        self._error(403, "pairing_closed", "请先在 FoilPage 设置中允许连接")
                        return
                    owner._clear_auth_failures("pair")
                    self._json(200, {"token": owner.token, "api_version": API_VERSION})
                    return
                if path == "/v1/setup":
                    if owner._is_auth_rate_limited("pair"):
                        self._error(429, "rate_limited", "配对尝试过于频繁，请稍后再试")
                        return
                    _, origin = self._single_origin()
                    if not EXTENSION_ORIGIN.fullmatch(origin or ""):
                        owner._record_auth_failure("pair")
                        self._error(403, "origin_denied", "只接受 Chrome 扩展配置请求")
                        return
                    # Setup shares the same atomic one-shot window as pair;
                    # a separate active check and later reset can admit two callers.
                    pinned = owner.origin_policy.origin
                    if pinned and not secrets.compare_digest(origin, pinned):
                        owner._record_auth_failure("pair")
                        self._error(403, "origin_denied", "已有其他扩展与 FoilPage 连接")
                        return
                    if not owner._claim_pairing(origin):
                        owner._record_auth_failure("pair")
                        self._error(403, "pairing_closed", "请先在 FoilPage 设置中允许连接")
                        return
                    owner._clear_auth_failures("pair")
                    setup = owner.setup_callback()
                    self._json(200, {
                        "token": owner.token,
                        "api_version": API_VERSION,
                        "setup": setup,
                    })
                    return
                if not self._authorized():
                    return
                try:
                    body = self._body()
                    desktop_request = re.fullmatch(
                        r"/v1/desktop-downloads/([a-f0-9]{32})(?:/(claim|failure))?", path,
                    )
                    if desktop_request:
                        action = desktop_request.group(2)
                        if action == "claim":
                            if not owner._claim_desktop_download(desktop_request.group(1)):
                                raise DownloadNotFoundError(desktop_request.group(1))
                            self._json(200, {"accepted": True})
                            return
                        result = owner._complete_desktop_download(
                            desktop_request.group(1), body,
                            failed=action == "failure",
                        )
                        if result.get("ok"):
                            self._json(202, {"job": result["job"]})
                        elif action == "failure" and result.get("job"):
                            # This is a successful write of a failed task. Return
                            # 202 so the extension does not retry the same report
                            # as an unrelated second incident.
                            self._json(202, {
                                "recorded": True,
                                "job": result["job"],
                                "failure": {"code": result.get("code"), "message": result.get("error")},
                            })
                        else:
                            # 提交被拒必须留痕（4xx 不进 ERROR 日志）：扩展侧
                            # 只见"未能创建"时，据此定位真实拒绝码（2026-10-14）。
                            import logging
                            logging.getLogger("shengjian.desktop").info(
                                "download_submit_rejected code=%s url=%s",
                                str(result.get("code") or "invalid_request"),
                                str(body.get("url", ""))[:120])
                            self._error(400, str(result.get("code") or "invalid_request"),
                                        str(result.get("error") or "抖音下载任务未能创建"))
                        return
                    if path == "/v1/diagnostics/douyin-capture":
                        diagnostic = _sanitize_capture_diagnostic(body)
                        import logging
                        logging.getLogger("shengjian.desktop").info(
                            "douyin_capture_diagnostic %s",
                            json.dumps(diagnostic, ensure_ascii=False, separators=(",", ":")),
                        )
                        self._json(202, {"recorded": True})
                        return
                    if path == "/v1/downloads/failures":
                        report = _sanitize_download_failure(body)
                        if report["code"] in {"login_required"} and not report.get("task_id"):
                            self._json(202, {"recorded": False, "reason": report["code"]})
                            return
                        item = owner.coordinator.record_extension_failure(**report)
                        self._json(202, {"recorded": True, "job": public_download_job(item)})
                        return
                    if path == "/v1/downloads":
                        if "cancel_request_id" in body:
                            cancelled = owner.coordinator.cancel_submission(body["cancel_request_id"])
                            self._json(202, {"cancelled": True, "job": public_download_job(cancelled) if cancelled else None})
                            return
                        download_options = body.get("options")
                        if download_options is not None and not isinstance(download_options, dict):
                            raise ValueError("下载选项必须是对象")
                        if body.get("client_request_id") is not None:
                            download_options = {**(download_options or {}), "client_request_id": body["client_request_id"]}
                        request_id = (download_options or {}).get("client_request_id", "")
                        if not isinstance(request_id, str) or (request_id and not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id)):
                            raise DownloadAdapterError("invalid_client_request_id", "提交凭据格式无效")
                        receipt = owner.controller.downloads.find_by_client_request_id(request_id)
                        if receipt is not None:
                            matching_submission_receipt(receipt, body.get("url", ""),
                                (download_options or {}).get("transcribe_after_download", bool(owner.controller.settings.get("transcribe_after_download", False))),
                                accepted_transcribe=owner.controller.downloads.accepted_transcription_intent(request_id, receipt),
                                accepted_variant=owner.controller.downloads.accepted_variant(request_id, receipt),
                                request_options=download_options,
                                allow_any_url=bool(owner.controller.settings.get("allow_any_url", False)))
                            item = owner.coordinator.get(receipt["id"]) or receipt
                            self._json(202, {"job": public_download_job(item)})
                            return
                        if request_id and owner.controller.downloads.client_request_cancelled(request_id):
                            raise DownloadAdapterError("cancelled", "任务已取消")
                        owner._require_work_account()
                        # TASK-8.17 封面云开关（client-config covers_enabled）：
                        # 关闭时不收扩展上送的封面地址，任务与现状完全一致。
                        submitted_cover_url = ""
                        if owner.client_config.covers_enabled():
                            submitted_cover_url = str(body.get("cover_url") or "")
                        # TASK-8.18 图集云开关：关闭时整组载荷就地拒收（不透传）。
                        submitted_gallery = None
                        if owner.client_config.gallery_enabled():
                            submitted_gallery = body.get("gallery_images")
                            if submitted_gallery is not None:
                                if (
                                    not isinstance(submitted_gallery, list)
                                    or not 1 <= len(submitted_gallery) <= 60
                                    or any(
                                        not isinstance(row, list) or not 1 <= len(row) <= 8
                                        or any(
                                            not isinstance(url, str) or not url or len(url) > 4096
                                            for url in row
                                        )
                                        for row in submitted_gallery
                                    )
                                ):
                                    raise DownloadAdapterError("invalid_gallery", "图集地址列表无效")
                        item = owner.coordinator.submit(
                            body.get("url", ""), title=body.get("title", ""),
                            options=download_options,
                            session_cookies=body.get("browser_session"),
                            media_url=body.get("media_url", ""),
                            media_candidates=body.get("media_candidates"),
                            mode=str(body.get("mode") or "local"),
                            cover_url=submitted_cover_url,
                            gallery_images=submitted_gallery,
                        )
                        self._json(202, {"job": public_download_job(item)})
                        return
                    if path == "/v1/imports":
                        download_id = str(body.get("download_id") or "")
                        linked = owner.coordinator.get(download_id) if re.fullmatch(r"[a-f0-9]{12}", download_id) else None
                        continuation = (
                            body.get("browser_download") is True and linked is not None
                            and linked["status"] in {"awaiting_browser", "done", "cancelled", "failed"}
                            and linked["options"].get("mode") == "browser"
                        )
                        authorized = True
                        try:
                            owner._require_work_account()
                        except AccountLoginRequired:
                            if not continuation:
                                raise
                            authorized = False
                        raw_path = body.get("path", "")
                        if (
                            not isinstance(raw_path, str)
                            or not raw_path.strip()
                            or len(raw_path) > 4096
                            or "\x00" in raw_path
                        ):
                            raise ValueError("本地媒体路径不能为空")
                        stripped_path = raw_path.strip()
                        if is_unc_or_device_path(stripped_path):
                            raise ValueError("不支持导入网络共享或设备路径")
                        raw_candidate = Path(stripped_path).expanduser()
                        raw_parts = raw_candidate.parts
                        if (
                            not raw_candidate.is_absolute()
                            or ".." in raw_parts
                            or any(
                                (":" in part and idx > 0) or is_windows_reserved_name(part)
                                for idx, part in enumerate(raw_parts)
                            )
                        ):
                            raise ValueError("本地媒体路径格式不安全")
                        if has_link_or_reparse_ancestor(raw_candidate):
                            raise ValueError("本地媒体路径不支持符号链接或重解析点")
                        candidate = raw_candidate.resolve(strict=True)
                        if is_link_or_reparse(candidate) or not candidate.is_file() or not stat.S_ISREG(candidate.lstat().st_mode):
                            raise ValueError("本地媒体路径必须是普通文件")
                        roots = [
                            Path(owner.controller.settings["download_dir"]).expanduser().resolve(),
                            Path(owner.controller.settings["browser_download_dir"]).expanduser().resolve(),
                            (Path.home() / "Downloads").resolve(),
                        ]
                        _, req_origin = self._single_origin()
                        # Chrome can use a user-selected download root. Only our
                        # paired extension's own transfer — live or late-completed
                        # onto a terminally failed task (1.3.10 resurrection) —
                        # may import outside configured roots, and never from
                        # install/profile/system directories or links.
                        owned_browser_file = (
                            body.get("browser_download") is True and linked is not None
                            and linked["status"] in {"awaiting_browser", "failed"}
                            and linked["options"].get("mode") == "browser"
                            and owner._is_safe_custom_browser_file(candidate, req_origin)
                        )
                        if not owned_browser_file and not any(candidate == root or root in candidate.parents for root in roots):
                            raise ValueError("本地媒体路径不在允许的下载目录内")
                        transcribe_flag = body.get("transcribe")
                        if transcribe_flag is None:
                            transcribe_flag = bool(
                                owner.controller.settings.get("transcribe_after_download", False)
                            )
                        if not authorized:
                            # A completion may finish work accepted before logout,
                            # but cannot upgrade that original download-only request.
                            transcribe_flag = bool(linked["options"].get("transcribe_after_download", False))
                        try:
                            imported = owner.coordinator.submit_local_file(
                                str(candidate),
                                title=str(body.get("title", "")),
                                transcribe=bool(transcribe_flag),
                                download_id=str(body.get("download_id") or "") or None,
                                validate_media=body.get("browser_download") is True,
                            )
                        except MediaTypeError as exc:
                            # 无扩展名/不支持的文件是永久性失败：结构化 415 让
                            # 扩展停止重试（2026-10 实机：超长标题截断丢后缀的
                            # 无后缀残留曾在待导入队列里无限重试）。
                            self._error(415, "unsupported_media_format", str(exc))
                            return
                        self._json(202, {"job": imported})
                        return
                    if path == "/v1/quit":
                        # Defer so the HTTP response is flushed before the
                        # owner tears down this server (shutdown() would
                        # otherwise deadlock on the active handler).
                        if owner.quit_callback is not None:
                            _quit_timer = threading.Timer(0.3, owner.quit_callback)
                            _quit_timer.daemon = True
                            _quit_timer.start()
                        self._json(200, {"quitting": owner.quit_callback is not None})
                        return
                    if path == "/v1/downloads/batch":
                        owner._require_work_account()
                        entries = body.get("items")
                        if not isinstance(entries, list) or not 1 <= len(entries) <= 50:
                            self._error(400, "invalid_batch", "批量任务数量必须为 1 到 50")
                            return
                        accepted, rejected = [], []
                        for index, entry in enumerate(entries):
                            try:
                                item = owner.coordinator.submit(
                                    entry.get("url", ""), title=entry.get("title", ""),
                                    options=entry.get("options"),
                                )
                                accepted.append(public_download_job(item))
                            except Exception as exc:
                                rejected.append({"index": index, "message": str(exc)[:300]})
                        self._json(202, {"accepted": accepted, "rejected": rejected})
                        return
                    match = re.fullmatch(
                        r"/v1/downloads/([a-f0-9]{12})/(cancel|retry|recover|browser-failure|fallback|finish-fallback)",
                        path,
                    )
                    if match:
                        action = match.group(2)
                        if action == "cancel":
                            item = owner.coordinator.cancel(match.group(1))
                        elif action == "retry":
                            owner._require_work_account()
                            current = owner.controller.downloads.get(match.group(1))
                            if current and douyin_recovery_video(current):
                                item = owner.request_douyin_recovery(match.group(1))
                            else:
                                item = owner.coordinator.retry(match.group(1))
                        elif action == "recover":
                            owner._require_work_account()
                            if set(body) - {"action", "recovery_id", "video_id", "media_candidates"}:
                                raise ValueError("恢复请求包含不受支持的字段")
                            item, accepted = owner.coordinator.continue_douyin_recovery(
                                match.group(1), recovery_id=body.get("recovery_id", ""),
                                video_id=body.get("video_id", ""), action=body.get("action", ""),
                                media_candidates=body.get("media_candidates"),
                            )
                            self._json(200, {"job": public_download_job(item), "accepted": accepted})
                            return
                        elif action == "fallback":
                            try:
                                item = owner.coordinator.continue_fallback(
                                    match.group(1), stage=str(body.get("stage") or ""),
                                    media_url=body.get("media_url", ""),
                                    media_candidates=body.get("media_candidates"),
                                    session_cookies=body.get("browser_session"),
                                )
                            finally:
                                body.pop("browser_session", None)
                        elif action == "finish-fallback":
                            item = owner.coordinator.finish_fallback(match.group(1), message=_safe_failure_text(body.get("message", "")))
                        else:
                            failure_phase = body.get("phase", "browser_download_interrupted")
                            if not isinstance(failure_phase, str) or failure_phase not in _DOWNLOAD_FAILURE_PHASES:
                                failure_phase = "browser_download_interrupted"
                            item = owner.coordinator.record_browser_download_failure(
                                match.group(1),
                                browser_error=body.get("browser_error"),
                                bytes_received=body.get("bytes_received"),
                                total_bytes=body.get("total_bytes"),
                                phase=failure_phase,
                                browser_detail=_safe_failure_text(body.get("browser_detail", "")),
                            )
                        self._json(200, {"job": public_download_job(item)})
                        return
                    self._error(404, "not_found", "接口不存在")
                except AccountLoginRequired as exc:
                    self._error(403, exc.code, str(exc))
                except DownloadNotFoundError:
                    self._error(404, "not_found", "下载任务不存在")
                except (DownloadAdapterError, DownloadStateError, ValueError) as exc:
                    code = getattr(exc, "code", "invalid_request")
                    # Browser resolver failures already have a durable download
                    # row. Return that row to the extension so it can display
                    # the actual failure and avoid creating a duplicate report.
                    download_id = str(getattr(exc, "download_id", "") or "")
                    if path == "/v1/downloads" and re.fullmatch(r"[a-f0-9]{12}", download_id):
                        try:
                            failed_job = owner.coordinator.get(download_id)
                        except Exception:
                            failed_job = None
                        if failed_job and failed_job.get("status") == "failed":
                            self._json(202, {"job": public_download_job(failed_job)})
                            return
                    self._error(400, code, str(exc))
                except OSError as exc:
                    # R12：导入路径不存在/不可访问应统一为 400 客户端错误
                    self._error(400, "invalid_path", f"路径不可用: {type(exc).__name__}")
                except json.JSONDecodeError:
                    self._error(400, "invalid_json", "请求体不是有效 JSON")
                except Exception as exc:
                    import logging
                    logging.getLogger("shengjian.desktop").exception("local api handler failed")
                    self._error(500, "internal_error", f"本地服务处理失败: {type(exc).__name__}")

            def _agent_call(self) -> None:
                if not self._agent_authorized():
                    return
                try:
                    if self.path != "/v1/agent/call":
                        raise AgentControlError(400, "invalid_request", "Agent 接口不接受查询参数")
                    body = self._agent_body()
                    if set(body) != {"method", "params"}:
                        raise AgentControlError(400, "invalid_request", "Agent 请求参数无效")
                    result = owner.agent_control.call(body["method"], body["params"])
                    self._json(200, {"ok": True, "result": result})
                except AgentControlError as exc:
                    self._error(exc.status, exc.code, str(exc))
                except Exception:
                    self._error(500, "internal_error", "Agent 操作未完成，请检查本地服务")

            def _agent_authorized(self) -> bool:
                if owner._is_auth_rate_limited("agent"):
                    self._error(429, "rate_limited", "Agent 鉴权失败过于频繁，请稍后再试")
                    return False
                hosts = self.headers.get_all("Host", [])
                if hosts != [f"127.0.0.1:{owner.address[1]}"]:
                    self._error(403, "host_denied", "Agent 接口仅接受本机地址")
                    return False
                if self.headers.get_all("Origin") is not None:
                    self._error(403, "origin_denied", "Agent 接口不接受浏览器来源")
                    return False
                if any(key.lower().startswith("sec-fetch-") for key in self.headers):
                    self._error(403, "browser_denied", "Agent 接口仅供本机原生客户端使用")
                    return False
                supplied = self.headers.get_all("Authorization", [])
                if len(supplied) != 1 or not secrets.compare_digest(
                    supplied[0].encode("utf-8"), f"Bearer {owner.agent_token}".encode("ascii"),
                ):
                    owner._record_auth_failure("agent")
                    self._error(401, "unauthorized", "Agent 连接令牌无效")
                    return False
                owner._clear_auth_failures("agent")
                return True

            def _agent_body(self) -> dict:
                if self.headers.get_all("Transfer-Encoding") is not None:
                    raise AgentControlError(400, "invalid_request", "Agent 请求体格式无效")
                lengths = self.headers.get_all("Content-Length", [])
                content_types = self.headers.get_all("Content-Type", [])
                if (len(lengths) != 1 or len(content_types) != 1
                        or content_types[0].split(";", 1)[0].strip().lower() != "application/json"):
                    raise AgentControlError(400, "invalid_request", "Agent 请求体格式无效")
                try:
                    if not re.fullmatch(r"[0-9]+", lengths[0]):
                        raise ValueError
                    length = int(lengths[0])
                except ValueError:
                    raise AgentControlError(400, "invalid_request", "Agent 请求体长度无效")
                if not 0 < length <= AGENT_MAX_BODY_BYTES:
                    raise AgentControlError(413, "request_too_large", "Agent 请求体超过限制")
                def unique_object(pairs):
                    value = {}
                    for key, item in pairs:
                        if key in value:
                            raise ValueError("duplicate key")
                        value[key] = item
                    return value
                def reject_constant(_value):
                    raise ValueError("nonfinite number")
                self._body_read = True
                previous_timeout = self.connection.gettimeout()
                try:
                    self.connection.settimeout(5.0)
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("incomplete body")
                    body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                                      parse_constant=reject_constant)
                    if not isinstance(body, dict):
                        raise ValueError("not object")
                    return body
                except (ValueError, UnicodeError, OSError, RecursionError) as exc:
                    raise AgentControlError(400, "invalid_request", "Agent 请求体格式无效") from exc
                finally:
                    self.connection.settimeout(previous_timeout)

            def _authorized(self) -> bool:
                if owner._is_auth_rate_limited("extension"):
                    self._error(429, "rate_limited", "扩展鉴权失败过于频繁，请稍后再试")
                    return False
                expected = f"Bearer {owner.token}"
                supplied = self.headers.get("Authorization", "")
                if not secrets.compare_digest(supplied, expected):
                    owner._record_auth_failure("extension")
                    self._error(401, "unauthorized", "连接令牌无效")
                    return False
                ok_origin, origin = self._single_origin()
                if not ok_origin or not owner.origin_policy.authorize(origin):
                    self._error(403, "origin_denied", "扩展来源未授权")
                    return False
                owner._clear_auth_failures("extension")
                return True

            def _extension_events(self) -> None:
                """Keep the paired MV3 worker awake and push desktop link requests."""
                if owner._is_auth_rate_limited("extension"):
                    self._error(429, "rate_limited", "扩展鉴权失败过于频繁，请稍后再试")
                    return
                ok_origin, origin = self._single_origin()
                pinned = owner.origin_policy.origin
                protocols = [part.strip() for part in self.headers.get(
                    "Sec-WebSocket-Protocol", "",
                ).split(",") if part.strip()]
                supplied_token = protocols[1] if len(protocols) == 2 and protocols[0] == "shengjian-v1" else ""
                if (not ok_origin or not pinned or not secrets.compare_digest(origin, pinned)
                        or not secrets.compare_digest(supplied_token, owner.token)):
                    owner._record_auth_failure("extension")
                    self._error(401, "unauthorized", "浏览器扩展连接未授权")
                    return
                owner._clear_auth_failures("extension")
                if self.headers.get("Upgrade", "").lower() != "websocket" \
                        or self.headers.get("Sec-WebSocket-Version") != "13":
                    self._error(400, "invalid_websocket", "浏览器扩展连接格式无效")
                    return
                key = self.headers.get("Sec-WebSocket-Key", "")
                try:
                    if len(base64.b64decode(key, validate=True)) != 16:
                        raise ValueError
                except (ValueError, TypeError):
                    self._error(400, "invalid_websocket", "浏览器扩展连接格式无效")
                    return
                accept = base64.b64encode(hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()).decode("ascii")
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.send_header("Sec-WebSocket-Protocol", "shengjian-v1")
                self.end_headers()
                client = self.connection
                write_lock = owner._register_extension_client(client, origin)
                if write_lock is None:
                    return
                try:
                    # Text heartbeats dispatch a JS message event often enough
                    # to keep the MV3 worker alive; task events are pushed over
                    # the same authenticated socket immediately.
                    last_ext_sig = (_bundled_extension_latest(), _bundled_extension_revision())
                    heartbeat_seconds = float(getattr(owner, "_extension_heartbeat_seconds", 20.0))
                    while owner.running:
                        ready, _, _ = select.select([client], [], [], heartbeat_seconds)
                        if not owner.running:
                            break
                        if ready:
                            if _read_websocket_client_frame(client) is None:
                                break
                        else:
                            cur_ext_sig = (_bundled_extension_latest(), _bundled_extension_revision())
                            if cur_ext_sig != last_ext_sig and any(cur_ext_sig):
                                last_ext_sig = cur_ext_sig
                                payload = json.dumps({
                                    "type": "extension_update",
                                    "extension_latest": cur_ext_sig[0],
                                    "extension_revision": cur_ext_sig[1],
                                }, separators=(",", ":")).encode("utf-8")
                                with write_lock:
                                    client.sendall(_websocket_frame(payload))
                            else:
                                with write_lock:
                                    client.sendall(_websocket_frame(b'{"type":"heartbeat"}'))
                except (OSError, ValueError):
                    # Re-pairing may close this socket as select starts.
                    pass
                finally:
                    owner._remove_extension_client(client)

            def _body(self) -> dict[str, Any]:
                if self.headers.get_all("Transfer-Encoding") is not None:
                    self.close_connection = True
                    raise ValueError("不支持分块传输请求体")
                lengths = self.headers.get_all("Content-Length") or []
                if len(lengths) > 1:
                    self.close_connection = True
                    raise ValueError("请求体长度头无效")
                raw_length = lengths[0] if lengths else "0"
                length = int(raw_length)
                if length < 0 or length > MAX_BODY_BYTES:
                    raise ValueError("请求体过大")
                self._body_read = True
                if length == 0:
                    return {}
                previous_timeout = self.connection.gettimeout()
                try:
                    self.connection.settimeout(5.0)
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        self.close_connection = True
                        raise ValueError("请求体不完整")
                except (OSError, TimeoutError) as exc:
                    self.close_connection = True
                    raise ValueError("读取请求体超时或中断") from exc
                finally:
                    try:
                        self.connection.settimeout(previous_timeout)
                    except OSError:
                        pass
                data = json.loads(raw.decode("utf-8") or "{}")
                if not isinstance(data, dict):
                    raise ValueError("请求体必须是 JSON object")
                return data

            def _discard_unread_body(self) -> None:
                # Authentication and pairing can answer without using the body.
                # Leaving an already-sent body unread when closing the socket
                # resets Windows clients, hiding the actual 401/403 response.
                if self.command != "POST" or getattr(self, "_body_read", False):
                    return
                self._body_read = True
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except (TypeError, ValueError):
                    return
                maximum = AGENT_MAX_BODY_BYTES if urlsplit(self.path).path == "/v1/agent/call" else MAX_BODY_BYTES
                if not 0 < length <= maximum:
                    return
                previous_timeout = self.connection.gettimeout()
                try:
                    self.connection.settimeout(0.25)
                    self.rfile.read(length)
                except (OSError, TimeoutError):
                    pass
                finally:
                    try:
                        self.connection.settimeout(previous_timeout)
                    except OSError:
                        pass  # Graceful shutdown may have closed this connection.

            def _error(self, status: int, code: str, message: str) -> None:
                self._json(status, {"error": {"code": code, "message": message[:500]}})

            def _json(self, status: int, payload: dict) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                ok_origin, origin = self._single_origin()
                pairing_origin = (
                    ok_origin
                    and urlsplit(self.path).path in ("/v1/pair", "/v1/setup")
                    and EXTENSION_ORIGIN.fullmatch(origin or "")
                )
                login_origin = (
                    ok_origin
                    and urlsplit(self.path).path == '/v1/desktop-login/proof'
                    and self._desktop_login_origin()
                )
                if login_origin or (
                    ok_origin
                    and urlsplit(self.path).path != "/v1/agent/call"
                    and origin
                    and (pairing_origin or owner.origin_policy.allows_preflight(origin))
                ):
                    self._cors(origin)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                try:
                    self.end_headers()
                    self.wfile.write(raw)
                    self.wfile.flush()
                except ConnectionError:
                    # A probe or submitter may have timed out while queued.
                    # A lost acknowledgement cannot undo a committed job.
                    self.close_connection = True
                    return
                self._discard_unread_body()

            def _cors(self, origin: str) -> None:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        return Handler
