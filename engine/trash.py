# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Safe file removal with strict Windows Recycle Bin support."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import stat
import sys
import threading
import time

# IFileOperation flags (ShObjIdl_core.h / shellapi.h)
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400
_FOF_WANTNUKEWARNING = 0x4000
_FOFX_RECYCLEONDELETE = 0x00080000
_FOFX_EARLYFAILURE = 0x00100000
_FOFX_ADDUNDORECORD = 0x20000000

# Combined flags: recycle silently without UI, and NEVER silently fall back to
# permanent deletion when the Recycle Bin is unavailable or the file exceeds quota.
_RECYCLE_OPERATION_FLAGS = (
    _FOF_SILENT
    | _FOF_NOCONFIRMATION
    | _FOF_ALLOWUNDO
    | _FOF_NOERRORUI
    | _FOF_WANTNUKEWARNING
    | _FOFX_RECYCLEONDELETE
    | _FOFX_EARLYFAILURE
    | _FOFX_ADDUNDORECORD
)

# TRANSFER_SOURCE_FLAGS (ShObjIdl_core.h)
_TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x0080

# COM constants
_COINIT_APARTMENTTHREADED = 0x2
_CLSCTX_INPROC_SERVER = 0x1
_S_OK = 0
_S_FALSE = 1
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_E_NOINTERFACE = -2147467262       # 0x80004002
_E_ABORT = -2147467260             # 0x80004004

# Windows file / drive constants
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_DRIVE_FIXED = 3

if sys.platform == "win32":
    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text: str) -> _GUID:
            guid = cls()
            _OLE32.CLSIDFromString(text, ctypes.byref(guid))
            return guid

    _OLE32 = ctypes.WinDLL("ole32", use_last_error=True)
    _OLE32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_GUID)]
    _OLE32.CLSIDFromString.restype = ctypes.c_long
    _OLE32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _OLE32.CoInitializeEx.restype = ctypes.c_long
    _OLE32.CoUninitialize.argtypes = []
    _OLE32.CoUninitialize.restype = None
    _OLE32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _OLE32.CoCreateInstance.restype = ctypes.c_long

    _SHELL32 = ctypes.WinDLL("shell32", use_last_error=True)
    _SHELL32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _SHELL32.SHCreateItemFromParsingName.restype = ctypes.c_long

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _KERNEL32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    _KERNEL32.GetDriveTypeW.restype = wintypes.UINT

    _CLSID_FILE_OPERATION = _GUID.from_str("{3AD05575-8857-4850-9277-11B85BDB8E09}")
    _IID_IFILE_OPERATION = _GUID.from_str("{947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8}")
    _IID_ISHELL_ITEM = _GUID.from_str("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
    _IID_PROGRESS_SINK = _GUID.from_str("{04B0F1A7-9490-44BC-96E1-4296A31252E2}")
    _IID_IUNKNOWN = _GUID.from_str("{00000000-0000-0000-C000-000000000046}")

    _QI_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    )
    _REF_FN = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    _START_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    _FINISH_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_long)
    _PREREN_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
    )
    _POSTREN_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.LPCWSTR, ctypes.c_long, ctypes.c_void_p,
    )
    _PREMV_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.LPCWSTR,
    )
    _POSTMV_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_long, ctypes.c_void_p,
    )
    _PREDEL_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
    )
    _POSTDEL_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        ctypes.c_long, ctypes.c_void_p,
    )
    _PRENEW_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
    )
    _POSTNEW_FN = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_long, ctypes.c_void_p,
    )
    _PROG_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.UINT, wintypes.UINT)

    class _ProgressSinkVtbl(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", _QI_FN),
            ("AddRef", _REF_FN),
            ("Release", _REF_FN),
            ("StartOperations", _START_FN),
            ("FinishOperations", _FINISH_FN),
            ("PreRenameItem", _PREREN_FN),
            ("PostRenameItem", _POSTREN_FN),
            ("PreMoveItem", _PREMV_FN),
            ("PostMoveItem", _POSTMV_FN),
            ("PreCopyItem", _PREMV_FN),
            ("PostCopyItem", _POSTMV_FN),
            ("PreDeleteItem", _PREDEL_FN),
            ("PostDeleteItem", _POSTDEL_FN),
            ("PreNewItem", _PRENEW_FN),
            ("PostNewItem", _POSTNEW_FN),
            ("UpdateProgress", _PROG_FN),
            ("ResetTimer", _START_FN),
            ("PauseTimer", _START_FN),
            ("ResumeTimer", _START_FN),
        ]

    class _ProgressSinkObj(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(_ProgressSinkVtbl))]


def is_reparse_or_symlink(path: Path) -> bool:
    """Return True for symlinks AND Windows NTFS directory junctions/reparse points."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return True
        if getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
            return True
    except OSError:
        return False
    return False


def _normalize_win_path(path: Path) -> str:
    raw = os.path.abspath(str(path))
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\"):
        return raw[4:]
    return raw


def _drive_supports_recycle_bin(target: str) -> bool:
    """Only local fixed drives reliably have a Windows Recycle Bin."""
    if sys.platform != "win32":
        return False
    if not target or target.startswith("\\\\"):
        return False
    drive, _ = os.path.splitdrive(target)
    if len(drive) != 2 or drive[1] != ":":
        return False
    root = drive + "\\"
    try:
        return int(_KERNEL32.GetDriveTypeW(root)) == _DRIVE_FIXED
    except Exception:
        return False


def _com_call(ptr: ctypes.c_void_p, slot: int, restype, argtypes: list, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[slot])
    return fn(ptr, *args)


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        try:
            _com_call(ptr, 2, wintypes.ULONG, [])
        except Exception:
            pass


def _recycle_via_ifileoperation_sta(target: str) -> tuple[bool, bool]:
    """Run IFileOperation in an STA thread.

    Returns ``(recycled, need_sta_thread)`` where ``need_sta_thread`` is True if
    the calling thread is already initialized in MTA mode.
    """
    hr_init = _OLE32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    if hr_init == _RPC_E_CHANGED_MODE:
        return False, True
    if hr_init not in (_S_OK, _S_FALSE):
        return False, False

    fo = ctypes.c_void_p()
    si = ctypes.c_void_p()
    recycled_item_created = False
    permanent_delete_blocked = False

    try:
        hr = _OLE32.CoCreateInstance(
            ctypes.byref(_CLSID_FILE_OPERATION),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_IID_IFILE_OPERATION),
            ctypes.byref(fo),
        )
        if hr != _S_OK or not fo.value:
            return False, False

        if _com_call(fo, 5, ctypes.c_long, [wintypes.DWORD], _RECYCLE_OPERATION_FLAGS) != _S_OK:
            return False, False

        hr = _SHELL32.SHCreateItemFromParsingName(
            target, None, ctypes.byref(_IID_ISHELL_ITEM), ctypes.byref(si),
        )
        if hr != _S_OK or not si.value:
            return False, False

        def _qi(this, riid, ppv):
            if bytes(riid.contents) in (bytes(_IID_IUNKNOWN), bytes(_IID_PROGRESS_SINK)):
                ppv[0] = this
                return _S_OK
            ppv[0] = None
            return _E_NOINTERFACE

        def _pre_delete(_this, dw_flags, _psi_item):
            nonlocal permanent_delete_blocked
            if not (int(dw_flags) & _TSF_DELETE_RECYCLE_IF_POSSIBLE):
                permanent_delete_blocked = True
                return _E_ABORT
            return _S_OK

        def _post_delete(_this, _dw_flags, _psi_item, hr_delete, psi_newly_created):
            nonlocal recycled_item_created
            if int(hr_delete) >= 0 and bool(psi_newly_created):
                recycled_item_created = True
            return _S_OK

        # Keep every ctypes callback alive on the stack for the duration of PerformOperations.
        vtbl = _ProgressSinkVtbl(
            _QI_FN(_qi),
            _REF_FN(lambda _t: 1),
            _REF_FN(lambda _t: 1),
            _START_FN(lambda _t: _S_OK),
            _FINISH_FN(lambda _t, _hr: _S_OK),
            _PREREN_FN(lambda *_a: _S_OK),
            _POSTREN_FN(lambda *_a: _S_OK),
            _PREMV_FN(lambda *_a: _S_OK),
            _POSTMV_FN(lambda *_a: _S_OK),
            _PREMV_FN(lambda *_a: _S_OK),
            _POSTMV_FN(lambda *_a: _S_OK),
            _PREDEL_FN(_pre_delete),
            _POSTDEL_FN(_post_delete),
            _PRENEW_FN(lambda *_a: _S_OK),
            _POSTNEW_FN(lambda *_a: _S_OK),
            _PROG_FN(lambda *_a: _S_OK),
            _START_FN(lambda _t: _S_OK),
            _START_FN(lambda _t: _S_OK),
            _START_FN(lambda _t: _S_OK),
        )
        sink = _ProgressSinkObj(ctypes.pointer(vtbl))

        if _com_call(fo, 18, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p], si, ctypes.byref(sink)) != _S_OK:
            return False, False

        hr_perf = _com_call(fo, 21, ctypes.c_long, [])
        aborted = wintypes.BOOL()
        _com_call(fo, 22, ctypes.c_long, [ctypes.POINTER(wintypes.BOOL)], ctypes.byref(aborted))
        ok = (
            hr_perf == _S_OK
            and not bool(aborted.value)
            and not permanent_delete_blocked
            and recycled_item_created
        )
        return ok, False
    except Exception:
        return False, False
    finally:
        _com_release(si)
        _com_release(fo)
        _OLE32.CoUninitialize()


def _recycle_via_ifileoperation(target: str) -> bool:
    ok, need_sta = _recycle_via_ifileoperation_sta(target)
    if not need_sta:
        return ok
    outcome: list[bool] = [False]

    def _run_sta() -> None:
        res, _ = _recycle_via_ifileoperation_sta(target)
        outcome[0] = res

    worker = threading.Thread(target=_run_sta, name="foilpage-recycle-sta", daemon=True)
    worker.start()
    worker.join(timeout=30.0)
    return outcome[0]


def send_to_trash(path: Path, *, allow_in_tests: bool = False) -> bool:
    """Move a file or directory to the Windows Recycle Bin via COM IFileOperation.

    Returns True iff the target was moved into the Recycle Bin (verified by
    ``IFileOperationProgressSink``) and no longer exists at its original path.
    Returns False on non-Windows platforms, symlinks/junctions, non-fixed or UNC
    drives, test runs (unless explicitly requested), or any shell rejection.
    Never falls back to permanent deletion.
    """
    if sys.platform != "win32":
        return False
    if not allow_in_tests and "PYTEST_CURRENT_TEST" in os.environ:
        return False
    try:
        if is_reparse_or_symlink(path) or not path.exists():
            return False
    except OSError:
        return False
    target = _normalize_win_path(path)
    if "\x00" in target or not _drive_supports_recycle_bin(target):
        return False
    if not _recycle_via_ifileoperation(target):
        return False
    return not path.exists()


def _clear_readonly_if_unique(target_path: str | Path) -> bool:
    p = Path(target_path)
    try:
        st = os.lstat(p)
        attrs = getattr(st, "st_file_attributes", 0)
        if (attrs & stat.FILE_ATTRIBUTE_READONLY) and st.st_nlink == 1:
            os.chmod(p, stat.S_IWRITE)
            return True
    except OSError:
        pass
    return False


def _rmtree_onerror(func, path_str, _exc_info) -> None:
    if _clear_readonly_if_unique(path_str):
        func(path_str)
    else:
        raise PermissionError(path_str)


def _permanent_remove(path: Path, *, retry_permission: bool = True) -> None:
    if is_reparse_or_symlink(path):
        if path.is_dir() and not path.is_symlink():
            os.rmdir(path)
        else:
            path.unlink(missing_ok=True)
        return
    if path.is_file():
        try:
            path.unlink(missing_ok=True)
        except PermissionError:
            if _clear_readonly_if_unique(path):
                path.unlink(missing_ok=True)
                return
            if not retry_permission:
                raise
            time.sleep(0.05)
            path.unlink(missing_ok=True)
        return
    if path.is_dir():
        try:
            shutil.rmtree(path, onerror=_rmtree_onerror)
        except PermissionError:
            if not retry_permission:
                raise
            time.sleep(0.05)
            shutil.rmtree(path, onerror=_rmtree_onerror)


def remove_path(
    path: Path,
    *,
    use_recycle_bin: bool = False,
    retry_permission: bool = True,
    allow_trash_in_tests: bool = False,
) -> bool:
    """Remove a file or directory, optionally routing through the Recycle Bin.

    Symlinks and NTFS junctions are always unlinked directly without following
    targets. A failed Recycle Bin operation leaves the original in place.
    """
    target = Path(path)
    try:
        is_reparse = is_reparse_or_symlink(target)
        exists = is_reparse or target.exists()
    except OSError:
        return False
    if not exists:
        return False
    if is_reparse:
        if target.is_dir() and not target.is_symlink():
            os.rmdir(target)
        else:
            target.unlink(missing_ok=True)
        return not is_reparse_or_symlink(target) and not target.exists()
    if use_recycle_bin:
        if send_to_trash(target, allow_in_tests=allow_trash_in_tests):
            return True
        if retry_permission and sys.platform == "win32" and (
            allow_trash_in_tests or "PYTEST_CURRENT_TEST" not in os.environ
        ):
            time.sleep(0.05)
            if send_to_trash(target, allow_in_tests=allow_trash_in_tests):
                return True
        return False
    _permanent_remove(target, retry_permission=retry_permission)
    return not target.exists()
