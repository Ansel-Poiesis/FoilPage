# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Timed and idle resource curbing for FoilPage local services and memory."""
from __future__ import annotations

import ctypes
import gc
import logging
import os
import threading
import time
from typing import Any, Callable, Mapping

log = logging.getLogger("shengjian.desktop")

IDLE_CURB_MODES = ("standard", "deep")
DEFAULT_IDLE_CURB_MINUTES = 15
DEFAULT_IDLE_CURB_MODE = "standard"
LOCAL_API_RETRY_SECONDS = 10.0
MIN_WINDOW_MINUTES = 5
MAX_WINDOW_MINUTES = 480

# A download may be waiting for the browser for hours. Only known work
# outside the transcription process can safely overlap its idle shutdown.
_NON_WORKER_ACTIVITY = frozenset({
    "download", "postprocess", "model_download", "video_scan", "browser_pairing", "video_playback",
})


def trim_process_working_set() -> bool:
    """Release Python garbage and ask Windows to trim unused resident pages."""
    gc.collect()
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessWorkingSetSize.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
        ]
        kernel32.SetProcessWorkingSetSize.restype = ctypes.c_int
        handle = kernel32.GetCurrentProcess()
        max_size = ctypes.c_size_t(-1).value
        return bool(kernel32.SetProcessWorkingSetSize(handle, max_size, max_size))
    except Exception:
        return False


def _format_duration_label(seconds: int) -> str:
    remaining = max(0, int(seconds))
    if remaining < 60:
        return "不足 1 分钟"
    minutes = (remaining + 59) // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rem_min = divmod(minutes, 60)
    if rem_min == 0:
        return f"{hours} 小时"
    return f"{hours} 小时 {rem_min} 分钟"


class ResourceGuard:
    """Coordinated idle/timed curbing for Worker, MediaPreview, LocalApi & RAM.

    Design invariants:
    - Never interrupt active transcription, download, postprocessing, model
      download, video scan, or browser pairing.
    - Distinguish auto-suspended Worker from a manually stopped Worker:
      new transcription work wakes an auto-suspended Worker seamlessly,
      whereas a user-stopped Worker stays stopped until explicitly started.
    - Deep curb also stops LocalApiServer; reopening the window, waking from
      tray, or triggering a desktop action brings it back cleanly.
    """

    def __init__(
        self,
        *,
        settings_provider: Callable[[], Mapping[str, Any]],
        busy_probe: Callable[[], tuple[bool, list[str]]],
        pending_transcription_probe: Callable[[], bool],
        worker_running_probe: Callable[[], bool],
        stop_worker: Callable[[], Any],
        start_worker: Callable[[], Any],
        local_api_running_probe: Callable[[], bool],
        stop_local_api: Callable[[], Any],
        start_local_api: Callable[[], bool],
        recover_local_api: Callable[[], bool] | None = None,
        set_download_standby: Callable[[bool], Any] | None = None,
        media_preview_running_probe: Callable[[], bool] | None = None,
        close_media_preview: Callable[[], Any] | None = None,
        reclaim_memory: Callable[[], Any] | None = None,
        suspend_hidden_webview: Callable[[], Any] | None = None,
        restore_blocked_probe: Callable[[], bool] | None = None,
        on_state_change: Callable[[dict[str, Any]], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings_provider = settings_provider
        self._busy_probe = busy_probe
        self._pending_transcription_probe = pending_transcription_probe
        self._worker_running_probe = worker_running_probe
        self._stop_worker = stop_worker
        self._start_worker = start_worker
        self._local_api_running_probe = local_api_running_probe
        self._stop_local_api = stop_local_api
        self._start_local_api = start_local_api
        self._recover_local_api = recover_local_api
        self._next_api_retry = 0.0
        self._set_download_standby = set_download_standby or (lambda _standby: None)
        self._media_preview_running_probe = media_preview_running_probe or (lambda: False)
        self._close_media_preview = close_media_preview or (lambda: None)
        self._reclaim_memory = reclaim_memory or (lambda: None)
        self._suspend_hidden_webview = suspend_hidden_webview or (lambda: None)
        self._restore_blocked_probe = restore_blocked_probe or (lambda: False)
        self._on_state_change = on_state_change
        self._clock = clock
        self._wall_clock = wall_clock

        self._lock = threading.RLock()
        self.wake_event = threading.Event()
        now = float(self._clock())
        self._last_active_at = now
        self._last_worker_active_at = now
        self._curbed = False
        self._curb_level = ""
        self._last_curbed_at: float | None = None
        self._last_curb_actions: list[str] = []
        self._worker_idle_suspended = False
        self._local_api_idle_suspended = False
        self._user_stopped_worker = False
        self._pending_curb = False
        self._pending_curb_mode = ""
        self._window_minutes = 0
        self._window_deadline: float | None = None
        self._window_mode = ""
        self._curb_count = 0

    # --------------------------------------------------------------- config
    def _configured_minutes(self) -> int:
        try:
            raw = self._settings_provider().get("idle_curb_minutes", DEFAULT_IDLE_CURB_MINUTES)
            value = int(raw)
        except (TypeError, ValueError, AttributeError):
            value = DEFAULT_IDLE_CURB_MINUTES
        return max(0, min(value, 1440))

    def _configured_mode(self) -> str:
        try:
            mode = str(self._settings_provider().get("idle_curb_mode") or DEFAULT_IDLE_CURB_MODE)
        except AttributeError:
            mode = DEFAULT_IDLE_CURB_MODE
        return mode if mode in IDLE_CURB_MODES else DEFAULT_IDLE_CURB_MODE

    def _local_api_enabled(self) -> bool:
        try:
            return bool(self._settings_provider().get("local_api_enabled", True))
        except AttributeError:
            return True

    def _is_restore_blocked(self) -> bool:
        try:
            return bool(self._restore_blocked_probe())
        except Exception:
            return False

    @property
    def is_curbed(self) -> bool:
        with self._lock:
            return self._curbed

    @property
    def worker_idle_suspended(self) -> bool:
        with self._lock:
            return self._worker_idle_suspended

    @property
    def local_api_idle_suspended(self) -> bool:
        with self._lock:
            return self._local_api_idle_suspended

    # ------------------------------------------------------------- signals
    def note_activity(self, *, wake_local_api: bool = False, wake_worker: bool = False) -> None:
        """Record interactive or API activity and optionally wake suspended services."""
        with self._lock:
            self._last_active_at = float(self._clock())
            if wake_worker:
                self._last_worker_active_at = self._last_active_at
            should_wake_api = wake_local_api and self._local_api_idle_suspended
            should_wake_worker = (
                wake_worker
                and self._worker_idle_suspended
                and not self._user_stopped_worker
                and not self._is_restore_blocked()
            )
            if should_wake_api or should_wake_worker:
                self._wake_locked(
                    start_worker=should_wake_worker,
                    start_local_api=should_wake_api,
                    clear_window=False,
                )
            elif self._curbed and wake_local_api:
                try:
                    self._set_download_standby(False)
                except Exception:
                    pass
        self.wake_event.set()

    def on_user_worker_toggle(self, running: bool) -> None:
        """Keep manual Worker start/stop authoritative over auto-sleep."""
        with self._lock:
            self._last_worker_active_at = self._last_active_at = float(self._clock())
            self._worker_idle_suspended = False
            self._user_stopped_worker = not bool(running)
            if running and self._curbed:
                self._curbed = False
                self._curb_level = ""
        self.wake_event.set()

    def on_work_enqueued(self, *, kind: str = "transcription") -> bool:
        """Ensure required local services are awake when work is submitted."""
        woke = False
        with self._lock:
            self._last_active_at = float(self._clock())
            if kind == "transcription":
                self._last_worker_active_at = self._last_active_at
            if self._local_api_idle_suspended and self._local_api_enabled():
                woke |= self._resume_local_api_locked()
            try:
                self._set_download_standby(False)
            except Exception:
                pass
            if (
                kind == "transcription"
                and self._worker_idle_suspended
                and not self._user_stopped_worker
                and not self._is_restore_blocked()
            ):
                woke |= self._resume_worker_locked()
            if woke or (self._curbed and kind in ("transcription", "download")):
                self._curbed = False
                self._curb_level = ""
        self.wake_event.set()
        if woke:
            self._emit_state()
        return woke

    def on_window_shown(self) -> None:
        """Wake local API (if deep-curbed) and refresh activity without forcing Worker RAM."""
        changed = False
        with self._lock:
            self._last_active_at = float(self._clock())
            if self._local_api_idle_suspended and self._local_api_enabled():
                changed |= self._resume_local_api_locked()
            elif (
                self._local_api_enabled()
                and self._recover_local_api is not None
                and not self._is_restore_blocked()
                and not self._local_api_running()
            ):
                self._next_api_retry = 0.0
                try:
                    if self._recover_local_api():
                        changed = True
                except Exception:
                    pass
            try:
                self._set_download_standby(False)
            except Exception:
                pass
            if changed:
                if self._curbed and self._worker_idle_suspended:
                    self._curb_level = "standard"
                else:
                    self._curbed = False
                    self._curb_level = ""
        self.wake_event.set()
        if changed:
            self._emit_state()

    def on_settings_changed(self) -> None:
        """Re-anchor idle clock when the user updates curb settings."""
        with self._lock:
            self._last_worker_active_at = self._last_active_at = float(self._clock())
            if self._configured_minutes() == 0 and self._window_deadline is None:
                self._pending_curb = False
                self._pending_curb_mode = ""
        self.wake_event.set()

    # ------------------------------------------------------------ commands
    def curb_now(self, mode: str = "") -> dict[str, Any]:
        """Curb local services and memory now, or arm graceful curb when busy."""
        chosen = mode if mode in IDLE_CURB_MODES else self._configured_mode()
        deferred_snapshot: dict[str, Any] | None = None
        curb_actions: list[str] = []
        curb_seq = 0
        with self._lock:
            busy, reasons = self._safe_busy_probe()
            self._window_deadline = None
            self._window_minutes = 0
            self._window_mode = ""
            if busy:
                self._pending_curb = True
                self._pending_curb_mode = chosen
                deferred_snapshot = self.status()
                deferred_snapshot["ok"] = True
                deferred_snapshot["curbed"] = False
                deferred_snapshot["deferred"] = True
                deferred_snapshot["message"] = "当前有进行中的任务，将在完成后自动收束本地服务与占用"
            else:
                curb_actions, curb_seq = self._apply_curb_locked(chosen)
        if deferred_snapshot is not None:
            self._emit_state(deferred_snapshot)
            return deferred_snapshot
        actions = self._finish_curb_unlocked(chosen, curb_actions, curb_seq)
        snapshot = self.status()
        snapshot["ok"] = True
        snapshot["curbed"] = True
        snapshot["deferred"] = False
        snapshot["actions"] = actions
        snapshot["message"] = (
            "已深度收束：Worker 与本地 API 已暂停并释放内存，打开窗口或点击恢复即可重新启用"
            if chosen == "deep"
            else "已收束占用：Worker 与预览服务已休眠并回收内存，有新转写时会自动唤醒"
        )
        self._emit_state(snapshot)
        return snapshot

    def wake(self, *, start_worker: bool = True, reason: str = "manual") -> dict[str, Any]:
        """Wake suspended local services and cancel any pending curb or active timer."""
        with self._lock:
            self._pending_curb = False
            self._pending_curb_mode = ""
            self._window_deadline = None
            self._window_minutes = 0
            self._window_mode = ""
            self._last_active_at = float(self._clock())
            if start_worker:
                self._last_worker_active_at = self._last_active_at
            woke_api = False
            woke_worker = False
            if self._local_api_idle_suspended and self._local_api_enabled():
                woke_api = self._resume_local_api_locked()
            try:
                self._set_download_standby(False)
            except Exception:
                pass
            if (
                start_worker
                and not self._is_restore_blocked()
                and (self._worker_idle_suspended or (reason == "manual" and not self._worker_running()))
            ):
                self._user_stopped_worker = False
                woke_worker = self._resume_worker_locked()
            self._curbed = False
            self._curb_level = ""
            snapshot = self.status()
            snapshot["ok"] = True
            snapshot["woke_worker"] = woke_worker
            snapshot["woke_local_api"] = woke_api
            snapshot["message"] = "本地服务已恢复正常待命"
        self.wake_event.set()
        self._emit_state(snapshot)
        return snapshot

    def arm_service_window(self, minutes: int, mode: str = "") -> dict[str, Any]:
        """Keep local services active for a bounded duration, then curb automatically.

        Passing ``minutes=0`` cancels an active timed window without curbing.
        """
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            return {"ok": False, "error": "限时时长必须是整数分钟"}
        if minutes == 0:
            with self._lock:
                self._window_deadline = None
                self._window_minutes = 0
                self._window_mode = ""
                self._pending_curb = False
                self._pending_curb_mode = ""
                self._last_worker_active_at = self._last_active_at = float(self._clock())
                snapshot = self.status()
                snapshot["ok"] = True
                snapshot["message"] = "已取消限时收束"
            self.wake_event.set()
            self._emit_state(snapshot)
            return snapshot
        if not MIN_WINDOW_MINUTES <= minutes <= MAX_WINDOW_MINUTES:
            return {
                "ok": False,
                "error": f"限时时长需在 {MIN_WINDOW_MINUTES}–{MAX_WINDOW_MINUTES} 分钟之间",
            }
        chosen = mode if mode in IDLE_CURB_MODES else self._configured_mode()
        with self._lock:
            self._pending_curb = False
            self._pending_curb_mode = ""
            now = float(self._clock())
            self._last_worker_active_at = self._last_active_at = now
            self._window_minutes = minutes
            self._window_deadline = now + minutes * 60.0
            self._window_mode = chosen
            if self._local_api_idle_suspended and self._local_api_enabled():
                self._resume_local_api_locked()
            try:
                self._set_download_standby(False)
            except Exception:
                pass
            if self._worker_idle_suspended and not self._user_stopped_worker and not self._is_restore_blocked():
                self._resume_worker_locked()
            self._curbed = False
            self._curb_level = ""
            snapshot = self.status()
            snapshot["ok"] = True
            snapshot["message"] = f"已开启限时运行：将在 {minutes} 分钟后自动收束本地服务与占用"
        self.wake_event.set()
        self._emit_state(snapshot)
        return snapshot

    # ------------------------------------------------------------ polling
    def tick(self) -> str:
        """Evaluate wake, timed window, pending curb, and idle auto-curb."""
        changed = False
        action = "noop"
        pending_curb_cleanup: tuple[str, list[str], int] | None = None
        snapshot: dict[str, Any] | None = None
        with self._lock:
            now = float(self._clock())
            # 1. Auto-wake suspended Worker whenever pending ASR work appears
            # (for example submitted by Browser Extension, Agent, or retry).
            if (
                self._worker_idle_suspended
                and not self._user_stopped_worker
                and not self._is_restore_blocked()
                and self._safe_pending_transcription_probe()
            ):
                self._resume_worker_locked()
                try:
                    self._set_download_standby(False)
                except Exception:
                    pass
                self._curbed = False
                self._curb_level = ""
                self._last_worker_active_at = self._last_active_at = now
                changed = True
                action = "woke_for_transcription"
            else:
                busy, reasons = self._safe_busy_probe()
                if busy:
                    self._last_active_at = now
                    if not reasons or not _NON_WORKER_ACTIVITY.issuperset(reasons):
                        self._last_worker_active_at = now
                    if self._window_deadline is not None and now >= self._window_deadline:
                        self._pending_curb = True
                        self._pending_curb_mode = self._window_mode or self._configured_mode()
                        self._window_deadline = None
                        self._window_minutes = 0
                        self._window_mode = ""
                        changed = True
                        action = "deferred_curb"
                else:
                    if self._pending_curb:
                        target_mode = self._pending_curb_mode or self._configured_mode()
                        curb_actions, curb_seq = self._apply_curb_locked(target_mode)
                        pending_curb_cleanup = (target_mode, curb_actions, curb_seq)
                        changed = True
                        action = f"curbed:{target_mode}"
                    elif self._window_deadline is not None:
                        if now >= self._window_deadline:
                            target_mode = self._window_mode or self._configured_mode()
                            self._window_deadline = None
                            self._window_minutes = 0
                            self._window_mode = ""
                            curb_actions, curb_seq = self._apply_curb_locked(target_mode)
                            pending_curb_cleanup = (target_mode, curb_actions, curb_seq)
                            changed = True
                            action = f"window_curbed:{target_mode}"
                    else:
                        limit_minutes = self._configured_minutes()
                        if (
                            limit_minutes > 0
                            and not self._curbed
                            and (now - self._last_active_at) >= limit_minutes * 60.0
                        ):
                            target_mode = self._configured_mode()
                            curb_actions, curb_seq = self._apply_curb_locked(target_mode)
                            pending_curb_cleanup = (target_mode, curb_actions, curb_seq)
                            changed = True
                            action = f"idle_curbed:{target_mode}"
                if action == "noop" and self._curb_idle_worker_locked(now):
                    changed = True
                    action = "worker_idle_curbed"
            if self._recover_local_api_locked(now):
                changed = True
                if action == "noop":
                    action = "recovered_local_api"
            if changed and pending_curb_cleanup is None:
                snapshot = self.status()
        if pending_curb_cleanup is not None:
            mode, curb_actions, curb_seq = pending_curb_cleanup
            self._finish_curb_unlocked(mode, curb_actions, curb_seq)
            if changed:
                snapshot = self.status()
        if changed and snapshot is not None:
            self._emit_state(snapshot)
        return action

    # ------------------------------------------------------------ internals
    def _safe_busy_probe(self) -> tuple[bool, list[str]]:
        try:
            busy, reasons = self._busy_probe()
            return bool(busy), list(reasons or [])
        except Exception:
            log.exception("resource guard busy probe failed; assuming busy for safety")
            return True, ["probe_error"]

    def _safe_pending_transcription_probe(self, *, on_error: bool = False) -> bool:
        try:
            return bool(self._pending_transcription_probe())
        except Exception:
            return on_error

    def _worker_running(self) -> bool:
        try:
            return bool(self._worker_running_probe())
        except Exception:
            return False

    def _local_api_running(self) -> bool:
        try:
            return bool(self._local_api_running_probe())
        except Exception:
            return False

    def _media_preview_running(self) -> bool:
        try:
            return bool(self._media_preview_running_probe())
        except Exception:
            return False

    def _resume_worker_locked(self) -> bool:
        try:
            if not self._worker_running():
                self._start_worker()
            self._worker_idle_suspended = False
            log.info("resource guard resumed Worker on demand")
            return True
        except Exception:
            log.exception("resource guard failed to resume Worker")
            return False

    def _resume_local_api_locked(self) -> bool:
        if self._is_restore_blocked():
            return False
        # This is an explicit wake. Even if the port is still occupied,
        # future ticks should retry instead of treating the API as suspended.
        self._local_api_idle_suspended = False
        try:
            if not self._local_api_running():
                started = self._start_local_api()
                if started is False:
                    return False
            log.info("resource guard resumed LocalApiServer")
            return True
        except Exception:
            log.exception("resource guard failed to resume LocalApiServer")
            return False

    def _recover_local_api_locked(self, now: float) -> bool:
        if (self._recover_local_api is None or self._local_api_idle_suspended
                or now < self._next_api_retry or not self._local_api_enabled()
                or self._local_api_running() or self._is_restore_blocked()):
            return False
        self._next_api_retry = now + LOCAL_API_RETRY_SECONDS
        if not self._recover_local_api():
            return False
        if self._curbed:
            self._curb_level = "standard"
            self._set_download_standby(True)
        log.info("resource guard recovered LocalApiServer")
        return True

    def _wake_locked(self, *, start_worker: bool, start_local_api: bool, clear_window: bool) -> None:
        if clear_window:
            self._window_deadline = None
            self._window_minutes = 0
            self._window_mode = ""
        if start_local_api and self._local_api_idle_suspended and self._local_api_enabled():
            self._resume_local_api_locked()
        try:
            self._set_download_standby(False)
        except Exception:
            pass
        if start_worker and self._worker_idle_suspended and not self._user_stopped_worker:
            self._resume_worker_locked()
        if not self._worker_idle_suspended and not self._local_api_idle_suspended:
            self._curbed = False
            self._curb_level = ""

    def _curb_idle_worker_locked(self, now: float) -> bool:
        """Release only the model in standard mode, leaving other services active."""
        if (self._curbed or self._worker_idle_suspended or self._user_stopped_worker
                or self._pending_curb or self._window_deadline is not None):
            return False
        minutes = self._configured_minutes()
        if (minutes <= 0 or now - self._last_worker_active_at < minutes * 60
                or self._configured_mode() != "standard" or not self._worker_running()
                or self._is_restore_blocked()):
            return False
        # A download may have queued transcription since the busy snapshot.
        if self._safe_pending_transcription_probe(on_error=True):
            self._last_worker_active_at = self._last_active_at = now
            return False
        if not self._suspend_worker_locked():
            return False
        log.info("resource guard suspended idle Worker independently after %s minutes", minutes)
        return True

    def _suspend_worker_locked(self) -> bool:
        try:
            self._stop_worker()
            self._worker_idle_suspended = True
            return True
        except Exception:
            log.exception("resource guard failed to stop Worker")
            return False

    def _apply_curb_locked(self, mode: str) -> tuple[list[str], int]:
        actions: list[str] = []
        self._pending_curb = False
        self._pending_curb_mode = ""
        if self._worker_running() and self._suspend_worker_locked():
            actions.append("worker_stopped")
        try:
            if self._media_preview_running():
                actions.append("media_preview_closed")
            self._close_media_preview()
        except Exception:
            log.exception("resource guard failed to close MediaPreviewServer")
        if mode == "deep":
            if self._local_api_running() or self._local_api_enabled():
                try:
                    self._stop_local_api()
                    self._local_api_idle_suspended = True
                    actions.append("local_api_stopped")
                except Exception:
                    log.exception("resource guard failed to stop LocalApiServer")
        else:
            try:
                self._set_download_standby(True)
                actions.append("polling_throttled")
            except Exception:
                log.exception("resource guard failed to enable download standby")
        self._curbed = True
        self._curb_level = mode
        self._last_curbed_at = float(self._wall_clock())
        self._last_curb_actions = list(actions)
        self._curb_count += 1
        return actions, self._curb_count

    def _finish_curb_unlocked(self, mode: str, actions: list[str], curb_seq: int) -> list[str]:
        """Run external memory reclamation and OS cleanup outside ``self._lock``.

        Never hold ``self._lock`` while invoking ``_reclaim_memory()`` (which
        acquires ``Bridge._lock`` and ``DocumentIndex.lock``) or UI callbacks,
        breaking any AB-BA lock cycle with Bridge status/push paths.
        """
        extra: list[str] = []
        try:
            from app.native_notifications import shutdown_notifier
            shutdown_notifier()
        except Exception:
            pass
        try:
            self._reclaim_memory()
            extra.append("db_memory_reclaimed")
        except Exception:
            log.exception("resource guard failed to reclaim DB memory")
        try:
            if self._suspend_hidden_webview():
                extra.append("webview_suspended")
        except Exception:
            log.exception("resource guard failed to suspend hidden WebView")
        if trim_process_working_set():
            extra.append("working_set_trimmed")
        combined = [*actions, *extra]
        with self._lock:
            if self._curb_count == curb_seq:
                self._last_curb_actions = list(combined)
        log.info("resource guard curbed (%s): %s", mode, ", ".join(combined) or "idle_standby")
        return combined

    def _emit_state(self, snapshot: dict[str, Any] | None = None) -> None:
        callback = self._on_state_change
        if callback is None:
            return
        try:
            callback(snapshot if snapshot is not None else self.status())
        except Exception:
            pass

    # -------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        with self._lock:
            now = float(self._clock())
            idle_minutes = self._configured_minutes()
            idle_mode = self._configured_mode()
            worker_running = self._worker_running()
            local_api_running = self._local_api_running()
            preview_running = self._media_preview_running()
            busy, reasons = self._safe_busy_probe()

            window_remaining = 0
            if self._window_deadline is not None:
                window_remaining = max(0, int(round(self._window_deadline - now)))

            idle_remaining = 0
            if idle_minutes > 0 and not self._curbed and self._window_deadline is None:
                if busy:
                    idle_remaining = idle_minutes * 60
                else:
                    idle_remaining = max(0, int(round(idle_minutes * 60.0 - (now - self._last_active_at))))

            if self._pending_curb:
                state = "pending_curb"
                label = "等待任务结束后收束"
                summary = "当前有进行中的任务，完成后将自动释放本地服务与占用"
            elif self._curbed:
                state = "curbed"
                if self._curb_level == "deep":
                    label = "已深度收束"
                    summary = "Worker、预览服务与本地 API 已暂停；打开窗口或点击恢复即可重新启用"
                else:
                    label = "已收束占用"
                    summary = "Worker 与预览服务已休眠释放内存/显存，新转写任务会自动唤醒"
            elif self._window_deadline is not None:
                state = "window_active"
                label = "限时运行中"
                summary = f"约 {_format_duration_label(window_remaining)} 后自动收束本地服务与占用"
            else:
                state = "active"
                label = "正常待命"
                if self._worker_idle_suspended and not worker_running:
                    label = "转写已休眠"
                    summary = "新的转写任务会自动唤醒转写服务"
                elif idle_minutes <= 0:
                    summary = "自动收束已关闭（可在下方开启闲置收束或临时限时）"
                elif busy and idle_mode == "standard":
                    summary = f"转写空闲 {idle_minutes} 分钟后休眠，其他任务继续运行"
                elif busy:
                    summary = f"任务运行中；全部空闲 {idle_minutes} 分钟后自动收束"
                else:
                    summary = f"空闲 {idle_minutes} 分钟后自动收束"

            return {
                "state": state,
                "curbed": self._curbed,
                "curb_level": self._curb_level,
                "idle_curb_minutes": idle_minutes,
                "idle_curb_mode": idle_mode,
                "worker_running": worker_running,
                "worker_idle_suspended": self._worker_idle_suspended,
                "local_api_running": local_api_running,
                "local_api_idle_suspended": self._local_api_idle_suspended,
                "media_preview_running": preview_running,
                "busy": busy,
                "busy_reasons": reasons,
                "pending_curb": self._pending_curb,
                "pending_curb_mode": self._pending_curb_mode,
                "window_minutes": self._window_minutes,
                "window_remaining_seconds": window_remaining,
                "window_remaining_minutes": (window_remaining + 59) // 60 if window_remaining else 0,
                "window_mode": self._window_mode,
                "idle_remaining_seconds": idle_remaining,
                "last_curbed_at": self._last_curbed_at,
                "last_curb_actions": list(self._last_curb_actions),
                "curb_count": self._curb_count,
                "label": label,
                "summary": summary,
            }

    def push_snapshot(self) -> dict[str, Any]:
        """Stable snapshot for 2s push_state digest (omits per-second counters)."""
        full = self.status()
        full.pop("idle_remaining_seconds", None)
        full.pop("window_remaining_seconds", None)
        return full
