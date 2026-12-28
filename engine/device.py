# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""设备指纹：稳定设备标识，用于许可证绑定与防一号多机滥用。

标识是数据目录下的一次性随机 uuid 文件：跨重启稳定、卸载重装即换新，
不采集硬件序列号等可追溯信息。服务端签发许可证时把 device_id 写入
payload，客户端验证时核对（engine.license.verify_license）。
"""
from __future__ import annotations

import os
import stat
import tempfile
import threading
import uuid
from pathlib import Path

DEVICE_ID_FILE = "device.id"
_CACHE_LOCK = threading.RLock()
_CACHE_MAX = 64
# key: resolved file path string -> (st_mtime_ns, st_size, st_ino, device_id)
_DEVICE_ID_CACHE: dict[str, tuple[int, int, int, str]] = {}


def _cache_set(key: str, mtime_ns: int, size: int, ino: int, value: str) -> None:
    with _CACHE_LOCK:
        if len(_DEVICE_ID_CACHE) >= _CACHE_MAX and key not in _DEVICE_ID_CACHE:
            _DEVICE_ID_CACHE.clear()
        _DEVICE_ID_CACHE[key] = (mtime_ns, size, ino, value)


def device_id(data_dir: str | Path) -> str:
    """返回数据目录对应的设备标识；首次调用时原子生成并落盘，随后按文件 stat 轻量缓存。"""
    path = (Path(data_dir) / DEVICE_ID_FILE).resolve()
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        st = None
    if st is not None and stat.S_ISREG(st.st_mode):
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        with _CACHE_LOCK:
            cached = _DEVICE_ID_CACHE.get(key)
            if cached is not None and cached[:3] == sig:
                return cached[3]
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            try:
                after = path.stat()
                if (after.st_mtime_ns, after.st_size, after.st_ino) == sig:
                    _cache_set(key, after.st_mtime_ns, after.st_size, after.st_ino, existing)
            except OSError:
                pass
            return existing

    value = uuid.uuid4().hex
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".device-id-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Atomic non-overwriting publish prevents dual-process race on first boot.
            os.link(temp_path, path)
            final_value = value
        except FileExistsError:
            # Another process won the race (or an empty placeholder existed).
            raced = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
            if raced:
                final_value = raced
            else:
                os.replace(temp_path, path)
                temp_path = None
                final_value = value
        except OSError:
            # Filesystems without hardlink support (e.g. FAT32/exFAT) fall back to atomic replace.
            os.replace(temp_path, path)
            temp_path = None
            final_value = value
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    try:
        after = path.stat()
        _cache_set(key, after.st_mtime_ns, after.st_size, after.st_ino, final_value)
    except OSError:
        pass
    return final_value
