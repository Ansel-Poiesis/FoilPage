# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Bounded local audit of the three idle and browser timeout settings."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile

from engine.local_file_lock import metadata_lock


RESOURCE_FIELDS = ("idle_curb_minutes", "idle_curb_mode", "download_pending_timeout_minutes")
SOURCES = ("ui", "agent", "local", "migration", "restore", "external", "baseline")
HISTORY_LIMIT = 100


def _valid(field, value) -> bool:
    if field == "idle_curb_mode":
        return value in ("standard", "deep")
    minimum = 0 if field == "idle_curb_minutes" else 5
    return field in RESOURCE_FIELDS and type(value) is int and minimum <= value <= 1440


def _snapshot(settings: dict) -> dict:
    return {field: settings[field] for field in RESOURCE_FIELDS if _valid(field, settings.get(field))}


def _entry(row: dict) -> dict | None:
    if not isinstance(row, dict):
        return None
    field, source, at = row.get("field"), row.get("source"), row.get("at")
    before, after = row.get("before"), row.get("after")
    if (source not in SOURCES or not _valid(field, after)
            or not isinstance(at, str) or len(at) > 40):
        return None
    if (source == "baseline" and before is not None) or (source != "baseline" and not _valid(field, before)):
        return None
    try:
        timestamp = datetime.fromisoformat(at)
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        return None
    # Rebuild the allowlisted fields even when the local journal was edited.
    return dict(field=field, source=source, at=timestamp.isoformat(), before=before, after=after)


class ResourceSettingsHistory:
    def __init__(self, base_dir: Path):
        self.path = base_dir / "resource-settings-history.json"

    def _read(self) -> tuple[dict, list[dict]]:
        try:
            if self.path.stat().st_size > 65536:
                return {}, []
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, RecursionError):
            return {}, []
        if not isinstance(payload, dict) or not isinstance(payload.get("current"), dict):
            return {}, []
        rows = payload.get("entries")
        if not isinstance(rows, list):
            return {}, []
        return _snapshot(payload["current"]), [row for raw in rows[:HISTORY_LIMIT] if (row := _entry(raw))]

    def entries(self) -> list[dict]:
        try:
            return self._read()[1]
        except OSError:
            return []

    def observe(self, settings: dict, source: str = "external", *, before: dict | None = None) -> None:
        """Call after a successful commit. Reconcile missed writes on the next startup."""
        if source not in SOURCES or source == "baseline":
            source = "local"
        try:
            with metadata_lock(self.path):
                current, rows = self._read()
                additions = []
                now = datetime.now(timezone.utc).isoformat()
                # A previous process or an older build may have changed the
                # file since our last snapshot. Never credit this to today's edit.
                snapshots = []
                if before is not None:
                    snapshots.append((_snapshot(before), "external"))
                snapshots.append((_snapshot(settings), source))
                for snapshot, origin in snapshots:
                    for field, value in snapshot.items():
                        old = current.get(field)
                        if old != value:
                            additions.append(dict(at=now, field=field, before=old, after=value,
                                                  source="baseline" if old is None else origin))
                            current[field] = value
                if additions:
                    self._write(current, [*reversed(additions), *rows][:HISTORY_LIMIT])
        except OSError:
            # A local metadata write cannot undo an already committed setting.
            logging.getLogger(__name__).warning("资源设置历史暂时无法写入，将在下次启动时核对")

    def _write(self, current: dict, rows: list[dict]) -> None:
        temp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".resource-history-", delete=False) as stream:
                temp = Path(stream.name)
                json.dump({"current": current, "entries": rows}, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
            temp = None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
