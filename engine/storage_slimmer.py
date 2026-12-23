# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Storage overview, safe slimming actions, and scheduled old-file cleanup.

Strict safety invariants:
- External user-imported files are never deleted. Only FoilPage-owned managed
  downloads verified by ``is_managed_download`` and ``media_file_matches_record``
  are eligible for video/audio cleanup.
- Active downloading/transcribing jobs are always excluded.
- WebView2 cache cleanup touches only regenerable HTTP/Code/GPU cache folders,
  never Cookies, Local Storage, IndexedDB or Preferences.
- Old document text cleanup is strictly opt-in (default 0 = disabled).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
from typing import Any, Mapping

from engine.media_store import media_file_matches_record
from engine.trash import is_reparse_or_symlink, remove_path

_LOG = logging.getLogger(__name__)

_ACTIVE_JOB_STATUSES = frozenset({"queued", "running", "retryable"})
_TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})
_STATE_FILENAME = "storage-cleanup-state.json"

# Only regenerable WebView2 browser caches — never user profile state/cookies/storage.
_WEBVIEW_DEFAULT_CACHE_SUBDIRS = (
    ("Cache",),
    ("Code Cache",),
    ("GPUCache",),
    ("GrShaderCache",),
    ("GraphiteDawnCache",),
    ("DawnWebGPUCache",),
    ("DawnGraphiteCache",),
    ("Service Worker", "CacheStorage"),
    ("Service Worker", "ScriptCache"),
)
_WEBVIEW_ROOT_CACHE_SUBDIRS = (
    ("ShaderCache",),
    ("GrShaderCache",),
)
_HASH_JPG_RE = re.compile(r"[a-f0-9]{64}\.jpg")
_HASH_MP4_RE = re.compile(r"[a-f0-9]{64}\.mp4")


def _safe_stat_size_and_count(root: Path, *, max_age_cutoff: float | None = None) -> tuple[int, int]:
    total = 0
    count = 0
    if not root.exists():
        return 0, 0
    try:
        if is_reparse_or_symlink(root):
            return 0, 0
        if root.is_file():
            st = root.stat()
            if max_age_cutoff is not None and st.st_mtime > max_age_cutoff:
                return 0, 0
            return st.st_size, 1
    except OSError:
        return 0, 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        if max_age_cutoff is not None and info.st_mtime > max_age_cutoff:
                            continue
                        total += info.st_size
                        count += 1
        except OSError:
            continue
    return total, count


def _webview_cache_dirs(base_dir: Path) -> list[Path]:
    eb = base_dir / "cache" / "webview2" / "EBWebView"
    if not eb.is_dir() or is_reparse_or_symlink(eb):
        return []
    targets: list[Path] = []
    default_profile = eb / "Default"
    if default_profile.is_dir() and not is_reparse_or_symlink(default_profile):
        for parts in _WEBVIEW_DEFAULT_CACHE_SUBDIRS:
            candidate = default_profile.joinpath(*parts)
            if candidate.is_dir() and not is_reparse_or_symlink(candidate):
                targets.append(candidate)
    for parts in _WEBVIEW_ROOT_CACHE_SUBDIRS:
        candidate = eb.joinpath(*parts)
        if candidate.is_dir() and not is_reparse_or_symlink(candidate):
            targets.append(candidate)
    return targets


def _delete_dir_contents(root: Path, *, older_than_ts: float | None = None) -> tuple[int, int, int]:
    """Delete files inside ``root`` (never following symlinks); return (freed_bytes, removed_count, skipped_locked)."""
    freed = 0
    removed = 0
    skipped = 0
    if not root.is_dir() or is_reparse_or_symlink(root):
        return 0, 0, 0
    dirs_to_prune: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
                        continue
                    child = Path(entry.path)
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(child)
                        dirs_to_prune.append(child)
                    elif stat.S_ISREG(info.st_mode):
                        if older_than_ts is not None and info.st_mtime > older_than_ts:
                            continue
                        try:
                            child.unlink()
                            freed += info.st_size
                            removed += 1
                        except OSError:
                            skipped += 1
        except OSError:
            skipped += 1
    for folder in reversed(dirs_to_prune):
        try:
            folder.rmdir()
        except OSError:
            pass
    return freed, removed, skipped


def _parse_iso_ts(value: object) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.timestamp()
        return dt.astimezone(timezone.utc).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _norm_path(value: object) -> str:
    if not value:
        return ""
    raw = str(value)
    expanded = os.path.expanduser(raw) if "~" in raw else raw
    return os.path.normcase(os.path.abspath(expanded))


def document_modified_at(job: Mapping[str, Any], manifest: Mapping[str, Any] | None) -> float:
    """Use actual edit times, including individual versions and external edits."""
    manifest = manifest or {}
    paths = {value for record in (job, manifest)
             for key in ("final_path", "raw_path", "translation_path", "distill_path")
             if (value := record.get(key)) and isinstance(value, str)}
    paths.update(version["path"] for version in manifest.get("distill_versions") or ()
                 if isinstance(version, dict) and isinstance(version.get("path"), str) and version["path"])
    latest = _parse_iso_ts(job.get("updated_at")) or _parse_iso_ts(job.get("created_at")) or 0
    for value in paths:
        try:
            latest = max(latest, Path(value).expanduser().stat().st_mtime)
        except FileNotFoundError:
            continue
        except (OSError, RuntimeError, ValueError):
            # An unreadable timestamp must never authorize automated deletion.
            return time.time()
    return latest or time.time()


def _default_managed_roots(controller) -> tuple[Path, ...]:
    roots: list[Path] = []
    dl_dir = controller.settings.get("download_dir")
    if dl_dir:
        roots.append(Path(str(dl_dir)).expanduser().resolve())
    base_dir = getattr(getattr(controller, "settings_store", None), "base_dir", None)
    if base_dir:
        roots.append((Path(str(base_dir)) / "downloads").expanduser().resolve())
    return tuple(roots)


def _active_source_keys(controller, jobs: list[dict]) -> set[str]:
    keys = {_norm_path(job.get("source_path")) for job in jobs if job.get("status") in _ACTIVE_JOB_STATUSES}
    for path in controller.downloads.active_paths():
        keys.add(_norm_path(path))
    keys.discard("")
    return keys


def _transcribed_source_keys(jobs: list[dict]) -> set[str]:
    """Return normalized source_paths that have a completed job with surviving text output."""
    result: set[str] = set()
    dir_cache: dict[str, bool] = {}
    for job in jobs:
        if job.get("status") != "done":
            continue
        has_text = False
        for key in ("final_path", "raw_path"):
            raw = job.get(key)
            if not raw:
                continue
            expanded = os.path.expanduser(str(raw)) if "~" in str(raw) else str(raw)
            parent = os.path.dirname(expanded)
            grandparent = os.path.dirname(parent) if parent else ""
            if grandparent and grandparent != parent:
                gp_ok = dir_cache.get(grandparent)
                if gp_ok is None:
                    gp_ok = os.path.isdir(grandparent)
                    dir_cache[grandparent] = gp_ok
                if not gp_ok:
                    continue
            if os.path.isfile(expanded):
                has_text = True
                break
        if has_text and job.get("source_path"):
            result.add(_norm_path(job["source_path"]))
    return result


def _job_text_files_exist(job: dict, dir_cache: dict[str, bool]) -> tuple[bool, bool]:
    flags = []
    for key in ("final_path", "raw_path"):
        raw = job.get(key)
        if not raw:
            flags.append(False)
            continue
        expanded = os.path.expanduser(str(raw)) if "~" in str(raw) else str(raw)
        parent = os.path.dirname(expanded)
        grandparent = os.path.dirname(parent) if parent else ""
        if grandparent and grandparent != parent:
            gp_ok = dir_cache.get(grandparent)
            if gp_ok is None:
                gp_ok = os.path.isdir(grandparent)
                dir_cache[grandparent] = gp_ok
            if not gp_ok:
                flags.append(False)
                continue
        flags.append(os.path.isfile(expanded))
    return flags[0], flags[1]


def _db_stats(controller) -> dict[str, int]:
    db_path = Path(str(controller.settings.get("database_path") or "")).expanduser()
    size_bytes = 0
    wal_bytes = 0
    reclaimable_bytes = 0
    try:
        if db_path.is_file():
            size_bytes = db_path.stat().st_size
        wal = Path(str(db_path) + "-wal")
        shm = Path(str(db_path) + "-shm")
        if wal.is_file():
            wal_bytes = wal.stat().st_size
        if shm.is_file():
            wal_bytes += shm.stat().st_size
    except OSError:
        pass
    try:
        conn = getattr(controller.queue, "_conn", None)
        lock = getattr(controller.queue, "_lock", None)
        if isinstance(conn, sqlite3.Connection):
            if lock is not None:
                with lock:
                    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
                    freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            else:
                page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
                freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            reclaimable_bytes = freelist * page_size + wal_bytes
    except sqlite3.Error:
        pass
    return {
        "bytes": size_bytes + wal_bytes,
        "main_bytes": size_bytes,
        "wal_bytes": wal_bytes,
        "reclaimable_bytes": reclaimable_bytes,
    }


def _read_cleanup_state(base_dir: Path) -> dict[str, Any]:
    path = base_dir / _STATE_FILENAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cleanup_state(base_dir: Path, payload: Mapping[str, Any]) -> None:
    path = base_dir / _STATE_FILENAME
    base_dir.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=base_dir, prefix=".cleanup-state-", suffix=".tmp", delete=False,
        ) as stream:
            json.dump(dict(payload), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            temp_path = Path(stream.name)
        os.replace(temp_path, path)
        temp_path = None
    except OSError:
        _LOG.debug("Failed to persist cleanup state", exc_info=True)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _job_has_any_text_artifact(
    job: Mapping[str, Any],
    manifest: Mapping[str, Any] | None,
    dir_cache: dict[str, bool],
) -> tuple[bool, bool, bool]:
    """Return (has_final, has_raw, has_any_including_derived)."""
    has_final, has_raw = _job_text_files_exist(dict(job), dir_cache)
    if has_final or has_raw:
        return has_final, has_raw, True
    if not manifest:
        return False, False, False
    extra_paths: list[str] = []
    for key in ("distill_path", "translation_path"):
        val = manifest.get(key)
        if isinstance(val, str) and val.strip():
            extra_paths.append(val)
    for entry in manifest.get("distill_versions") or ():
        if isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"].strip():
            extra_paths.append(entry["path"])
    for raw in extra_paths:
        expanded = os.path.expanduser(raw) if "~" in raw else raw
        if os.path.isfile(expanded):
            return False, False, True
    return False, False, False


def _managed_media_candidates(
    controller,
    *,
    now: float | None = None,
    busy_media_ids: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], int]:
    """Return (eligible_managed_items, missing_video_count)."""
    now_ts = time.time() if now is None else float(now)
    jobs = controller.queue.list_jobs()
    active_keys = _active_source_keys(controller, jobs)
    transcribed_keys = _transcribed_source_keys(jobs)
    media_items = controller.media.list_media()
    grouped = controller.downloads.by_media(item["id"] for item in media_items)
    resolved_roots = _default_managed_roots(controller)
    root_cache: dict[str, Path] = {}
    dir_cache: dict[str, bool] = {}

    jobs_by_source: dict[str, list[str]] = {}
    for job in jobs:
        key = _norm_path(job.get("source_path"))
        if key:
            jobs_by_source.setdefault(key, []).append(f"job:{job['id']}")

    candidates: list[dict[str, Any]] = []
    missing_videos = 0
    for item in media_items:
        source = item["source_path"]
        parent = os.path.dirname(source)
        if parent:
            ok = dir_cache.get(parent)
            if ok is None:
                ok = os.path.isdir(parent)
                dir_cache[parent] = ok
            exists = ok and os.path.isfile(source)
        else:
            exists = os.path.isfile(source)
        if not exists:
            if item.get("media_type") == "video":
                missing_videos += 1
            continue
        if item["id"] in busy_media_ids:
            continue
        related = grouped.get(item["id"], [])
        if not related:
            continue
        if any(row.get("status") not in _TERMINAL_STATUSES for row in related):
            continue
        src_key = _norm_path(source)
        if src_key in active_keys:
            continue
        path = Path(source).expanduser().absolute()
        try:
            if is_reparse_or_symlink(path):
                continue
            path_resolved = path.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if path_resolved != path:
            continue
        owned = any(
            controller.is_managed_download(
                path, item, row,
                resolved_roots=resolved_roots,
                path_resolved=path_resolved,
                root_cache=root_cache,
            )
            for row in related
        )
        if not owned:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        download = related[0]
        age_days = max(0.0, (now_ts - st.st_mtime) / 86400.0)
        transcribed = src_key in transcribed_keys
        links = list(jobs_by_source.get(src_key, []))
        for row in related:
            links.append(f"dl:{row['id']}")
            if row.get("job_id"):
                links.append(f"job:{row['job_id']}")
        candidates.append({
            "id": item["id"],
            "title": download.get("title") or os.path.splitext(item["filename"])[0],
            "filename": item["filename"],
            "media_type": item.get("media_type") or "video",
            "extension": item.get("extension") or path.suffix.lower(),
            "source": download.get("platform_hint") or "浏览器下载",
            "source_path": source,
            "size_bytes": int(st.st_size),
            "mtime": float(st.st_mtime),
            "age_days": int(age_days * 10) / 10,
            "modified_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "transcribed": transcribed,
            "has_text": transcribed,
            "task_ids": list(dict.fromkeys(links)),
            "deletable": True,
        })
    return candidates, missing_videos


def storage_overview(controller) -> dict[str, Any]:
    """Read-only storage breakdown for Settings -> Data -> Storage & Slimming."""
    base_dir = Path(str(controller.settings_store.base_dir))
    dl_dir = Path(str(controller.settings.get("download_dir") or base_dir / "downloads")).expanduser()
    out_dir = Path(str(controller.settings.get("output_dir") or base_dir / "output")).expanduser()
    compat_dir = base_dir / "cache" / "video-compat"
    covers_dir = base_dir / "cache" / "video-covers"

    dl_bytes, dl_count = _safe_stat_size_and_count(dl_dir)
    out_bytes, out_count = _safe_stat_size_and_count(out_dir)
    compat_bytes, compat_count = _safe_stat_size_and_count(compat_dir)
    covers_bytes, covers_count = _safe_stat_size_and_count(covers_dir)

    wv_bytes = 0
    wv_count = 0
    for wv_dir in _webview_cache_dirs(base_dir):
        b, c = _safe_stat_size_and_count(wv_dir)
        wv_bytes += b
        wv_count += c

    temp_bytes = 0
    temp_count = 0
    for item in controller._cache_candidates():
        b, c = _safe_stat_size_and_count(item)
        temp_bytes += b
        temp_count += c

    logs_dir = base_dir / "logs"
    logs_bytes, logs_count = _safe_stat_size_and_count(logs_dir)

    db_info = _db_stats(controller)

    model_bytes = 0
    model_count = 0
    try:
        from engine.model_manager import ModelManager

        manager = ModelManager(
            controller.settings.get("model_dir", "") or None,
            endpoint=controller.settings.get("hf_endpoint", ""),
        )
        for state in manager.list_models(verify=False):
            if state.bytes_on_disk > 0:
                model_bytes += int(state.bytes_on_disk)
                model_count += 1
    except Exception:
        pass

    managed_items, missing_videos_count = _managed_media_candidates(controller)
    managed_video_bytes = sum(i["size_bytes"] for i in managed_items if i["media_type"] == "video")
    managed_audio_bytes = sum(i["size_bytes"] for i in managed_items if i["media_type"] == "audio")
    transcribed_items = [i for i in managed_items if i["transcribed"]]
    transcribed_bytes = sum(i["size_bytes"] for i in transcribed_items)

    jobs = controller.queue.list_jobs()
    downloads = controller.downloads.list(limit=None)
    linked_job_ids = {j["id"] for j in jobs}
    failed_jobs = sum(1 for j in jobs if j.get("status") in ("failed", "cancelled"))
    failed_dls = sum(
        1 for d in downloads
        if d.get("job_id") not in linked_job_ids and d.get("status") in ("failed", "cancelled")
    )
    manifests = controller.queue.list_manifests()
    dir_cache: dict[str, bool] = {}
    empty_shells = 0
    if out_dir.is_dir():
        for job in jobs:
            if job.get("status") != "done":
                continue
            job_out = str(job.get("output_dir") or "").strip()
            if job_out:
                ok = dir_cache.get(job_out)
                if ok is None:
                    ok = os.path.isdir(os.path.expanduser(job_out))
                    dir_cache[job_out] = ok
                if not ok:
                    continue
            _hf, _hr, has_any = _job_has_any_text_artifact(job, manifests.get(job["id"]), dir_cache)
            if not has_any:
                empty_shells += 1

    disk_free = 0
    disk_total = 0
    try:
        usage_root = dl_dir if dl_dir.exists() else base_dir
        usage = shutil.disk_usage(usage_root)
        disk_free = int(usage.free)
        disk_total = int(usage.total)
    except OSError:
        pass

    reclaimable_now = temp_bytes + compat_bytes + covers_bytes + wv_bytes + db_info["reclaimable_bytes"]
    total_app_data = dl_bytes + out_bytes + compat_bytes + covers_bytes + wv_bytes + logs_bytes + db_info["bytes"]

    return {
        "ok": True,
        "downloads": {
            "bytes": dl_bytes,
            "count": dl_count,
            "managed_count": len(managed_items),
            "managed_bytes": managed_video_bytes + managed_audio_bytes,
            "video_bytes": managed_video_bytes,
            "audio_bytes": managed_audio_bytes,
            "transcribed_count": len(transcribed_items),
            "transcribed_bytes": transcribed_bytes,
        },
        "output": {"bytes": out_bytes, "count": out_count},
        "video_compat": {"bytes": compat_bytes, "count": compat_count},
        "video_covers": {"bytes": covers_bytes, "count": covers_count},
        "webview_cache": {"bytes": wv_bytes, "count": wv_count},
        "temp_and_logs": {"bytes": temp_bytes, "count": temp_count},
        "logs": {"bytes": logs_bytes, "count": logs_count},
        "database": db_info,
        "models": {"bytes": model_bytes, "count": model_count},
        "missing_videos_count": missing_videos_count,
        "failed_tasks_count": failed_jobs + failed_dls,
        "empty_shell_jobs_count": empty_shells,
        "total_app_data_bytes": total_app_data,
        "reclaimable_now_bytes": reclaimable_now,
        "disk_free_bytes": disk_free,
        "disk_total_bytes": disk_total,
        "delete_to_recycle_bin": bool(controller.settings.get("delete_to_recycle_bin", True)),
        "last_auto_cleanup": _read_cleanup_state(base_dir),
    }


def list_cleanup_candidates(
    controller,
    *,
    kind: str = "videos",
    filter_mode: str = "all",
    sort_by: str = "size_desc",
    tag_filter: str = "",
    now: float | None = None,
    busy_media_ids: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """List safe cleanup candidates for the Space Cleaner / Library Batch Cleaner modals."""
    if kind not in ("videos", "documents"):
        return {"ok": False, "error": "无效的清理分类"}
    recycle = bool(controller.settings.get("delete_to_recycle_bin", True))
    now_ts = time.time() if now is None else float(now)

    if kind == "videos":
        items, missing_count = _managed_media_candidates(controller, now=now_ts, busy_media_ids=busy_media_ids)
        items = [item for item in items if item["media_type"] in ("video", "audio")]
        total_bytes = sum(i["size_bytes"] for i in items)
        if filter_mode == "transcribed":
            matched = [i for i in items if i["transcribed"]]
        elif filter_mode == "untranscribed":
            matched = [i for i in items if not i["transcribed"]]
        elif filter_mode == "older_7d":
            matched = [i for i in items if i["age_days"] >= 7.0]
        elif filter_mode == "older_30d":
            matched = [i for i in items if i["age_days"] >= 30.0]
        elif filter_mode == "large_100m":
            matched = [i for i in items if i["size_bytes"] >= 100 * 1024 * 1024]
        else:
            matched = list(items)

        if sort_by == "oldest":
            matched.sort(key=lambda x: (x["mtime"], -x["size_bytes"]))
        elif sort_by == "newest":
            matched.sort(key=lambda x: (-x["mtime"], -x["size_bytes"]))
        else:
            matched.sort(key=lambda x: (-x["size_bytes"], x["mtime"]))

        return {
            "ok": True,
            "kind": "videos",
            "items": matched,
            "total": len(matched),
            "all_count": len(items),
            "total_bytes": total_bytes,
            "matched_bytes": sum(i["size_bytes"] for i in matched),
            "missing_count": missing_count,
            "delete_to_recycle_bin": recycle,
        }

    # kind == "documents"
    managed_videos, _ = _managed_media_candidates(controller, now=now_ts, busy_media_ids=busy_media_ids)
    managed_by_source = {_norm_path(v["source_path"]): v for v in managed_videos}
    rows = [
        t for t in controller.task_rows(include_archived=True)
        if t.get("kind") == "transcription" and t.get("status") == "done"
    ]
    manifests = controller.queue.list_manifests()
    dir_cache: dict[str, bool] = {}
    docs: list[dict[str, Any]] = []
    empty_shells = 0
    tag_clean = (tag_filter or "").strip()

    for row in rows:
        job_id = str(row.get("task_id") or row.get("id") or "").removeprefix("job:")
        manifest = manifests.get(job_id)
        has_final, has_raw, has_any = _job_has_any_text_artifact(row, manifest, dir_cache)
        if not has_any:
            job_out = str(row.get("output_dir") or "").strip()
            if job_out:
                out_ok = dir_cache.get(job_out)
                if out_ok is None:
                    out_ok = os.path.isdir(os.path.expanduser(job_out))
                    dir_cache[job_out] = out_ok
                if not out_ok:
                    continue
            empty_shells += 1
            continue
        size_bytes = 0
        out_dir = row.get("output_dir") or ""
        if out_dir and job_id:
            try:
                job_dir = Path(str(out_dir)).expanduser() / str(job_id)
                managed_files = controller._job_text_paths(
                    {**row, "id": job_id}, manifest, job_dir,
                )
                for mf in managed_files:
                    try:
                        size_bytes += mf.stat().st_size
                    except OSError:
                        pass
            except (OSError, ValueError, RuntimeError):
                pass
        if size_bytes == 0:
            for k in ("final_path", "raw_path"):
                if row.get(k):
                    try:
                        size_bytes += Path(str(row[k])).expanduser().stat().st_size
                    except OSError:
                        pass
        ts = document_modified_at(row, manifest)
        age_days = max(0.0, (now_ts - ts) / 86400.0)
        src_key = _norm_path(row.get("source_path"))
        mv = managed_by_source.get(src_key)
        tags = list(row.get("tags") or [])
        docs.append({
            "task_id": f"job:{job_id}",
            "title": str(row.get("display_title") or "未命名文稿"),
            "size_bytes": size_bytes,
            "age_days": int(age_days * 10) / 10,
            "updated_at": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"),
            "ts": ts,
            "tags": tags,
            "has_final": has_final,
            "has_raw": has_raw,
            "has_video": mv is not None,
            "video_size_bytes": int(mv["size_bytes"]) if mv is not None else 0,
        })

    total_bytes = sum(d["size_bytes"] for d in docs)
    matched = list(docs)
    if tag_clean:
        matched = [d for d in matched if tag_clean in d["tags"]]
    if filter_mode == "older_7d":
        matched = [d for d in matched if d["age_days"] >= 7.0]
    elif filter_mode == "older_30d":
        matched = [d for d in matched if d["age_days"] >= 30.0]
    elif filter_mode == "older_90d":
        matched = [d for d in matched if d["age_days"] >= 90.0]
    elif filter_mode == "with_video":
        matched = [d for d in matched if d["has_video"]]

    if sort_by == "size_desc":
        matched.sort(key=lambda x: (-(x["size_bytes"] + x["video_size_bytes"]), x["ts"]))
    elif sort_by == "newest":
        matched.sort(key=lambda x: -x["ts"])
    else:
        matched.sort(key=lambda x: x["ts"])

    for d in matched:
        d.pop("ts", None)

    return {
        "ok": True,
        "kind": "documents",
        "items": matched,
        "total": len(matched),
        "all_count": len(docs),
        "total_bytes": total_bytes,
        "matched_bytes": sum(d["size_bytes"] for d in matched),
        "matched_video_bytes": sum(d["video_size_bytes"] for d in matched),
        "empty_shell_count": empty_shells,
        "delete_to_recycle_bin": recycle,
    }


def _vacuum_database(controller) -> tuple[int, int, str]:
    """Run WAL TRUNCATE checkpoint and VACUUM safely; returns (before, after, warning)."""
    before = _db_stats(controller)["bytes"]
    db_path = Path(str(controller.settings.get("database_path") or "")).expanduser()
    if not db_path.is_file():
        return before, before, ""
    if controller.has_pending_transcription() or controller.has_active_downloads():
        return before, before, "存在进行中的下载或转写任务，已跳过数据库压缩"
    warning = ""
    try:
        # Flush WAL pages from existing store connections first.
        for store in (controller.queue, controller.downloads, controller.media):
            conn = getattr(store, "_conn", None)
            lock = getattr(store, "_lock", None)
            if not isinstance(conn, sqlite3.Connection):
                continue
            if lock is not None:
                with lock:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            else:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        # Execute VACUUM via a short-lived autocommit connection with busy timeout.
        vac_conn = sqlite3.connect(str(db_path), timeout=3.0, isolation_level=None)
        try:
            vac_conn.execute("PRAGMA busy_timeout=3000")
            vac_conn.execute("VACUUM")
            vac_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            vac_conn.close()
    except sqlite3.OperationalError:
        warning = "数据库当前正被后台进程占用，暂未执行压缩"
    except sqlite3.Error as exc:
        warning = f"数据库压缩未完成：{exc}"
    after = _db_stats(controller)["bytes"]
    return before, after, warning


def slim_storage(controller, options: Mapping[str, Any] | None = None, *, preview_server=None) -> dict[str, Any]:
    """Run selected software-slimming actions and return a detailed receipt."""
    opts = dict(options or {})
    default_bundle = not opts
    do_temp = bool(opts.get("clean_temp_and_logs", default_bundle))
    do_compat = bool(opts.get("clean_video_compat", default_bundle))
    do_covers = bool(opts.get("clean_video_covers", default_bundle))
    do_webview = bool(opts.get("clean_webview_cache", default_bundle))
    do_vacuum = bool(opts.get("vacuum_database", default_bundle))
    do_missing = bool(opts.get("clean_missing_videos", default_bundle))
    do_orphans = bool(opts.get("clean_orphans", False))
    do_failed = bool(opts.get("clean_failed_tasks", False))
    do_shells = bool(opts.get("clean_empty_shells", False))

    base_dir = Path(str(controller.settings_store.base_dir))
    breakdown: dict[str, int] = {}
    warnings: list[str] = []
    skipped_locked = 0
    removed_missing_videos = 0
    removed_orphans = 0
    removed_failed_tasks = 0
    removed_empty_shells = 0
    db_before = 0
    db_after = 0
    should_reclaim_memory = False

    with controller._writable_action():
        if do_temp:
            res = controller.cleanup_cache()
            breakdown["temp_and_logs"] = int(res.get("freed_bytes") or 0)

        if do_compat:
            compat_dir = base_dir / "cache" / "video-compat"
            freed = 0
            recent_tmp_cutoff = time.time() - 1800.0
            if compat_dir.is_dir() and not is_reparse_or_symlink(compat_dir):
                for entry in list(compat_dir.iterdir()):
                    if is_reparse_or_symlink(entry) or not entry.is_file():
                        continue
                    is_tmp = entry.name.endswith(".tmp")
                    if not (_HASH_MP4_RE.fullmatch(entry.name) or is_tmp):
                        continue
                    try:
                        st = entry.stat()
                        # Never delete an in-progress FFmpeg compat transcode temp file.
                        if is_tmp and st.st_mtime > recent_tmp_cutoff:
                            skipped_locked += 1
                            continue
                        sz = st.st_size
                        entry.unlink()
                        freed += sz
                    except OSError:
                        skipped_locked += 1
            if preview_server is not None:
                with preview_server._lock:
                    preview_server._failed_compat.clear()
                    # Only prune idle compat locks; never drop a lock held by an active transcode thread.
                    for key in [k for k, lk in preview_server._compat_locks.items() if not lk.locked()]:
                        preview_server._compat_locks.pop(key, None)
                combing_cache = getattr(preview_server, "combing_cache", None)
                if combing_cache is not None and callable(getattr(combing_cache, "prune_missing", None)):
                    try:
                        valid_ids = {str(m["id"]) for m in controller.media.list_media(media_type="video")}
                        combing_cache.prune_missing(valid_ids)
                    except Exception:
                        pass
            breakdown["video_compat"] = freed

        if do_covers:
            covers_dir = base_dir / "cache" / "video-covers"
            freed = 0
            if covers_dir.is_dir() and not is_reparse_or_symlink(covers_dir):
                for entry in list(covers_dir.iterdir()):
                    if is_reparse_or_symlink(entry) or not entry.is_file():
                        continue
                    if not _HASH_JPG_RE.fullmatch(entry.name):
                        continue
                    try:
                        sz = entry.stat().st_size
                        entry.unlink()
                        freed += sz
                    except OSError:
                        skipped_locked += 1
            if preview_server is not None:
                with preview_server._lock:
                    preview_server._failed_covers.clear()
                    preview_server._covers.clear()
            breakdown["video_covers"] = freed

        if do_webview:
            wv_freed = 0
            for wv_dir in _webview_cache_dirs(base_dir):
                f, _r, sk = _delete_dir_contents(wv_dir)
                wv_freed += f
                skipped_locked += sk
            breakdown["webview_cache"] = wv_freed

        if do_missing:
            removed_missing_videos = controller.remove_missing_video_records()

        if do_orphans:
            from app.data_health import orphan_download_files, orphan_output_dirs, purge_orphan

            orphan_freed = 0
            for item in orphan_output_dirs(controller):
                if purge_orphan(controller, item["path"], output=True):
                    orphan_freed += int(item.get("bytes") or 0)
                    removed_orphans += 1
            for item in orphan_download_files(controller):
                if purge_orphan(controller, item["path"], output=False):
                    orphan_freed += int(item.get("bytes") or 0)
                    removed_orphans += 1
            breakdown["orphans"] = orphan_freed

        if do_failed:
            res_failed = controller.clean_failed_and_cancelled_tasks()
            removed_failed_tasks = int(res_failed.get("removed") or 0)

        if do_shells:
            removed_empty_shells = controller.clean_empty_shell_jobs()

        if do_vacuum:
            db_before, db_after, warn = _vacuum_database(controller)
            if warn:
                warnings.append(warn)
            else:
                should_reclaim_memory = True
            breakdown["database"] = max(0, db_before - db_after)

    if should_reclaim_memory and hasattr(controller, "reclaim_memory"):
        controller.reclaim_memory()

    total_freed = sum(breakdown.values())
    return {
        "ok": True,
        "freed_bytes": total_freed,
        "breakdown": breakdown,
        "db_before": db_before,
        "db_after": db_after,
        "db_freed": max(0, db_before - db_after),
        "removed_missing_videos": removed_missing_videos,
        "removed_orphans": removed_orphans,
        "removed_failed_tasks": removed_failed_tasks,
        "removed_empty_shells": removed_empty_shells,
        "skipped_locked": skipped_locked,
        "warnings": warnings,
    }


def _select_scheduled_video_targets(
    candidates: list[dict[str, Any]],
    *,
    max_age_days: int,
    max_gib: float,
    scope: str,
) -> list[dict[str, Any]]:
    eligible = [
        item for item in candidates
        if scope == "all_managed" or item["transcribed"]
    ]
    selected_ids: set[str] = set()
    chosen: list[dict[str, Any]] = []

    if max_age_days > 0:
        for item in eligible:
            if item["age_days"] >= float(max_age_days):
                selected_ids.add(item["id"])
                chosen.append(item)

    if max_gib > 0:
        cap_bytes = int(float(max_gib) * (1024 ** 3))
        total_bytes = sum(item["size_bytes"] for item in candidates)
        already_freed = sum(item["size_bytes"] for item in chosen)
        remaining_bytes = total_bytes - already_freed
        if remaining_bytes > cap_bytes:
            pool = sorted(
                (item for item in eligible if item["id"] not in selected_ids),
                key=lambda x: (x["mtime"], -x["size_bytes"]),
            )
            for item in pool:
                if remaining_bytes <= cap_bytes:
                    break
                selected_ids.add(item["id"])
                chosen.append(item)
                remaining_bytes -= item["size_bytes"]

    return chosen


class StorageRetentionScheduler:
    """Scheduled old-file cleanup engine with dry-run preview & safe execution."""

    def __init__(self, base_dir: Path | str) -> None:
        self.base_dir = Path(base_dir)
        self._lock = threading.Lock()
        self._last_run_at: float | None = None

    @staticmethod
    def _policy(settings: Mapping[str, Any]) -> dict[str, Any]:
        videos_days = int(settings.get("auto_clean_videos_days", 0) or 0)
        videos_scope = str(settings.get("auto_clean_videos_scope") or "transcribed_only")
        if videos_scope not in ("transcribed_only", "all_managed"):
            videos_scope = "transcribed_only"
        max_gib = float(settings.get("auto_clean_downloads_max_gib", 0.0) or 0.0)
        cache_days = int(settings.get("auto_clean_cache_days", 0) or 0)
        orphans = bool(settings.get("auto_clean_orphans_enabled", False))
        docs_days = int(settings.get("auto_clean_documents_days", 0) or 0)
        interval_hours = max(1, int(settings.get("auto_cleanup_interval_hours", 24) or 24))
        enabled = bool(
            videos_days > 0
            or max_gib > 0.0
            or cache_days > 0
            or orphans
            or docs_days > 0
        )
        return {
            "enabled": enabled,
            "videos_days": videos_days,
            "videos_scope": videos_scope,
            "downloads_max_gib": max_gib,
            "cache_days": cache_days,
            "orphans_enabled": orphans,
            "documents_days": docs_days,
            "interval_hours": interval_hours,
        }

    def _persisted_last_run(self) -> float | None:
        if self._last_run_at is not None:
            return self._last_run_at
        state = _read_cleanup_state(self.base_dir)
        ts = _parse_iso_ts(state.get("ran_at"))
        if ts is not None:
            self._last_run_at = ts
        return self._last_run_at

    def preview(self, controller, settings: Mapping[str, Any], *, now: float | None = None) -> dict[str, Any]:
        policy = self._policy(settings)
        now_ts = time.time() if now is None else float(now)
        videos_targets: list[dict[str, Any]] = []
        if policy["videos_days"] > 0 or policy["downloads_max_gib"] > 0:
            all_managed, _ = _managed_media_candidates(controller, now=now_ts)
            videos_targets = _select_scheduled_video_targets(
                all_managed,
                max_age_days=policy["videos_days"],
                max_gib=policy["downloads_max_gib"],
                scope=policy["videos_scope"],
            )

        cache_bytes = 0
        cache_count = 0
        if policy["cache_days"] > 0:
            cutoff = now_ts - policy["cache_days"] * 86400.0
            for cache_dir in (self.base_dir / "cache" / "video-compat", self.base_dir / "cache" / "video-covers"):
                b, c = _safe_stat_size_and_count(cache_dir, max_age_cutoff=cutoff)
                cache_bytes += b
                cache_count += c
            for item in controller._cache_candidates():
                b, c = _safe_stat_size_and_count(item, max_age_cutoff=cutoff)
                cache_bytes += b
                cache_count += c

        orphan_outputs: list[dict] = []
        orphan_downloads: list[dict] = []
        if policy["orphans_enabled"]:
            from app.data_health import orphan_download_files, orphan_output_dirs

            orphan_outputs = orphan_output_dirs(controller)
            orphan_downloads = orphan_download_files(controller)

        doc_targets: list[dict[str, Any]] = []
        if policy["documents_days"] > 0:
            listing = list_cleanup_candidates(
                controller, kind="documents", filter_mode="all", sort_by="oldest", now=now_ts,
            )
            doc_targets = [
                item for item in listing.get("items", [])
                if item["age_days"] >= float(policy["documents_days"])
            ]

        video_bytes = sum(v["size_bytes"] for v in videos_targets)
        orphan_bytes = sum(int(i.get("bytes") or 0) for i in orphan_outputs) + sum(
            int(i.get("bytes") or 0) for i in orphan_downloads
        )
        doc_bytes = sum(d["size_bytes"] for d in doc_targets)

        return {
            "ok": True,
            "policy": policy,
            "enabled": policy["enabled"],
            "delete_to_recycle_bin": bool(settings.get("delete_to_recycle_bin", True)),
            "videos": {
                "count": len(videos_targets),
                "bytes": video_bytes,
                "samples": [v["title"] for v in videos_targets[:5]],
            },
            "cache": {"count": cache_count, "bytes": cache_bytes},
            "orphans": {
                "count": len(orphan_outputs) + len(orphan_downloads),
                "bytes": orphan_bytes,
            },
            "documents": {
                "count": len(doc_targets),
                "bytes": doc_bytes,
                "samples": [d["title"] for d in doc_targets[:5]],
            },
            "total_items": len(videos_targets) + cache_count + len(orphan_outputs) + len(orphan_downloads) + len(doc_targets),
            "total_bytes": video_bytes + cache_bytes + orphan_bytes + doc_bytes,
            "last_run": _read_cleanup_state(self.base_dir),
        }

    def run_if_due(
        self,
        controller,
        settings: Mapping[str, Any],
        *,
        now: float | None = None,
        force: bool = False,
        preview_server=None,
        busy_document_check=None,
        busy_media_ids: set[str] | frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        policy = self._policy(settings)
        if not policy["enabled"]:
            return {
                "ok": True,
                "enabled": False,
                "ran": False,
                "freed_bytes": 0,
                "recycled_bytes": 0,
                "removed_videos": 0,
                "removed_cache_files": 0,
                "removed_orphans": 0,
                "removed_documents": 0,
                "failed_count": 0,
            }
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            last = self._persisted_last_run()
            if not force and last is not None and (now_ts - last) < policy["interval_hours"] * 3600.0:
                return {
                    "ok": True,
                    "enabled": True,
                    "ran": False,
                    "freed_bytes": 0,
                    "recycled_bytes": 0,
                    "removed_videos": 0,
                    "removed_cache_files": 0,
                    "removed_orphans": 0,
                    "removed_documents": 0,
                    "failed_count": 0,
                }
            recycle = bool(settings.get("delete_to_recycle_bin", True))
            freed_bytes = 0
            recycled_bytes = 0
            removed_videos = 0
            removed_cache_files = 0
            removed_orphans = 0
            removed_documents = 0
            failed_count = 0

            with controller._writable_action():
                # 1. Old managed videos/audio (strictly verified, never touches external imports)
                if policy["videos_days"] > 0 or policy["downloads_max_gib"] > 0:
                    all_managed, _ = _managed_media_candidates(
                        controller, now=now_ts, busy_media_ids=busy_media_ids,
                    )
                    targets = _select_scheduled_video_targets(
                        all_managed,
                        max_age_days=policy["videos_days"],
                        max_gib=policy["downloads_max_gib"],
                        scope=policy["videos_scope"],
                    )
                    if targets:
                        grouped = controller.downloads.by_media(item["id"] for item in targets)
                        for item in targets:
                            try:
                                media = controller.media.get_media(item["id"])
                                path = Path(media["source_path"])
                                if not path.is_file() or not media_file_matches_record(path, media):
                                    continue
                                size = path.stat().st_size
                                if not remove_path(path, use_recycle_bin=recycle):
                                    failed_count += 1
                                    continue
                                controller.media.delete_media(media["id"])
                                if preview_server is not None:
                                    preview_server.evict(media["id"])
                                for row in grouped.get(media["id"], []):
                                    controller.downloads.transition(
                                        row["id"], row["status"],
                                        media_id=None,
                                        downloaded_path=None,
                                        options={**row["options"], "video_library_removed": True},
                                    )
                                if recycle:
                                    recycled_bytes += size
                                else:
                                    freed_bytes += size
                                removed_videos += 1
                            except Exception:
                                failed_count += 1
                                _LOG.debug("Scheduled video cleanup skipped %s", item["id"], exc_info=True)

                # 2. Old regenerable caches (always direct delete, never recycle bin)
                if policy["cache_days"] > 0:
                    cutoff = now_ts - policy["cache_days"] * 86400.0
                    for cache_dir in (
                        self.base_dir / "cache" / "video-compat",
                        self.base_dir / "cache" / "video-covers",
                    ):
                        f, r, _sk = _delete_dir_contents(cache_dir, older_than_ts=cutoff)
                        freed_bytes += f
                        removed_cache_files += r
                    for item in controller._cache_candidates():
                        try:
                            if is_reparse_or_symlink(item):
                                continue
                            if item.is_dir():
                                f, r, _sk = _delete_dir_contents(item, older_than_ts=cutoff)
                                freed_bytes += f
                                removed_cache_files += r
                                try:
                                    item.rmdir()
                                except OSError:
                                    pass
                                continue
                            if item.stat().st_mtime > cutoff:
                                continue
                            sz, cnt = _safe_stat_size_and_count(item)
                            if remove_path(item, use_recycle_bin=False):
                                freed_bytes += sz
                                removed_cache_files += cnt
                        except OSError:
                            continue

                # 3. Orphan outputs & download residue
                if policy["orphans_enabled"]:
                    from app.data_health import orphan_download_files, orphan_output_dirs, purge_orphan

                    for item in orphan_output_dirs(controller):
                        if purge_orphan(controller, item["path"], output=True):
                            freed_bytes += int(item.get("bytes") or 0)
                            removed_orphans += 1
                    for item in orphan_download_files(controller):
                        if purge_orphan(controller, item["path"], output=False):
                            freed_bytes += int(item.get("bytes") or 0)
                            removed_orphans += 1

                # 4. Old documents (strictly opt-in: default 0 = off)
                if policy["documents_days"] > 0:
                    listing = list_cleanup_candidates(
                        controller,
                        kind="documents",
                        filter_mode="all",
                        sort_by="oldest",
                        now=now_ts,
                        busy_media_ids=busy_media_ids,
                    )
                    doc_targets = [
                        item for item in listing.get("items", [])
                        if item["age_days"] >= float(policy["documents_days"])
                    ]
                    if doc_targets:
                        bare_ids = [
                            str(item["task_id"]).removeprefix("job:")
                            for item in doc_targets
                            if not (callable(busy_document_check) and busy_document_check(str(item["task_id"])))
                        ]
                        size_map = {
                            str(item["task_id"]).removeprefix("job:"): int(item["size_bytes"])
                            for item in doc_targets
                        }
                        if bare_ids:
                            cleared = controller.delete_texts(
                                bare_ids, older_than=now_ts - policy["documents_days"] * 86400.0,
                            )
                            removed_documents = len(cleared)
                            cleared_bytes = sum(size_map.get(jid, 0) for jid in cleared)
                            if recycle:
                                recycled_bytes += cleared_bytes
                            else:
                                freed_bytes += cleared_bytes
                            if len(cleared) < len(bare_ids):
                                failed_count += len(bare_ids) - len(cleared)

            total_removed = removed_videos + removed_cache_files + removed_orphans + removed_documents
            # Only advance the persisted schedule clock if cleanup wasn't a total failure.
            if total_removed > 0 or failed_count == 0:
                self._last_run_at = now_ts
                receipt = {
                    "ran_at": datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat(timespec="seconds"),
                    "freed_bytes": freed_bytes,
                    "recycled_bytes": recycled_bytes,
                    "removed_videos": removed_videos,
                    "removed_cache_files": removed_cache_files,
                    "removed_orphans": removed_orphans,
                    "removed_documents": removed_documents,
                    "failed_count": failed_count,
                }
                _write_cleanup_state(self.base_dir, receipt)
            else:
                receipt = {
                    "ran_at": datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat(timespec="seconds"),
                    "freed_bytes": freed_bytes,
                    "recycled_bytes": recycled_bytes,
                    "removed_videos": removed_videos,
                    "removed_cache_files": removed_cache_files,
                    "removed_orphans": removed_orphans,
                    "removed_documents": removed_documents,
                    "failed_count": failed_count,
                }
            return {"ok": True, "enabled": True, "ran": True, **receipt}
