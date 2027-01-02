# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""FoilPage WebView2 桌面入口、原生窗口与后台生命周期。"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from contextlib import nullcontext
import ctypes
import ctypes.wintypes
from datetime import date
import hashlib
import http.client
import json
import logging
import logging.handlers
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import webview

log = logging.getLogger("shengjian.desktop")

from app.bridge import APP_VERSION, Bridge
from app import ci_runner
from app.controller import AppController
from app.folder_watcher import FolderWatcher
from app.local_api import LocalApiServer
from app.client_config import CLIENT_CONFIG_COMPATIBILITY_VERSION
from app.process_manager import SingleInstance, WorkerProcessManager, worker_command
from app.resource_guard import ResourceGuard
from app.tray import TrayController
from app.task_notifications import TaskNotifications
from app.native_notifications import APP_NAME, register_identity, show_toast, shutdown_notifier
from app.window_chrome import NativeDragController, install_resize_frame
from app.windows_icons import NativeWindowIcons
from app.webview_api import expose_bridge
from engine import service_http
from engine.settings import SettingsError, SettingsStore, default_logs_dir
from engine.library_location import LibraryLocationError, validate_storage_path
from engine.storage_slimmer import StorageRetentionScheduler

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_COLOR_NONE = 0xFFFFFFFE
DWMWCP_ROUND = 2

_dwmapi = ctypes.windll.dwmapi
_dwmapi.DwmSetWindowAttribute.argtypes = [
    ctypes.wintypes.HWND, ctypes.wintypes.DWORD,
    ctypes.c_void_p, ctypes.wintypes.DWORD,
]
_dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long


def _set_dwm_window_colors(hwnd: int, *, dark: bool) -> None:
    """Align the native Windows caption with the current application theme."""
    if not hwnd:
        return
    # COLORREF stores its channels as 0x00BBGGRR.
    rgb = (40, 47, 43) if dark else (231, 236, 229)
    colorref = ctypes.c_uint(rgb[0] | (rgb[1] << 8) | (rgb[2] << 16))
    border_none = ctypes.c_uint(DWMWA_COLOR_NONE)
    text = ctypes.c_uint((238 | (243 << 8) | (237 << 16)) if dark else (29 | (33 << 8) | (29 << 16)))
    immersive_dark = ctypes.c_int(1 if dark else 0)
    # Individual calls deliberately fail independently. Windows 10 lacks the
    # newer border/corner attributes, but it still benefits from dark mode.
    for attribute, value in (
        (DWMWA_USE_IMMERSIVE_DARK_MODE, immersive_dark),
        (DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.c_int(DWMWCP_ROUND)),
        (DWMWA_BORDER_COLOR, border_none),
        (DWMWA_CAPTION_COLOR, colorref),
        (DWMWA_TEXT_COLOR, text),
    ):
        try:
            _dwmapi.DwmSetWindowAttribute(
                hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value),
            )
        except OSError:
            # Older Windows builds can reject individual newer attributes.
            # Keep applying the rest so one unsupported capability cannot
            # leave a focused white edge behind.
            continue


def _system_theme_is_dark() -> bool:
    """跟随系统：读取 Windows 应用深浅色偏好，失败时默认深色。"""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        try:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return value == 0
        finally:
            winreg.CloseKey(key)
    except Exception:
        return True


def _resource_path(*parts: str) -> Path:
    """Resolve bundled assets inside a PyInstaller one-folder build."""
    base = Path(getattr(sys, "_MEIPASS", ROOT))
    return base.joinpath(*parts)


WEBVIEW_UI_DIR = _resource_path("app", "webview_ui")

PUSH_INTERVAL_SECONDS = 2.0
PLAN_EXPIRY_CHECK_INTERVAL_SECONDS = 300.0
_LIGHT_NATIVE_THEMES = frozenset({"paper", "light", "latte", "nord-light"})
_TERMINAL_TASK_STATUSES = frozenset({"done", "failed", "cancelled"})


def _notification_poll_interval(
    *,
    has_active_tasks: bool,
    window_hidden: bool,
    is_curbed: bool,
    idle_ticks: int,
) -> float:
    """Compute adaptive notification poll delay: snappy when active, quiet when idle/hidden."""
    if has_active_tasks:
        return 1.0
    if is_curbed or window_hidden:
        return 10.0
    if idle_ticks >= 2:
        return 3.0
    return 1.0


def _instance_event_names(base_dir: Path) -> tuple[str, str]:
    """Per-data-dir Windows Named Events for waking/showing a deep-curbed instance."""
    token = hashlib.sha256(str(base_dir.expanduser().resolve()).casefold().encode("utf-8")).hexdigest()[:16]
    return f"Local\\FoilPageShow-{token}", f"Local\\FoilPageWake-{token}"


def _signal_named_event(name: str) -> bool:
    if os.name != "nt" or not name:
        return False
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenEventW.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.LPCWSTR]
        kernel.OpenEventW.restype = ctypes.wintypes.HANDLE
        kernel.SetEvent.argtypes = [ctypes.wintypes.HANDLE]
        kernel.SetEvent.restype = ctypes.wintypes.BOOL
        kernel.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        kernel.CloseHandle.restype = ctypes.wintypes.BOOL
        EVENT_MODIFY_STATE = 0x0002
        handle = kernel.OpenEventW(EVENT_MODIFY_STATE, False, name)
        if not handle:
            return False
        try:
            return bool(kernel.SetEvent(handle))
        finally:
            kernel.CloseHandle(handle)
    except Exception:
        return False


def _allow_set_foreground_window() -> None:
    """Grant any running FoilPage process permission to take foreground focus on Windows."""
    if os.name != "nt":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.AllowSetForegroundWindow.argtypes = [ctypes.wintypes.DWORD]
        user32.AllowSetForegroundWindow.restype = ctypes.wintypes.BOOL
        user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
    except Exception:
        pass


def _bring_window_to_front(window: object) -> None:
    """Reliably restore and surface the WinForms/WebView2 window above the browser on Windows."""
    if os.name != "nt" or window is None:
        return
    native = getattr(window, "native", None)
    if native is None:
        return

    def _activate_hwnd() -> None:
        try:
            raw_handle = getattr(native, "Handle", None)
            if raw_handle is None:
                return
            hwnd = int(raw_handle.ToInt64()) if hasattr(raw_handle, "ToInt64") else int(raw_handle)
            if not hwnd:
                return
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            SW_RESTORE = 9
            SW_SHOW = 5
            HWND_TOPMOST = ctypes.c_void_p(-1)
            HWND_NOTOPMOST = ctypes.c_void_p(-2)
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_SHOWWINDOW = 0x0040
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)
            fg_hwnd = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
            try:
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)
            if callable(getattr(native, "Activate", None)):
                native.Activate()
        except Exception:
            pass

    try:
        if callable(getattr(native, "BeginInvoke", None)):
            import System.Windows.Forms as WinForms
            native.BeginInvoke(WinForms.MethodInvoker(_activate_hwnd))
            return
    except Exception:
        pass
    _activate_hwnd()


def _activate_running_instance(data_dir: str | None, *, show: bool) -> bool:
    store = SettingsStore(base_dir=data_dir) if data_dir else SettingsStore()
    show_event, wake_event = _instance_event_names(store.base_dir)
    if not show:
        _signal_named_event(wake_event)
        return True
    _allow_set_foreground_window()
    settings = store.load()
    token = settings.get("local_api_token", "")
    if token:
        connection = http.client.HTTPConnection(
            "127.0.0.1", int(settings.get("local_api_port", 18765)), timeout=0.5,
        )
        try:
            connection.request(
                "POST", "/v1/show", body=b"{}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            data = json.loads(response.read().decode("utf-8") or "{}")
            if response.status == 200 and data.get("shown") is True:
                return True
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        finally:
            connection.close()
    # Deep-curbed instances stop LocalApiServer; wake + show via Named Event.
    return _signal_named_event(show_event)


class WebDesktopApp:
    """WebView2 版桌面应用：组装引擎组件并托管桥接窗口。"""

    def __init__(
        self,
        *,
        data_dir: str | None = None,
        demo: bool = False,
        start_worker: bool = True,
        window_title: str = APP_NAME,
        initially_hidden: bool = False,
        ui_dir: str | None = None,
        create_window: bool = True,
    ) -> None:
        log.info("WebDesktopApp.__init__ start")
        self.settings_store = SettingsStore(base_dir=data_dir) if data_dir else SettingsStore()
        self.controller = AppController(self.settings_store)
        settings = self.controller.settings
        self.demo = demo
        self._closed = False
        self._close_lock = threading.RLock()
        self._window = None
        self._window_hidden = bool(initially_hidden)
        self._instance_event_stop = threading.Event()
        self._instance_event_handles: list[int] = []
        self._launch_context = {"mode": "background" if initially_hidden else "manual", "sequence": 0}
        self._resize_callback = None
        self._native_drag = None
        self._native_icons = None
        self._folder_watcher = FolderWatcher()
        self._notification_identity = register_identity(_resource_path("assets", "icons", "foilpage.png")) if not demo else False
        self.tray: TrayController | None = None
        self.local_api: LocalApiServer | None = None
        self._push_timer: threading.Timer | None = None
        self._push_wake = threading.Event()
        self._push_thread: threading.Thread | None = None
        self._notification_stop = threading.Event()
        self._notification_thread: threading.Thread | None = None
        self._notification_events: list[dict] = []
        self._notification_events_lock = threading.Lock()
        self._quit_watchdog_armed = False
        _init_theme = str(settings.get("theme") or "").strip().lower()
        self._native_theme = "light" if _init_theme in _LIGHT_NATIVE_THEMES else "dark"

        # Keep the database bound to this desktop. Re-evaluate limits on every
        # spawn, including supervised restarts. The worker reads the model cache
        # from the same settings snapshot as the other per-job ASR options.
        def command():
            return worker_command(
                ROOT,
                settings["database_path"],
                settings_dir=str(self.settings_store.base_dir),
                poll=settings["poll_seconds"],
                heartbeat=settings["heartbeat_seconds"],
                lease_timeout=settings["lease_timeout_seconds"],
                concurrency=self._effective_concurrency(),
                asr_concurrency=self._effective_asr_concurrency(),
            )
        self.worker = WorkerProcessManager(
            command,
            auto_restart=settings.get("worker_auto_restart", True),
            log_callback=self._worker_log_line,
            environment_provider=self._worker_environment,
        )
        from engine.postprocess_store import PostprocessStore
        self.bridge = Bridge(
            self.controller,
            self.worker,
            self.settings_store,
            window_provider=lambda: self._window,
            on_quit=self._quit,
            local_api_provider=lambda: self.local_api,
            native_theme_applier=self.set_native_theme,
            notifier=self._notify_bubble,
            launch_context_provider=lambda: self._launch_context,
            native_drag_provider=lambda: bool(self._native_drag and self._native_drag.enabled),
            postprocess_store=PostprocessStore(settings["database_path"]),
            beeper=self._notify_beep,
        )
        self._notifications = TaskNotifications(self._notify_bubble, beep=self._notify_beep)
        self._notifications.update(self.bridge.get_notification_tasks())
        self.resource_guard = ResourceGuard(
            settings_provider=lambda: self.controller.settings,
            busy_probe=self._resource_busy_probe,
            pending_transcription_probe=self.controller.has_pending_transcription,
            worker_running_probe=lambda: bool(self.worker.running),
            stop_worker=self._stop_worker_for_curb,
            start_worker=self.worker.start,
            local_api_running_probe=lambda: bool(self.local_api is not None and self.local_api.healthy),
            stop_local_api=self._stop_local_api_for_curb,
            start_local_api=self._start_local_api_for_curb,
            recover_local_api=lambda: self._start_local_api_for_curb(recover=True),
            set_download_standby=self._set_download_standby,
            media_preview_running_probe=self.bridge.media_preview_running,
            close_media_preview=self.bridge.close_media_preview,
            reclaim_memory=self._reclaim_all_memory,
            suspend_hidden_webview=self._suspend_hidden_webview,
            restore_blocked_probe=lambda: self.bridge._restore_entry_error() is not None,
        )
        self.bridge.set_resource_guard(self.resource_guard)
        self.controller.set_work_enqueued_callback(self.resource_guard.on_work_enqueued)

        # Dedicated caption surface; controls are outside the drag region.
        webview.settings["DRAG_REGION_SELECTOR"] = ".window-drag-fallback"
        webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = False

        if create_window:
            index_path = Path(ui_dir) / "index.html" if ui_dir else WEBVIEW_UI_DIR / "index.html"
            if not index_path.is_file():
                raise FileNotFoundError(f"前端入口缺失: {index_path}")
            self._window = webview.create_window(
                window_title,
                url=str(index_path),
                js_api=None,
                width=1280,
                height=800,
                min_size=(560, 500),
                background_color=("#e7ece5" if self._native_theme == "light" else "#282f2b"),
                hidden=initially_hidden,
                frameless=True,
                resizable=True,
                easy_drag=False,
            )
            expose_bridge(self._window, self.bridge)
            self._window.events.closing += self._on_closing
            self._window.events.closed += self._on_closed
            self._window.events.before_show += self._prepare_native_drag
            self._window.events.loaded += lambda: self.bridge._bind_media_drop(self._window)
            self._window.events.closed += self._release_native_icons

        if demo:
            self._seed_demo()
        self._start_local_api_for_curb()
        if start_worker and settings.get("worker_auto_start", True) and not demo:
            log.info("starting worker")
            self.worker.start()
            log.info("worker started")
        if not demo:
            tray = TrayController(
                icon_path=_resource_path("assets", "icons", "foilpage.ico"),
                show=self._show_from_api,
                quit_app=self._request_quit,
                version=APP_VERSION,
                curb_resources=self._curb_from_tray,
                wake_services=self._wake_from_tray,
            )
            if tray.start():
                self.tray = tray
            log.info("tray started=%s", self.tray is not None)

    # ------------------------------------------------------------ lifecycle
    def _resource_busy_probe(self) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        if self.controller.has_pending_transcription():
            reasons.append("transcription")
        if self.controller.has_active_downloads():
            reasons.append("download")
        if self.bridge._has_active_postprocessing():
            reasons.append("postprocess")
        if self.bridge._model_download.get("name"):
            reasons.append("model_download")
        scan_status = getattr(self.controller, "video_catalog", None)
        if scan_status is not None:
            probe = getattr(scan_status, "snapshot", None)
            if not callable(probe):
                probe = getattr(scan_status, "status", None)
            if callable(probe):
                try:
                    info = probe()
                    if isinstance(info, Mapping) and info.get("running"):
                        reasons.append("video_scan")
                except Exception:
                    pass
        api = self.local_api
        if api is not None and getattr(api, "pairing_active", False):
            reasons.append("browser_pairing")
        playback_probe = getattr(self.bridge, "is_video_playback_active", None)
        if callable(playback_probe):
            try:
                if playback_probe():
                    reasons.append("video_playback")
            except Exception:
                pass
        return bool(reasons), reasons

    def _stop_worker_for_curb(self) -> None:
        timeout = 8
        try:
            timeout = max(1, int(self.controller.settings.get("worker_stop_timeout", 8)))
        except Exception:
            pass
        self.worker.stop(timeout=timeout)

    def _stop_local_api_for_curb(self) -> None:
        api = self.local_api
        if api is not None:
            api.stop(timeout=2)

    def _local_api_allowed(self) -> bool:
        return (not self.demo and not self._closed and not self._notification_stop.is_set()
                and self.controller.settings.get("local_api_enabled", True)
                and self.bridge._restore_entry_error() is None)

    def _start_local_api_for_curb(self, *, recover: bool = False) -> bool:
        if not self._local_api_allowed():
            return False
        try:
            if self.local_api is None:
                self.local_api = LocalApiServer(
                    self.controller,
                    show_callback=self._show_from_api,
                    quit_callback=self._quit,
                    desktop_login_callback=self.bridge._web_login_proof,
                    agent_operations=self.bridge.agent_operations_facade(),
                    app_version=CLIENT_CONFIG_COMPATIBILITY_VERSION,
                    watchdog_allowed=self._local_api_allowed,
                    on_video_imported=self.bridge.schedule_video_combing_check,
                )
                recover = False
            self.local_api.start(recover=recover)
            if self.local_api.healthy:
                self._port_conflict_notified = False
                return True
            return False
        except OSError as exc:
            log.warning("本地连接服务启动失败，将在后台重试 (%s)", exc)
            if not getattr(self, "_port_conflict_notified", False):
                self._port_conflict_notified = True
                port = int(self.controller.settings.get("local_api_port", 18765))
                self._notify_bubble(
                    "FoilPage 本地端口被占用",
                    f"端口 {port} 已被本机其他程序占用，浏览器扩展暂无法连接；关闭冲突程序后将自动恢复。",
                )
            return False

    def _set_download_standby(self, enabled: bool) -> None:
        api = self.local_api
        coordinator = getattr(api, "coordinator", None) if api is not None else None
        if coordinator is not None and callable(getattr(coordinator, "set_standby", None)):
            coordinator.set_standby(enabled)

    def _reclaim_all_memory(self) -> None:
        if hasattr(self.controller, "reclaim_memory"):
            self.controller.reclaim_memory()
        if hasattr(self.bridge, "reclaim_postprocess_memory"):
            self.bridge.reclaim_postprocess_memory()

    def _suspend_hidden_webview(self) -> bool:
        """Best-effort WebView2 TrySuspendAsync while hidden in tray on Windows."""
        if os.name != "nt" or not getattr(self, "_window_hidden", False):
            return False
        window = self._window
        native = getattr(window, "native", None) if window is not None else None
        webview_ctrl = getattr(native, "webview", None) if native is not None else None
        if native is None or webview_ctrl is None:
            return False
        try:
            import System.Windows.Forms as WinForms

            def _try_suspend() -> None:
                try:
                    core = getattr(webview_ctrl, "CoreWebView2", None)
                    if core is not None and hasattr(core, "TrySuspendAsync"):
                        core.TrySuspendAsync()
                except Exception:
                    pass

            if callable(getattr(native, "BeginInvoke", None)):
                native.BeginInvoke(WinForms.MethodInvoker(_try_suspend))
                return True
        except Exception:
            pass
        return False

    def _curb_from_tray(self) -> None:
        guard = getattr(self, "resource_guard", None)
        if guard is None:
            return
        result = guard.curb_now()
        msg = str(result.get("message") or "已收束本地服务与内存占用")
        self._notify_bubble("FoilPage 资源收束", msg)

    def _wake_from_tray(self) -> None:
        guard = getattr(self, "resource_guard", None)
        if guard is None:
            return
        result = guard.wake(start_worker=True, reason="manual")
        msg = str(result.get("message") or "本地服务已恢复待命")
        self._notify_bubble("FoilPage 本地服务", msg)

    def _start_instance_event_watcher(self) -> None:
        """Watch Windows Named Events so desktop/protocol relaunches wake deep-curbed instances."""
        if os.name != "nt" or self.demo:
            return
        show_name, wake_name = _instance_event_names(self.settings_store.base_dir)

        def _watch() -> None:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateEventW.argtypes = [
                ctypes.c_void_p, ctypes.wintypes.BOOL, ctypes.wintypes.BOOL, ctypes.wintypes.LPCWSTR,
            ]
            kernel.CreateEventW.restype = ctypes.wintypes.HANDLE
            kernel.WaitForMultipleObjects.argtypes = [
                ctypes.wintypes.DWORD, ctypes.POINTER(ctypes.wintypes.HANDLE),
                ctypes.wintypes.BOOL, ctypes.wintypes.DWORD,
            ]
            kernel.WaitForMultipleObjects.restype = ctypes.wintypes.DWORD
            kernel.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
            kernel.CloseHandle.restype = ctypes.wintypes.BOOL
            # Auto-reset events (bManualReset=False) for show and wake; manual-reset for stop.
            h_show = kernel.CreateEventW(None, False, False, show_name)
            h_wake = kernel.CreateEventW(None, False, False, wake_name)
            h_stop = kernel.CreateEventW(None, True, False, None)
            if not (h_show and h_wake and h_stop):
                for h in (h_show, h_wake, h_stop):
                    if h:
                        kernel.CloseHandle(h)
                return
            self._instance_event_handles = [int(h_stop)]
            handles = (ctypes.wintypes.HANDLE * 3)(h_stop, h_show, h_wake)
            try:
                while not self._instance_event_stop.is_set() and not self._closed:
                    result = kernel.WaitForMultipleObjects(3, handles, False, 0xFFFFFFFF)
                    if result == 0:  # stop
                        break
                    if result == 1:  # show
                        self._show_from_api()
                    elif result == 2:  # wake background local services
                        guard = getattr(self, "resource_guard", None)
                        if guard is not None:
                            guard.on_window_shown()
                    else:
                        break
            finally:
                self._instance_event_handles = []
                for h in (h_show, h_wake, h_stop):
                    kernel.CloseHandle(h)

        threading.Thread(target=_watch, name="shengjian-instance-events", daemon=True).start()

    def _worker_log_line(self, line: str) -> None:
        """Worker 子进程 stdout 落盘（logs/worker.log 随 desktop.log 轮转）。"""
        logging.getLogger("shengjian.worker").info("%s", line)

    def start(self, *, debug: bool = False) -> None:
        log.info("app.start, launching webview")
        # push_state() 依赖已绑定的 GUI：在 webview.start() 进入 GUI 循环前
        # 直接调用 evaluate_js 会阻塞（pywebview 等待 GUI 线程），因此延迟 1s
        # 由单条常驻后台线程驱动状态推送。
        self._start_push_timer(initial_delay=1.0)
        self._notification_thread = threading.Thread(target=self._notification_loop, daemon=True)
        self._notification_thread.start()
        self._start_instance_event_watcher()
        threading.Thread(target=self._ci_runner_wakeup_once, daemon=True).start()
        log.info("webview.start entering")
        storage_path = None
        if not self.demo:
            webview_cache = validate_storage_path(Path(self.settings_store.base_dir) / "cache" / "webview2")
            webview_cache.mkdir(parents=True, exist_ok=True)
            storage_path = str(webview_cache)
        webview.start(
            self._fix_native_window,
            debug=debug,
            private_mode=self.demo,
            storage_path=storage_path,
        )
        log.info("webview.start returned")

    def _ci_runner_wakeup_once(self) -> None:
        """启动时唤起本机 CI Runner 服务（设置 ci_runner_wakeup 控制；任何异常不影响启动）。"""
        try:
            if self.demo or not self.controller.settings.get("ci_runner_wakeup", False):
                return
            result = ci_runner.wake_runner_service()
            if result in ("started", "start-pending", "start-failed", "probe-failed"):
                log.info("ci runner service wakeup: %s", result)
        except Exception:
            log.exception("ci runner service wakeup failed")

    # -------------------------------------------------- native titlebar
    def _release_native_icons(self) -> None:
        owner = getattr(self, "_native_icons", None)
        if owner is not None:
            owner.close()

    def _prepare_native_drag(self) -> None:
        """before_show runs on the GUI thread before WebView2 navigation."""
        if os.name != "nt" or self._window is None or self._native_drag is not None:
            return
        try:
            self._native_drag = NativeDragController(self._window.native.webview)
        except Exception:
            log.warning("Could not initialize native window dragging", exc_info=True)

    def _native_hwnd(self) -> int | None:
        """当前窗口的 Win32 HWND。"""
        window = self._window
        if window is None:
            return None
        try:
            native = getattr(window, "native", None)
            if native is None:
                return None
            handle = getattr(native, "Handle", None)
            if handle is not None:
                return int(handle.ToInt64())
        except Exception:
            pass
        return None

    def _fix_native_window(self) -> None:
        """Install native sizing behind the custom caption on the GUI thread."""
        last_error = None
        for _ in range(15):
            try:
                hwnd = self._native_hwnd()
                if hwnd:
                    _set_dwm_window_colors(hwnd, dark=self._native_theme == "dark")
                    import System.Windows.Forms as WinForms
                    from System.Drawing import Icon
                    native = self._window.native

                    def apply_icon() -> None:
                        icon_path = _resource_path("assets", "icons", "foilpage.ico")
                        native.Icon = Icon(str(icon_path))
                        if self._native_icons is None:
                            self._native_icons = NativeWindowIcons(hwnd, icon_path)
                        native.Text = APP_NAME
                        if self._resize_callback is None:
                            self._resize_callback = install_resize_frame(hwnd)

                    native.Invoke(WinForms.MethodInvoker(apply_icon))
                    return
            except Exception as exc:
                last_error = (type(exc), exc, exc.__traceback__)
            time.sleep(0.2)
        log.warning("Native window icon/frame initialization did not complete after startup", exc_info=last_error)


    def set_native_theme(self, theme: str) -> None:
        """设置原生标题栏主题色（paper/light/latte/nord-light 为浅色，其余深色），未安装时先记录待用。"""
        raw = str(theme or "").strip().lower()
        resolved = "light" if raw in _LIGHT_NATIVE_THEMES else "dark"
        self._native_theme = resolved
        hwnd = self._native_hwnd()
        if hwnd:
            _set_dwm_window_colors(hwnd, dark=resolved == "dark")

    def _ensure_push_wake(self) -> threading.Event:
        wake = getattr(self, "_push_wake", None)
        if wake is None:
            wake = threading.Event()
            self._push_wake = wake
        return wake

    def _launch_push_timer_later(self) -> None:
        self._start_push_timer(initial_delay=1.0)

    def _start_push_timer(self, *, initial_delay: float = 0.0) -> None:
        wake = self._ensure_push_wake()
        existing = getattr(self, "_push_thread", None)
        if existing is not None and existing.is_alive():
            wake.set()
            return
        thread = threading.Thread(
            target=self._push_loop,
            args=(initial_delay,),
            name="shengjian-state-push",
            daemon=True,
        )
        self._push_thread = thread
        thread.start()

    def _push_loop(self, initial_delay: float = 0.0) -> None:
        wake = self._ensure_push_wake()
        stop = getattr(self, "_notification_stop", None)

        def _stopping() -> bool:
            return bool(self._closed) or (stop is not None and stop.is_set())

        if initial_delay > 0 and not _stopping():
            wake.wait(initial_delay)
            wake.clear()
        while not _stopping():
            hidden = bool(getattr(self, "_window_hidden", False))
            if not hidden:
                try:
                    with (getattr(self, "_notification_events_lock", None) or nullcontext()):
                        events, self._notification_events = self._notification_events, []
                    self.bridge.push_state(events)
                except Exception:
                    if _stopping():
                        return
                    log.debug("状态推送失败", exc_info=True)
            if _stopping():
                return
            hidden = bool(getattr(self, "_window_hidden", False))
            guard = getattr(self, "resource_guard", None)
            if hidden:
                interval = 60.0
            elif guard is not None and guard.is_curbed:
                interval = 5.0
            else:
                interval = PUSH_INTERVAL_SECONDS
            wake.wait(interval)
            wake.clear()

    def _plan_expiry_notice_once(self) -> None:
        """套餐到期预警（先生 2026-10-14）：距到期不足 3 天或已过期时，每天
        至多一条系统通知；去重键写回设置。本地转写不受影响，仅云端权益。"""
        try:
            stop = getattr(self, "_notification_stop", None)
            if getattr(self, "_closed", False) or (stop is not None and stop.is_set()):
                return
            if not self.controller.settings.get("task_notifications", True):
                return
            # 生产环境下仅读取纯本地缓存的订阅评估结果，绝不在通知线程触发 12s 同步网络自愈；
            # 后台刷新由 sync_subscription_in_background() 独立承担。
            if (
                isinstance(self.bridge, Bridge)
                and "get_subscription_status" not in getattr(self.bridge, "__dict__", {})
            ):
                sub_status = self.bridge._subscription_status_locked()
            else:
                sub_status = self.bridge.get_subscription_status()
            notice = sub_status.get("plan_expiry_notice") if isinstance(sub_status, Mapping) else None
            if not notice:
                return
            today = date.today().isoformat()
            scope = [str(self.controller.settings.get("subscription_server_url") or "").rstrip("/"),
                str(self.controller.settings.get("account_user_id") or "local"), str(notice["date"]), str(notice["expired"])]
            notice_key = hashlib.sha256(json.dumps(scope, ensure_ascii=False).encode("utf-8")).hexdigest()
            stored = self.controller.settings.get("plan_expiry_last_notice_day")
            sent = stored.get("keys", []) if isinstance(stored, dict) and stored.get("day") == today else []
            sent = [key for key in sent if isinstance(key, str)] if isinstance(sent, list) else []
            if notice_key in sent:
                return
            last_key, last_attempt = getattr(self, "_plan_expiry_notice_attempt", ("", 0.0))
            if last_key == notice_key and time.monotonic() - last_attempt < 60:
                return
            self._plan_expiry_notice_attempt = (notice_key, time.monotonic())
            local_note = "本地转写与下载无需登录即可继续使用"
            countdown = "24 小时内" if notice["days"] == 0 else f"{notice['days']} 天后"
            message = (f"套餐已到期（{notice['date']}）：云端整理暂停；{local_note}，可在订阅页续费"
                       if notice["expired"] else
                       f"套餐将于 {countdown}（{notice['date']}）到期；到期后云端整理暂停；{local_note}。可在订阅页续费")
            if self._notify_bubble("FoilPage 套餐即将到期" if not notice["expired"] else "FoilPage 套餐已到期", message):
                self.controller.save_settings({"plan_expiry_last_notice_day": {"day": today, "keys": [*sent, notice_key][-64:]}})
        except Exception:
            log.exception("套餐到期提醒失败")

    def _notification_loop(self) -> None:
        # 先生 2026-11-15：2026-11-14 08:20 实机 sqlite3.OperationalError
        # （"database or disk is full"，磁盘实际剩余 399GiB）连续 4 分钟每秒
        # 刷屏 234 次堆栈。库级瞬时故障改为指数退避（1s→30s，恢复即复位）；
        # 首次错误附带一行磁盘剩余/库体积诊断，用于区分真满与瞬时锁/配额。
        db_error_delay = 1.0
        guard = getattr(self, "resource_guard", None)
        last_tasks_snapshot: object = None
        last_has_active_tasks = False
        idle_ticks = 0
        last_expiry_check_at: float | None = None
        last_expiry_check_day = ""

        def _stopping() -> bool:
            return bool(self._closed) or self._notification_stop.is_set()

        while not self._notification_stop.is_set():
            wait_seconds = _notification_poll_interval(
                has_active_tasks=last_has_active_tasks,
                window_hidden=bool(getattr(self, "_window_hidden", False)),
                is_curbed=bool(guard is not None and guard.is_curbed),
                idle_ticks=idle_ticks,
            )
            if guard is not None:
                woke = guard.wake_event.wait(wait_seconds)
                if woke:
                    guard.wake_event.clear()
                    idle_ticks = 0
                if self._notification_stop.is_set():
                    return
            elif self._notification_stop.wait(wait_seconds):
                return
            try:
                # 缩小 _close_lock 临界区：仅在读取 DB 快照与轻量状态检查瞬间持锁；
                # 通知弹窗、保留清理、订阅预警与资源收束全部在锁外执行，绝不阻塞 _close()。
                with self._close_lock:
                    if _stopping():
                        return
                    tasks_snapshot = self.bridge.get_notification_tasks()
                    settings_snapshot = (
                        dict(self.controller.settings)
                        if isinstance(self.controller.settings, dict)
                        else self.controller.settings
                    )
                if _stopping():
                    return
                if last_tasks_snapshot is not None and tasks_snapshot is last_tasks_snapshot:
                    events: list[dict] = []
                    has_active_tasks = last_has_active_tasks
                else:
                    last_tasks_snapshot = tasks_snapshot
                    has_active_tasks = any(
                        str(task.get("status") or "") not in _TERMINAL_TASK_STATUSES
                        for task in tasks_snapshot
                    )
                    last_has_active_tasks = has_active_tasks
                    if isinstance(self._notifications, TaskNotifications):
                        # Windows banners and sounds can be muted without losing in-app results.
                        external = settings_snapshot.get("task_notifications", True)
                        events = self._notifications.update(
                            tasks_snapshot,
                            notify_download=external and settings_snapshot.get("notify_on_download_complete", True),
                            notify_transcribe=external and settings_snapshot.get("notify_on_transcribe_complete", True),
                        )
                    else:
                        events = self._notifications.update(
                            tasks_snapshot,
                            enabled=settings_snapshot.get("task_notifications", True),
                        )
                if events:
                    with (getattr(self, "_notification_events_lock", None) or nullcontext()):
                        self._notification_events.extend(events)
                        self._notification_events[:] = self._notification_events[-10:]
                    push_wake = getattr(self, "_push_wake", None)
                    if push_wake is not None and not getattr(self, "_window_hidden", False):
                        push_wake.set()
                if _stopping():
                    return
                self.bridge.sync_subscription_in_background()
                self.bridge.sync_product_notifications_in_background()
                if _stopping():
                    return
                with self.controller.media_action_lock:
                    if _stopping():
                        return
                    self.controller.failed_task_retention.run_if_due(self.controller.settings)
                if _stopping():
                    return
                # StorageRetentionScheduler acquires its own lock BEFORE controller._writable_action()
                # (media_action_lock). Never wrap it in media_action_lock here or manual
                # run_auto_cleanup_now() triggers an AB-BA deadlock.
                retention = self.controller.storage_retention
                if isinstance(retention, StorageRetentionScheduler):
                    retention.run_if_due(
                        self.controller,
                        self.controller.settings,
                        preview_server=getattr(self.bridge, "_media_preview", None),
                        busy_document_check=getattr(self.bridge, "is_document_busy_for_deletion", None),
                        busy_media_ids=getattr(self.bridge, "active_deinterlace_media_ids", lambda: frozenset())(),
                    )
                else:
                    retention.run_if_due(
                        self.controller,
                        self.controller.settings,
                        preview_server=getattr(self.bridge, "_media_preview", None),
                    )
                if _stopping():
                    return
                watcher = getattr(self, "_folder_watcher", None)
                if watcher is not None:
                    watcher.poll_if_due(
                        self.controller,
                        self.controller.settings,
                        on_enqueued=lambda: self.bridge._notify_work_enqueued("transcription"),
                    )
                if _stopping():
                    return
                now_mono = time.monotonic()
                today_iso = date.today().isoformat()
                if (
                    last_expiry_check_at is None
                    or today_iso != last_expiry_check_day
                    or (now_mono - last_expiry_check_at) >= PLAN_EXPIRY_CHECK_INTERVAL_SECONDS
                ):
                    last_expiry_check_at = now_mono
                    last_expiry_check_day = today_iso
                    self._plan_expiry_notice_once()
                if _stopping():
                    return
                if guard is not None:
                    guard.tick()
                idle_ticks = 0 if (has_active_tasks or events) else min(idle_ticks + 1, 10)
                db_error_delay = 1.0
            except sqlite3.OperationalError as error:
                if _stopping():
                    return
                idle_ticks = 0
                if db_error_delay <= 1.0:
                    log.error(
                        "任务通知数据库读取失败，开始退避: %s; %s",
                        error,
                        self._database_health_snapshot(),
                    )
                self._notification_stop.wait(db_error_delay)
                db_error_delay = min(db_error_delay * 2, 30.0)
            except Exception:
                if _stopping():
                    return
                log.exception("任务通知检查失败")

    def _database_health_snapshot(self) -> str:
        """退避首错时的一次性库健康摘要；自身异常不影响退避主流程。"""
        try:
            db_path = Path(str(self.controller.settings.get("database_path") or ""))
            free = shutil.disk_usage(db_path.parent).free if str(db_path) else None
            size = db_path.stat().st_size if str(db_path) and db_path.exists() else None
            return (
                f"disk_free={free / 1024 ** 3:.1f}GiB" if free is not None else "disk_free=unknown"
            ) + (
                f", db_size={size / 1024 ** 2:.1f}MiB" if size is not None else ", db_size=unknown"
            )
        except Exception:
            return "disk_free=unknown, db_size=unknown"

    def _on_closing(self) -> bool | None:
        """驻留托盘时，关闭窗口仅隐藏；否则允许关闭并清理。"""
        if (
            not self._closed
            and self.controller.settings.get("close_to_tray", True)
            and self.tray is not None
            and self.tray.available
        ):
            try:
                self._window.hide()
                self._window_hidden = True
                if not self.controller.settings.get("tray_hide_notified", False):
                    self._notify_bubble("FoilPage 已转入后台托盘", "任务会在后台继续，右键托盘图标可退出或收束占用。")
                    threading.Thread(
                        target=lambda: self.controller.save_settings({"tray_hide_notified": True}),
                        name="foilpage-tray-flag",
                        daemon=True,
                    ).start()
            except Exception:
                return None
            return False
        return None

    def _on_closed(self) -> None:
        self._close()

    def _show_from_api(self, page: str = "") -> None:
        guard = getattr(self, "resource_guard", None)
        if guard is not None:
            guard.on_window_shown()
        window = self._window
        if window is None:
            return
        self._window_hidden = False
        if not page:
            page = "workbench" if self.controller.settings.get("setup_completed") is True else "setup"
        if page in {"setup", "workbench"}:
            self._launch_context = {"mode": "manual", "sequence": self._launch_context["sequence"] + 1}
        try:
            window.show()
            window.restore()
            _bring_window_to_front(window)
        except Exception:
            pass
        if not self._closed:
            push_wake = getattr(self, "_push_wake", None)
            if push_wake is not None:
                push_wake.set()
            push_thread = getattr(self, "_push_thread", None)
            if push_thread is None or not push_thread.is_alive():
                def _push_after_show() -> None:
                    try:
                        with (getattr(self, "_notification_events_lock", None) or nullcontext()):
                            events, self._notification_events = self._notification_events, []
                        self.bridge.push_state(events)
                    except Exception:
                        pass
                threading.Thread(target=_push_after_show, name="shengjian-show-push", daemon=True).start()
        # Keep native navigation restricted to known pages and opaque local IDs.
        target = re.fullmatch(r"(document|download):([0-9a-f]{12})", page)
        if target or page in {"setup", "subscription", "workbench", "videos", "library", "browser", "links", "import", "settings"}:
            def _navigate() -> None:
                if target:
                    kind, key = target.groups()
                    ids = ["job:" + key] if kind == "document" else ["dl:" + key]
                    if kind == "download":
                        # Imported downloads share the transcription's row.
                        try:
                            row = self.controller.downloads.get(key) or {}
                            linked = str(row.get("job_id") or "")
                            if re.fullmatch(r"[0-9a-f]{12}", linked):
                                ids.append("job:" + linked)
                        except Exception:
                            log.debug("Could not resolve the linked task", exc_info=True)
                    payload = json.dumps({"view": "library" if kind == "document" else "workbench", "taskIds": ids})
                    js = (f"if (window.__appReady && window.openNativeTarget) {{ window.openNativeTarget({payload}); }} "
                          f"else {{ window.__pendingNativeView = {payload}; }} true;")
                else:
                    js = (f"if (window.__appReady && typeof switchView === 'function') {{ switchView('{page}'); }} "
                          f"else {{ window.__pendingNativeView = '{page}'; }} true;")
                for _ in range(6):
                    try:
                        window.evaluate_js(js)
                        return
                    except Exception:
                        pass
                    time.sleep(0.25)
            threading.Thread(target=_navigate, name="shengjian-show-page", daemon=True).start()

    def _worker_environment(self) -> dict[str, str]:
        settings = self.controller.settings
        policy = service_http.network_policy_for(
            settings.get("download_proxy_policy"),
            settings.get("download_proxy_url"),
        )
        return service_http.worker_environment(os.environ, policy)

    def _effective_concurrency(self) -> int:
        """BYOK 本地/自带密钥模式默认 8 路流水线高并发（可由 worker_concurrency 调优）；托管模式走订阅档位。"""
        try:
            current_settings = self.settings_store.load()
        except Exception:
            current_settings = {}
        billing_mode = str(current_settings.get("agent_billing_mode") or "byok").strip().lower()
        if billing_mode != "hosted" or not (current_settings.get("agent_enabled")
                                            or current_settings.get("title_optimization_enabled")):
            try:
                configured = int(current_settings.get("worker_concurrency") or 0)
            except (TypeError, ValueError):
                configured = 0
            return max(1, min(16, configured)) if configured >= 1 else 8
        try:
            from engine.subscription import FREE_CONCURRENCY, status as subscription_status
            from engine.device import device_id

            st = subscription_status(current_settings, device_id=device_id(self.settings_store.base_dir))
            if st.get("active") or st.get("credit_pack_balance"):
                return int(st.get("max_concurrency") or FREE_CONCURRENCY)
        except Exception:
            pass
        # Unlimited credits do not imply unlimited hosted concurrency.
        return 1

    def _effective_asr_concurrency(self) -> int:
        try:
            val = int(self.settings_store.load().get("asr_concurrency") or 0)
            return max(0, min(4, val))
        except Exception:
            return 0

    def _notify_bubble(self, title: str, message: str) -> bool:
        """Notification-area bubble for task completion / failure.

        True means Windows accepted the request through the live tray icon.
        Unavailable delivery is logged and exposed to the in-app fallback.
        """
        try:
            if getattr(self, "_notification_identity", False) and show_toast(title, message):
                return True
            tray = self.tray
            if tray is not None and tray.notify(title, message):
                return True
        except Exception:
            pass
        try:
            log.warning("系统通知不可用: %s", title)
            return False
        except Exception:
            return False

    def _notify_beep(self, kind: str) -> None:
        """终端态提示音：按设置的预设组/自定义 WAV 播放（非 Windows 静默跳过）。"""
        try:
            from app.notification_sounds import play_notification_sound

            play_notification_sound(kind, self.controller.settings)
        except Exception:
            pass

    def _arm_quit_watchdog(self) -> None:
        r"""先生 2026-11-16：退出兜底看门狗（只武装一次）。

        清理链任何一环卡死——_close_lock 被轮询饿死、GUI 线程被长 RPC
        占住导致 destroy 排队、pystray 非 daemon 托盘线程悬挂——都会让
        进程僵死并占住 Local\FoilPageDesktop 单例互斥量（2026-08-26 实测
        点退出后 12 分钟才死，期间无法启动新实例）。看门狗在退出发起
        30 秒后强制结束进程：必死、互斥量必释放、立即可再启动。
        """
        if self._quit_watchdog_armed:
            return
        self._quit_watchdog_armed = True

        def _watchdog() -> None:
            time.sleep(30)
            logging.getLogger("shengjian.desktop").error(
                "退出收尾超过 30 秒未完成，看门狗强制结束进程"
            )
            os._exit(0)

        threading.Thread(target=_watchdog, name="shengjian-quit-watchdog", daemon=True).start()

    def _quit(self) -> None:
        """清理并销毁窗口；可由托盘、桥接或窗口事件重复调用。"""
        self._arm_quit_watchdog()
        try:
            self._close()
        except Exception:
            log.exception("退出清理失败，继续关闭窗口")
        finally:
            # pywebview marshals destroy_window through the WinForms GUI
            # thread. It must still run when stopping an already-dead Worker
            # raises from the tray callback thread.
            if self._window is not None:
                try:
                    self._window.destroy()
                except Exception:
                    pass

    def _request_quit(self) -> None:
        """托盘退出入口。

        pystray 回调来自独立消息线程；退出动作必须经过同一个幂等入口，
        不能只隐藏窗口或只停止托盘，否则主循环/Worker/本地 API 可能残留。
        pywebview 的 destroy_window 会在 WinForms UI 线程执行实际销毁。
        """
        # Never stop/join the pystray loop from its own menu callback thread.
        threading.Thread(target=self._quit, name="shengjian-quit", daemon=True).start()

    def _close(self) -> None:
        # 先生 2026-11-16：先叫停通知循环并等它退出当前一轮（最多 3s），
        # 再取 _close_lock。轮询每秒全程持锁做库读与同步，数据库抖动时
        # 单轮可持锁数秒且立即重入，退出会被反复插队饿死（2026-11-14 磁盘
        # 满风暴的实测形态）。停止事件置位后循环不再重新取锁，等待上界即
        # 当前一轮的剩余时长。
        stop = getattr(self, "_notification_stop", None)
        if stop is not None:
            stop.set()
        push_wake = getattr(self, "_push_wake", None)
        if push_wake is not None:
            push_wake.set()
        guard = getattr(self, "resource_guard", None)
        if guard is not None:
            guard.wake_event.set()
        inst_stop = getattr(self, "_instance_event_stop", None)
        if inst_stop is not None:
            inst_stop.set()
        for raw_handle in list(getattr(self, "_instance_event_handles", ())):
            try:
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.SetEvent.argtypes = [ctypes.wintypes.HANDLE]
                kernel.SetEvent.restype = ctypes.wintypes.BOOL
                kernel.SetEvent(ctypes.wintypes.HANDLE(raw_handle))
            except Exception:
                pass
        notification_thread = getattr(self, "_notification_thread", None)
        if notification_thread is not None and notification_thread is not threading.current_thread():
            notification_thread.join(timeout=3)
        push_thread = getattr(self, "_push_thread", None)
        if push_thread is not None and push_thread is not threading.current_thread():
            push_thread.join(timeout=1)
        log.info("正在退出，收尾中…")
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            if push_wake is not None:
                push_wake.set()
            if self._push_timer is not None:
                self._push_timer.cancel()
                self._push_timer = None
            tray = self.tray
            self.tray = None
            local_api = self.local_api
            self.local_api = None
            # Each component must be stopped even if an earlier stop fails.
            # 先生 2026-11-16：Worker 优雅窗口从固定 2s 加宽到可配置
            # worker_stop_timeout（默认 8s）——转写任务在段边界协作取消后
            # 通常能在窗口内排干，避免硬杀丢租约与落盘。
            worker_stop_timeout = 8
            try:
                worker_stop_timeout = max(1, int(self.controller.settings.get("worker_stop_timeout", 8)))
            except Exception:
                pass
            cleanups = [lambda: self.worker.stop(timeout=worker_stop_timeout)]
            if local_api is not None:
                cleanups.append(lambda: local_api.stop(timeout=2))
            bridge = getattr(self, "bridge", None)
            if bridge is not None:
                cleanups.append(bridge.close_postprocessing)
                cleanups.append(bridge.close_media_preview)
            def _close_controller() -> None:
                if (
                    notification_thread is not None
                    and notification_thread is not threading.current_thread()
                    and notification_thread.is_alive()
                ):
                    notification_thread.join(timeout=0.5)
                    if notification_thread.is_alive():
                        log.warning(
                            "通知与清理线程仍在运行，跳过强制关闭共享数据库连接以交由进程退出回收"
                        )
                        return
                self.controller.close()

            cleanups.append(_close_controller)
            cleanups.append(shutdown_notifier)
            if tray is not None:
                cleanups.append(tray.stop)
            for cleanup in cleanups:
                try:
                    cleanup()
                except Exception:
                    log.exception("退出组件清理失败")

    # ---------------------------------------------------------------- demo
    def _seed_demo(self) -> None:
        demo_dir = Path(self.controller.settings_store.base_dir) / "demo-media"
        demo_dir.mkdir(parents=True, exist_ok=True)
        samples = (
            ("产品访谈.mp4", b"demo-video-1"),
            ("课程录音.wav", b"RIFF-demo-audio-2"),
            ("会议片段.m4a", b"demo-audio-3"),
        )
        for name, data in samples:
            path = demo_dir / name
            if not path.exists():
                path.write_bytes(data)
        self.controller.import_files([str(demo_dir / name) for name, _data in samples])
        rows = self.controller.media.list_media()
        if rows and not self.controller.queue.list_jobs():
            self.controller.enqueue_media([rows[0]["id"]])




_LOG_DIRECTORY: Path | None = None


def _runtime_log_dir(base_dir: str | Path | None = None) -> Path:
    """运行数据目录下的 logs 子目录（F06：日志统一落盘并轮转）。"""
    log_dir = validate_storage_path(default_logs_dir(base_dir=base_dir))
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _setup_logging(base_dir: str | Path | None = None) -> None:
    global _LOG_DIRECTORY
    log_dir = _runtime_log_dir(base_dir)
    _LOG_DIRECTORY = log_dir
    level = logging.DEBUG if os.environ.get("SHENGJIAN_DEBUG_LOG") else logging.INFO
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handler = logging.handlers.RotatingFileHandler(
        log_dir / "desktop.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(level)
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    logging.getLogger("shengjian.worker").propagate = True


def _verify_packaged_preview(app) -> None:
    """Opt-in release check, exclusively inside the supplied isolated data dir."""
    import subprocess
    import uuid
    from urllib.request import Request, urlopen
    from engine.audio import get_ffmpeg
    base = Path(app.settings_store.base_dir)
    source = base / f"smoke-preview-{uuid.uuid4().hex}.mp4"
    subprocess.run([get_ffmpeg(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=12", "-t", "1", "-pix_fmt", "yuv420p", str(source)],
                   check=True, timeout=15, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    item = app.controller.media.import_file(str(source)).item
    preview = app.bridge.get_video_preview(item["id"])
    if preview.get("ok") is not True:
        raise RuntimeError("随包视频预览初始化失败")
    with urlopen(Request(preview["preview_url"], headers={"Range": "bytes=0-31"}), timeout=5) as response:
        if response.status != 206 or len(response.read()) != 32:
            raise RuntimeError("随包视频流与进度定位失败")
    with urlopen(preview["thumbnail_url"], timeout=15) as response:
        cover = response.read()
        if response.status != 200 or not cover.startswith(b"\xff\xd8"):
            raise RuntimeError("随包封面解码失败")
    (base / "media-preview-smoke.json").write_text(json.dumps({"ok": True, "version": APP_VERSION,
        "byte_range": True, "real_cover_jpeg": True, "cover_bytes": len(cover)}, ensure_ascii=False), encoding="utf-8")
    _verify_packaged_browser_import(app, source)


def _verify_packaged_browser_import(app, source: Path) -> None:
    """Exercise the frozen receipt validator during isolated release smoke."""
    from app.download_coordinator import DownloadCoordinator
    from engine.downloader import DownloadAdapterError

    base = Path(app.settings_store.base_dir)
    coordinator = DownloadCoordinator(app.controller)
    def pending_job(label):
        job = coordinator.store.create("https://www.douyin.com/video/1234567890123456", label, "douyin", {
            "mode": "browser", "browser_fallback": True, "transcribe_after_download": False,
            "managed_download_root": str(base / "browser-managed"),
        })
        for status in ("resolving", "awaiting_browser"):
            coordinator.store.transition(job["id"], status)
        return job
    try:
        job = pending_job("packaged-browser-receipt")
        imported = coordinator.submit_local_file(str(source), download_id=job["id"],
            transcribe=False, validate_media=True)
        if (coordinator.store.get(job["id"])["status"] != "done" or imported["job_id"] is not None
                or not Path(imported["path"]).is_file()):
            raise RuntimeError("随包浏览器有效媒体接收失败")
        bad = base / "browser-denied.mp4"
        bad.write_text("<html>access denied</html>", encoding="utf-8")
        rejected = pending_job("packaged-invalid-receipt")
        media_before = len(app.controller.media.list_media())
        try:
            coordinator.submit_local_file(str(bad), download_id=rejected["id"],
                transcribe=False, validate_media=True)
        except DownloadAdapterError as exc:
            if exc.code != "media_not_video":
                raise RuntimeError("随包媒体校验组件不可用") from exc
        else:
            raise RuntimeError("随包浏览器错误正文被误当成视频")
        if len(app.controller.media.list_media()) != media_before or app.controller.queue.list_jobs():
            raise RuntimeError("随包浏览器校验创建了额外资料或处理任务")
        (base / "browser-import-smoke.json").write_text(json.dumps({
            "ok": True, "version": APP_VERSION, "frozen_receiver": bool(getattr(sys, "frozen", False)),
            "valid_video_imported": True, "same_download_task_done": True,
            "invalid_html_rejected": True, "processing_jobs": 0,
        }), encoding="utf-8")
    finally:
        coordinator.stop()


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FoilPage 桌面工作台（WebView2）")
    parser.add_argument("--data-dir", default=None, help="覆盖运行数据目录（测试用）")
    parser.add_argument("--demo", action="store_true", help="载入演示媒体，不启动 Worker")
    parser.add_argument("--smoke", action="store_true", help="初始化后立即退出")
    parser.add_argument("--smoke-preview", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--background", action="store_true", help="静默运行浏览器连接和转写服务")
    parser.add_argument("--title", default=APP_NAME, help=argparse.SUPPRESS)
    parser.add_argument("--geometry", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--webview-ui", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--debug", action="store_true", help=argparse.SUPPRESS)
    # 协议拉起（2026-10-19）：浏览器一键启动传 URL 作 argv，归一为后台静默
    # 启动，行为与 --background 完全一致。2026-11-16 品牌统一：主协议
    # foilpage://，shengjian:// 保留为存量扩展的兼容别名。
    if argv:
        argv = [
            "--background" if str(item).startswith(("shengjian://", "foilpage://")) else item
            for item in argv
        ]
    args = parser.parse_args(argv)
    if args.smoke_preview and (not args.smoke or not args.data_dir):
        parser.error("预览检查须使用 --smoke 和独立 --data-dir")
    _setup_logging(args.data_dir)
    log.info("desktop_web starting, args=%s", argv)
    if args.smoke:
        import yt_dlp
        from engine.agent_client import _simplified_chinese

        if _simplified_chinese("軟體開發與學習") != "软体开发与学习":
            raise RuntimeError("桌面端繁简转换打包验证失败")

        if not getattr(yt_dlp, "version", None):
            raise RuntimeError("yt-dlp 打包验证失败")
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as downloader:
            for extractor in ("Youtube", "BiliBili", "Douyin", "Twitter"):
                downloader.get_info_extractor(extractor)
    instance = None
    if not args.smoke and not args.demo:
        try:
            instance = SingleInstance()
        except RuntimeError:
            return 0 if _activate_running_instance(args.data_dir, show=not args.background) else 1
    try:
        app = WebDesktopApp(
            data_dir=args.data_dir,
            demo=args.demo,
            start_worker=not (args.demo or args.smoke),
            window_title=args.title,
            initially_hidden=args.background,
            ui_dir=args.webview_ui,
            create_window=not args.smoke,
        )
        try:
            if args.smoke:
                if args.smoke_preview:
                    _verify_packaged_preview(app)
                return 0
            app.start(debug=args.debug)
            return 0
        finally:
            # GUI loop can return from window destroy, while the tray callback
            # may still be winding down. Always perform a final idempotent close.
            app._close()
    finally:
        if instance:
            instance.close()



def main(argv: list[str] | None = None) -> int:
    """Entry point with crash logging (packaged builds have no console)."""
    try:
        return _main(argv)
    except (LibraryLocationError, SettingsError) as exc:
        message = f"原资料库暂不可用，已停止启动以保留原资料。\n\n{exc}"
        print(message, file=sys.stderr)
        if getattr(sys, "frozen", False):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "FoilPage · 资料位置", 0x10)
        return 2
    except BaseException:
        import traceback
        try:
            if _LOG_DIRECTORY is not None:
                (_LOG_DIRECTORY / "desktop_crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise


if __name__ == "__main__":
    sys.exit(main())
