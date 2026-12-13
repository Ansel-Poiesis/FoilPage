# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Branded Windows toasts, using the OS WinRT API without extra packages."""
from __future__ import annotations

import atexit
import base64
import ctypes
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring

APP_ID = "Ansel.ShengJian.Desktop"
APP_NAME = "FoilPage"
_XML_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FAILURE_COOLDOWN_SEC = 60.0


def register_identity(icon_path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon_path.resolve()))
            winreg.SetValueEx(key, "ShowInSettings", 0, winreg.REG_DWORD, 1)
        setter = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = [ctypes.c_wchar_p]
        setter.restype = ctypes.c_long
        setter(APP_ID)
        return True
    except (OSError, AttributeError):
        return False


def toast_xml(title: str, message: str) -> str:
    root = Element("toast", {"duration": "short"})
    binding = SubElement(SubElement(root, "visual"), "binding", {"template": "ToastGeneric"})
    # The Windows app header supplies APP_NAME. Strip XML 1.0 illegal control
    # characters so external video titles never crash WinRT XmlDocument.LoadXml.
    clean_title = _XML_ILLEGAL_CTRL_RE.sub("", str(title or ""))[:64]
    clean_message = _XML_ILLEGAL_CTRL_RE.sub("", str(message or ""))[:200]
    SubElement(binding, "text").text = clean_title
    SubElement(binding, "text").text = clean_message
    # TaskNotifications owns the success/error beep; do not play two sounds.
    SubElement(root, "audio", {"silent": "true"})
    return tostring(root, encoding="unicode")


def _powershell_path() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"


class _PersistentToastWorker:
    """Keep a hidden PowerShell WinRT host warm so repeated toasts fire in <30ms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._cooldown_until: float = 0.0

    def _start_locked(self) -> subprocess.Popen[str] | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._stop_locked()
        # Only fixed APP_ID enters code; payloads are strictly base64 XML lines.
        script = (
            "$ErrorActionPreference='Stop';"
            "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] > $null;"
            "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime] > $null;"
            f"$notifier=[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}');"
            "[Console]::Out.WriteLine('READY');[Console]::Out.Flush();"
            "while(($line=[Console]::In.ReadLine()) -ne $null){"
            "  if($line -eq '__EXIT__'){break}"
            "  try{"
            "    $doc=New-Object Windows.Data.Xml.Dom.XmlDocument;"
            "    $doc.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)));"
            "    $toast=[Windows.UI.Notifications.ToastNotification]::new($doc);"
            "    $notifier.Show($toast);"
            "    [Console]::Out.WriteLine('OK');"
            "  }catch{"
            "    [Console]::Out.WriteLine('ERR');"
            "  }"
            "  [Console]::Out.Flush();"
            "}"
        )
        command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        try:
            proc = subprocess.Popen(
                [str(_powershell_path()), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ready = self._readline_with_timeout(proc, 4.0)
            if ready != "READY":
                self._kill_proc(proc)
                return None
            self._proc = proc
            return proc
        except (OSError, subprocess.SubprocessError):
            return None

    @staticmethod
    def _readline_with_timeout(proc: subprocess.Popen[str], timeout: float) -> str:
        result: list[str] = []

        def _read() -> None:
            try:
                if proc.stdout is not None:
                    result.append(proc.stdout.readline().strip())
            except Exception:
                pass

        thread = threading.Thread(target=_read, daemon=True)
        thread.start()
        thread.join(timeout=timeout)
        return result[0] if result else ""

    @staticmethod
    def _kill_proc(proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                try:
                    proc.stdin.write("__EXIT__\n")
                    proc.stdin.flush()
                except Exception:
                    pass
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _stop_locked(self) -> None:
        proc, self._proc = self._proc, None
        self._kill_proc(proc)

    def send(self, payload: str) -> bool:
        with self._lock:
            now = time.monotonic()
            if now < self._cooldown_until:
                return False
            proc = self._start_locked()
            if proc is None or proc.stdin is None:
                self._cooldown_until = now + _FAILURE_COOLDOWN_SEC
                return False
            try:
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
                reply = self._readline_with_timeout(proc, 2.5)
                if reply == "OK":
                    self._cooldown_until = 0.0
                    return True
                self._stop_locked()
                self._cooldown_until = time.monotonic() + _FAILURE_COOLDOWN_SEC
                return False
            except Exception:
                self._stop_locked()
                self._cooldown_until = time.monotonic() + _FAILURE_COOLDOWN_SEC
                return False

    def in_cooldown(self) -> bool:
        with self._lock:
            return time.monotonic() < self._cooldown_until

    def shutdown(self) -> None:
        with self._lock:
            self._stop_locked()


_WORKER = _PersistentToastWorker()
atexit.register(_WORKER.shutdown)


def shutdown_notifier() -> None:
    """Stop the warm PowerShell toast worker cleanly on application exit."""
    _WORKER.shutdown()


def _show_toast_oneshot(payload: str) -> bool:
    script = (
        "$ErrorActionPreference='Stop';"
        "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime] > $null;"
        "$doc=New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$doc.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}')));"
        "$toast=[Windows.UI.Notifications.ToastNotification]::new($doc);"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show($toast);"
    )
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            [str(_powershell_path()), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            capture_output=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def show_toast(title: str, message: str) -> bool:
    """True means OS submission succeeded; focus assist can suppress display."""
    if os.name != "nt":
        return False
    payload = base64.b64encode(toast_xml(title, message).encode("utf-8")).decode("ascii")
    if _WORKER.in_cooldown():
        return False
    if _WORKER.send(payload):
        return True
    return _show_toast_oneshot(payload)
