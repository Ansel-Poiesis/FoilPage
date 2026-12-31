# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Lifecycle manager for the independent queue Worker process."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Mapping, Sequence

# STD_INPUT_HANDLE / STD_OUTPUT_HANDLE / STD_ERROR_HANDLE，按 WinAPI 的无符号写法。
_STD_HANDLE_IDS = (-10 & 0xFFFFFFFF, -11 & 0xFFFFFFFF, -12 & 0xFFFFFFFF)
_TASKKILL_EXE = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"),
    "System32",
    "taskkill.exe",
)
_THREAD_TYPE = threading.Thread
_DEFAULT_SLEEP = time.sleep


def _signal_windows_worker_stop_event(pid: int) -> int | None:
    """Create-or-open the PID-scoped Win32 Event and signal graceful stop.

    Returns the open handle so the caller keeps the event object alive until
    the worker observes it (avoiding any startup race before the worker opens
    the same name). Caller must release it with ``_close_windows_stop_event``.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    name = f"Local\\FoilPageWorkerStop-PID-{pid}"
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.SetEvent.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateEventW(None, True, False, name)
    if not handle:
        return None
    if not kernel.SetEvent(handle):
        kernel.CloseHandle(handle)
        return None
    return int(handle)


def _close_windows_stop_event(handle: int | None) -> None:
    if not handle:
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.CloseHandle(wintypes.HANDLE(handle))


def _kill_windows_process_tree(pid: int) -> bool:
    """Force-terminate a timed-out Worker and its child process tree (e.g. ffmpeg.exe)."""
    if os.name != "nt" or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        result = subprocess.run(
            [_TASKKILL_EXE, "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _send_windows_stop_signal(process: subprocess.Popen[str]) -> None:
    """Deliver CTRL_BREAK from a windowed parent without showing a console.

    A frozen Desktop/pythonw parent has no console, unlike CLI test runners.
    Attach only to the worker's existing hidden console for signal delivery;
    never allocate a console or detach a console owned by our caller. The
    parent's own standard handles are restored afterwards (see below).
    """
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetConsoleProcessList.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    kernel.GetConsoleProcessList.restype = wintypes.DWORD
    kernel.AttachConsole.argtypes = [wintypes.DWORD]
    kernel.AttachConsole.restype = wintypes.BOOL
    kernel.FreeConsole.argtypes = []
    kernel.FreeConsole.restype = wintypes.BOOL
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    kernel.SetStdHandle.restype = wintypes.BOOL
    attached = False
    saved_std_handles: list = []
    processes = (wintypes.DWORD * 1)()
    if kernel.GetConsoleProcessList(processes, 1) == 0:
        # 2026-11-25：AttachConsole 会用被挂接控制台的标准句柄覆盖本进程的标准句柄
        # （窗口程序没有 STARTF_USESTDHANDLES 保护）。脱离后这些句柄指向已销毁的控制台，
        # 之后任何继承标准句柄的 subprocess 都报 WinError 6——停止 Worker 一次，就再也
        # 启动不了（GPU 探测同样失败），只能重启应用。先记下原值，脱离后原样恢复。
        saved_std_handles = [kernel.GetStdHandle(kind) for kind in _STD_HANDLE_IDS]
        if not kernel.AttachConsole(process.pid):
            raise ctypes.WinError(ctypes.get_last_error())
        attached = True
    try:
        process.send_signal(signal.CTRL_BREAK_EVENT)
    finally:
        if attached:
            kernel.FreeConsole()
            for kind, handle in zip(_STD_HANDLE_IDS, saved_std_handles):
                kernel.SetStdHandle(kind, handle)


class WorkerProcessManager:
    def __init__(
        self,
        command: Sequence[str] | Callable[[], Sequence[str]],
        *,
        log_callback: Callable[[str], None] | None = None,
        state_callback: Callable[[str], None] | None = None,
        auto_restart: bool = True,
        environment_provider: Callable[[], Mapping[str, str] | None] | None = None,
    ) -> None:
        self.command = command if callable(command) else list(command)
        self.log_callback = log_callback or (lambda _line: None)
        self.state_callback = state_callback or (lambda _state: None)
        self.auto_restart = auto_restart
        self._environment_provider = environment_provider
        self._environment: dict[str, str] | None = None
        self._process: subprocess.Popen[str] | None = None
        self._stop_requested = False
        self._lock = threading.RLock()
        self._monitor: threading.Thread | None = None
        self._backoff_cancel = threading.Event()
        # 先生 2026-11-16：守护重启退避与上限。实机日志曾出现 1.18 秒内
        # "杀掉→重启→再死→再重启"的循环；无退避无上限的守护会把一次环境
        # 故障（DLL 初始化失败、磁盘满）放大成进程风暴。
        self._crash_restarts = 0
        self._started_at = 0.0

    _RESTART_BACKOFF = (2.0, 5.0, 15.0, 60.0)
    _MAX_CONSECUTIVE_RESTARTS = 5
    _STABLE_UPTIME_SECONDS = 300.0

    @property
    def running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    @property
    def pid(self) -> int | None:
        with self._lock:
            return self._process.pid if self.running and self._process else None

    def start(self) -> bool:
        """显式启动（应用启动或用户手动）：崩溃计数清零，重新计守护额度。"""
        with self._lock:
            if self.running:
                return False
            # Cancel any previous monitor thread waiting in its backoff window.
            self._backoff_cancel.set()
            self._backoff_cancel = threading.Event()
            self._stop_requested = False
            self._crash_restarts = 0
            if self._environment_provider is not None:
                environment = self._environment_provider()
                self._environment = dict(environment) if environment is not None else None
            return self._spawn_locked()

    def _spawn_locked(self) -> bool:
        """在已持锁的前提下拉起进程与监控线程；不动退出意图与崩溃计数。"""
        creationflags = 0
        if os.name == "nt":
            # 2026-11-27：改用 CREATE_NO_WINDOW + PID 命名 Win32 Event 优雅退出。
            # 彻底杜绝 Windows 11 下 STARTUPINFO(SW_HIDE) 仍闪烁命令行窗口与
            # 常驻 conhost.exe，也不再污染子进程 env 或触发 AttachConsole。
            creationflags = subprocess.CREATE_NO_WINDOW
        self._process = subprocess.Popen(
            list(self.command()) if callable(self.command) else self.command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
            env=dict(self._environment) if self._environment is not None else None,
        )
        self._started_at = time.monotonic()
        self.state_callback("running")
        cancel_event = self._backoff_cancel
        self._monitor = threading.Thread(
            target=self._monitor_loop, args=(self._process, cancel_event), daemon=True,
        )
        self._monitor.start()
        return True

    def stop(self, timeout: float = 8.0) -> bool:
        with self._lock:
            process = self._process
            self._stop_requested = True
            self._backoff_cancel.set()
        if process is None or process.poll() is not None:
            self.state_callback("stopped")
            return False
        stop_handle: int | None = None
        try:
            if os.name == "nt":
                stop_handle = _signal_windows_worker_stop_event(process.pid)
                if not stop_handle:
                    _send_windows_stop_signal(process)
            else:
                process.send_signal(signal.SIGTERM)
            process.wait(timeout=timeout)
        except (OSError, SystemError, subprocess.TimeoutExpired):
            # Windows: kill the entire process tree BEFORE single-PID terminate() so
            # orphaned children like ffmpeg.exe cannot escape once the parent exits.
            tree_killed = _kill_windows_process_tree(getattr(process, "pid", None))
            if not tree_killed or process.poll() is None:
                try:
                    process.terminate()
                except (OSError, SystemError):
                    pass
            try:
                process.wait(timeout=3)
            except (OSError, SystemError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                except (OSError, SystemError):
                    pass
                try:
                    process.wait(timeout=3)
                except (OSError, SystemError, subprocess.TimeoutExpired):
                    pass
        finally:
            if stop_handle:
                _close_windows_stop_event(stop_handle)
        self.state_callback("stopped")
        return True

    def _monitor_loop(
        self,
        process: subprocess.Popen[str] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if process is None:
            process = self._process
        if process is None:
            return
        if cancel_event is None:
            cancel_event = self._backoff_cancel
        if process.stdout is not None:
            try:
                for line in process.stdout:
                    self.log_callback(line.rstrip())
            finally:
                close_stdout = getattr(process.stdout, "close", None)
                if callable(close_stdout):
                    try:
                        close_stdout()
                    except OSError:
                        pass
        code = process.wait()
        current_thread = threading.current_thread()
        with self._lock:
            stale_monitor = (
                isinstance(self._monitor, _THREAD_TYPE)
                and self._monitor is not current_thread
            )
            expected = self._stop_requested or stale_monitor
            if self._process is process:
                self._process = None
            # Keep the stop decision and restart decision under one lock. A
            # tray/window shutdown racing with process exit must not resurrect
            # a new worker after ``stop()`` has requested termination.
            should_restart = (
                not expected
                and self.auto_restart
                and not self._stop_requested
                and not stale_monitor
            )
            delay = 0.0
            if should_restart:
                uptime = time.monotonic() - self._started_at
                if uptime >= self._STABLE_UPTIME_SECONDS:
                    # 稳定运行过一段时间：这次崩溃视为新事件，重新计数。
                    self._crash_restarts = 0
                if self._crash_restarts >= self._MAX_CONSECUTIVE_RESTARTS:
                    should_restart = False
                else:
                    delay = self._RESTART_BACKOFF[
                        min(self._crash_restarts, len(self._RESTART_BACKOFF) - 1)
                    ]
                    self._crash_restarts += 1
        self.state_callback("stopped" if expected else "crashed")
        if not should_restart:
            cap_reached = (
                not expected and self.auto_restart
                and self._crash_restarts >= self._MAX_CONSECUTIVE_RESTARTS
            )
            if cap_reached:
                self.log_callback(
                    f"Worker 异常退出 ({code})，连续 {self._crash_restarts} 次重启无效，"
                    "停止自动重启；可在应用中手动启动 Worker"
                )
                self.state_callback("disabled")
            return
        self.log_callback(
            f"Worker 异常退出 ({code})，{delay:.0f} 秒后第 {self._crash_restarts} 次重启"
        )
        # 退避在锁外等：等待期间收到 stop()/重新 start() 立即唤醒并放弃重启；
        # 若单测 monkeypatch 了 time.sleep，则沿用该测试钩子以保持零延迟。
        if time.sleep is not _DEFAULT_SLEEP:
            time.sleep(delay)
            if cancel_event.is_set():
                return
        elif cancel_event.wait(delay):
            return
        with self._lock:
            stale_monitor = (
                isinstance(self._monitor, _THREAD_TYPE)
                and self._monitor is not current_thread
            )
            if self._stop_requested or self.running or stale_monitor:
                return
            self._spawn_locked()


def worker_command(
    project_root: Path,
    db_path: str,
    *,
    model_dir: str = "",
    settings_dir: str = "",
    poll: float = 2.0,
    heartbeat: float = 5.0,
    lease_timeout: float = 300.0,
    concurrency: int = 1,
    asr_concurrency: int = 0,
) -> list[str]:
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
        candidates = (
            app_dir / "worker" / "FoilPage-Worker.exe",
            app_dir / "worker" / "VideoToArticle-Worker.exe",
            app_dir.parent / "FoilPage-Worker" / "FoilPage-Worker.exe",
            app_dir.parent / "VideoToArticle-Worker" / "VideoToArticle-Worker.exe",
            app_dir / "FoilPage-Worker.exe",
            app_dir / "VideoToArticle-Worker.exe",
        )
        for candidate in candidates:
            if candidate.is_file():
                executable = str(candidate)
                break
        else:
            raise FileNotFoundError("安装目录中缺少 FoilPage-Worker.exe")
    else:
        executable = sys.executable

    command = [executable]
    if not getattr(sys, "frozen", False):
        command.append(str(project_root / "app" / "worker.py"))
    command.extend([
        "--db", db_path,
        "--poll", str(poll),
        "--heartbeat", str(heartbeat),
        "--lease-timeout", str(lease_timeout),
        "--concurrency", str(max(1, int(concurrency))),
    ])
    if int(asr_concurrency or 0) > 0:
        command.extend(["--asr-concurrency", str(max(1, int(asr_concurrency)))])
    if model_dir:
        command.extend(["--model-dir", model_dir])
    if settings_dir:
        command.extend(["--settings-dir", settings_dir])
    return command


class SingleInstance:
    def __init__(self, name: str = "Local\\FoilPageDesktop") -> None:
        self._handle = None
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            self._handle = kernel32.CreateMutexW(None, False, name)
            if not self._handle or kernel32.GetLastError() == 183:
                if self._handle:
                    kernel32.CloseHandle(self._handle)
                    self._handle = None
                raise RuntimeError("应用已经在运行")

    def close(self) -> None:
        if self._handle:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None
