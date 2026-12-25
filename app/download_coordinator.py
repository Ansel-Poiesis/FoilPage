# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Bridge browser download jobs into the existing media and ASR queues."""
from __future__ import annotations

import inspect
import logging
import os
import re
import hashlib
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from app.controller import AppController
from app.network_diagnostics import active_vpn_tunnel
from app.task_notifications import TaskNotifications
from engine.audio import validate_media_streams
from engine.contracts import DOWNLOAD_QUALITIES, DownloadJob, DownloadOptions, EngineError
from engine.download_store import (
    DownloadClaimBusy, DownloadNotFoundError, DownloadReceiptError, DownloadStateError, download_variant,
)
from engine.downloader import (
    DownloadAdapter,
    DownloadAdapterError,
    DownloadCancelled,
    YtDlpAdapter,
    download_cover_image,
    download_direct_media,
    is_browser_download_url,
    is_direct_media_url,
    is_douyin_cover_url,
    is_hls_media_url,
    is_play_endpoint_url,
    prepare_download_output,
    proxy_route_for_platform,
    sanitize_download_filename,
    sanitize_douyin_session_cookies,
    detect_platform,
    validate_supported_url,
)
from engine.power import keep_awake


log = logging.getLogger("shengjian.desktop")
_UNSET = object()


def _has_real_method(obj: object, name: str) -> bool:
    """Return True if ``obj`` defines ``name`` explicitly (not a dynamic Mock child)."""
    if obj is None:
        return False
    if callable(getattr(type(obj), name, None)):
        return True
    inst_dict = getattr(obj, "__dict__", None)
    if isinstance(inst_dict, dict) and name in inst_dict and callable(inst_dict[name]):
        return True
    mock_children = getattr(obj, "_mock_children", None)
    return isinstance(mock_children, dict) and name in mock_children


def _failure_options(current: dict, error: dict, channel: str) -> dict:
    """Keep bounded channel classifications across handoffs, without URLs/text."""
    options = dict(current.get("options") or {})
    fields = ("code", "channel", "phase", "browser_error")
    history = []
    for item in (options.get("failure_history") or [])[-8:]:
        if isinstance(item, dict):
            history.append({key: value for key, value in item.items() if key in fields
                            and isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value)})
    diagnostic = error.get("diagnostic") or {}
    entry = {"code": error.get("code", "download_failed"), "channel": channel}
    entry.update({key: diagnostic[key] for key in ("phase", "browser_error") if key in diagnostic
                  and isinstance(diagnostic[key], str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", diagnostic[key])})
    history.append(entry)
    history = [history[0], *history[-7:]] if len(history) > 8 else history
    options["failure_history"] = history
    # A first local failure (for example disk space) keeps its established
    # public shape. Expose history once channels/candidates have accumulated.
    if channel == "chrome.downloads" or len(history) > 1:
        error.setdefault("diagnostic", {})["failure_history"] = history
    return options

DEFAULT_DOWNLOAD_OPTIONS: DownloadOptions = {
    "quality": "best-available",
    "audio_only": False,
    "transcribe_after_download": True,
    "language": "zh",
}

# 先生 2026-11-15：两通道终态指引。实机失败主体是「本地解析被平台校验
# 拦截 → 转浏览器通道 → CDN 403」的链路（实机库 66+62 例）。终态错误要
# 把两条通道都被平台拒绝讲清楚并给出可操作指引，而不是只留最后一条
# Chrome 错误码让用户误以为换个按钮就能成功。
_LOCAL_PLATFORM_BLOCK_CODES = frozenset({
    "douyin_verification_required", "media_forbidden", "authorization_required", "source_rate_limited",
})
_BOTH_CHANNELS_GUIDANCE = (
    "本地解析与浏览器通道都被平台拒绝。可依次尝试：在 Chrome 打开该视频页确认仍处于"
    "登录状态，让视频正常播放片刻后重试；若页面要求验证或登录，先完成再重试；断开 VPN"
    "或代理（国内平台会拒绝境外出口）后重试。短时间内反复重试可能加剧平台拦截。"
)


def _both_channels_blocked(current: dict, error: dict) -> bool:
    """有界失败历史同时含本地通道平台拦截与浏览器通道 403 时为真。"""
    history = list((current.get("options") or {}).get("failure_history") or [])
    diagnostic = error.get("diagnostic") or {}
    history.append({
        "code": error.get("code"),
        "channel": diagnostic.get("channel"),
        "browser_error": diagnostic.get("browser_error"),
    })
    local_blocked = any(
        isinstance(item, dict)
        and str(item.get("code") or "") in _LOCAL_PLATFORM_BLOCK_CODES
        and str(item.get("channel") or "local_download") != "chrome.downloads"
        for item in history
    )
    browser_forbidden = any(
        isinstance(item, dict) and str(item.get("browser_error") or "") == "SERVER_FORBIDDEN"
        for item in history
    )
    return local_blocked and browser_forbidden


def matching_submission_receipt(
    receipt: DownloadJob, url: str, transcribe: bool, *, accepted_transcribe: bool,
    accepted_variant: str, allow_any_url: bool = False, request_options: dict | None = None,
) -> DownloadJob:
    """A receipt can replay its accepted request, never change its identity."""
    if not isinstance(transcribe, bool):
        raise DownloadAdapterError("invalid_options", "transcribe_after_download 必须是布尔值")
    normalized = validate_supported_url(url, allow_any_url=allow_any_url)
    explicit = request_options or {}
    # Replaying a click that followed the default must survive settings changes.
    explicit_variant = explicit.get("audio_only") or explicit.get("quality") not in (None, "", "default")
    if (normalized not in (receipt["url"], receipt["options"].get("desktop_page")) or accepted_transcribe != transcribe
            or (explicit_variant and accepted_variant != download_variant(explicit))):
        raise DownloadAdapterError("invalid_client_request_id", "提交凭据与原任务不一致")
    return receipt

# 提交去重认定的“仍在处理中”状态：received → … → imported/queued/
# transcribing 链上的任务都算（与 store.DOWNLOAD_STATUSES 对齐）。
_DEDUP_ACTIVE_STATUSES = frozenset({
    "received", "resolving", "downloading", "awaiting_browser",
    "imported", "queued", "transcribing",
})


def douyin_recovery_video(item: dict) -> str:
    """Only revisit a concrete Douyin video, never a gallery, CDN or arbitrary URL."""
    if (item.get("platform_hint") != "douyin" or item.get("downloaded_path")
            or item.get("media_id") or item.get("job_id") or (item.get("options") or {}).get("gallery_images")):
        return ""
    match = re.fullmatch(
        r"https?://(?:[\w-]+\.)*douyin\.com/(?:share/)?video/([0-9]{10,24})/?(?:[?#].*)?",
        str(item.get("url") or ""), re.ASCII | re.IGNORECASE,
    )
    return match.group(1) if match else ""


def _fresh_local_candidates(candidates: object, rejected: set[str]) -> list[str]:
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 8:
        raise DownloadAdapterError("invalid_media_url", "需要 1 到 8 条新的媒体地址")
    fresh = []
    for url in candidates:
        if (not isinstance(url, str) or len(url) > 4096 or url != url.strip()
                or is_play_endpoint_url(url) or not (is_browser_download_url(url) or is_hls_media_url(url))):
            raise DownloadAdapterError("invalid_media_url", "新的媒体地址无效")
        if url not in fresh and hashlib.sha256(url.encode("utf-8")).hexdigest() not in rejected:
            fresh.append(url)
    if not fresh:
        raise DownloadAdapterError("invalid_media_url", "媒体地址已经尝试过")
    return fresh


def _recovery_error(stage: str, remaining: int = 2) -> dict:
    # Rotation invalidates late callbacks from a previous retry, including
    # responses queued in a browser that was asleep during cancellation.
    return {"code": "douyin_recovery", "message": "", "retryable": False,
            "diagnostic": {"recovery_stage": stage, "recovery_id": secrets.token_hex(12),
                           "recovery_remaining": remaining}}


def _local_recovery_owns_transfer(item: dict) -> bool:
    return ((item.get("error") or {}).get("code") == "douyin_recovery"
            and item["status"] in ("received", "resolving", "downloading"))


_CHROME_DOWNLOAD_ERRORS = {
    "FILE_FAILED", "FILE_ACCESS_DENIED", "FILE_NO_SPACE", "FILE_NAME_TOO_LONG",
    "FILE_TOO_LARGE", "FILE_VIRUS_INFECTED", "FILE_TRANSIENT_ERROR", "FILE_BLOCKED",
    "FILE_SECURITY_CHECK_FAILED", "FILE_TOO_SHORT", "FILE_HASH_MISMATCH",
    "FILE_SAME_AS_SOURCE", "NETWORK_FAILED", "NETWORK_TIMEOUT", "NETWORK_DISCONNECTED",
    "NETWORK_SERVER_DOWN", "NETWORK_INVALID_REQUEST", "SERVER_FAILED", "SERVER_NO_RANGE",
    "SERVER_BAD_CONTENT", "SERVER_UNAUTHORIZED", "SERVER_CERT_PROBLEM", "SERVER_FORBIDDEN",
    "SERVER_UNREACHABLE", "SERVER_CONTENT_LENGTH_MISMATCH", "SERVER_CROSS_ORIGIN_REDIRECT",
    "USER_CANCELED", "USER_SHUTDOWN", "CRASH",
    # A completed browser transfer can be permanently rejected at import.
    "UNSUPPORTED_MEDIA_FORMAT",
    "BROWSER_DOWNLOAD_HISTORY_MISSING",
}


def _safe_resolver_error(value: object, *, limit: int = 500) -> str:
    """Retain useful resolver detail while removing URLs and credential values."""
    text = " ".join(str(value or "").split())
    text = re.sub(r"https?://[^\s<>\"']+", "[URL 已脱敏]", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?i)(cookie|authorization|token|signature|x-bogus|mstoken|verifyfp)\s*[:=]\s*[^\s,;&]+",
        r"\1=[已脱敏]", text,
    )
    return text[:limit]


_CHROME_DOWNLOAD_ERROR_MESSAGES = {
    "FILE_ACCESS_DENIED": "浏览器没有权限写入下载目录，请到「设置 → 数据」检查或更换保存目录。",
    "FILE_NO_SPACE": "硬盘剩余空间不足，清理磁盘或更换下载目录后重试。",
    "FILE_NAME_TOO_LONG": "视频标题过长导致文件名超出系统限制，请改用较短的保存目录路径。",
    "FILE_TOO_LARGE": "视频体积超出浏览器单文件下载上限。",
    "FILE_VIRUS_INFECTED": "浏览器安全扫描拦截了该文件，请在浏览器下载记录中查看。",
    "FILE_BLOCKED": "浏览器安全策略阻止了保存，请检查浏览器下载保护设置。",
    "NETWORK_FAILED": "下载连接中断，请检查网络或代理状态后重试。",
    "NETWORK_TIMEOUT": "下载超时未完成，请检查网络稳定性后重试（国内平台请确认已关闭 VPN）。",
    "NETWORK_DISCONNECTED": "网络连接已断开，恢复联网后重试即可。",
    "NETWORK_SERVER_DOWN": "视频服务器暂时无响应，稍后重试即可。",
    "NETWORK_INVALID_REQUEST": "下载请求参数异常，请刷新视频页后重新点击下载。",
    "SERVER_FAILED": "视频服务器中止了下载请求，请稍后重试或刷新视频页后再试。",
    "SERVER_NO_RANGE": "视频服务器不支持断点续传，请重新发起下载。",
    "SERVER_BAD_CONTENT": "服务器返回的不是有效视频内容，请确认该页面能正常播放后再试。",
    "SERVER_UNAUTHORIZED": "平台要求当前浏览器保持登录状态，请先在视频页确认已登录后重试。",
    "SERVER_FORBIDDEN": "平台拒绝了本次下载地址（HTTP 403），通常因链接过期或代理拦截；请刷新视频页播放 2 秒后重下。",
    "SERVER_CERT_PROBLEM": "服务器安全证书校验失败，请检查系统时间或代理证书设置。",
    "SERVER_UNREACHABLE": "暂时连不上视频服务器，请检查网络或代理设置后重试。",
    "SERVER_CONTENT_LENGTH_MISMATCH": "视频文件传输不完整，请重新下载一次。",
    "SERVER_CROSS_ORIGIN_REDIRECT": "视频地址发生跨站跳转被浏览器拦截，请刷新视频页后重试。",
    "USER_CANCELED": "下载已被取消。",
    "USER_SHUTDOWN": "浏览器关闭导致下载中断，重新打开浏览器后可再次提交。",
    "CRASH": "浏览器下载进程意外退出，重新提交即可。",
    "UNSUPPORTED_MEDIA_FORMAT": "已下载的文件格式无法识别，请回原视频页重新下载。",
    "BROWSER_DOWNLOAD_HISTORY_MISSING": "浏览器下载记录已清空或丢失，请回原视频页重新下载。",
}

_RETRYABLE_CHROME_DOWNLOAD_ERRORS = frozenset({
    "FILE_TRANSIENT_ERROR", "NETWORK_FAILED", "NETWORK_TIMEOUT", "NETWORK_DISCONNECTED",
    "NETWORK_SERVER_DOWN", "SERVER_FAILED", "SERVER_UNREACHABLE",
    "BROWSER_DOWNLOAD_HISTORY_MISSING",
})


class DownloadCoordinator:
    def __init__(
        self,
        controller: AppController,
        *,
        adapter: DownloadAdapter | None = None,
        on_video_imported: Callable[[str], None] | None = None,
    ) -> None:
        self.controller = controller
        self.store = controller.downloads
        self.adapter = adapter or YtDlpAdapter()
        self._on_video_imported = on_video_imported
        self.download_dir = Path(controller.settings["download_dir"]).expanduser().resolve()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle_lock = threading.Lock()
        self._browser_resolutions = 0
        # 代理隧道探针（先生 2026-11-19）：60s 节流；隧道关闭（含启动时本就
        # 关闭）即统一重下被拦截的任务。
        self._vpn_probe_at = 0.0
        self._stale_sweep_at = 0.0
        self._standby = False
        self._submission_lock = threading.RLock()
        self.dispatch_desktop_link: Callable[[], None] | None = None
        self._session_lock = threading.RLock()
        # Browser credentials are deliberately process-memory only. They are
        # never added to DownloadJob, SQLite, settings, or diagnostics.
        self._transient_sessions: dict[str, tuple[dict[str, object], ...]] = {}
        # Signed player URLs are also one-shot process-memory data. They let
        # the local Worker download a captured Douyin media stream when the
        # page extractor returns a fresh-cookie challenge.
        self._transient_media_hints: dict[str, tuple[str, ...]] = {}
        # TASK-8.17：热切换配置由 LocalApiServer 装配时注入（云开关
        # covers_enabled 门住整条封面能力）；缺省视为关闭（功能随云配置开）。
        self.client_config = None

    def _covers_cloud_enabled(self) -> bool:
        client_config = getattr(self, "client_config", None)
        enabled = getattr(client_config, "covers_enabled", None)
        return callable(enabled) and bool(enabled())

    @property
    def worker_exited_unexpectedly(self) -> bool:
        thread = self._thread
        return thread is not None and not thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                if self._stop.is_set():
                    raise OSError("下载服务正在停止，请稍后重试")
                return
            if self._browser_resolutions:
                raise OSError("浏览器下载请求正在解析，请稍后重试")
            self.download_dir.mkdir(parents=True, exist_ok=True)
            # A process restart loses only ephemeral URLs and credentials. Keep the
            # durable task and resume public-page resolution or its browser handoff.
            for item in self._list_all_downloads(("resolving", "downloading")):
                if item.get("cancel_requested"):
                    self.store.transition(item["id"], "cancelled", cancel_requested=False)
                else:
                    self.store.transition(item["id"], "received", progress=0.0)
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._worker_main, name="browser-download-worker", daemon=True,
            )
            self._thread.start()

    def _worker_main(self) -> None:
        try:
            self._loop()
        finally:
            self._clear_transient_data()

    def stop(self, timeout: float = 3.0) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            self._wake.set()
            worker = self._thread
            if worker is None or not worker.is_alive():
                self._clear_transient_data()
                return
        worker.join(timeout=timeout)
        if worker.is_alive():
            log.warning("Download worker still stopping; session cleanup is deferred until exit")

    def _clear_transient_data(self) -> None:
        with self._session_lock:
            sessions = tuple(self._transient_sessions.values())
            self._transient_sessions.clear()
            self._transient_media_hints.clear()
        for session in sessions:
            self._erase_session(session)

    @contextmanager
    def _submission(self, session):
        with self._submission_lock, self.controller.media_action_lock:
            try:
                yield
            except DownloadReceiptError as exc:
                self._erase_session(session)
                raise DownloadAdapterError(exc.code, str(exc)) from exc
            except Exception:
                self._erase_session(session)
                raise

    def submit(
        self,
        url: str,
        *,
        title: str = "",
        options: dict | None = None,
        session_cookies: object | None = None,
        media_url: str = "",
        media_candidates: object | None = None,
        mode: str = "local",
        cover_url: str = "",
        gallery_images: list[list[str]] | None = None,
        desktop_pending: bool = False,
        desktop_task_id: str = "",
        desktop_attempt: int = 0,
    ) -> DownloadJob:
        normalized = validate_supported_url(
            url,
            allow_any_url=bool(self.controller.settings.get("allow_any_url", False)),
        )
        platform = detect_platform(normalized)
        if session_cookies is not None and platform != "douyin":
            raise DownloadAdapterError("invalid_browser_session", "浏览器授权仅支持当前抖音下载任务。")
        if options is not None and not isinstance(options, dict):
            raise DownloadAdapterError("invalid_options", "下载选项必须是对象")
        merged: DownloadOptions = dict(DEFAULT_DOWNLOAD_OPTIONS)
        # 全局默认画质与“下载后自动转写”由设置控制；显式传入的选项优先。
        default_quality = str(self.controller.settings.get("download_quality") or "best-available")
        merged["quality"] = default_quality if default_quality in DOWNLOAD_QUALITIES else "best-available"
        merged["transcribe_after_download"] = bool(
            self.controller.settings.get("transcribe_after_download", False)
        )
        incoming = dict(options or {})
        if incoming.get("quality") in (None, "", "default"):
            incoming.pop("quality", None)
        merged.update(incoming)
        if merged.get("quality") == "audio-only":
            merged["audio_only"] = True
        if mode not in ("local", "browser"):
            raise DownloadAdapterError("invalid_mode", "下载模式仅支持 local/browser")
        merged["mode"] = mode
        # TASK-8.17 封面：非法地址直接丢弃而不是拒绝任务——封面只是增强项。
        cover_hint = str(cover_url or "").strip()
        if cover_hint and not is_douyin_cover_url(cover_hint):
            cover_hint = ""
            log.info("cover_url dropped: not a douyin image CDN address")
        merged["cover_url"] = cover_hint
        # TASK-8.18 图集：非法条目剔除、全空整组拒绝；图文无音轨，绝不转写。
        if gallery_images is not None:
            cleaned_gallery = self._sanitize_gallery_images(gallery_images)
            merged["gallery_images"] = cleaned_gallery
            merged["transcribe_after_download"] = False
            merged["browser_fallback"] = False
        self._validate_options(merged)
        if desktop_pending:
            if platform != "douyin" or mode != "local" or not merged.get("client_request_id"):
                raise DownloadAdapterError("invalid_request", "桌面链接提交无效")
            merged["desktop_page"] = normalized
        # Server-owned snapshot: changing the folder affects new submissions,
        # while an already queued transfer keeps its original destination.
        merged["managed_download_root"] = str(Path(self.controller.settings["download_dir"]).expanduser().resolve())
        media_hint = ""
        media_hints: list[str] = []
        if media_url:
            if not isinstance(media_url, str) or len(media_url) > 4096:
                raise DownloadAdapterError("invalid_media_url", "浏览器媒体地址无效")
            media_hint = media_url.strip()
            if media_hint and not (
                is_browser_download_url(media_hint) or is_hls_media_url(media_hint)
            ):
                raise DownloadAdapterError(
                    "invalid_media_url",
                    "浏览器提供的媒体地址不受支持，请刷新页面后重试",
                    retryable=False,
                )
        if media_candidates is not None:
            if not isinstance(media_candidates, (list, tuple)) or len(media_candidates) > 8:
                raise DownloadAdapterError("invalid_media_url", "媒体候选地址数量无效")
            for candidate in media_candidates:
                if not isinstance(candidate, str) or len(candidate) > 4096:
                    raise DownloadAdapterError("invalid_media_url", "浏览器媒体候选地址无效")
                value = candidate.strip()
                if not value:
                    continue
                if not (is_browser_download_url(value) or is_hls_media_url(value)):
                    raise DownloadAdapterError(
                        "invalid_media_url",
                        "浏览器提供的媒体候选地址不受支持，请刷新页面后重试",
                        retryable=False,
                    )
                if value not in media_hints:
                    media_hints.append(value)
        if media_hint and media_hint not in media_hints:
            media_hints.insert(0, media_hint)
        elif media_hints and not media_hint:
            media_hint = media_hints[0]
        transient_session = sanitize_douyin_session_cookies(session_cookies) if session_cookies is not None else ()
        with self._submission(transient_session):
            if desktop_task_id:
                current = self.store.get(desktop_task_id)
                if (not current or current["url"] != normalized or current["status"] != "awaiting_browser"
                        or (current.get("error") or {}).get("code") != "desktop_pending"
                        or current["error"]["diagnostic"]["dispatch_attempts"] != desktop_attempt
                        or self._stop.is_set()
                        or current.get("cancel_requested") or current["platform_hint"] != "douyin"):
                    self._erase_session(transient_session)
                    if current:
                        return current
                    raise DownloadNotFoundError(desktop_task_id)
                if not transient_session and not media_hints:
                    raise DownloadAdapterError("authorization_required", "扩展未提供可用的视频地址或授权")
                # The immutable request already owns a destination and quality.
                # Preserve any transcription upgrade made while the browser slept.
                restored = {**current["options"], "referer": normalized, "user_agent": merged.get("user_agent", "")}
                item = self.store.transition(desktop_task_id, "received", expected_status="awaiting_browser",
                                             options=restored, error=None)
                with self._session_lock:
                    if transient_session:
                        self._transient_sessions[desktop_task_id] = transient_session
                    if media_hints:
                        self._transient_media_hints[desktop_task_id] = tuple(media_hints)
                self._wake.set()
                return item
            request_id = merged.get("client_request_id", "")
            if request_id and self.store.client_request_cancelled(request_id):
                self._erase_session(transient_session)
                raise DownloadAdapterError("cancelled", "任务已取消")
            receipt = self.store.find_by_client_request_id(request_id)
            if receipt is not None:
                matching_submission_receipt(receipt, normalized, bool(merged.get("transcribe_after_download")),
                    accepted_transcribe=self.store.accepted_transcription_intent(request_id, receipt),
                    accepted_variant=self.store.accepted_variant(request_id, receipt),
                    request_options=incoming,
                    allow_any_url=bool(self.controller.settings.get("allow_any_url", False)))
                self._erase_session(transient_session)
                return receipt
            transcribe = bool(merged.get("transcribe_after_download"))
            variant = download_variant(merged)

            def _variant_satisfies(existing_variant: str) -> bool:
                if existing_variant == variant:
                    return True
                # A full video download satisfies an audio-only transcription request;
                # never let an audio-only record replace a video download request.
                return transcribe and variant == "audio-only" and existing_variant not in ("audio-only", "gallery")

            existing = next((row for row in self.store.list(_DEDUP_ACTIVE_STATUSES, url=normalized, limit=None)
                             if _variant_satisfies(download_variant(row["options"]))), None)
            if existing:
                if transcribe and not existing["options"].get("transcribe_after_download"):
                    existing = self.store.promote_transcription(existing["id"], request_id=request_id, variant=variant)
                else:
                    self.store.remember_client_request(request_id, existing["id"], transcribe, variant)
                self._erase_session(transient_session)
                return existing
            if transcribe:
                for existing in self.store.list(("done",), url=normalized, limit=None):
                    if not _variant_satisfies(download_variant(existing["options"])):
                        continue
                    if not existing.get("media_id") or not existing.get("downloaded_path"):
                        continue
                    if not Path(existing["downloaded_path"]).is_file():
                        continue
                    queued = self.controller.enqueue_media([existing["media_id"]])
                    linked = queued.created[0] if queued.created else self._active_job_for_media(existing["media_id"])
                    if not linked:
                        continue
                    self.store.promote_transcription(existing["id"], request_id=request_id, variant=variant)
                    promoted = self.store.transition(existing["id"], "queued", job_id=linked)
                    self._erase_session(transient_session)
                    self._wake.set()
                    return promoted
            item, created = self.store.create_or_replay(normalized, title, platform, merged)
            if not created:
                self._erase_session(transient_session)
                return item
            # Reserve the browser handoff before the local worker can claim it.
            if mode == "browser":
                item = self._reserve_browser_job(item["id"])
            if transient_session and mode == "local":
                with self._session_lock:
                    self._transient_sessions[item["id"]] = transient_session
            if media_hints and mode == "local":
                with self._session_lock:
                    self._transient_media_hints[item["id"]] = tuple(media_hints)
        if mode == "browser":
            return self._resolve_browser_job(item, media_url=media_hint, session=transient_session)
        self._wake.set()
        return item

    def _copy_browser_output(self, current: DownloadJob, source: Path) -> Path:
        from engine.media_store import _sha256

        settings = self.controller.settings
        root = Path(current["options"].get("managed_download_root") or settings["download_dir"]).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        target = root / (current["id"] + "-" + source.name)
        with tempfile.TemporaryDirectory(prefix=".browser-import-", dir=root) as staging:
            platform = str(current.get("platform_hint") or detect_platform(current.get("url", "")))
            output = prepare_download_output(
                source, Path(staging), download_variant(current["options"]),
                lambda: self.store.is_cancel_requested(current["id"]),
                ffmpeg_path=str(settings.get("ffmpeg_path") or ""),
                allow_single_stream_fallback=(platform == "douyin"),
            )
            if output != source:
                target = target.with_suffix(output.suffix)
            if target.exists():
                if not target.is_file() or _sha256(target) != _sha256(output):
                    raise DownloadAdapterError("file_conflict", "保存目录内已有同名文件，请更改目录后重试。")
            else:
                tmp_path: Path | None = None
                try:
                    with output.open("rb") as incoming, tempfile.NamedTemporaryFile(
                        mode="wb", dir=root, prefix=f".{current['id']}-", suffix=".part", delete=False,
                    ) as outgoing:
                        tmp_path = Path(outgoing.name)
                        shutil.copyfileobj(incoming, outgoing, length=1 << 20)
                        outgoing.flush()
                        os.fsync(outgoing.fileno())
                    if target.exists():
                        if not target.is_file() or _sha256(target) != _sha256(output):
                            raise DownloadAdapterError("file_conflict", "保存目录内已有同名文件，请更改目录后重试。")
                        tmp_path.unlink(missing_ok=True)
                        tmp_path = None
                    else:
                        os.replace(tmp_path, target)
                        tmp_path = None
                finally:
                    if tmp_path is not None:
                        tmp_path.unlink(missing_ok=True)
        return target

    def submit_local_file(
        self,
        path: str,
        *,
        title: str = "",
        transcribe: bool = True,
        download_id: str | None = None,
        validate_media: bool = False,
    ) -> dict:
        """Import a file already downloaded by Chrome and optionally queue ASR."""
        # done/cancelled/downloaded_path rows are complete — a repeat import is a
        # no-op. A terminal "failed" row is deliberately NOT in this set: the
        # original Chrome transfer can still finish after every fallback channel
        # was exhausted, and its late completion resurrects this task (1.3.10).
        if download_id:
            existing = self.store.get(download_id)
            if existing and (existing.get("downloaded_path") or existing["status"] in {"done", "cancelled"}
                             or _local_recovery_owns_transfer(existing)):
                return {"media_id": existing.get("media_id"), "job_id": existing.get("job_id"), "path": existing.get("downloaded_path")}
        if validate_media:
            try:
                validate_media_streams(str(path), str(self.controller.settings.get("ffmpeg_path") or ""))
            except EngineError as exc:
                if exc.code == "corrupt_media":
                    if download_id:
                        self.record_browser_download_failure(download_id, browser_error="SERVER_BAD_CONTENT")
                    raise DownloadAdapterError("media_not_video", "浏览器返回的文件不是可播放媒体，正在尝试其他下载通道。") from exc
                # The transfer completed. Keep it pending import instead of
                # blaming the CDN and starting another network download.
                with self.controller.media_action_lock:
                    current = self.store.get(download_id) if download_id else None
                    if (current and current["status"] == "awaiting_browser" and not current.get("downloaded_path")
                            and (current.get("error") or {}).get("code") != "douyin_recovery"):
                        self.store.transition(download_id, "awaiting_browser", error={
                            "code": exc.code, "message": exc.message, "retryable": True,
                            "diagnostic": {"channel": "local_api", "phase": "browser_import"},
                        })
                raise DownloadAdapterError(exc.code, exc.message, retryable=True) from exc
        # Paired browser downloads are retained by Chrome; the application
        # stores its own managed copy in the selected folder.
        current = self.store.get(download_id) if download_id else None
        terminal_import_error = isinstance(current.get("error"), dict) and current["error"].get("code") in (
            "audio_extract_failed", "quality_unavailable", "media_processing_failed",
        ) if current else False
        if (validate_media and current and current["options"].get("mode") == "browser"
                and (current["status"] == "awaiting_browser" or (
                    current["status"] == "failed"
                    and not terminal_import_error
                    and download_variant(current["options"]) != "best-available"
                ))):
            try:
                path = str(self._copy_browser_output(current, Path(path).expanduser().resolve(strict=True)))
            except DownloadAdapterError as exc:
                if exc.code in ("audio_extract_failed", "quality_unavailable", "media_processing_failed"):
                    self._fail(current["id"], exc.code, exc.message, exc.retryable)
                raise
        # 封面在网络侧取回（不占媒体锁）；Chrome 导入轨与 worker 轨同款落位。
        browser_cover = (
            self._fetch_task_cover(dict(current.get("options") or {}), Path(path))
            if current is not None else None
        )
        with self.controller.media_action_lock:
            current = self.store.get(download_id) if download_id else None
            if current and (current.get("downloaded_path") or current["status"] in {"done", "cancelled"}
                            or _local_recovery_owns_transfer(current)):
                return {"media_id": current.get("media_id"), "job_id": current.get("job_id"), "path": current.get("downloaded_path")}
            # A later click can promote this same download to ASR while Chrome
            # is transferring it. The durable intent wins over old bridge data.
            if current and current["options"].get("mode") == "browser":
                transcribe = bool(current["options"].get("transcribe_after_download"))
            imported = self.controller.import_files([path], display_names=[title])[0]
            media_id = imported.item["id"]
            job_id = None
            if transcribe:
                queued = self.controller.enqueue_media([media_id])
                job_id = queued.created[0] if queued.created else self._active_job_for_media(media_id)
            result = {
                "media_id": media_id,
                "job_id": job_id,
                "path": imported.item["source_path"],
            }
            if download_id:
                current = self.store.get(download_id)
                # "failed" here means terminally failed after all fallbacks —
                # the Chrome transfer that just delivered this very file may be
                # the one that auto-resumed and outlived them. Resurrect the
                # same row instead of leaving the download unrecorded.
                if current and current["status"] in {"awaiting_browser", "failed"}:
                    self.store.transition(
                        download_id, "imported", progress=1.0,
                        downloaded_path=result["path"], media_id=media_id, error=None,
                        options={**current["options"], "download_content_sha256": imported.item["content_sha256"]},
                        cover_path=browser_cover,
                    )
                    if job_id:
                        self.store.transition(download_id, "queued", job_id=job_id)
                    else:
                        self.store.transition(download_id, "done")
            imported_is_video = imported.item.get("media_type") == "video"
        if imported_is_video:
            self._notify_video_imported(media_id)
        return result

    def _notify_video_imported(self, media_id: str) -> None:
        cb = getattr(self, "_on_video_imported", None)
        if not callable(cb) or not media_id:
            return
        try:
            cb(str(media_id))
        except Exception:
            log.debug("on_video_imported callback failed for %s", media_id, exc_info=True)

    def _list_all_downloads(self, statuses=None) -> list[DownloadJob]:
        store = self.store
        if statuses is not None:
            if _has_real_method(store, "list_all_by_statuses"):
                return list(store.list_all_by_statuses(statuses))
            if _has_real_method(store, "iter_by_statuses"):
                return list(store.iter_by_statuses(statuses))
            return store.list(statuses, limit=None)
        return store.list(limit=None)

    def _get_jobs_by_ids(self, job_ids) -> dict[str, dict]:
        ids = [jid for jid in dict.fromkeys(job_ids) if isinstance(jid, str) and jid]
        if not ids:
            return {}
        queue = self.controller.queue
        result: dict[str, dict] = {}
        used_batch = False
        if _has_real_method(queue, "get_jobs_by_ids"):
            result = dict(queue.get_jobs_by_ids(ids))
            used_batch = True
        else:
            conn = getattr(queue, "_conn", None)
            if isinstance(conn, sqlite3.Connection) and hasattr(queue, "_row_to_job"):
                lock = getattr(queue, "_lock", None)
                for start in range(0, len(ids), 500):
                    batch = ids[start:start + 500]
                    marks = ",".join("?" for _ in batch)
                    sql = f"SELECT * FROM jobs WHERE id IN ({marks})"
                    if lock is not None:
                        with lock:
                            rows = conn.execute(sql, batch).fetchall()
                    else:
                        rows = conn.execute(sql, batch).fetchall()
                    for row in rows:
                        job = queue._row_to_job(row)
                        result[job["id"]] = job
                used_batch = True
        if not used_batch:
            for jid in ids:
                job = queue.get_job(jid)
                if job is not None:
                    result[jid] = job
            return result
        # If a test monkeypatched queue.get_job on the instance (without patching
        # get_jobs_by_ids) to serve synthetic IDs not in SQLite, resolve only missing IDs.
        inst_dict = getattr(queue, "__dict__", None)
        if isinstance(inst_dict, dict) and "get_job" in inst_dict and "get_jobs_by_ids" not in inst_dict:
            for jid in ids:
                if jid not in result:
                    job = queue.get_job(jid)
                    if job is not None:
                        result[jid] = job
        return result

    def list(self, *, statuses=None, url: str | None = None, limit: int = 100) -> list[DownloadJob]:
        self.refresh_linked_jobs()
        rows = self.store.list(statuses, url=url, limit=limit)
        job_ids = [item["job_id"] for item in rows if item.get("job_id")]
        jobs_by_id = self._get_jobs_by_ids(job_ids) if job_ids else {}
        return [
            self._decorate_linked_job(
                item,
                linked=jobs_by_id.get(item["job_id"]) if item.get("job_id") else None,
            )
            for item in rows
        ]

    def get(self, download_id: str) -> DownloadJob | None:
        self.refresh_linked_jobs(download_id)
        item = self.store.get(download_id)
        return self._decorate_linked_job(item) if item else None

    def _decorate_linked_job(self, item: DownloadJob, *, linked: object = _UNSET) -> DownloadJob:
        """Expose stage snapshots without copying private queue paths or persisting them."""
        if linked is _UNSET:
            linked = self.controller.queue.get_job(item["job_id"]) if item.get("job_id") else None
        if not linked:
            return item
        decorated = dict(item)
        for name in ("body_enabled_snapshot", "title_enabled_snapshot"):
            if isinstance(linked.get(name), bool):
                decorated[name] = linked[name]
        for name in ("body_status", "title_status"):
            if linked.get(name) in {"pending", "running", "done", "skipped", "disabled", "cancelled", "failed"}:
                decorated[name] = linked[name]
        # 配额耗尽标记直达任务呈现层：用户必须知道整理未做的原因与去处。
        for name in ("body_quota_exceeded", "title_quota_exceeded"):
            if linked.get(name) is True:
                decorated[name] = True
        if linked.get("status") in {"done", "failed"}:
            label, failed = TaskNotifications.terminal_label(linked)
            decorated["transcription_label"] = label
            decorated["transcription_error"] = failed
        return decorated

    def cancel_submission(self, request_id: object) -> DownloadJob | None:
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id):
            raise DownloadAdapterError("invalid_client_request_id", "提交凭据格式无效")
        with self._submission_lock:
            self.store.cancel_client_request(request_id)
            item = self.store.find_by_client_request_id(request_id)
            return self.cancel(item["id"]) if item else None

    def cancel(self, download_id: str) -> DownloadJob:
        with self.controller.media_action_lock:
            item = self.store.get(download_id)
            if item and item.get("job_id"):
                self.controller.cancel_jobs([item["job_id"]])
            updated = self.store.request_cancel(download_id)
            if updated["status"] == "cancelled":
                self.release_cancelled_download(download_id)
            return updated

    def release_cancelled_download(self, download_id: str) -> None:
        self._discard_transient_session(download_id)
        self._discard_transient_media_hint(download_id)

    def record_browser_download_failure(
        self,
        download_id: str,
        *,
        browser_error: object = "",
        bytes_received: object = None,
        total_bytes: object = None,
        phase: object = "browser_download_interrupted",
        browser_detail: object = "",
    ) -> DownloadJob:
        with self.controller.media_action_lock:
            return self._record_browser_download_failure(
                download_id, browser_error=browser_error,
                bytes_received=bytes_received, total_bytes=total_bytes,
                phase=phase, browser_detail=browser_detail,
            )

    def _record_browser_download_failure(
        self,
        download_id: str,
        *,
        browser_error: object = "",
        bytes_received: object = None,
        total_bytes: object = None,
        phase: object = "browser_download_interrupted",
        browser_detail: object = "",
    ) -> DownloadJob:
        """Persist Chrome's interruption reason without retaining signed URLs."""
        current = self.store.get(download_id)
        if current is None:
            raise DownloadNotFoundError(download_id)
        if (current.get("downloaded_path") or current["status"] in ("done", "failed", "cancelled")
                or (current.get("error") or {}).get("code") == "douyin_recovery"):
            return current
        if current["options"].get("mode") != "browser" or current["status"] != "awaiting_browser":
            raise DownloadStateError("该任务不在等待浏览器下载")

        raw_code = str(browser_error or "").strip().upper()
        code = raw_code if raw_code in _CHROME_DOWNLOAD_ERRORS else "BROWSER_INTERRUPTED_UNKNOWN"
        message = _CHROME_DOWNLOAD_ERROR_MESSAGES.get(
            code, "Chrome 中断了下载，但没有返回可识别的原因。",
        )
        retryable = code in _RETRYABLE_CHROME_DOWNLOAD_ERRORS
        can_fallback = (
            current["options"].get("browser_fallback")
            and current["options"].get("fallback_stage") != "resolver"
            and code in {
                "NETWORK_FAILED", "NETWORK_TIMEOUT", "NETWORK_DISCONNECTED", "NETWORK_SERVER_DOWN",
                "SERVER_FAILED", "SERVER_NO_RANGE", "SERVER_BAD_CONTENT", "SERVER_UNAUTHORIZED",
                "SERVER_FORBIDDEN", "SERVER_UNREACHABLE", "SERVER_CONTENT_LENGTH_MISMATCH",
                "SERVER_CROSS_ORIGIN_REDIRECT", "BROWSER_INTERRUPTED_UNKNOWN",
            }
        )
        target_status = "cancelled" if code == "USER_CANCELED" else "awaiting_browser" if can_fallback else "failed"

        def safe_size(value: object) -> int | None:
            if isinstance(value, bool):
                return None
            try:
                number = int(value)
            except (TypeError, ValueError, OverflowError):
                return None
            return number if 0 <= number <= 2**53 - 1 else None

        received = safe_size(bytes_received)
        total = safe_size(total_bytes)
        phase_value = str(phase or "browser_download_interrupted")[:64]
        detail = str(browser_detail or "").strip()[:500]
        start_failure = phase_value == "browser_download_start"
        specific_failure = {
            "UNSUPPORTED_MEDIA_FORMAT": "unsupported_media_format",
            "BROWSER_DOWNLOAD_HISTORY_MISSING": "browser_download_history_missing",
        }.get(code)
        error = {
            "code": specific_failure or ("browser_download_start_failed" if start_failure else "browser_download_interrupted"),
            "message": (
                message if specific_failure else f"Chrome 未能启动下载：{detail or message}"
                if start_failure else f"Chrome 下载错误 {code}：{message}"
            ),
            "retryable": retryable,
            "diagnostic": {
                "channel": "chrome.downloads",
                "phase": phase_value,
                "browser_error": code,
                "browser_detail": detail,
                "bytes_received": received,
                "total_bytes": total,
            },
        }
        if can_fallback:
            error["diagnostic"]["fallback_pending"] = "browser" if len(current["options"].get("browser_attempted") or []) < 8 else "resolver"
        if target_status == "failed" and _both_channels_blocked(current, error):
            error["message"] = f"{error['message']} {_BOTH_CHANNELS_GUIDANCE}"
        return self.store.transition(
            download_id, target_status, error=error, cancel_requested=False,
            bytes_done=received or 0, bytes_total=total,
            options=_failure_options(current, error, "chrome.downloads"),
        )

    def record_extension_failure(
        self,
        *,
        url: str,
        title: str = "",
        event_id: str,
        phase: str,
        channel: str,
        code: str,
        message: str,
        diagnostic: dict | None = None,
        retryable: bool = False,
        task_id: str = "",
    ) -> DownloadJob:
        """Write extension-side failures into the same persistent task history.

        ``event_id`` makes extension retries idempotent. URL and error details are
        validated at the API boundary; this method retains only the submitted
        video page URL, never media URLs or browser credentials.
        """
        normalized = validate_supported_url(
            url,
            allow_any_url=bool(self.controller.settings.get("allow_any_url", False)),
        )
        if not isinstance(diagnostic, dict):
            diagnostic = {}
        error_diagnostic = dict(diagnostic)
        error_diagnostic.update({
            "event_id": event_id,
            "phase": phase,
            "channel": channel,
        })
        report = {
            "code": str(code or "extension_error")[:64],
            "message": str(message or "扩展未能完成视频下载。")[:500],
            "retryable": bool(retryable),
            "diagnostic": error_diagnostic,
        }

        with self._submission_lock, self.controller.media_action_lock:
            # A timed-out HTTP response may be retried after the server already
            # committed the first report. Find its durable event id before making
            # another row. The same pass resolves the URL match for receipt-less
            # reports (task_id empty or unknown): those arrive when the submit
            # response was lost while the task actually lives on, and must be
            # attached to that task instead of minting standalone failed rows —
            # one click can never grow extra failure records.
            matched_live = matched_finished = matched_failed = None
            conn = getattr(self.store, "_conn", None)
            if isinstance(conn, sqlite3.Connection) and hasattr(self.store, "_from_row"):
                lock = getattr(self.store, "_lock", None)
                sql = (
                    "SELECT * FROM download_jobs "
                    "WHERE error IS NOT NULL AND instr(error, ?) > 0 "
                    "ORDER BY requested_at DESC, id DESC"
                )
                if lock is not None:
                    with lock:
                        event_rows = conn.execute(sql, (event_id,)).fetchall()
                else:
                    event_rows = conn.execute(sql, (event_id,)).fetchall()
                for raw_row in event_rows:
                    existing = self.store._from_row(raw_row)
                    existing_error = existing.get("error") or {}
                    existing_diag = existing_error.get("diagnostic") or {}
                    if existing_diag.get("event_id") == event_id:
                        return existing
                    if any(
                        isinstance(item, dict) and (
                            item.get("event_id") == event_id
                            or (isinstance(item.get("diagnostic"), dict) and item["diagnostic"].get("event_id") == event_id)
                        )
                        for item in existing_error.get("incident_reports", [])
                    ):
                        return existing
                if not task_id:
                    for existing in self.store.list(url=normalized, limit=None):
                        if existing.get("url") != normalized:
                            continue
                        existing_status = existing.get("status")
                        if existing_status in {"done", "cancelled"}:
                            matched_finished = matched_finished or existing
                        elif existing_status == "failed":
                            matched_failed = matched_failed or existing
                        else:
                            matched_live = existing
                            break
            else:
                for existing in self._list_all_downloads():
                    existing_error = existing.get("error") or {}
                    existing_diag = existing_error.get("diagnostic") or {}
                    if existing_diag.get("event_id") == event_id:
                        return existing
                    if any(
                        isinstance(item, dict) and (
                            item.get("event_id") == event_id
                            or (isinstance(item.get("diagnostic"), dict) and item["diagnostic"].get("event_id") == event_id)
                        )
                        for item in existing_error.get("incident_reports", [])
                    ):
                        return existing
                    if task_id or existing.get("url") != normalized:
                        continue
                    existing_status = existing.get("status")
                    if existing_status in {"done", "cancelled"}:
                        matched_finished = matched_finished or existing
                    elif existing_status == "failed":
                        matched_failed = matched_failed or existing
                    else:
                        # list() is newest-first: the first live task for this URL wins.
                        matched_live = existing
                        break

            current = self.store.get(task_id) if task_id else None
            if current and (current.get("downloaded_path") or current.get("status") in {"done", "cancelled"}):
                return current
            if current and current.get("status") == "failed":
                previous = current.get("error") or {}
                reports = list(previous.get("incident_reports") or [])
                reports.append(report)
                previous["incident_reports"] = reports[-10:]
                previous_diag = dict(previous.get("diagnostic") or {})
                previous_diag["additional_report_count"] = len(previous["incident_reports"])
                previous["diagnostic"] = previous_diag
                return self.store.transition(task_id, "failed", error=previous)

            if current:
                # startBrowserDownload's generic incident can arrive after its
                # dedicated failure report, or after the next transfer started.
                # An uncorrelated report cannot terminate that active transfer.
                if (phase == "browser_download_start" and current["status"] == "awaiting_browser"
                        and current["options"].get("mode") == "browser"
                        and not current["options"].get("failure_history")):
                    return self._record_browser_download_failure(
                        task_id, phase=phase, browser_detail=message,
                    )
                return current

            if current is None:
                if matched_live:
                    # The live task owns its own failure path; a receipt-less
                    # report describes the same submission and must not kill it.
                    return matched_live
                if matched_finished:
                    return matched_finished
                if matched_failed:
                    previous = matched_failed.get("error") or {}
                    reports = list(previous.get("incident_reports") or [])
                    reports.append(report)
                    previous["incident_reports"] = reports[-10:]
                    previous_diag = dict(previous.get("diagnostic") or {})
                    previous_diag["additional_report_count"] = len(previous["incident_reports"])
                    previous["diagnostic"] = previous_diag
                    return self.store.transition(matched_failed["id"], "failed", error=previous)
                platform = detect_platform(normalized)
                item = self.store.create(
                    normalized,
                    str(title or "")[:240],
                    platform,
                    {
                        "quality": "best-available",
                        "audio_only": False,
                        "transcribe_after_download": False,
                        "language": "zh",
                        "mode": "browser",
                    },
                )
                task_id = item["id"]
                current = self.store.transition(task_id, "resolving")
            return self.store.transition(task_id, "failed", error=report, cancel_requested=False)

    def request_douyin_recovery(self, download_id: str) -> DownloadJob:
        """Arm one explicit retry. Neither startup nor a reconnect scans failed history."""
        with self._submission_lock, self.controller.media_action_lock:
            item = self.store.get(download_id)
            if item is None:
                raise DownloadNotFoundError(download_id)
            if (item["status"] == "awaiting_browser"
                    and (item.get("error") or {}).get("code") == "douyin_recovery"):
                return item
            video_id = douyin_recovery_video(item)
            if item["status"] != "failed" or not video_id:
                raise DownloadStateError("该任务无法恢复视频下载")
            if any(douyin_recovery_video(other) == video_id
                   and download_variant(other["options"]) == download_variant(item["options"])
                   for other in self.store.list(_DEDUP_ACTIVE_STATUSES, limit=None)):
                raise DownloadStateError("同一视频正在下载")
            options = _failure_options(item, item.get("error") or {}, "desktop_retry")
            self._discard_transient_session(download_id)
            self._discard_transient_media_hint(download_id)
            return self.store.transition(
                download_id, "awaiting_browser", expected_status="failed",
                options=options, error=_recovery_error("capture"), progress=0.0,
                bytes_done=0, bytes_total=None, cancel_requested=False,
            )

    def continue_douyin_recovery(
        self, download_id: str, *, recovery_id: str, video_id: str, action: str,
        media_candidates: object | None = None,
    ) -> tuple[DownloadJob, bool]:
        """Claim at most one background lookup, then accept only a matching local transfer."""
        with self._submission_lock, self.controller.media_action_lock:
            item = self.store.get(download_id)
            if not item:
                raise DownloadNotFoundError(download_id)
            diagnostic = (item.get("error") or {}).get("diagnostic") or {}
            phase = diagnostic.get("recovery_stage")
            if (item["status"] != "awaiting_browser" or item.get("cancel_requested")
                    or not recovery_id or recovery_id != diagnostic.get("recovery_id")
                    or not video_id or video_id != douyin_recovery_video(item)
                    or phase not in ("capture", "verify")):
                return item, False
            if action == "claim":
                if phase != "capture":
                    return item, False
                # Commit the one-shot before opening a muted background tab.
                # After an interrupted lookup a visible original page still works.
                return self.store.transition(
                    download_id, "awaiting_browser", expected_status="awaiting_browser",
                    error=_recovery_error("verify"),
                ), True
            if action != "resume" or phase != "verify":
                return item, False
            options = item["options"]
            blocked = set(options.get("rejected_media") or []) | set(options.get("browser_attempted") or [])
            fresh = _fresh_local_candidates(media_candidates, blocked)
            # Keep the task identity, download variant, ASR intent and receipts.
            # A recovery may never start another Chrome download.
            remaining = int(diagnostic.get("recovery_remaining", 1))
            if remaining <= 0:
                return item, False
            item = self.store.transition(
                download_id, "received", expected_status="awaiting_browser",
                error=_recovery_error("local", remaining - 1), options={**options, "mode": "local"},
                progress=0.0, bytes_done=0, bytes_total=None,
            )
            with self._session_lock:
                self._transient_media_hints[download_id] = tuple(fresh)
            self._wake.set()
            return item, True

    def continue_fallback(
        self, download_id: str, *, stage: str, media_url: str = "",
        media_candidates: object | None = None, session_cookies: object | None = None,
    ) -> DownloadJob:
        """Continue an authorized browser handoff without creating another row."""
        with self._submission_lock:
            item = self.store.get(download_id)
            if item is None:
                raise DownloadNotFoundError(download_id)
            pending = (item.get("error") or {}).get("diagnostic", {}).get("fallback_pending")
            if item["status"] in {"done", "cancelled"} or (item["status"] == "awaiting_browser" and not pending):
                return item  # A duplicate handoff never restarts Chrome.
            if item["status"] != "awaiting_browser" or pending not in {"browser", "resolver"}:
                raise DownloadStateError("该任务没有待接续的下载通道")
            if stage not in {"browser", "resolver", "refresh"} or (pending == "resolver" and stage != "resolver"):
                raise DownloadStateError("下载通道顺序无效")
            options = dict(item["options"])
            if stage == "refresh":
                # One new set of signed URLs, still owned by the original task.
                # Never store signed URLs in the job, or send cookies to a CDN.
                if not item["error"]["diagnostic"].get("can_refresh_media") or options.get("fallback_stage"):
                    raise DownloadStateError("该任务没有待更新的媒体地址")
                if session_cookies is not None:
                    raise DownloadAdapterError("invalid_media_url", "需要 1 到 8 条新的媒体地址")
                fresh = _fresh_local_candidates(media_candidates, set(options.get("rejected_media") or []))
                options.update(mode="local", fallback_stage="refresh")
                item = self.store.transition(download_id, "received", options=options, error=None,
                                             progress=0.0, bytes_done=0, bytes_total=None)
                with self._session_lock:
                    self._transient_media_hints[download_id] = tuple(fresh)
                self._wake.set()
                return item
            if stage == "browser":
                candidates = media_candidates if media_candidates is not None else [media_url]
                if not isinstance(candidates, list) or len(candidates) > 8:
                    raise DownloadAdapterError("invalid_media_url", "浏览器媒体候选地址数量无效")
                attempted = set(options.get("browser_attempted") or [])
                rejected = set(options.get("rejected_media") or [])
                selected = ""
                for candidate in candidates:
                    if not isinstance(candidate, str) or len(candidate) > 4096 or not is_browser_download_url(candidate):
                        raise DownloadAdapterError("invalid_media_url", "浏览器媒体候选地址无效")
                    if hashlib.sha256(candidate.encode("utf-8")).hexdigest() not in attempted | rejected and not selected:
                        selected = candidate
                if not selected or len(attempted) >= 8:
                    error = dict(item.get("error") or {})
                    diagnostic = dict(error.get("diagnostic") or {})
                    diagnostic["fallback_pending"] = "resolver"
                    error["diagnostic"] = diagnostic
                    return self.store.transition(download_id, "awaiting_browser", error=error)
                media_url = selected
            options.update(mode="browser" if stage == "browser" else "local", fallback_stage=stage)
            self._discard_transient_session(download_id)
            session = sanitize_douyin_session_cookies(session_cookies) if session_cookies is not None else ()
            self._discard_transient_media_hint(download_id)
            changes = dict(options=options, error=None, progress=0.0, bytes_done=0, bytes_total=None)
            if stage == "browser":
                item = self._reserve_browser_job(download_id, **changes)
                return self._resolve_browser_job(item, media_url=media_url, session=session)
            item = self.store.transition(download_id, "received", **changes)
            if session:
                with self._session_lock:
                    self._transient_sessions[download_id] = session
            self._wake.set()
            return item

    def finish_fallback(self, download_id: str, *, message: str = "") -> DownloadJob:
        item = self.store.get(download_id)
        if item is None:
            raise DownloadNotFoundError(download_id)
        if item["status"] != "awaiting_browser" or not (item.get("error") or {}).get("diagnostic", {}).get("fallback_pending"):
            return item
        error = dict(item.get("error") or {})
        diagnostic = dict(error.get("diagnostic") or {})
        diagnostic.pop("fallback_pending", None)
        error.update(code="download_channels_exhausted", message=_safe_resolver_error(message or error.get("message") or "可用下载通道均未成功，请在任务详情查看原因。"), retryable=True, diagnostic=diagnostic)
        self._discard_transient_session(download_id)
        self._discard_transient_media_hint(download_id)
        return self.store.transition(download_id, "failed", error=error)

    def retry(self, download_id: str) -> DownloadJob:
        current = self.store.get(download_id)
        if current is None:
            raise DownloadNotFoundError(download_id)
        if current["options"].get("mode") == "browser":
            if current["status"] != "failed":
                raise DownloadStateError("只有可重试的失败下载才能重试")
            with self._submission_lock:
                self.store.retry(download_id)
                retried = self._reserve_browser_job(download_id)
            return self._resolve_browser_job(retried)
        item = self.store.retry(download_id)
        self._wake.set()
        return item

    def _reserve_browser_job(self, download_id: str, **changes) -> DownloadJob:
        # Startup recovery may only reclaim a resolving row after its request exits.
        with self._lifecycle_lock:
            item = self.store.transition(download_id, "resolving", **changes)
            self._browser_resolutions += 1
            return item

    def _resolve_browser_job(
        self, item: DownloadJob, *, media_url: str = "", session: tuple[dict[str, object], ...] = (),
    ) -> DownloadJob:
        try:
            return self._resolve_browser_url(item, media_url, session)
        finally:
            self._erase_session(session)
            with self._lifecycle_lock:
                self._browser_resolutions -= 1

    def _resolve_browser_url(
        self, item: DownloadJob, media_url: str, session: tuple[dict[str, object], ...],
    ) -> DownloadJob:
        """Resolve a direct URL synchronously and wait for the browser download."""
        download_id = item["id"]
        if item["platform_hint"] != "douyin":
            self._fail(
                download_id, "unsupported_browser_download",
                "浏览器直提目前仅支持抖音当前视频", retryable=False,
            )
            error = DownloadAdapterError(
                "unsupported_browser_download",
                "浏览器直提目前仅支持抖音当前视频",
            )
            error.download_id = download_id
            raise error
        # The request owns this session before handoff and can outlive worker shutdown.
        try:
            if media_url:
                resolved = self._browser_media_hint(item, media_url)
            else:
                quality_args = {}
                if "quality" in inspect.signature(self.adapter.resolve).parameters:
                    quality_args["quality"] = download_variant(item["options"])
                resolved = self.adapter.resolve(
                    item["url"],
                    **quality_args,
                    referer=str(item["options"].get("referer", "")),
                    user_agent=str(item["options"].get("user_agent", "")),
                    session_cookies=session,
                    js_runtime_path=str(
                        self.controller.settings.get("js_runtime_path") or ""
                    ),
                    proxy_policy=str(
                        self.controller.settings.get("download_proxy_policy") or "auto"
                    ),
                    proxy_url=str(
                        self.controller.settings.get("download_proxy_url") or ""
                    ),
                )
            if not isinstance(resolved, dict):
                raise DownloadAdapterError(
                    "resolve_failed", "解析结果无效", retryable=True,
                )
            download_url = str(resolved.get("download_url") or "")
            if not is_browser_download_url(download_url):
                raise DownloadAdapterError(
                    "resolve_failed",
                    "解析结果不是可直提的媒体地址；请回到视频页面重新提交",
                    retryable=True,
                )
            filename = sanitize_download_filename(
                str(resolved.get("filename") or ""), fallback="douyin-video",
            )
            raw_headers = resolved.get("headers")
            safe_headers: dict[str, str] = {}
            if isinstance(raw_headers, dict):
                for name, value in raw_headers.items():
                    if str(name).lower() == "accept":
                        safe_headers[str(name)] = str(value)[:2048]
            with self.controller.media_action_lock:
                current = self.store.get(download_id)
                if current is None or current["status"] == "cancelled" or current.get("cancel_requested"):
                    raise DownloadCancelled()
                options = dict(current["options"])
                attempted = list(options.get("browser_attempted") or [])
                fingerprint = hashlib.sha256(download_url.encode("utf-8")).hexdigest()
                if fingerprint not in attempted:
                    attempted.append(fingerprint)
                options["browser_attempted"] = attempted[-8:]
                current = self.store.transition(download_id, "awaiting_browser", options=options)
            current["browser_download"] = {
                "download_url": download_url,
                "filename": filename,
                "headers": safe_headers,
            }
            return current
        except DownloadCancelled:
            raise
        except DownloadAdapterError as exc:
            if item["options"].get("browser_fallback") and item["options"].get("fallback_stage") != "resolver":
                return self.store.transition(download_id, "awaiting_browser", error={
                    "code": exc.code, "message": _safe_resolver_error(exc.message), "retryable": exc.retryable,
                    "diagnostic": {"fallback_pending": "resolver", "channel": "desktop_resolver", "phase": "media_resolution"},
                })
            self.store.transition(download_id, "failed", error={
                "code": exc.code, "message": exc.message[:500],
                "retryable": exc.retryable,
                "diagnostic": {
                    "phase": "media_resolution",
                    "channel": "desktop_resolver",
                    "error_type": type(exc).__name__,
                },
            })
            exc.download_id = download_id
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {_safe_resolver_error(exc)}"
            if item["options"].get("browser_fallback") and item["options"].get("fallback_stage") != "resolver":
                return self.store.transition(download_id, "awaiting_browser", error={
                    "code": "resolve_failed", "message": message, "retryable": True,
                    "diagnostic": {"fallback_pending": "resolver", "phase": "media_resolution", "channel": "desktop_resolver"},
                })
            self.store.transition(download_id, "failed", error={
                "code": "resolve_failed", "message": message[:500],
                "retryable": True,
                "diagnostic": {
                    "phase": "media_resolution",
                    "channel": "desktop_resolver",
                    "error_type": type(exc).__name__,
                },
            })
            error = DownloadAdapterError("resolve_failed", message, retryable=True)
            error.download_id = download_id
            raise error from exc

    @staticmethod
    def _browser_media_hint(item: DownloadJob, media_url: str) -> dict[str, str]:
        """Turn an extension-observed player URL into the browser-handoff contract."""
        if not is_browser_download_url(media_url):
            raise DownloadAdapterError(
                "invalid_media_url",
                "浏览器提供的媒体地址不受支持，请刷新页面后重试",
                retryable=False,
            )
        return {
            "download_url": media_url,
            "filename": f"{sanitize_download_filename(str(item.get('title') or ''), fallback='douyin-video')}.mp4",
            "headers": {"Accept": "video/*,audio/*,application/octet-stream;q=0.9,*/*;q=0.8"},
        }

    def refresh_linked_jobs(self, only_id: str | None = None) -> None:
        items = (
            [self.store.get(only_id)]
            if only_id
            else self._list_all_downloads(("queued", "transcribing"))
        )
        candidates = [
            item for item in items
            if item and item.get("job_id") and item["status"] in ("queued", "transcribing")
        ]
        if not candidates:
            return
        jobs_by_id = self._get_jobs_by_ids(item["job_id"] for item in candidates)
        status_map = {
            "queued": "queued", "retryable": "queued", "running": "transcribing",
            "done": "done", "failed": "failed", "cancelled": "cancelled",
        }
        for item in candidates:
            linked = jobs_by_id.get(item["job_id"])
            if not linked:
                continue
            target = status_map.get(linked["status"])
            if target == "failed" and item.get("downloaded_path") and Path(item["downloaded_path"]).is_file():
                # ASR failure is carried by the linked transcription job. Do not
                # discard the successful download or suggest fetching it again.
                target = "done"
            if target and target != item["status"]:
                changes = {}
                if target == "failed":
                    error = linked.get("error") or {}
                    changes["error"] = {
                        "code": error.get("code", "transcription_failed"),
                        "message": error.get("message", "转写失败")[:500],
                        "retryable": linked["status"] == "retryable",
                    }
                with self.controller.media_action_lock:
                    current = self.store.get(item["id"])
                    if current and current.get("job_id") == item["job_id"] and current["status"] == item["status"]:
                        self.store.transition(item["id"], target, expected_status=item["status"], **changes)

    def sweep_stale_pending(self) -> list[str]:
        """悬挂在浏览器等待态的任务按设置限期自动判失败（先生 2026-10-25）。

        download_pending_timeout_minutes 只限制等待浏览器接续的时长，
        与转写休眠、页面缓存时长和签名视频地址的实际有效期相互独立。
        """
        try:
            minutes = int(self.controller.settings.get("download_pending_timeout_minutes") or 120)
        except (TypeError, ValueError):
            minutes = 120
        minutes = min(max(minutes, 5), 1440)
        cutoff = datetime.now() - timedelta(minutes=minutes)
        error = {
            "code": "download_pending_timeout",
            "message": (
                f"等待浏览器超过 {minutes} 分钟，任务已停止。请确认扩展已连接并重试。"
                "如果视频地址已失效，请收藏该视频，刷新页面，等画面加载后重新下载。"
                "等待时限可在「设置 → 数据 → 下载」中调整。"
            ),
            "retryable": True,
        }
        swept: list[str] = []
        while not self._stop.is_set():
            expired = self.store.expire_pending_batch(cutoff.isoformat(), error)
            if not expired:
                break
            swept.extend(expired)
        return swept

    def retry_vpn_blocked_tasks(self, *, max_age_hours: float = 48.0, limit: int = 20) -> list[str]:
        """代理关闭后统一重下（先生 2026-11-19）：收集带 vpn_tunnel 证据的
        终态失败任务回队。限 48h 内、每任务 vpn_auto_retries 封顶 3 次，
        防止 VPN 反复开关造成下载风暴。"""
        cutoff = datetime.now() - timedelta(hours=max_age_hours)
        retried: list[str] = []
        for row in self._list_all_downloads(("failed",)):
            error = row.get("error") or {}
            if not (error.get("diagnostic") or {}).get("vpn_tunnel"):
                continue
            try:
                requested = datetime.fromisoformat(str(row.get("requested_at") or ""))
            except ValueError:
                continue
            if requested < cutoff:
                continue
            options = dict(row.get("options") or {})
            if int(options.get("vpn_auto_retries") or 0) >= 3:
                continue
            try:
                self.store.retry(row["id"])
            except (DownloadNotFoundError, DownloadStateError):
                continue
            options["vpn_auto_retries"] = int(options.get("vpn_auto_retries") or 0) + 1
            self.store.transition(row["id"], "received", options=options)
            retried.append(row["id"])
            if len(retried) >= limit:
                break
        if retried:
            log.info("vpn tunnel cleared: auto-retried %d blocked downloads %s", len(retried), retried)
        return retried

    def _has_recent_vpn_failed(self, *, hours: int = 48) -> bool:
        store = self.store
        if _has_real_method(store, "has_recent_vpn_failed"):
            return bool(store.has_recent_vpn_failed(hours=hours))
        cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        conn = getattr(store, "_conn", None)
        if isinstance(conn, sqlite3.Connection):
            lock = getattr(store, "_lock", None)
            sql = (
                "SELECT 1 FROM download_jobs "
                "WHERE status='failed' AND requested_at >= ? "
                "AND error IS NOT NULL AND coalesce(json_extract(error, '$.diagnostic.vpn_tunnel'), '') <> '' "
                "AND coalesce(json_extract(options, '$.vpn_auto_retries'), 0) < 3 "
                "LIMIT 1"
            )
            if lock is not None:
                with lock:
                    return conn.execute(sql, (cutoff,)).fetchone() is not None
            return conn.execute(sql, (cutoff,)).fetchone() is not None
        cutoff_dt = datetime.now() - timedelta(hours=hours)
        for row in self._list_all_downloads(("failed",)):
            error = row.get("error") or {}
            if not (error.get("diagnostic") or {}).get("vpn_tunnel"):
                continue
            try:
                requested = datetime.fromisoformat(str(row.get("requested_at") or ""))
            except ValueError:
                continue
            if requested < cutoff_dt:
                continue
            options = row.get("options") or {}
            if int(options.get("vpn_auto_retries") or 0) >= 3:
                continue
            return True
        return False

    def _probe_vpn_state(self) -> None:
        """每 60s（休眠收束时 300s）探一次隧道状态；仅在存在近 48h 待重下
        VPN 拦截任务时才检测系统隧道，避免闲置时周期性冷启 PowerShell。"""
        now = time.monotonic()
        interval = 300.0 if self._standby else 60.0
        if now - self._vpn_probe_at < interval:
            return
        self._vpn_probe_at = now
        if not self._has_recent_vpn_failed(hours=48):
            return
        if not active_vpn_tunnel():
            self.retry_vpn_blocked_tasks()

    def wake(self) -> None:
        """Wake the download loop immediately when new work or retry arrives."""
        self._standby = False
        self._wake.set()

    def set_standby(self, enabled: bool) -> None:
        """Toggle low-frequency idle standby without dropping instant wake on submit."""
        previous = self._standby
        self._standby = bool(enabled)
        if previous and not self._standby:
            self._wake.set()

    def _loop(self) -> None:
        backoff = 0.1
        try:
            max_downloads = max(1, min(8, int(self.controller.settings.get("download_concurrency") or 3)))
        except (TypeError, ValueError):
            max_downloads = 3
        slots = threading.Semaphore(max_downloads)

        def _execute_item(job_item: DownloadJob) -> None:
            try:
                # 下载期间机器休眠会让任务无声挂起（用户视角=软件卡死）；
                # 持线程级执行锁直到本任务收敛（含导入与转写入队）。
                with keep_awake(f"download:{job_item['id']}"):
                    self._run_one(job_item)
            except Exception:
                log.exception("download task crashed: %s", job_item.get("id"))
            finally:
                slots.release()
                self._wake.set()

        with ThreadPoolExecutor(max_workers=max_downloads, thread_name_prefix="foilpage-dl") as pool:
            while not self._stop.is_set():
                # Handoff waits for a paired extension, not for a fixed wall-clock
                # deadline. Browser channels are bounded by attempted candidate hashes;
                # a temporary offline browser/service must not consume those attempts.
                now = time.monotonic()
                sweep_interval = 120.0 if self._standby else 30.0
                if not self._stale_sweep_at or now - self._stale_sweep_at >= sweep_interval:
                    self._stale_sweep_at = now
                    try:
                        self.sweep_stale_pending()
                    except Exception:
                        log.exception("stale pending sweep failed")
                try:
                    self._probe_vpn_state()
                except Exception:
                    log.exception("vpn state probe failed")
                if self.dispatch_desktop_link is not None:
                    try:
                        self.dispatch_desktop_link()
                    except Exception:
                        log.exception("desktop link dispatch deferred")
                if not slots.acquire(timeout=0.5):
                    continue
                if self._stop.is_set():
                    slots.release()
                    break
                try:
                    with self._submission_lock:
                        item = self.store.claim_next()
                except DownloadClaimBusy:
                    slots.release()
                    self._stop.wait(backoff)
                    backoff = min(2.0, backoff * 2)
                    continue
                except Exception:
                    slots.release()
                    raise
                backoff = 0.1
                if item is None:
                    slots.release()
                    wait_seconds = 30.0 if self._standby else 1.5
                    self._wake.wait(wait_seconds)
                    self._wake.clear()
                    continue
                self._standby = False
                if max_downloads <= 1:
                    _execute_item(item)
                else:
                    pool.submit(_execute_item, item)

    def _run_one(self, item: DownloadJob) -> None:
        download_id = item["id"]
        download_dir = Path(item["options"].get("managed_download_root") or self.controller.settings["download_dir"]).expanduser().resolve()
        try:
            download_dir.mkdir(parents=True, exist_ok=True)
            # TASK-8.18：图集任务——签名图片直链逐张下载（取证④：无 Referer/
            # Cookie 门禁），不经媒体提示与浏览器授权链，须在授权检查前分流。
            if item["options"].get("gallery_images"):
                self.store.transition(download_id, "downloading", progress=0.0)

                def cancelled() -> bool:
                    return self._stop.is_set() or self.store.is_cancel_requested(download_id)

                def progress(done: int, total: int | None) -> None:
                    value = min(1.0, done / total) if total else 0.0
                    self.store.transition(
                        download_id, "downloading", progress=value,
                        bytes_done=max(0, done), bytes_total=total,
                    )

                self._run_gallery_images(download_id, item, download_dir, cancelled, progress)
                return
            session_cookies = self._transient_session(download_id)
            media_hints = self._transient_media_hints_for(download_id)
            # A captured player URL is CDN-signed (Referer-guarded, not cookie-
            # guarded — verified against douyinvod directly), so it downloads
            # without any browser login state. Douyin cookies are only demanded
            # when yt-dlp must resolve the page itself.
            if (item["platform_hint"] == "douyin" and not session_cookies and not media_hints
                    and not is_direct_media_url(item["url"])):
                if (item["options"].get("desktop_page") and not item["options"].get("fallback_stage")
                        and (item.get("error") or {}).get("code") != "douyin_recovery"):
                    # A process restart lost the one-shot material after acceptance.
                    # Request fresh material on the same task, never store it.
                    with self.controller.media_action_lock:
                        if self.store.is_cancel_requested(download_id):
                            raise DownloadCancelled()
                        self.store.transition(download_id, "awaiting_browser", error=self.store.desktop_waiting())
                    return
                raise DownloadAdapterError(
                    "authorization_required",
                    "抖音下载需要在视频页面重新授权；FoilPage 不会保存浏览器登录态。",
                )
            settings = self.controller.settings
            proxy_policy = str(settings.get("download_proxy_policy") or "auto")
            proxy_url = str(settings.get("download_proxy_url") or "")
            minimum_free = float(settings.get("download_min_free_gib", 5.0))
            free_bytes = shutil.disk_usage(download_dir).free
            if free_bytes < minimum_free * (1024 ** 3):
                raise DownloadAdapterError(
                    "insufficient_disk_space",
                    f"下载目录剩余空间不足，需要至少保留 {minimum_free:g} GiB",
                    retryable=True,
                )
            self.store.transition(download_id, "downloading", progress=0.0)

            def cancelled() -> bool:
                return self._stop.is_set() or self.store.is_cancel_requested(download_id)

            def progress(done: int, total: int | None) -> None:
                value = min(1.0, done / total) if total else 0.0
                self.store.transition(
                    download_id, "downloading", progress=value,
                    bytes_done=max(0, done), bytes_total=total,
                )

            # TASK-8.17：云开关（client-config covers_enabled）与本地设置
            # 双门控；抖音任务的专用封面地址优先于 extractor 缩略图。
            wants_cover = (
                bool(settings.get("download_covers", True))
                and self._covers_cloud_enabled()
                and not str(item["options"].get("cover_url") or "")
            )

            variant = download_variant(item["options"])

            def adapter_download(target_url: str) -> Path:
                dl_kwargs = {
                    "audio_only": bool(item["options"]["audio_only"]) or item["options"].get("quality") == "audio-only",
                    "rate_limit_bps": int(settings.get("download_rate_limit_kib", 0)) * 1024 or None,
                    "referer": str(item["options"].get("referer") or item["url"]),
                    "user_agent": str(item["options"].get("user_agent", "")),
                    "session_cookies": session_cookies,
                    "progress": progress,
                    "cancel_check": cancelled,
                    "js_runtime_path": str(settings.get("js_runtime_path") or ""),
                    "proxy_policy": proxy_policy,
                    "proxy_url": proxy_url,
                    "with_cover": wants_cover,
                }
                params = inspect.signature(self.adapter.download).parameters
                if isinstance(self.adapter, YtDlpAdapter) or "quality" in params:
                    dl_kwargs["quality"] = str(item["options"].get("quality") or "best-available")
                if isinstance(self.adapter, YtDlpAdapter) or "ffmpeg_path" in params:
                    dl_kwargs["ffmpeg_path"] = str(settings.get("ffmpeg_path") or "")
                if isinstance(self.adapter, YtDlpAdapter) or "with_subtitles" in params:
                    dl_kwargs["with_subtitles"] = bool(settings.get("subtitle_anchor_enabled", True))
                return self.adapter.download(target_url, download_dir, **dl_kwargs)

            if media_hints:
                def download_media_hint(hint: str) -> Path:
                    if is_hls_media_url(hint):
                        # HLS 主清单交给 yt-dlp 分片下载，不能当单文件保存。
                        return adapter_download(hint)
                    if is_play_endpoint_url(hint) and not session_cookies:
                        raise DownloadAdapterError(
                            "media_forbidden",
                            "该播放地址需要浏览器登录态",
                            retryable=False,
                        )
                    try:
                        return download_direct_media(
                            hint, download_dir,
                            quality=variant,
                            ffmpeg_path=str(settings.get("ffmpeg_path") or ""),
                            allow_single_stream_fallback=True,
                            referer=str(item["options"].get("referer") or item["url"]),
                            user_agent=str(item["options"].get("user_agent", "")),
                            session_cookies=session_cookies,
                            rate_limit_bps=int(settings.get("download_rate_limit_kib", 0)) * 1024 or None,
                            progress=progress,
                            cancel_check=cancelled,
                            proxy_route=proxy_route_for_platform(
                                "douyin", policy=proxy_policy, custom_url=proxy_url,
                            ),
                        )
                    except DownloadAdapterError as exc:
                        # 签名播放地址可能跳转到 HLS；清单与分片交给 yt-dlp。
                        if exc.code != "hls_redirect":
                            raise
                        return adapter_download(getattr(exc, "final_url", "") or hint)

                last_candidate_error: DownloadAdapterError | None = None
                media_path = None
                for hint in media_hints:
                    if cancelled():
                        raise DownloadCancelled()
                    try:
                        media_path = download_media_hint(hint)
                        break
                    except DownloadAdapterError as exc:
                        if exc.code not in {
                            "media_forbidden", "media_http_error", "media_not_video",
                            "media_empty", "media_download_failed", "media_redirect_denied",
                            "audio_extract_failed",
                        }:
                            raise
                        last_candidate_error = exc
                if media_path is None:
                    # A valid one-shot session opens a distinct page-extractor
                    # channel after every observed stream has been exhausted.
                    if session_cookies:
                        media_path = adapter_download(item["url"])
                    elif last_candidate_error is not None:
                        raise last_candidate_error
                    if media_path is None:
                        raise DownloadAdapterError(
                            "media_download_failed", "所有抖音媒体候选地址均不可用",
                        )
            elif is_direct_media_url(item["url"]):
                media_path = download_direct_media(
                    item["url"], download_dir,
                    quality=variant,
                    ffmpeg_path=str(settings.get("ffmpeg_path") or ""),
                    referer=str(item["options"].get("referer", "")),
                    user_agent=str(item["options"].get("user_agent", "")),
                    session_cookies=session_cookies,
                    rate_limit_bps=int(settings.get("download_rate_limit_kib", 0)) * 1024 or None,
                    progress=progress,
                    cancel_check=cancelled,
                    proxy_route=proxy_route_for_platform(
                        detect_platform(item["url"]), policy=proxy_policy, custom_url=proxy_url,
                    ),
                )
            else:
                media_path = adapter_download(item["url"])
            # The extractor has finished using the one-shot session. Drop it
            # before importing or queuing, which cannot require credentials.
            self._discard_transient_session(download_id)
            if cancelled():
                raise DownloadCancelled()
            # 封面取回/落位在媒体锁外完成（网络动作不占锁），失败不阻断。
            cover_path = self._fetch_task_cover(dict(item["options"]), media_path)
            imported_video_id = ""
            with self.controller.media_action_lock:
                if cancelled():
                    raise DownloadCancelled()
                # A second click may have upgraded the task while it transferred.
                options = self.store.get(download_id)["options"]
                imported = self.controller.import_files([str(media_path)])[0]
                media_id = imported.item["id"]
                if imported.item.get("media_type") == "video":
                    imported_video_id = media_id
                self.store.transition(
                    download_id, "imported", progress=1.0,
                    bytes_done=media_path.stat().st_size,
                    bytes_total=media_path.stat().st_size,
                    downloaded_path=str(media_path), media_id=media_id,
                    options={**options, "download_content_sha256": imported.item["content_sha256"]},
                    cover_path=cover_path, error=None,
                )
                if not options["transcribe_after_download"]:
                    self.store.transition(download_id, "done")
                else:
                    queued = self.controller.enqueue_media([media_id])
                    linked_id = queued.created[0] if queued.created else self._active_job_for_media(media_id)
                    if not linked_id:
                        raise DownloadAdapterError("queue_conflict", "媒体已存在但无法关联转写任务")
                    self.store.transition(download_id, "queued", job_id=linked_id)
            if imported_video_id:
                self._notify_video_imported(imported_video_id)
        except DownloadCancelled:
            current = self.store.get(download_id)
            if current and current["status"] != "cancelled":
                if self._stop.is_set() and not current.get("cancel_requested"):
                    self.store.transition(download_id, "received", progress=0.0)
                else:
                    self.store.transition(download_id, "cancelled", cancel_requested=False)
        except DownloadAdapterError as exc:
            self._fail(download_id, exc.code, exc.message, exc.retryable)
        except Exception as exc:
            self._fail(download_id, "download_failed", f"{type(exc).__name__}: {_safe_resolver_error(exc)}", True)
        finally:
            current = self.store.get(download_id)
            if not current or current.get("downloaded_path") or current["status"] in ("done", "failed", "cancelled"):
                self._discard_transient_session(download_id)
                self._discard_transient_media_hint(download_id)

    GALLERY_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})

    def _sanitize_gallery_images(self, gallery_images: object) -> list[list[str]]:
        """图集载荷清洗：形状硬校验＋图片域白名单（与封面同口径）。"""
        if not isinstance(gallery_images, list) or not 1 <= len(gallery_images) <= 60:
            raise DownloadAdapterError("invalid_gallery", "图集地址数量无效（1-60 张）")
        cleaned: list[list[str]] = []
        for row in gallery_images:
            if not isinstance(row, list) or not 1 <= len(row) <= 8:
                raise DownloadAdapterError("invalid_gallery", "图集候选地址数量无效")
            urls = [
                url.strip() for url in row
                if isinstance(url, str) and url.strip() and len(url) <= 4096
                and is_douyin_cover_url(url.strip())
            ]
            if urls:
                cleaned.append(urls[:8])
        if not cleaned:
            raise DownloadAdapterError("invalid_gallery", "图集地址均不受支持")
        return cleaned

    def _run_gallery_images(
        self,
        download_id: str,
        item: DownloadJob,
        download_dir: Path,
        cancelled: Callable[[], bool],
        progress: Callable[[int, int | None], None],
    ) -> None:
        """图集下载引擎：并发 3、逐图候选回退、断点续传（文件在即跳过）。

        产物落 ``<下载目录>/<标题>-<note_id>/001.<ext>…``；部分失败持久化
        ``gallery_done``，重试只补缺图。图文无音轨：完成即 done，不进转写。
        """
        options = dict(item["options"])
        images = options["gallery_images"]
        total = len(images)
        note_url = str(item["url"])
        video_id = note_url.rstrip("/").rsplit("/", 1)[-1]
        stem = sanitize_download_filename(str(item.get("title") or ""), fallback="douyin-gallery")
        gallery_dir = download_dir / f"{stem}-{video_id[:24]}"
        gallery_dir.mkdir(parents=True, exist_ok=True)
        settings = self.controller.settings
        proxy_route = proxy_route_for_platform(
            "douyin",
            policy=str(settings.get("download_proxy_policy") or "auto"),
            custom_url=str(settings.get("download_proxy_url") or ""),
        )
        user_agent = str(options.get("user_agent", ""))

        def image_suffix(urls: list[str]) -> str:
            suffix = Path(urlparse(urls[0]).path).suffix.lower()
            return suffix if suffix in self.GALLERY_IMAGE_EXTENSIONS else ".jpeg"

        def fetch_one(index: int) -> bool:
            target = gallery_dir / f"{index + 1:03d}{image_suffix(images[index])}"
            if target.is_file() and target.stat().st_size > 0:
                return True  # 断点续传：已落盘的图直接跳过
            for url in images[index]:
                if cancelled():
                    raise DownloadCancelled()
                try:
                    download_cover_image(
                        url, target, referer=note_url,
                        user_agent=user_agent, proxy_route=proxy_route,
                    )
                    return True
                except Exception as exc:
                    log.info("gallery image %d candidate failed: %s", index + 1, str(exc)[:120])
            return False

        completed_indexes: list[int] = []
        failed_indexes: list[int] = []
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="gallery-img") as pool:
            for index, ok in zip(range(total), pool.map(fetch_one, range(total))):
                (completed_indexes if ok else failed_indexes).append(index)
                progress(len(completed_indexes), total)

        if failed_indexes:
            # 部分失败：持久化已完成序号，重试只补缺图。
            current = self.store.get(download_id) or {}
            merged_options = dict(current.get("options") or options)
            merged_options["gallery_done"] = completed_indexes
            self.store.transition(download_id, "downloading", options=merged_options)
            raise DownloadAdapterError(
                "gallery_partial",
                f"图集有 {len(failed_indexes)}/{total} 张图片下载失败，已保留成功部分；重试将只补缺图。",
                retryable=True,
            )

        cover_path = None
        cover_url = str(options.get("cover_url") or "")
        if cover_url and is_douyin_cover_url(cover_url):
            try:
                cover_path = str(download_cover_image(
                    cover_url, gallery_dir / "cover.jpg",
                    referer=note_url, user_agent=user_agent, proxy_route=proxy_route,
                ))
            except Exception as exc:
                log.info("gallery cover skipped: %s", str(exc)[:120])
        final_options = {**options, "gallery_done": completed_indexes}
        self.store.transition(
            download_id, "imported", progress=1.0,
            downloaded_path=str(gallery_dir), media_id=None,
            cover_path=cover_path, options=final_options,
        )
        self.store.transition(download_id, "done")

    def _transient_session(self, download_id: str) -> tuple[dict[str, object], ...]:
        with self._session_lock:
            return self._transient_sessions.get(download_id, ())

    def _fetch_task_cover(self, options: dict, media_path: Path) -> str | None:
        """TASK-8.17 封面落位：与媒体同名（<stem>.jpg）。

        抖音走任务携带的已验签白名单封面地址；yt-dlp 轨道的封面由适配器
        在下载时同步写好，这里只确认存在。封面是增强项：设置关闭、地址
        非法或下载失败都只记日志并返回 None，绝不影响主任务。
        """
        if not bool(self.controller.settings.get("download_covers", True)):
            return None
        if not self._covers_cloud_enabled():
            return None
        target = media_path.with_name(f"{media_path.stem}.jpg")
        cover_url = str(options.get("cover_url") or "")
        if not cover_url:
            # 封面取证（2026-11-01）：实机 455 个完成任务封面全空。抖音直下
            # 轨道没有 extractor 缩略图，此处置空意味着扩展端封面从未送达
            # （捕获字段漂移或 CDN 换域）——必须留痕，配合扩展诊断的
            # response_cover_* 计数定位，不再静默吞掉。
            if not target.is_file():
                log.info(
                    "task cover missing: no cover_url supplied and no thumbnail landed (%s)",
                    media_path.name,
                )
            return str(target) if target.is_file() else None
        if not is_douyin_cover_url(cover_url):
            return None
        try:
            download_cover_image(
                cover_url, target,
                referer=str(options.get("referer") or ""),
                user_agent=str(options.get("user_agent", "")),
                proxy_route=proxy_route_for_platform(
                    "douyin",
                    policy=str(self.controller.settings.get("download_proxy_policy") or "auto"),
                    custom_url=str(self.controller.settings.get("download_proxy_url") or ""),
                ),
            )
            log.info("task cover saved: %s", target.name)
            return str(target)
        except Exception as exc:  # 增强项失败不冒泡
            log.info("task cover skipped (%s): %s", type(exc).__name__, str(exc)[:160])
            return None

    def _discard_transient_session(self, download_id: str) -> None:
        with self._session_lock:
            session = self._transient_sessions.pop(download_id, ())
        self._erase_session(session)

    @staticmethod
    def _erase_session(session: tuple[dict[str, object], ...]) -> None:
        for cookie in session:
            cookie["value"] = ""
            cookie.clear()

    def _transient_media_hints_for(self, download_id: str) -> tuple[str, ...]:
        with self._session_lock:
            return self._transient_media_hints.get(download_id, ())

    def _discard_transient_media_hint(self, download_id: str) -> None:
        with self._session_lock:
            self._transient_media_hints.pop(download_id, None)
    def _active_job_for_media(self, media_id: str) -> str | None:
        media = self.controller.media.get_media(media_id)
        for job in reversed(self.controller.queue.list_jobs()):
            if job["source_path"] == media["source_path"] and job["status"] in (
                "queued", "running", "retryable", "done",
            ):
                return job["id"]
        return None

    def _fail(self, download_id: str, code: str, message: str, retryable: bool) -> None:
        with self.controller.media_action_lock:
            current = self.store.get(download_id)
            if not current or current.get("downloaded_path") or current["status"] in {"failed", "cancelled", "done"}:
                return
            error = {"code": code, "message": _safe_resolver_error(message), "retryable": retryable}
            # 412/网络错误与「系统级 VPN 隧道把国内平台流量绕到境外出口」高度
            # 同源（2026-11-01 实机取证：Windscribe 下 B 站 412 秒拒、抖音
            # 0.4 MiB/s）。应用代理策略改不了路由表，必须让用户在任务诊断里
            # 直接看到隧道证据，而不是误判为平台抽风或网络抖动。
            if code in ("source_rate_limited", "network_error"):
                tunnel = active_vpn_tunnel()
                if tunnel:
                    error["message"] += (
                        f" 检测到活动 VPN 隧道（{tunnel}）：国内平台会拒绝境外"
                        "出口，请断开 VPN 或将其配置为放行国内域名后重试。"
                    )
                    error["diagnostic"] = {"vpn_tunnel": tunnel, "phase": "download_failure"}
            max_attempts = int(self.controller.settings.get("max_attempts", 3))
            failure_options = _failure_options(current, error, "local_download")
            if (current.get("error") or {}).get("code") == "douyin_recovery":
                if current.get("cancel_requested"):
                    self.store.transition(download_id, "cancelled", cancel_requested=False, error=None)
                    return
                if current["status"] == "awaiting_browser":
                    return
                remaining = int(current["error"]["diagnostic"].get("recovery_remaining", 0))
                # Restarting loses the in-memory signature. Return to passive
                # page capture without spending another background-tab attempt.
                hints = self._transient_media_hints_for(download_id)
                if not hints and code == "authorization_required":
                    self.store.transition(download_id, "awaiting_browser", error=_recovery_error("verify", remaining + 1))
                    return
                if code in {"media_forbidden", "douyin_verification_required", "authorization_required"}:
                    rejected = list(failure_options.get("rejected_media") or [])
                    rejected.extend(hashlib.sha256(url.encode("utf-8")).hexdigest() for url in hints)
                    failure_options["rejected_media"] = list(dict.fromkeys(rejected))[-16:]
                    # One further pool after the user verifies on the original
                    # page. Do not reopen a tab or reuse a denied signature.
                    if remaining > 0:
                        self._discard_transient_media_hint(download_id)
                        self.store.transition(download_id, "awaiting_browser",
                                              error=_recovery_error("verify", remaining), options=failure_options)
                        return
                self.store.transition(download_id, "failed", error=error, options=failure_options)
                return
            # Retry inside the same active task; intermediate errors are never a
            # terminal state and cannot trigger a completion notification.
            if (retryable and code != "insufficient_disk_space"
                    and current["options"].get("mode") != "browser"
                    and int(current.get("attempts", 0)) < max_attempts):
                self.store.transition(download_id, "received", error=error, progress=0.0, options=failure_options)
                self._wake.set()
                return
            fallback_codes = {
                "network_error", "download_failed", "source_rate_limited", "invalid_filename",
                "media_download_failed", "media_forbidden", "media_http_error", "media_not_video",
                "media_empty", "media_redirect_denied", "invalid_media_url", "authorization_required",
                "douyin_verification_required",
            }
            if (current["platform_hint"] == "douyin" and current["options"].get("browser_fallback")
                    and current["options"].get("fallback_stage") != "resolver" and code in fallback_codes):
                stage = "resolver" if current["options"].get("mode") == "browser" else "browser"
                fallback_diagnostic = {"fallback_pending": stage, "phase": "download_handoff", "channel": "local_download"}
                # 合并而非覆盖：上面网络诊断附加的 vpn_tunnel 证据要留到终态。
                fallback_diagnostic.update(error.get("diagnostic") or {})
                error["diagnostic"] = fallback_diagnostic
                options = failure_options
                if code in {"media_forbidden", "douyin_verification_required", "authorization_required"}:
                    rejected = list(options.get("rejected_media") or [])
                    rejected.extend(hashlib.sha256(value.encode("utf-8")).hexdigest()
                                    for value in self._transient_media_hints_for(download_id))
                    options["rejected_media"] = list(dict.fromkeys(rejected))[-16:]
                    if stage == "browser" and not options.get("fallback_stage"):
                        fallback_diagnostic["can_refresh_media"] = True
                self.store.transition(download_id, "awaiting_browser", error=error, options=options)
                self._discard_transient_session(download_id)
                return
            if _both_channels_blocked(current, error):
                error["message"] = f"{error['message']} {_BOTH_CHANNELS_GUIDANCE}"
                # 签名年龄观测（先生 2026-11-18 风控波）：终态失败附上提交时
                # 候选年龄与重捕获血缘，把「旧候选=必死」从推断变成数据。
                diagnostic = dict(error.get("diagnostic") or {})
                if current["options"].get("media_candidate_ages_ms"):
                    diagnostic["candidate_ages_ms"] = current["options"]["media_candidate_ages_ms"]
                if current["options"].get("recapture_of"):
                    diagnostic["recapture_of"] = current["options"]["recapture_of"]
                if diagnostic:
                    error["diagnostic"] = diagnostic
            self.store.transition(download_id, "failed", error=error, options=failure_options)

    @staticmethod
    def _validate_options(options: DownloadOptions) -> None:
        request_id = options.get("client_request_id", "")
        if not isinstance(request_id, str) or (request_id and not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id)):
            raise DownloadAdapterError("invalid_client_request_id", "提交凭据格式无效")
        allowed = {
            "quality", "audio_only", "transcribe_after_download", "language", "client_request_id",
            "share_body", "share_hashtags", "share_raw", "referer", "user_agent",
            "mode", "browser_fallback", "fallback_stage", "browser_attempted", "rejected_media",
            "cover_url", "gallery_images", "gallery_done",
            "media_candidate_ages_ms", "recapture_of", "vpn_auto_retries",
        }
        unknown = set(options) - allowed
        if unknown:
            raise DownloadAdapterError("invalid_options", "下载选项包含未支持的字段")
        if "cover_url" in options and (
            not isinstance(options["cover_url"], str) or len(options["cover_url"]) > 4096
        ):
            raise DownloadAdapterError("invalid_options", "封面地址无效")
        for gallery_key in ("gallery_images", "gallery_done"):
            if gallery_key in options and not isinstance(options[gallery_key], list):
                raise DownloadAdapterError("invalid_options", "图集载荷无效")
        for field in ("browser_attempted", "rejected_media"):
            if field not in options:
                continue
            values = options[field]
            max_values = 16 if field == "rejected_media" else 8
            if not isinstance(values, list) or len(values) > max_values or any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value) for value in values):
                raise DownloadAdapterError("invalid_options", "下载候选记录无效")
        # 候选签名年龄（毫秒，仅观测）与自动重捕获的取代血缘（原任务 id）。
        if "media_candidate_ages_ms" in options:
            ages = options["media_candidate_ages_ms"]
            if not isinstance(ages, list) or len(ages) > 8 or any(
                not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 2**31 - 1
                for value in ages
            ):
                raise DownloadAdapterError("invalid_options", "候选年龄观测值无效")
        if "recapture_of" in options and (
            not isinstance(options["recapture_of"], str)
            or not re.fullmatch(r"[a-f0-9]{12}", options["recapture_of"])
        ):
            raise DownloadAdapterError("invalid_options", "重捕获血缘无效")
        # 代理关闭后统一重下的每任务计数（先生 2026-11-19），封顶 3。
        if "vpn_auto_retries" in options and (
            not isinstance(options["vpn_auto_retries"], int)
            or isinstance(options["vpn_auto_retries"], bool)
            or not 0 <= options["vpn_auto_retries"] <= 3
        ):
            raise DownloadAdapterError("invalid_options", "代理自动重试计数无效")
        if "browser_fallback" in options and not isinstance(options["browser_fallback"], bool):
            raise DownloadAdapterError("invalid_options", "browser_fallback 必须是布尔值")
        if options.get("fallback_stage") not in (None, "browser", "resolver", "refresh"):
            raise DownloadAdapterError("invalid_options", "下载通道无效")
        if options.get("quality") not in DOWNLOAD_QUALITIES:
            raise DownloadAdapterError("invalid_options", "不支持的下载画质档位")
        if options.get("mode") not in ("local", "browser"):
            raise DownloadAdapterError("invalid_options", "mode 必须是 local/browser")
        if not isinstance(options.get("audio_only"), bool):
            raise DownloadAdapterError("invalid_options", "audio_only 必须是布尔值")
        if not isinstance(options.get("transcribe_after_download"), bool):
            raise DownloadAdapterError("invalid_options", "transcribe_after_download 必须是布尔值")
        if not isinstance(options.get("language"), str) or options["language"] not in ("zh", "en", "auto"):
            raise DownloadAdapterError("invalid_options", "language 必须是 zh/en/auto")
        for field in ("referer", "user_agent"):
            if field in options and (not isinstance(options[field], str) or len(options[field]) > 2048):
                raise DownloadAdapterError("invalid_options", f"{field} 必须是短字符串")
