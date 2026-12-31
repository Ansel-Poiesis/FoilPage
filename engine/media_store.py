# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""SQLite media library with content deduplication and relocation support."""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import struct
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Literal, Mapping, Optional, TypedDict

from .audio import AUDIO_EXTS, webm_info

MediaType = Literal["audio", "video"]
VIDEO_EXTS = {
    ".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".m4v", ".mpeg",
    ".mpg", ".ts", ".mts", ".m2ts", ".3gp", ".webm",
}
MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS
SCHEMA_VERSION = 2


class MediaItem(TypedDict):
    id: str
    source_path: str
    filename: str
    extension: str
    media_type: MediaType
    size_bytes: int
    modified_ns: int
    content_sha256: str
    duration_sec: Optional[float]
    missing: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ImportResult:
    item: MediaItem
    created: bool
    duplicate_of: Optional[str] = None


@dataclass
class ImportSummary:
    created: int = 0
    existing: int = 0
    duplicates: int = 0
    skipped: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)


class MediaStoreError(RuntimeError):
    pass


class MediaImportCancelled(MediaStoreError):
    pass


class MediaNotFoundError(MediaStoreError):
    pass


class MediaTypeError(MediaStoreError):
    pass


class RelocationMismatchError(MediaStoreError):
    pass


class DuplicateContentError(MediaStoreError):
    pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_schema (
    component TEXT PRIMARY KEY,
    version   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS media (
    id             TEXT PRIMARY KEY,
    canonical_path TEXT NOT NULL UNIQUE COLLATE NOCASE,
    source_path    TEXT NOT NULL,
    filename       TEXT NOT NULL,
    extension      TEXT NOT NULL,
    media_type     TEXT NOT NULL,
    size_bytes     INTEGER NOT NULL,
    modified_ns    INTEGER NOT NULL,
    content_sha256 TEXT NOT NULL UNIQUE,
    duration_sec   REAL,
    missing        INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_filename ON media(filename COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_media_type_missing ON media(media_type, missing);
CREATE INDEX IF NOT EXISTS idx_media_created_filename ON media(created_at DESC, filename);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sha256(path: Path, *, cancel_event: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            if cancel_event is not None and cancel_event.is_set():
                raise MediaImportCancelled("媒体读取已停止")
            digest.update(chunk)
    return digest.hexdigest()


FAST_HASH_VERIFY_THRESHOLD_BYTES = 8 * 1024 * 1024


def media_file_matches_record(path: Path, media: Mapping[str, object]) -> bool:
    """Verify an on-disk file still matches its recorded media entry.

    Files larger than 8 MiB with unchanged byte size and nanosecond mtime
    short-circuit without reading gigabytes from disk; small files and any
    file with changed metadata still run full SHA-256 verification.
    """
    try:
        info = path.stat()
    except OSError:
        return False
    recorded_size = media.get("size_bytes")
    if isinstance(recorded_size, int) and not isinstance(recorded_size, bool) and info.st_size != recorded_size:
        return False
    recorded_mtime = media.get("modified_ns")
    if (
        info.st_size > FAST_HASH_VERIFY_THRESHOLD_BYTES
        and isinstance(recorded_mtime, int)
        and not isinstance(recorded_mtime, bool)
        and recorded_mtime > 0
        and info.st_mtime_ns == recorded_mtime
    ):
        return True
    expected_hash = media.get("content_sha256")
    return bool(expected_hash and _sha256(path) == expected_hash)


def is_video_file(path: Path) -> bool:
    extension = path.suffix.lower()
    return webm_info(path)[0] == "video" if extension == ".webm" else extension in VIDEO_EXTS


def _media_type(path: Path) -> MediaType:
    extension = path.suffix.lower()
    if extension == ".webm":
        kind, _ = webm_info(path)
        if not kind:
            raise MediaTypeError("无法读取 WebM 媒体轨道")
        return kind
    if extension in AUDIO_EXTS:
        return "audio"
    if extension in VIDEO_EXTS:
        return "video"
    raise MediaTypeError(f"不支持的媒体格式: {path.suffix or '<无扩展名>'}")


def _display_filename(source: Path, display_name: str) -> str:
    """Return a safe library label without altering the source file on disk."""
    title = str(display_name or "").replace("\x00", "")
    title = " ".join(title.replace("/", " ").replace("\\", " ").split()).strip()
    if not title:
        return source.name
    suffix = source.suffix
    if title.casefold().endswith(suffix.casefold()):
        return title[:240]
    return f"{title[: max(1, 240 - len(suffix))]}{suffix}"


_MP4_DURATION_EXTS = frozenset({".mp4", ".m4v", ".m4a", ".mov", ".3gp"})


def mp4_duration_sec(path: Path) -> Optional[float]:
    """Read MP4/MOV/M4A duration directly from ``moov -> mvhd`` without PyAV or FFmpeg."""
    if path.suffix.lower() not in _MP4_DURATION_EXTS:
        return None
    try:
        file_size = path.stat().st_size
        if file_size < 32:
            return None
        with path.open("rb") as fh:
            pos = 0
            moov_data: bytes | None = None
            while pos + 8 <= file_size:
                fh.seek(pos)
                head = fh.read(16)
                if len(head) < 8:
                    break
                size, box_type = struct.unpack_from(">I4s", head, 0)
                header = 8
                if size == 1:
                    if len(head) < 16:
                        break
                    size = struct.unpack_from(">Q", head, 8)[0]
                    header = 16
                elif size == 0:
                    size = file_size - pos
                if size < header or pos + size > file_size:
                    break
                if box_type == b"moov":
                    payload = size - header
                    if 0 < payload <= 16 * 1024 * 1024:
                        fh.seek(pos + header)
                        moov_data = fh.read(payload)
                    break
                pos += size
        if not moov_data:
            return None
        cpos = 0
        end = len(moov_data)
        while cpos + 8 <= end:
            csize, ctype = struct.unpack_from(">I4s", moov_data, cpos)
            cheader = 8
            if csize == 1:
                if cpos + 16 > end:
                    break
                csize = struct.unpack_from(">Q", moov_data, cpos + 8)[0]
                cheader = 16
            elif csize == 0:
                csize = end - cpos
            if csize < cheader or cpos + csize > end:
                break
            if ctype == b"mvhd":
                bstart = cpos + cheader
                bend = cpos + csize
                if bend - bstart < 20:
                    return None
                version = moov_data[bstart]
                if version == 0 and bend - bstart >= 20:
                    timescale, duration = struct.unpack_from(">II", moov_data, bstart + 12)
                elif version == 1 and bend - bstart >= 32:
                    timescale, duration = struct.unpack_from(">IQ", moov_data, bstart + 20)
                else:
                    return None
                if timescale > 0 and duration > 0:
                    sec = float(duration) / float(timescale)
                    if 0.0 < sec < 86400.0 * 30:
                        return round(sec, 3)
                return None
            cpos += csize
    except OSError:
        return None
    return None


def _ffmpeg_duration_sec(path: Path) -> Optional[float]:
    """Bounded FFmpeg header probe fallback for non-MP4 containers in packaged Desktop."""
    try:
        if path.stat().st_size < 256:
            return None
        from .audio import get_ffmpeg

        ffmpeg = get_ffmpeg()
        proc = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-i", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=3.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        stderr = (proc.stderr or b"").decode("utf-8", errors="replace")
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
        if not match:
            return None
        sec = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
        if 0.0 < sec < 86400.0 * 30:
            return round(sec, 3)
    except Exception:
        return None
    return None


def _duration_sec(path: Path) -> Optional[float]:
    if path.suffix.lower() == ".webm":
        return webm_info(path)[1]
    mp4_sec = mp4_duration_sec(path)
    if mp4_sec is not None:
        return mp4_sec
    try:
        import av

        with av.open(str(path)) as container:
            if container.duration is None:
                return None
            return max(float(container.duration) / 1_000_000, 0.0)
    except Exception:
        pass
    return _ffmpeg_duration_sec(path)


def _is_memory_db(db_path: str) -> bool:
    raw = str(db_path or "").strip()
    return raw in ("", ":memory:") or ":memory:" in raw or "mode=memory" in raw


_REQUIRED_MEDIA_COLUMNS = frozenset({
    "id", "canonical_path", "source_path", "filename", "extension",
    "media_type", "size_bytes", "modified_ns", "content_sha256",
    "original_content_sha256", "duration_sec", "missing", "created_at", "updated_at",
})
_REQUIRED_MEDIA_INDEXES = frozenset({
    "idx_media_filename",
    "idx_media_type_missing",
    "idx_media_created_filename",
})


class MediaStore:
    def __init__(self, db_path: str, *, busy_timeout_ms: int = 5000):
        if _is_memory_db(db_path):
            self.db_path = str(db_path)
        else:
            self.db_path = str(Path(db_path).resolve())
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        timeout_ms = max(0, int(busy_timeout_ms))
        self._conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=timeout_ms / 1000,
        )
        try:
            self._conn.row_factory = sqlite3.Row
            self._supported_schema_version()
            self._conn.execute("PRAGMA foreign_keys=ON")
            fk_row = self._conn.execute("PRAGMA foreign_keys").fetchone()
            if fk_row is None or int(fk_row[0]) != 1:
                raise MediaStoreError("SQLite 外键约束未启用")
            self._enable_wal(timeout_ms)
            if not self._schema_is_current():
                self._migrate()
        except BaseException:
            self._conn.close()
            raise

    def _enable_wal(self, busy_timeout_ms: int) -> None:
        deadline = time.monotonic() + busy_timeout_ms / 1000
        try:
            while True:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                self._conn.execute(f"PRAGMA busy_timeout={remaining_ms}")
                try:
                    row = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()
                    if not _is_memory_db(self.db_path):
                        mode = str(row[0]).lower() if row is not None else ""
                        if mode != "wal":
                            raise MediaStoreError(f"SQLite WAL 模式未生效: {mode!r}")
                    self._conn.execute("PRAGMA synchronous=NORMAL")
                    self._conn.execute("PRAGMA temp_store=MEMORY")
                    return
                except sqlite3.OperationalError as exc:
                    code = getattr(exc, "sqlite_errorcode", None)
                    if not isinstance(code, int) or (code & 0xFF) not in (
                        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                    ):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise
                    time.sleep(min(0.01, remaining))
        finally:
            self._conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")

    def _schema_is_current(self) -> bool:
        self._conn.execute("BEGIN")
        try:
            if self._supported_schema_version() != SCHEMA_VERSION:
                return False
            tables = {
                row[0] for row in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('app_schema', 'media')"
                )
            }
            if tables != {"app_schema", "media"}:
                return False
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(media)")}
            if not (_REQUIRED_MEDIA_COLUMNS <= columns):
                return False
            indexes = {
                row[0] for row in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            return _REQUIRED_MEDIA_INDEXES <= indexes
        finally:
            self._conn.rollback()

    def _supported_schema_version(self) -> int:
        registered = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_schema'"
        ).fetchone()
        row = self._conn.execute(
            "SELECT version FROM app_schema WHERE component='media'"
        ).fetchone() if registered else None
        version = row["version"] if row else 0
        if version > SCHEMA_VERSION:
            raise MediaStoreError(
                f"媒体库版本 {version} 高于当前支持版本 {SCHEMA_VERSION}，请更新 FoilPage 后再打开"
            )
        return version

    def _migrate(self) -> None:
        with self._lock, self._conn:
            # Inspect and change the shared schema under one writer transaction.
            # Recheck after waiting so a concurrent newer opener cannot be stamped down.
            self._conn.execute("BEGIN IMMEDIATE")
            self._supported_schema_version()
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    self._conn.execute(statement)
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(media)")}
            if "original_content_sha256" not in columns:
                self._conn.execute("ALTER TABLE media ADD COLUMN original_content_sha256 TEXT")
                self._conn.execute("UPDATE media SET original_content_sha256=content_sha256")
            self._conn.execute(
                """
                INSERT INTO app_schema(component, version) VALUES ('media', ?)
                ON CONFLICT(component) DO UPDATE SET version=excluded.version
                """, (SCHEMA_VERSION,),
            )

    def import_file(self, path: str, *, display_name: str = "", fast_if_unchanged: bool = False,
                    cancel_event: threading.Event | None = None) -> ImportResult:
        source = Path(path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise FileNotFoundError(f"媒体文件不存在: {path}")
        media_type = _media_type(source)
        filename = _display_filename(source, display_name)
        stat = source.stat()
        canonical = os.path.normcase(str(source))
        # Directory refresh is an index operation, not a repeated full-file
        # content verification. Explicit imports keep their original hash check.
        if fast_if_unchanged:
            with self._lock, self._conn:
                cached = self._conn.execute("SELECT * FROM media WHERE canonical_path=?", (canonical,)).fetchone()
                if cached is not None and cached["size_bytes"] == stat.st_size and cached["modified_ns"] == stat.st_mtime_ns:
                    if cached["missing"] or cached["media_type"] != media_type:
                        self._conn.execute("UPDATE media SET missing=0, media_type=?, updated_at=? WHERE id=?",
                                           (media_type, _now(), cached["id"]))
                        return ImportResult(self.get_media(cached["id"]), False)
                    return ImportResult(self._row_to_item(cached), False)
        content_hash = _sha256(source) if cancel_event is None else _sha256(source, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            raise MediaImportCancelled("媒体读取已停止")
        duration = _duration_sec(source)
        if cancel_event is not None and cancel_event.is_set():
            raise MediaImportCancelled("媒体读取已停止")
        after = source.stat()
        if (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise MediaStoreError("媒体仍在写入，请稍后重新读取")

        with self._lock, self._conn:
            by_path = self._conn.execute(
                "SELECT * FROM media WHERE canonical_path=?", (canonical,)
            ).fetchone()
            if by_path is not None:
                content_owner = self._conn.execute(
                    "SELECT id FROM media WHERE content_sha256=? AND id<>?",
                    (content_hash, by_path["id"]),
                ).fetchone()
                if content_owner is not None:
                    raise DuplicateContentError(
                        f"当前内容已属于媒体记录: {content_owner['id']}"
                    )
                self._conn.execute(
                    """
                    UPDATE media
                       SET source_path=?, filename=?, extension=?, media_type=?,
                           size_bytes=?, modified_ns=?, content_sha256=?,
                           duration_sec=?, missing=0, updated_at=?
                     WHERE id=?
                    """,
                    (
                        str(source), filename, source.suffix.lower(), media_type,
                        stat.st_size, stat.st_mtime_ns, content_hash, duration,
                        _now(), by_path["id"],
                    ),
                )
                return ImportResult(self.get_media(by_path["id"]), False)

            by_content = self._conn.execute(
                "SELECT * FROM media WHERE content_sha256=?", (content_hash,)
            ).fetchone()
            if by_content is not None:
                return ImportResult(
                    self._row_to_item(by_content),
                    False,
                    duplicate_of=by_content["id"],
                )

            media_id = uuid.uuid4().hex
            now = _now()
            self._conn.execute(
                """
                INSERT INTO media
                  (id, canonical_path, source_path, filename, extension, media_type,
                   size_bytes, modified_ns, content_sha256, duration_sec, missing,
                   created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    media_id, canonical, str(source), filename,
                    source.suffix.lower(), media_type, stat.st_size,
                    stat.st_mtime_ns, content_hash, duration, now, now,
                ),
            )
            self._conn.execute("UPDATE media SET original_content_sha256=content_sha256 WHERE id=? AND original_content_sha256 IS NULL", (media_id,))
            return ImportResult(self.get_media(media_id), True)

    def update_duration_if_missing(self, media_id: str, duration_sec: float) -> bool:
        """Backfill NULL duration_sec on existing media rows without bumping content metadata."""
        if not media_id or duration_sec is None or duration_sec <= 0:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE media SET duration_sec=? WHERE id=? AND duration_sec IS NULL",
                (round(float(duration_sec), 3), str(media_id)),
            )
            return bool(cur.rowcount)

    def import_directory(self, path: str, *, recursive: bool = True) -> ImportSummary:
        root = Path(path).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(f"目录不存在: {path}")
        summary = ImportSummary()
        iterator = root.rglob("*") if recursive else root.glob("*")
        ignored_db_paths = {
            os.path.normcase(self.db_path + suffix) for suffix in ("", "-wal", "-shm")
        }
        for candidate in sorted(iterator):
            if not candidate.is_file():
                continue
            if os.path.normcase(str(candidate.resolve())) in ignored_db_paths:
                continue
            if candidate.suffix.lower() not in MEDIA_EXTS:
                summary.skipped += 1
                continue
            try:
                result = self.import_file(str(candidate))
            except (OSError, MediaStoreError) as exc:
                summary.errors.append((str(candidate), str(exc)))
                continue
            if result.created:
                summary.created += 1
            elif result.duplicate_of:
                summary.duplicates += 1
            else:
                summary.existing += 1
        return summary

    def import_paths(
        self,
        paths: Iterable[str],
        *,
        progress: Callable[[int, int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ImportSummary:
        candidates = list(dict.fromkeys(os.path.abspath(path) for path in paths))
        summary = ImportSummary()
        total = len(candidates)
        for index, candidate in enumerate(candidates, start=1):
            if cancel_event is not None and cancel_event.is_set():
                summary.skipped += total - index + 1
                break
            try:
                result = self.import_file(candidate)
            except (OSError, MediaStoreError) as exc:
                summary.errors.append((candidate, str(exc)))
            else:
                if result.created:
                    summary.created += 1
                elif result.duplicate_of:
                    summary.duplicates += 1
                else:
                    summary.existing += 1
            if progress is not None:
                progress(index, total, candidate)
        return summary

    def get_media(self, media_id: str) -> MediaItem:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM media WHERE id=?", (media_id,)
            ).fetchone()
            if row is None:
                raise MediaNotFoundError(f"媒体不存在: {media_id}")
            return self._row_to_item(row)

    def get_by_source_path(self, source_path: str) -> Optional[MediaItem]:
        """Indexed point lookup by canonical_path (with fallback on exact source_path)."""
        if not source_path:
            return None
        try:
            canonical = os.path.normcase(str(Path(source_path).expanduser().resolve()))
        except (OSError, RuntimeError, ValueError):
            canonical = os.path.normcase(os.path.abspath(os.path.expanduser(source_path)))
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM media WHERE canonical_path=?", (canonical,)
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    "SELECT * FROM media WHERE canonical_path=?",
                    (os.path.normcase(source_path),),
                ).fetchone()
            if row is None:
                row = self._conn.execute(
                    "SELECT * FROM media WHERE source_path=? LIMIT 1",
                    (source_path,),
                ).fetchone()
            return self._row_to_item(row) if row is not None else None

    def list_media(
        self,
        *,
        query: str = "",
        media_type: Optional[MediaType] = None,
        missing: Optional[bool] = None,
    ) -> list[MediaItem]:
        clauses: list[str] = []
        params: list[object] = []
        if query.strip():
            clauses.append("(filename LIKE ? OR source_path LIKE ?)")
            pattern = f"%{query.strip()}%"
            params.extend((pattern, pattern))
        if media_type is not None:
            if media_type not in ("audio", "video"):
                raise ValueError(f"media_type 非法: {media_type}")
            clauses.append("media_type=?")
            params.append(media_type)
        if missing is not None:
            clauses.append("missing=?")
            params.append(int(missing))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM media{where} ORDER BY created_at DESC, filename",
                params,
            ).fetchall()
            return [self._row_to_item(row) for row in rows]

    def list_scan_index(self) -> dict[str, tuple[str, int, int, bool]]:
        """Return {normcase(canonical_path): (id, size_bytes, modified_ns, missing)} in one query."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT canonical_path, id, size_bytes, modified_ns, missing FROM media"
            ).fetchall()
            return {
                os.path.normcase(row["canonical_path"]): (
                    row["id"],
                    int(row["size_bytes"]),
                    int(row["modified_ns"]),
                    bool(row["missing"]),
                )
                for row in rows
            }

    def correct_webm_types(self, cancel_event: threading.Event) -> int:
        """Repair pre-probe WebM entries in the background, without relinking changed files."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, source_path, size_bytes, modified_ns FROM media "
                "WHERE extension='.webm' AND media_type='audio' AND missing=0"
            ).fetchall()
        changed = 0
        for row in rows:
            if cancel_event.is_set():
                break
            source = Path(row["source_path"])
            try:
                stat = source.stat()
            except OSError:
                continue
            if (stat.st_size, stat.st_mtime_ns) != (row["size_bytes"], row["modified_ns"]):
                continue
            if is_video_file(source) and not cancel_event.is_set():
                with self._lock, self._conn:
                    changed += self._conn.execute(
                        "UPDATE media SET media_type='video', updated_at=? WHERE id=? AND source_path=? "
                        "AND size_bytes=? AND modified_ns=? AND media_type='audio'",
                        (_now(), row["id"], row["source_path"], stat.st_size, stat.st_mtime_ns),
                    ).rowcount
        return changed

    def refresh_missing(
        self,
        *,
        cancel_event: threading.Event | None = None,
        present_paths: set[str] | frozenset[str] | None = None,
    ) -> int:
        missing_count = 0
        total_changed = 0
        last_id = ""
        parent_exists: dict[str, bool] = {}
        while cancel_event is None or not cancel_event.is_set():
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, canonical_path, source_path, missing FROM media WHERE id>? ORDER BY id LIMIT 256",
                    (last_id,),
                ).fetchall()
            if not rows:
                break
            changes = []
            for row in rows:
                if cancel_event is not None and cancel_event.is_set():
                    self.last_refresh_changed = total_changed
                    return missing_count
                if present_paths and os.path.normcase(row["canonical_path"]) in present_paths:
                    missing = False
                else:
                    source_path = row["source_path"]
                    parent = os.path.dirname(source_path)
                    if parent:
                        parent_ok = parent_exists.get(parent)
                        if parent_ok is None:
                            parent_ok = os.path.isdir(parent)
                            parent_exists[parent] = parent_ok
                        missing = True if not parent_ok else not Path(source_path).is_file()
                    else:
                        missing = not Path(source_path).is_file()
                missing_count += int(missing)
                if missing != bool(row["missing"]):
                    changes.append((missing, _now(), row["id"], row["source_path"], row["missing"]))
            if changes and (cancel_event is None or not cancel_event.is_set()):
                with self._lock, self._conn:
                    self._conn.executemany(
                        "UPDATE media SET missing=?, updated_at=? WHERE id=? AND source_path=? AND missing=?",
                        changes,
                    )
                total_changed += len(changes)
            last_id = rows[-1]["id"]
        self.last_refresh_changed = total_changed
        return missing_count

    def relocate(self, media_id: str, new_path: str) -> MediaItem:
        current = self.get_media(media_id)
        target = Path(new_path).expanduser().resolve(strict=True)
        if not target.is_file():
            raise FileNotFoundError(f"重新定位目标不存在: {new_path}")
        media_type = _media_type(target)
        target_hash = _sha256(target)
        if target_hash != current["content_sha256"]:
            raise RelocationMismatchError("重新定位目标与原媒体内容哈希不一致")
        canonical = os.path.normcase(str(target))
        stat = target.stat()
        with self._lock, self._conn:
            conflict = self._conn.execute(
                "SELECT id FROM media WHERE canonical_path=? AND id<>?",
                (canonical, media_id),
            ).fetchone()
            if conflict is not None:
                raise RelocationMismatchError("重新定位目标已属于另一条媒体记录")
            self._conn.execute(
                """
                UPDATE media
                   SET canonical_path=?, source_path=?, filename=?, extension=?,
                       media_type=?, size_bytes=?, modified_ns=?, missing=0,
                       updated_at=?
                 WHERE id=?
                """,
                (
                    canonical, str(target), target.name, target.suffix.lower(),
                    media_type, stat.st_size, stat.st_mtime_ns, _now(), media_id,
                ),
            )
            return self.get_media(media_id)

    def delete_media(self, media_id: str) -> bool:
        with self._lock, self._conn:
            cursor = self._conn.execute("DELETE FROM media WHERE id=?", (media_id,))
            return cursor.rowcount == 1

    def clear_media(self) -> int:
        """Remove library index records while leaving user files and jobs intact."""
        with self._lock, self._conn:
            cursor = self._conn.execute("DELETE FROM media")
            return cursor.rowcount

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> MediaItem:
        return {
            "id": row["id"],
            "source_path": row["source_path"],
            "filename": row["filename"],
            "extension": row["extension"],
            "media_type": row["media_type"],
            "size_bytes": row["size_bytes"],
            "modified_ns": row["modified_ns"],
            "content_sha256": row["content_sha256"],
            "original_content_sha256": row["original_content_sha256"],
            "duration_sec": row["duration_sec"],
            "missing": bool(row["missing"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
