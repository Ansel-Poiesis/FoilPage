# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""配置备份/迁移与诊断包导出（底二层）。"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import stat
import tempfile
import zipfile
import re
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path


from engine.library_location import (
    has_link_or_reparse_ancestor,
    is_unc_or_device_path,
    is_windows_reserved_name,
    validate_storage_path,
)
from engine.settings import SECRET_FIELDS as _SETTINGS_SECRET_FIELDS, default_logs_dir
from engine.resource_settings import RESOURCE_FIELDS
from engine.queue_store import QueueStore, SCHEMA_VERSION
from engine.download_store import DownloadStore
from engine.media_store import MediaStore
from engine.postprocess_store import PostprocessStore
from app.backup_restore import (
    BackupRestoreError, RECOVERY_DIRECTORY, apply_backup_import,
)

TEXT_SUFFIXES = frozenset({".md", ".txt", ".json", ".srt", ".vtt"})
LOG_TAIL_LINES = 500
MANIFEST_ARTIFACT_PATHS = ("segments_path", "translation_path", "translation_segments_path", "distill_path")
BACKUP_FORMAT_VERSION = 2
_BACKUP_EXCLUDED_PARTS = (".text-delete-", ".deletion-cache-", RECOVERY_DIRECTORY)
_MAX_BACKUP_MEMBERS = 20_000
_MAX_BACKUP_TOTAL_BYTES = 512 * 1024 * 1024
_MAX_BACKUP_MANIFEST_BYTES = 8 * 1024 * 1024
_PROTECTED_PROFILE_NAMES = frozenset({"settings.json", "library.db", "library.db-wal", "library.db-shm"})


class _MissingBackupFiles(ValueError):
    def __init__(self, paths: list[str]) -> None:
        self.paths = paths
        example = Path(paths[0])
        super().__init__(
            f"缺少 {len(paths)} 个已登记的文本文件，原备份未替换。"
            f"请先找回「{example.name}」并放回「{example.parent}」。"
        )


def _artifact_references(metadata: dict):
    """Keep backup enumeration and both restore formats on the same fields."""
    for key in MANIFEST_ARTIFACT_PATHS:
        if metadata.get(key):
            yield metadata, key
    for entry in metadata.get("distill_versions") or ():
        if isinstance(entry, dict) and entry.get("path"):
            yield entry, "path"


def _database_text_paths(connection) -> list[tuple[str, str]]:
    """Use the same live text fields as the library, including older databases."""
    paths = [(job_id, value) for job_id, raw, final in connection.execute(
        "SELECT id, raw_path, final_path FROM jobs") for value in (raw, final) if value]
    columns = {row[1] for row in connection.execute("PRAGMA table_info(manifests)")}
    metadata_column = "metadata_json" if "metadata_json" in columns else "'{}'"
    for job_id, raw, final, payload in connection.execute(
        f"SELECT job_id, raw_path, final_path, {metadata_column} FROM manifests"
    ):
        metadata = json.loads(payload or "{}")
        if not isinstance(metadata, dict):
            raise ValueError("文稿元数据必须是 JSON object")
        if metadata.get("text_outputs_cleared"):
            continue
        paths.extend((job_id, value) for value in (raw, final) if value)
        paths.extend((job_id, record[key]) for record, key in _artifact_references(metadata))
    return paths


@contextmanager
def _backup_snapshot(controller, settings_store):
    """Block desktop edits and new Worker claims while copying the complete set."""
    with (controller.media_action_lock, controller._settings_lock, settings_store._lock,
          controller.media._lock, controller.queue._lock, controller.downloads._lock):
        if getattr(controller, "_backup_restore_blocked", False):
            raise ValueError("备份恢复尚未完成，请先重启完成恢复")
        database = Path(str(controller.settings["database_path"])).expanduser().resolve()
        with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=2)) as gate:
            gate.execute("BEGIN IMMEDIATE")
            try:
                if gate.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone():
                    raise ValueError("请先停止 Worker，再导出完整备份")
                if gate.execute("SELECT 1 FROM download_jobs WHERE status IN "
                                "('resolving','awaiting_browser','downloading','imported','transcribing') LIMIT 1").fetchone():
                    raise ValueError("请先完成或取消进行中的下载，再导出完整备份")
                if gate.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='postprocess_runs'").fetchone():
                    if gate.execute("SELECT 1 FROM postprocess_runs WHERE status='running' LIMIT 1").fetchone():
                        raise ValueError("请先等待翻译、提炼、核验或批量整理结束，再导出完整备份")
                yield gate
            finally:
                gate.rollback()


def _plain_backup_file(path: Path) -> None:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"备份文本必须是普通文件，不能是链接: {path}")


def _file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _backup_text_inventory(controller, connection) -> tuple[dict[str, Path], list[dict], dict[str, str]]:
    current = Path(str(controller.settings["output_dir"])).expanduser().absolute()
    jobs = connection.execute("SELECT id, output_dir FROM jobs").fetchall()
    original_roots = {current}
    scan_directories = {current.resolve()}
    for job_id, value in jobs:
        if not isinstance(value, str) or not value or not Path(value).expanduser().is_absolute():
            raise ValueError("任务输出目录必须是本机绝对路径")
        root = Path(value).expanduser().absolute()
        original_roots.add(root)
        if not root.resolve().is_relative_to(current.resolve()):
            if not isinstance(job_id, str) or Path(job_id).name != job_id or job_id in {".", ".."}:
                raise ValueError("任务身份不能作为输出子目录使用")
            scan_directories.add(root.resolve() / job_id)
    references = _database_text_paths(connection)
    missing = []
    job_records = {job_id: {"id": job_id, "output_dir": value} for job_id, value in jobs}
    for job_id, value in references:
        if not isinstance(value, str) or not Path(value).expanduser().is_absolute():
            raise ValueError("已登记文本路径必须是本机绝对路径")
        path = Path(value).expanduser()
        if not path.is_file():
            missing.append(value)
        elif not controller.is_available_job_output(job_records.get(job_id, {}), path, current):
            raise ValueError(f"已登记文本不在当前输出根或所属任务目录: {path}")
    if missing:
        raise _MissingBackupFiles(sorted(set(missing)))

    current_real = current.resolve()
    roots = {}
    for root in sorted(original_roots, key=str):
        real = root.resolve()
        destination = (real.relative_to(current_real).as_posix() if real.is_relative_to(current_real)
                       else ".foilpage-history/" + hashlib.sha256(str(real).casefold().encode("utf-8")).hexdigest()[:16])
        if destination == ".":
            destination = ""
        roots[root] = (real, destination)
        roots[real] = (real, destination)

    files: dict[str, Path] = {}
    sources: dict[Path, str] = {}
    reserved = {Path(controller.settings["database_path"]).expanduser().resolve(),
                controller.settings_store.path.resolve()}

    def include(path):
        _plain_backup_file(path)
        real = path.resolve()
        if real in reserved:
            return
        matching = [(root, destination) for root, destination in roots.values() if real.is_relative_to(root)]
        root, destination = max(matching, key=lambda item: len(item[0].parts))
        relative = real.relative_to(root)
        if any(part.startswith(_BACKUP_EXCLUDED_PARTS) for part in relative.parts):
            return
        # Never walk a nested junction or symlink to collect unrelated files.
        boundaries = [candidate for candidate in roots if path.absolute().is_relative_to(candidate)]
        boundary = max(boundaries, key=lambda candidate: len(candidate.parts))
        cursor = path.parent
        while cursor != boundary and cursor != cursor.parent:
            info = cursor.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"备份文本目录包含链接: {path}")
            cursor = cursor.parent
        name = "output/" + "/".join(part for part in (destination, relative.as_posix()) if part)
        if name in files and files[name].resolve() != real:
            raise ValueError("不同输出目录的备份文件名冲突，请保留现场并调整输出目录")
        files[name] = path
        sources[real] = name

    for root in sorted(scan_directories, key=str):
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if any(part.startswith(_BACKUP_EXCLUDED_PARTS) for part in path.relative_to(root).parts):
                    continue
                if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
                    include(path)
    for _, value in references:
        include(Path(value).expanduser())
    path_map = {value: sources[Path(value).expanduser().resolve()] for _, value in references}
    output_roots = [{"source": str(root), "destination": destination}
                    for root, (_, destination) in sorted(roots.items(), key=lambda item: str(item[0]))]
    return files, output_roots, path_map


def _verify_archive(zip_file) -> dict | None:
    """Legacy archives remain readable; new archives verify every member first."""
    infos = zip_file.infolist()
    if len(infos) > _MAX_BACKUP_MEMBERS:
        raise ValueError(f"备份文件数量超出上限（>{_MAX_BACKUP_MEMBERS}）")
    for member in infos:
        if stat.S_ISLNK((member.external_attr >> 16) & 0o170000):
            raise ValueError(f"备份禁止包含符号链接条目: {member.filename!r}")
    names = [item.filename for item in infos if not item.is_dir()]
    if len(names) != len(set(name.casefold() for name in names)):
        raise ValueError("备份包含重复文件名")
    if "backup_manifest.json" not in names:
        return None
    with zip_file.open("backup_manifest.json") as manifest_stream:
        manifest_raw = manifest_stream.read(_MAX_BACKUP_MANIFEST_BYTES + 1)
    if len(manifest_raw) > _MAX_BACKUP_MANIFEST_BYTES:
        raise ValueError("备份清单体积超出 8 MiB 安全上限")
    manifest = json.loads(manifest_raw)
    if not isinstance(manifest, dict):
        raise ValueError("备份清单必须是 JSON object")
    if "format_version" not in manifest:
        if {"files", "references", "output_roots", "kind", "library_id", "complete", "includes_media"} & manifest.keys():
            raise ValueError("备份清单缺少格式版本，不能按旧备份导入")
        return None
    if manifest.get("format_version") != BACKUP_FORMAT_VERSION or manifest.get("kind") != "document_backup":
        raise ValueError("备份格式版本不受支持，请升级 FoilPage 后再导入")
    if manifest.get("complete") is not True or manifest.get("includes_media") is not False:
        raise ValueError("备份必须是完整文稿备份，不能将媒体清单当作完整文件")
    if not isinstance(manifest.get("library_id"), str) or not re.fullmatch(r"[a-f0-9]{32}", manifest["library_id"]):
        raise ValueError("备份缺少有效资料库身份")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(names) - {"backup_manifest.json"}:
        raise ValueError("备份文件清单不完整")
    verified_total_bytes = 0
    for name, expected in files.items():
        if (not isinstance(expected, dict) or type(expected.get("size_bytes")) is not int
                or expected["size_bytes"] < 0 or expected["size_bytes"] > _MAX_BACKUP_TOTAL_BYTES
                or not isinstance(expected.get("sha256"), str)):
            raise ValueError("备份文件摘要无效")
        digest = hashlib.sha256()
        size = 0
        with zip_file.open(name) as stream:
            for chunk in iter(lambda: stream.read(256 * 1024), b""):
                size += len(chunk)
                verified_total_bytes += len(chunk)
                if verified_total_bytes > _MAX_BACKUP_TOTAL_BYTES:
                    raise ValueError("备份解压体积超出 512 MiB 安全上限")
                digest.update(chunk)
        if size != expected["size_bytes"] or digest.hexdigest() != expected["sha256"]:
            raise ValueError(f"备份文件缺失或摘要不符: {name}")
    references = manifest.get("references")
    roots = manifest.get("output_roots")
    if not isinstance(references, dict) or not isinstance(roots, list):
        raise ValueError("备份文本路径清单无效")
    for source, name in references.items():
        if (not isinstance(source, str) or not Path(source).expanduser().is_absolute()
                or not isinstance(name, str) or not name.startswith("output/") or name not in files):
            raise ValueError("备份文本引用不完整")
    for root in roots:
        if (not isinstance(root, dict) or set(root) != {"source", "destination"}
                or not isinstance(root["source"], str) or not Path(root["source"]).expanduser().is_absolute()
                or not isinstance(root["destination"], str)):
            raise ValueError("备份输出根无效")
        relative = Path(root["destination"])
        if relative.anchor or ".." in relative.parts or any(
            ":" in part or Path(part).is_reserved() or is_windows_reserved_name(part)
            for part in relative.parts
        ):
            raise ValueError("备份输出根包含不安全路径")
    root_mappings = {}
    for root in roots:
        source, destination = Path(root["source"]).expanduser(), Path(root["destination"])
        if source in root_mappings and root_mappings[source] != destination:
            raise ValueError("备份包含冲突的输出根映射")
        root_mappings[source] = destination
    for value, name in references.items():
        source = Path(value).expanduser()
        matching = [root for root in root_mappings if source.is_relative_to(root)]
        if not matching:
            raise ValueError("备份文本引用缺少所属输出根")
        root = max(matching, key=lambda candidate: len(candidate.parts))
        expected = Path("output") / root_mappings[root] / source.relative_to(root)
        if Path(name) != expected:
            raise ValueError("备份文本引用与输出根不符，已停止恢复以避免串稿")
    return manifest


def _restore_text_references(connection, manifest: dict, output: Path) -> None:
    """Map exact registered files; resolve directory overlaps by longest prefix."""
    references = manifest["references"]
    for _, value in _database_text_paths(connection):
        if value not in references:
            raise ValueError(f"备份缺少已登记文本文件: {value}")

    def file_path(value):
        if not value:
            return value
        return str(output / references[value].removeprefix("output/"))

    roots = [(Path(item["source"]), Path(item["destination"])) for item in manifest["output_roots"]]
    for rowid, value, raw, final in connection.execute(
        "SELECT rowid, output_dir, raw_path, final_path FROM jobs"
    ).fetchall():
        source = Path(value)
        matches = [(root, destination) for root, destination in roots if source.is_relative_to(root)]
        if not matches:
            raise ValueError(f"备份缺少任务输出根映射: {value}")
        root, destination = max(matches, key=lambda item: len(item[0].parts))
        connection.execute("UPDATE jobs SET output_dir=?, raw_path=?, final_path=? WHERE rowid=?",
                           (str(output / destination / source.relative_to(root)), file_path(raw), file_path(final), rowid))
    columns = {row[1] for row in connection.execute("PRAGMA table_info(manifests)")}
    has_metadata = "metadata_json" in columns
    metadata_column = "metadata_json" if has_metadata else "'{}'"
    for rowid, raw, final, payload in connection.execute(
        f"SELECT rowid, raw_path, final_path, {metadata_column} FROM manifests"
    ).fetchall():
        metadata = json.loads(payload or "{}")
        if not metadata.get("text_outputs_cleared"):
            for record, key in _artifact_references(metadata):
                record[key] = file_path(record[key])
            connection.execute("UPDATE manifests SET raw_path=?, final_path=? WHERE rowid=?",
                               (file_path(raw), file_path(final), rowid))
        if has_metadata:
            connection.execute("UPDATE manifests SET metadata_json=? WHERE rowid=?",
                               (json.dumps(metadata, ensure_ascii=False), rowid))

# 诊断包日志脱敏：诊断包会被用户转发给开发者，观看记录痕迹不能随包外流。
# 保留域名（定位问题够用），去掉路径与查询（签名/视频号常在里面）；
# 15-20 位纯数字（抖音 aweme 号等）与 BV 号打码；Windows 用户名打码。
_RE_URL_TAIL = re.compile(r"(https?://[^/?\s\"']+)[^\s\"']*")
_RE_LONG_NUMERIC_ID = re.compile(r"\b\d{15,20}\b")
_RE_BILI_ID = re.compile(r"\bBV[0-9A-Za-z]{8,12}\b")
_RE_WIN_USER = re.compile(r"([A-Za-z]:\\Users\\)[^\\\s\"']+")
_RE_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{4,}")
_RE_AUTH_HEADER = re.compile(r"(?i)\b(Authorization\s*:\s*)(?:[A-Za-z0-9_-]+\s+)?[^\s,;\"']+")
_RE_COOKIE_HEADER = re.compile(r"(?i)\b((?:Set-)?Cookie\s*:\s*)[^\r\n]+")
_RE_DPAPI = re.compile(r"dpapi:v1:[A-Za-z0-9+/=]+")
_RE_API_KEY = re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{8,}\b")
_RE_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def _redact_line(line: str) -> str:
    line = _RE_URL_TAIL.sub(r"\1/…", line)
    line = _RE_BILI_ID.sub("BV…", line)
    line = _RE_LONG_NUMERIC_ID.sub("[id]", line)
    line = _RE_WIN_USER.sub(r"\1*", line)
    line = _RE_BEARER.sub("Bearer [redacted]", line)
    line = _RE_AUTH_HEADER.sub(r"\1[redacted]", line)
    line = _RE_COOKIE_HEADER.sub(r"\1[redacted]", line)
    line = _RE_DPAPI.sub("dpapi:v1:[redacted]", line)
    line = _RE_API_KEY.sub("sk-[redacted]", line)
    line = _RE_EMAIL.sub("[email]", line)
    return line


def _sanitize_settings(settings: dict) -> dict:
    data = dict(settings)
    for key in _SETTINGS_SECRET_FIELDS:
        if key in data:
            data[key] = ""
    return data


def _sqlite_backup_to_file(db_path: str, dest_file: Path) -> None:
    """用 SQLite backup API 直接流式导出一致快照到磁盘，避免内存翻倍。"""
    with (
        closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as src,
        closing(sqlite3.connect(str(dest_file), timeout=5)) as dst,
    ):
        src.execute("PRAGMA busy_timeout=5000")
        dst.execute("PRAGMA busy_timeout=5000")
        src.backup(dst)


def _verify_sqlite_integrity(db_path: Path, *, check_foreign_keys: bool = True, label: str = "备份数据库") -> None:
    """Open an independent read-only connection to verify quick_check and foreign keys."""
    with closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError(f"{label}损坏")
        if check_foreign_keys:
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                raise ValueError(f"{label}外键完整性校验失败（{len(fk_rows)} 处引用损坏）")


def _model_inventory(controller) -> dict:
    """已装转写模型清单（读取失败降级为空列表）。"""
    try:
        from engine.model_manager import ModelManager

        settings = controller.settings
        manager = ModelManager(
            settings.get("model_dir", "") or None,
            endpoint=settings.get("hf_endpoint", ""),
        )
        states = manager.list_models(verify=False)
        return {
            "cache_root": str(getattr(manager, "cache_root", "") or ""),
            "installed": [
                {"name": state.spec.name, "size_label": state.spec.size_label}
                for state in states
                if getattr(state, "installed", False)
            ],
        }
    except Exception as exc:
        return {"error": str(exc), "installed": []}


def _download_inventory(controller) -> list[dict]:
    dl_root = Path(str(controller.settings.get("download_dir", ""))).expanduser()
    rows: list[dict] = []
    if dl_root.is_dir():
        for entry in sorted(dl_root.iterdir(), key=lambda p: p.name.casefold()):
            if entry.is_file():
                try:
                    rows.append({"name": entry.name, "size_bytes": entry.stat().st_size})
                except OSError:
                    continue
    return rows


def _library_stats(controller) -> dict:
    from collections import Counter

    counts: dict[str, object] = {"jobs": dict(Counter(j["status"] for j in controller.queue.list_jobs()))}
    if hasattr(controller.downloads, "count_by_status"):
        counts["downloads"] = controller.downloads.count_by_status()
    else:
        counts["downloads"] = dict(Counter(d["status"] for d in controller.downloads.list(limit=None)))
    counts["media"] = len(controller.media.list_media())
    return counts


def _safe_extract(zip_file: zipfile.ZipFile, target: Path) -> None:
    """防 zip 路径穿越、符号链接与解压炸弹的流式受限解压。"""
    target = target.resolve()
    infos = zip_file.infolist()
    if len(infos) > _MAX_BACKUP_MEMBERS:
        raise ValueError(f"备份文件数量超出上限（>{_MAX_BACKUP_MEMBERS}）")
    total_written = 0
    for member in infos:
        name = member.filename.replace("\\", "/")
        parts = Path(name).parts
        if (
            not name
            or name.startswith("/")
            or ".." in parts
            or any(":" in part or Path(part).is_reserved() or is_windows_reserved_name(part) for part in parts)
        ):
            raise ValueError(f"备份内含不安全路径: {name!r}")
        if stat.S_ISLNK((member.external_attr >> 16) & 0o170000):
            raise ValueError(f"备份禁止包含符号链接条目: {name!r}")
        dest = (target / name).resolve()
        if not dest.is_relative_to(target):
            raise ValueError(f"备份路径越界: {name!r}")
        if member.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zip_file.open(member, "r") as src_stream, dest.open("wb") as dst_stream:
            while True:
                chunk = src_stream.read(256 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > _MAX_BACKUP_TOTAL_BYTES:
                    raise ValueError("备份解压体积超出 512 MiB 安全上限")
                dst_stream.write(chunk)


def export_backup(controller, settings_store, dest_path: str) -> dict:
    """Export a verified document backup; media/model files are inventory only."""
    temporary = None
    db_snapshot: Path | None = None
    try:
        from engine.library_location import read_library_identity

        raw_dest = str(dest_path or "").strip()
        if not raw_dest or "\x00" in raw_dest or is_unc_or_device_path(raw_dest):
            raise ValueError("备份导出路径无效")
        raw_path = Path(raw_dest).expanduser()
        parts = raw_path.parts
        if ".." in parts or any(
            (":" in part and idx > 0) or is_windows_reserved_name(part)
            for idx, part in enumerate(parts)
        ):
            raise ValueError("备份导出路径包含不安全字符或系统保留名")
        if has_link_or_reparse_ancestor(raw_path):
            raise ValueError("备份导出路径不支持符号链接或重解析点")
        dest = validate_storage_path(raw_path)
        if has_link_or_reparse_ancestor(dest):
            raise ValueError("备份导出路径不支持符号链接或重解析点")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with _backup_snapshot(controller, settings_store) as snapshot:
            files, roots, references = _backup_text_inventory(controller, snapshot)
            reserved = {settings_store.path.resolve(), Path(controller.settings["database_path"]).resolve(),
                        *(path.resolve() for path in files.values())}
            if dest.resolve() in reserved:
                raise ValueError("备份目标不能覆盖当前资料文件")
            fd, name = tempfile.mkstemp(prefix=".foilpage-backup-", suffix=".tmp", dir=dest.parent)
            os.close(fd)
            temporary = Path(name)
            db_fd, db_name = tempfile.mkstemp(prefix=".foilpage-backup-db-", suffix=".tmp", dir=dest.parent)
            os.close(db_fd)
            db_snapshot = Path(db_name)
            _sqlite_backup_to_file(str(controller.settings["database_path"]), db_snapshot)
            manifest = {
                "format_version": BACKUP_FORMAT_VERSION, "kind": "document_backup",
                "complete": True, "includes_media": False,
                "library_id": read_library_identity(snapshot),
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "content": ["settings.json", "library.db", "output/", "model_inventory.json", "download_inventory.json"],
                "files": {}, "output_roots": roots, "references": references,
            }
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zf:
                def write_bytes(member, content):
                    if not isinstance(content, bytes):
                        content = json.dumps(content, ensure_ascii=False, indent=2).encode("utf-8")
                    zf.writestr(member, content)
                    manifest["files"][member] = {"size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}

                # The controller may still be running with pre-restore settings.
                saved = settings_store.load()
                snapshot_settings = dict(controller.settings)
                snapshot_settings.update({key: saved[key] for key in RESOURCE_FIELDS})
                write_bytes("settings.json", _sanitize_settings(snapshot_settings))
                db_digest = _file_hash(db_snapshot)
                db_size = db_snapshot.stat().st_size
                zf.write(db_snapshot, "library.db")
                manifest["files"]["library.db"] = {"size_bytes": db_size, "sha256": db_digest}
                for member, path in sorted(files.items()):
                    before = path.stat()
                    digest = _file_hash(path)
                    zf.write(path, member)
                    after = path.stat()
                    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or _file_hash(path) != digest:
                        raise ValueError(f"备份期间文本发生变化，请重试: {path}")
                    manifest["files"][member] = {"size_bytes": after.st_size, "sha256": digest}
                write_bytes("model_inventory.json", _model_inventory(controller))
                write_bytes("download_inventory.json", _download_inventory(controller))
                zf.writestr("backup_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            with zipfile.ZipFile(temporary) as zf:
                _verify_archive(zf)
            with temporary.open("r+b") as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, dest)
        return {"ok": True, "complete": True, "kind": "document_backup", "includes_media": False,
                "path": str(dest), "size_bytes": dest.stat().st_size, "missing_files": []}
    except Exception as exc:
        return {"ok": False, "complete": False, "error": f"备份导出失败: {exc}",
                "missing_files": exc.paths if isinstance(exc, _MissingBackupFiles) else []}
    finally:
        if db_snapshot is not None:
            db_snapshot.unlink(missing_ok=True)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def import_backup(controller, settings_store, zip_path: str) -> dict:
    """Serialize the complete restore against application, settings and store writes."""
    with (controller.media_action_lock, controller._settings_lock, settings_store.write_transaction(),
          controller.media._lock, controller.queue._lock, controller.downloads._lock):
        if getattr(controller, "_backup_restore_blocked", False):
            return {"ok": False, "recovery_required": True,
                    "error": "备份导入尚未恢复完整，请解除文件占用后重启完成恢复"}
        return _import_backup(controller, settings_store, zip_path)


def _import_backup(controller, settings_store, zip_path: str) -> dict:
    """导入备份：先自动备份现状，再恢复设置/数据库/文本产物（重启后完全生效）。"""
    active = {"queued", "running", "retryable", "received", "resolving", "awaiting_browser", "downloading", "imported", "transcribing"}
    if any(task.get("status") in active for task in controller.task_rows()):
        return {"ok": False, "error": "请先完成或取消进行中的任务，再导入备份"}
    raw_zip = str(zip_path or "").strip()
    if not raw_zip or "\x00" in raw_zip or is_unc_or_device_path(raw_zip):
        return {"ok": False, "error": "备份文件路径无效"}
    source = Path(raw_zip).expanduser()
    if has_link_or_reparse_ancestor(source):
        return {"ok": False, "error": "备份文件路径不支持符号链接或重解析点"}
    if not source.is_file():
        return {"ok": False, "error": "备份文件不存在"}
    pre_dir = Path(str(settings_store.base_dir)).expanduser() / "backups"
    if has_link_or_reparse_ancestor(pre_dir):
        return {"ok": False, "error": "导入前备份目录不支持符号链接或重解析点"}
    pre_dir.mkdir(parents=True, exist_ok=True)
    pre_path = pre_dir / f"pre-import-{datetime.now():%Y%m%d-%H%M%S-%f}.zip"
    pre = export_backup(controller, settings_store, str(pre_path))
    if not pre.get("ok"):
        return {"ok": False, "complete": False, "missing_files": pre.get("missing_files", []),
                "error": f"导入前备份失败，已中止: {pre.get('error')}"}
    temp_dir = Path(tempfile.mkdtemp(prefix="foilpage-import-"))
    published = False
    try:
        with zipfile.ZipFile(source) as zf:
            names = set(zf.namelist())
            if "settings.json" not in names or "library.db" not in names:
                return {"ok": False, "error": "备份缺少 settings.json / library.db", "pre_backup": str(pre_path)}
            manifest = _verify_archive(zf)
            _safe_extract(zf, temp_dir)
        settings_raw = json.loads((temp_dir / "settings.json").read_text(encoding="utf-8"))
        before = settings_store.load()
        # Legacy archives have no choice to restore for these preferences.
        for key in RESOURCE_FIELDS:
            settings_raw.setdefault(key, before[key])
        old_output = Path(str(settings_raw.get("output_dir", ""))).expanduser()
        new_output = Path(str(controller.settings["output_dir"])).expanduser()
        # Restore into this installation, never switch to a path embedded by another machine.
        for key in ("database_path", "output_dir", "download_dir", "browser_download_dir", "model_dir", *_SETTINGS_SECRET_FIELDS):
            settings_raw[key] = controller.settings.get(key, "")
        defaults = settings_store.defaults()
        for key in ("residue_cleanup_default", "confirm_residue_cleanup"):
            settings_raw.setdefault(key, defaults[key])
        settings_store.validate(settings_raw)
        incoming_db = temp_dir / "library.db"
        # Step 1: Read-only quick_check and schema/version preflight before any writes.
        _verify_sqlite_integrity(incoming_db, check_foreign_keys=False, label="备份数据库")
        with closing(sqlite3.connect(incoming_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as ro:
            version = ro.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ValueError(f"备份数据库版本 {version} 高于当前支持版本 {SCHEMA_VERSION}，请升级FoilPage后再导入")
            from app.controller import AppController
            AppController._check_database_versions(str(incoming_db))
            PostprocessStore.validate_database(ro)
            tables = {row[0] for row in ro.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"jobs", "manifests", "media", "download_jobs"} <= tables:
                raise ValueError("备份数据库缺少必要数据表")
            for table in ("jobs", "download_jobs"):
                if any(row[0] in active for row in ro.execute(f"SELECT status FROM {table}")):
                    raise ValueError("备份含未完成任务，请先在原设备完成或取消后重新导出")
        # Step 2: Rebind library identity and rebase text references in isolated copy.
        with closing(sqlite3.connect(str(incoming_db), timeout=5)) as incoming:
            from engine.library_location import bind_library_identity
            settings_raw["library_id"] = bind_library_identity(incoming)
            if manifest and manifest["library_id"] != settings_raw["library_id"]:
                raise ValueError("备份资料库身份与数据库不符")
            settings_store.validate(settings_raw)
            # Text files travel with the archive; their database references must
            # follow this installation's output root as well.
            if manifest:
                _restore_text_references(incoming, manifest, new_output)
            elif old_output.is_absolute() and old_output != new_output:
                for table, columns in (("jobs", ("output_dir", "raw_path", "final_path")),
                                       ("manifests", ("raw_path", "final_path"))):
                    for column in columns:
                        for rowid, value in incoming.execute(f"SELECT rowid, {column} FROM {table}").fetchall():
                            if value and Path(value).expanduser().is_relative_to(old_output):
                                rebased = new_output / Path(value).expanduser().relative_to(old_output)
                                incoming.execute(f"UPDATE {table} SET {column}=? WHERE rowid=?", (str(rebased), rowid))
                manifest_columns = {
                    row[1] for row in incoming.execute("PRAGMA table_info(manifests)")
                }
                if "metadata_json" in manifest_columns:
                    for rowid, value in incoming.execute(
                        "SELECT rowid, metadata_json FROM manifests"
                    ).fetchall():
                        try:
                            metadata = json.loads(value or "{}")
                        except (TypeError, json.JSONDecodeError):
                            continue
                        changed = False
                        if isinstance(metadata, dict):
                            for record, key in _artifact_references(metadata):
                                value = record[key]
                                if isinstance(value, str) and Path(value).expanduser().is_relative_to(old_output):
                                    record[key] = str(new_output / Path(value).expanduser().relative_to(old_output))
                                    changed = True
                        if changed:
                            incoming.execute(
                                "UPDATE manifests SET metadata_json=? WHERE rowid=?",
                                (json.dumps(metadata, ensure_ascii=False), rowid),
                            )
            incoming.commit()
        # Step 3: Migrate all four store schemas on the isolated temporary DB before publishing.
        for store_cls in (QueueStore, DownloadStore, MediaStore, PostprocessStore):
            with closing(store_cls(str(incoming_db))):
                pass
        # Step 4: Independent integrity + foreign-key verification after full migration.
        _verify_sqlite_integrity(incoming_db, check_foreign_keys=True, label="迁移后备份数据库")
        db_target = Path(str(controller.settings["database_path"])).expanduser()
        out_root = Path(str(controller.settings["output_dir"])).expanduser()
        if has_link_or_reparse_ancestor(db_target) or has_link_or_reparse_ancestor(out_root):
            raise ValueError("数据库或输出目录不支持符号链接或重解析点")
        db_target.parent.mkdir(parents=True, exist_ok=True)
        out_root.mkdir(parents=True, exist_ok=True)
        apply_backup_import(settings_store, db_target, out_root, incoming_db,
                            temp_dir / "output", settings_raw)
        published = True
        # Step 5: Independent read-only readback verification on the published target DB.
        _verify_sqlite_integrity(db_target, check_foreign_keys=True, label="替换后数据库")
        # The import transaction can still roll back after publishing settings.
        # Record the replacement only after all three stores have committed.
        settings_store.resource_history.observe(settings_raw, "restore", before=before)
        controller.settings["library_id"] = settings_raw["library_id"]
        return {
            "ok": True,
            "pre_backup": str(pre_path),
            "restart_required": True,
            "message": "导入完成，请重启 FoilPage 后生效",
        }
    except Exception as exc:
        recovery_required = isinstance(exc, BackupRestoreError) and (
            settings_store.base_dir / RECOVERY_DIRECTORY).exists()
        must_freeze = recovery_required or published
        if must_freeze:
            controller._backup_restore_blocked = True
            # Existing background coordinators share these connections. Keep
            # reads available, but prevent direct store writes until restart.
            for store in (controller.media, controller.queue, controller.downloads):
                try:
                    store._conn.execute("PRAGMA query_only=ON")
                except sqlite3.Error:
                    pass
        result: dict[str, object] = {
            "ok": False,
            "error": f"导入失败: {exc}",
            "pre_backup": str(pre_path),
            "recovery_required": must_freeze,
        }
        if must_freeze:
            result["restart_required"] = True
        return result
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _tail_lines(path: Path, limit: int = LOG_TAIL_LINES) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(_redact_line(line) for line in lines[-limit:])
    except OSError:
        return ""


def export_diagnostics(controller, settings_store, dest_path: str, *, app_version: str = "") -> dict:
    """导出诊断包：版本/平台/脱敏设置/日志尾部/库统计/模型清单（原子落盘）。"""
    temporary: Path | None = None
    try:
        raw_dest = str(dest_path or "").strip()
        if not raw_dest or "\x00" in raw_dest or is_unc_or_device_path(raw_dest):
            raise ValueError("诊断包导出路径无效")
        raw_path = Path(raw_dest).expanduser()
        parts = raw_path.parts
        if ".." in parts or any(
            (":" in part and idx > 0) or is_windows_reserved_name(part)
            for idx, part in enumerate(parts)
        ):
            raise ValueError("诊断包导出路径包含不安全字符或系统保留名")
        if has_link_or_reparse_ancestor(raw_path):
            raise ValueError("诊断包导出路径不支持符号链接或重解析点")
        dest = validate_storage_path(raw_path)
        if has_link_or_reparse_ancestor(dest):
            raise ValueError("诊断包导出路径不支持符号链接或重解析点")
        reserved_paths: set[Path] = set()
        settings_file = getattr(settings_store, "path", None)
        if settings_file is not None:
            reserved_paths.add(Path(settings_file).expanduser().resolve())
        db_setting = str((getattr(controller, "settings", None) or {}).get("database_path") or "").strip()
        if db_setting:
            db_real = Path(db_setting).expanduser().resolve()
            reserved_paths.update({
                db_real,
                Path(str(db_real) + "-wal"),
                Path(str(db_real) + "-shm"),
            })
        if dest.resolve() in reserved_paths or dest.name.lower() in _PROTECTED_PROFILE_NAMES:
            raise ValueError("诊断包导出路径不能覆盖设置或数据库文件")
        dest.parent.mkdir(parents=True, exist_ok=True)
        base_dir = getattr(settings_store, "base_dir", None)
        log_root = (Path(base_dir) / "logs") if base_dir else default_logs_dir()
        fd, name = tempfile.mkstemp(prefix=".foilpage-diag-", suffix=".tmp", dir=dest.parent)
        os.close(fd)
        temporary = Path(name)
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "diagnostic_manifest.json",
                json.dumps(
                    {
                        "created_at": datetime.now().isoformat(timespec="seconds"),
                        "app_version": app_version,
                        "python": sys_version(),
                        "platform": platform.platform(),
                        # 日志尾部已脱敏：URL 只留域名，长数字视频号/BV 号/Windows
                        # 用户名打码；设置中的密钥字段同样为空。
                        "log_redaction": "urls: host only; video ids, windows usernames masked",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            zf.writestr(
                "settings.json",
                json.dumps(_sanitize_settings(dict(controller.settings)), ensure_ascii=False, indent=2),
            )
            zf.writestr("library_stats.json", json.dumps(_library_stats(controller), ensure_ascii=False, indent=2))
            zf.writestr("model_inventory.json", json.dumps(_model_inventory(controller), ensure_ascii=False, indent=2))
            for log_name in ("desktop.log", "worker.log", "desktop_crash.log"):
                content = _tail_lines(log_root / log_name)
                if content:
                    zf.writestr(f"logs/{log_name}", content)
        with temporary.open("r+b") as stream:
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, dest)
        temporary = None
        return {"ok": True, "path": str(dest), "size_bytes": dest.stat().st_size}
    except Exception as exc:
        return {"ok": False, "error": f"诊断包导出失败: {exc}"}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def sys_version() -> str:
    import sys

    return sys.version.split()[0]
