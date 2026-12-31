# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Local document search shared by the reader and Agent.

The index belongs to one controller and stays in memory. No document bodies,
paths or derived excerpts are saved to a second database or included in backups.
"""
from __future__ import annotations

import re
import stat
import sys
import threading
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice, zip_longest
from pathlib import Path

from app.controller import AppController
from app.distill_service import MAX_DISTILL_VERSIONS
from engine.agent_protocol import document_metadata

MAX_MATCHES = 6
MAX_QUERY = 1000
MAX_FILE_BYTES = 20_000_000  # Same limit as the reader's full text mode.
INDEX_BYTES = 64 * 1024 * 1024
_DECORATION = re.compile(r"\*+|`+|~~|__")
_VERSION = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _signature(folded: str) -> int:
    """Compact character index, including one-character Chinese queries.

    A bucket collision can only admit extra candidates. Exact substring matches
    below always verify the result without interpreting a query as a pattern.
    """
    bits = bytearray(512)
    for pos in range(0, len(folded), 16384):
        for char in set(folded[pos:pos + 16384]):
            bucket = ord(char) & 4095
            bits[bucket // 8] |= 1 << (bucket % 8)
    return int.from_bytes(bits, "little")


def _utf16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _file_stamp(path):
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino)
    except (OSError, ValueError):
        pass
    return None


def _positions(text: str, folded: str, needle: str):
    # Only scan individual characters if Unicode case folding changes length.
    start = folded.find(needle)
    pos = offset = 0
    while start >= 0:
        end = start + len(needle)
        if len(text) == len(folded):
            yield start, end
        else:
            while offset + len(text[pos].casefold()) <= start:
                offset += len(text[pos].casefold())
                pos += 1
            left = pos
            while offset < end:
                offset += len(text[pos].casefold())
                pos += 1
            yield left, pos
        start = folded.find(needle, max(end, offset))


@dataclass(slots=True)
class _Text:
    stamp: tuple
    folded: str
    signature: int
    cost: int
    has_decoration: bool
    source_data: str | bytes | None

    @classmethod
    def build(cls, stamp, source):
        display = _DECORATION.sub("", source)
        has_decoration = display != source
        folded = display.casefold()
        if not has_decoration and folded == source:
            folded = source
            source_data: str | bytes | None = None
        else:
            if folded == display:
                folded = display
            raw_utf8 = source.encode("utf-8", errors="surrogatepass")
            compressed = zlib.compress(raw_utf8, level=1)
            source_data = compressed if sys.getsizeof(compressed) < sys.getsizeof(source) else source
        if source_data is None:
            cost = sys.getsizeof(folded) + 1024
        else:
            cost = sum({id(item): sys.getsizeof(item) for item in (folded, source_data)}.values()) + 1024
        return cls(stamp, folded, _signature(folded), cost, has_decoration, source_data)

    def _materialize(self) -> tuple[str, str]:
        if self.source_data is None:
            return self.folded, self.folded
        if isinstance(self.source_data, bytes):
            source = zlib.decompress(self.source_data).decode("utf-8", errors="surrogatepass")
        else:
            source = self.source_data
        display = _DECORATION.sub("", source) if self.has_decoration else source
        return source, display

    def hits(self, needle, signature, *, raw_mode: bool = False):
        if raw_mode:
            if not self.has_decoration:
                return
            source, _ = self._materialize()
            source_folded = source.casefold()
            if source_folded.find(needle) < 0:
                return
            previous = units = 0
            for start, end in _positions(source, source_folded, needle):
                units += _utf16(source[previous:start])
                stop = units + _utf16(source[start:end])
                before = source[max(0, start - 36):start]
                matched = source[start:end]
                snippet = before + matched + source[end:end + 42]
                yield {"snippet": snippet, "start": units, "end": stop,
                       "match_start": _utf16(before), "match_end": _utf16(before + matched)}
                previous, units = end, stop
            return
        if self.signature & signature != signature:
            return
        if self.folded.find(needle) < 0:
            return
        source, display = self._materialize()
        # Retain exact source coordinates across hidden Markdown delimiters.
        marks = iter(_DECORATION.finditer(source)) if self.has_decoration else iter(())
        mark = next(marks, None)
        removed = previous = units = 0
        for start, end in _positions(display, self.folded, needle):
            while mark and mark.start() <= start + removed:
                removed += mark.end() - mark.start()
                mark = next(marks, None)
            left = start + removed
            while mark and mark.start() < end + removed:
                removed += mark.end() - mark.start()
                mark = next(marks, None)
            right = end + removed
            units += _utf16(source[previous:left])
            stop = units + _utf16(source[left:right])
            before = display[max(0, start - 36):start]
            matched = display[start:end]
            snippet = before + matched + display[end:end + 42]
            yield {"snippet": snippet, "start": units, "end": stop,
                   "match_start": _utf16(before), "match_end": _utf16(before + matched)}
            previous, units = right, stop


def _assets(row, manifest):
    for tab in ("final", "raw"):
        yield tab, "", "", row.get(tab + "_path")
    # The caller resolves this fallback only if cleanup removed the raw file.
    yield "timeline", "", "", None
    if manifest.get("distill_status") != "done":
        return
    versions = manifest.get("distill_versions")
    seen = set()
    for version in versions if isinstance(versions, list) else ():
        if not isinstance(version, dict):
            continue
        run = str(version.get("run_id") or "").strip()
        if run in seen or not _VERSION.fullmatch(run) or not version.get("path"):
            continue
        seen.add(run)
        created = str(version.get("created_at") or "")[:16].replace("T", " ")
        label = created if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", created) else f"版本 {len(seen)}"
        yield "distill", run, label, version["path"]
        if len(seen) >= MAX_DISTILL_VERSIONS:
            break
    if not seen:
        run = str(manifest.get("distill_run_id") or "legacy").strip()
        if _VERSION.fullmatch(run):
            yield "distill", run, "精简稿", manifest.get("distill_path")


class DocumentIndex:
    def __init__(self, *, max_bytes: int | None = None):
        self.lock = threading.Lock()
        self._gen_lock = threading.Lock()
        self._search_generation = 0
        self.files: OrderedDict[tuple, _Text] = OrderedDict()
        self.max_bytes = max_bytes
        self.cost = 0
        self.page_key = None
        self.stamps = {}
        self.results = []
        self.expires = 0
        self.cache_hits = 0
        self.cache_misses = 0
        self.cancelled_searches = 0

    def _bump_generation(self) -> int:
        with self._gen_lock:
            self._search_generation += 1
            return self._search_generation

    def stats(self) -> dict[str, int]:
        """Return lightweight in-memory cache and cancellation counters."""
        with self.lock:
            return {
                "cache_hits": self.cache_hits,
                "cache_misses": self.cache_misses,
                "cancelled_searches": self.cancelled_searches,
                "cached_files": len(self.files),
                "cached_bytes": self.cost,
                "generation": self._search_generation,
            }

    def clear(self) -> None:
        """Drop cached document entries and search snapshots to reclaim memory."""
        with self.lock:
            self.files.clear()
            self.cost = 0
            self.page_key = None
            self.stamps.clear()
            self.results = []
            self.expires = 0

    def _budget(self) -> int:
        return INDEX_BYTES if self.max_bytes is None else self.max_bytes

    def _read(self, row, path_value, root, live, *, timeline=None, stamps=None):
        if not path_value or not root:
            return None
        target_stamps = self.stamps if stamps is None else stamps
        try:
            path = Path(path_value).expanduser()
            if (timeline is None and path.suffix.lower() not in {".txt", ".md"}) or not path.is_absolute():
                return None
            stamp = target_stamps[path] = _file_stamp(path)
            if stamp is None:
                return None
            key = (row["task_id"], path, root, row.get("output_dir"),
                   None if timeline is None else str(timeline.get("duration_sec")))
            cached = self.files.get(key)
            if cached and cached.stamp == stamp:
                self.files.move_to_end(key)
                live.add(key)
                self.cache_hits += 1
                return cached
            self.cache_misses += 1
            if timeline is not None:
                from app.transcript_replay import load_transcript_timeline
                body, _ = load_transcript_timeline(path, timeline.get("duration_sec"))
            else:
                if not AppController.is_available_job_output(row, path, root):
                    return None
                with path.open("rb") as stream:
                    body = stream.read(min(stamp[0], MAX_FILE_BYTES)).decode("utf-8", errors="replace")
            text = _Text.build(stamp, body)
        except (OSError, ValueError, RuntimeError, TypeError):
            return None
        if cached:
            self.cost -= self.files.pop(key).cost
        budget = self._budget()
        if text.cost <= budget:
            while self.files and self.cost + text.cost > budget:
                _, evicted = self.files.popitem(last=False)
                self.cost -= evicted.cost
            self.cost = max(0, self.cost)
            self.files[key] = text
            live.add(key)
            self.cost += text.cost
        return text

    @staticmethod
    def _token(controller):
        return (id(controller.queue), str(controller.settings.get("output_dir") or ""), controller.settings.get("library_id"),
                controller.db_change_token())

    def search(self, controller, query, *, continuation=False):
        needle = query.strip().casefold()
        if not needle:
            return []
        signature = _signature(needle)
        raw_mode = bool(_DECORATION.search(needle))
        # Fast-path continuation check without ever acquiring controller.media_action_lock
        # inside self.lock (prevents AB-BA deadlock with controller lock -> doc_index.clear()).
        if continuation:
            pre_token = self._token(controller)
            if pre_token[-1] is not None:
                with self.lock:
                    if (
                        self.page_key == (pre_token, needle)
                        and time.monotonic() < self.expires
                        and all(_file_stamp(path) == saved for path, saved in self.stamps.items())
                    ):
                        self.cache_hits += 1
                        return self.results
        # Advance monotonic generation BEFORE waiting on controller/index locks
        # so an obsolete cold disk scan yields immediately to the newest query.
        generation = self._bump_generation()
        # pywebview runs RPCs on worker threads. Snapshot the database under
        # controller.media_action_lock BEFORE acquiring self.lock so self.lock
        # never nests controller.media_action_lock.
        with controller.media_action_lock:
            token = self._token(controller)
            rows = controller.task_rows(include_archived=True)
            manifests = controller.queue.list_manifests()
        with self.lock:
            if self._search_generation != generation:
                self.cancelled_searches += 1
                return []
            # File-only edits need not advance the SQLite generation. Recheck
            # file identities on pagination without re-reading a single body.
            if (
                continuation
                and token[-1] is not None
                and self.page_key == (token, needle)
                and time.monotonic() < self.expires
                and all(_file_stamp(path) == saved for path, saved in self.stamps.items())
            ):
                self.cache_hits += 1
                return self.results
            scan_stamps: dict[Path, tuple | None] = {}
            items, live = [], set()
            if self.files:
                cached_ids = {key[0] for key in self.files}
                rows = sorted(rows, key=lambda r: r.get("task_id") not in cached_ids)
            for row in rows:
                if self._search_generation != generation:
                    self.cancelled_searches += 1
                    return []
                if row.get("kind") != "transcription" or row.get("status") != "done":
                    continue
                identifier = row["task_id"]
                metadata = document_metadata(row)
                fields = [metadata["title"], row.get("display_title"), metadata["category"], *metadata["tags"]]
                meta_hit = any(needle in str(value or "").casefold() for value in fields)
                groups, available = [], set()
                manifest = manifests.get(identifier) or {}
                for tab, run, label, value in _assets(row, manifest):
                    if self._search_generation != generation:
                        self.cancelled_searches += 1
                        return []
                    if tab == "timeline":
                        if "raw" in available or "final" not in available:
                            continue
                        from app.transcript_replay import timeline_path
                        value = timeline_path(row, manifest, token[1])
                    text = self._read(
                        row, value, token[1], live,
                        timeline=manifest if tab == "timeline" else None,
                        stamps=scan_stamps,
                    )
                    if text is None:
                        continue
                    available.add(tab)
                    group = [dict(hit, tab=tab, version_id=run, version_label=label)
                             for hit in islice(text.hits(needle, signature, raw_mode=raw_mode), MAX_MATCHES + 1)]
                    if group:
                        groups.append(group)
                if not ({"final", "raw"} & available) or not (groups or meta_hit):
                    continue
                # Give each version one place before repeating a frequent hit.
                hits = [hit for layer in zip_longest(*groups) for hit in layer if hit]
                items.append({"task_id": "job:" + identifier, **metadata,
                              "has_final": "final" in available, "has_raw": "raw" in available,
                              "updated_at": str(row.get("updated_at") or ""), "archived": bool(row.get("archived")),
                              "metadata_match": meta_hit, "matches": hits[:MAX_MATCHES],
                              "has_more_matches": len(hits) > MAX_MATCHES})
            if self._search_generation != generation:
                self.cancelled_searches += 1
                return []
            for orphan in tuple(self.files.keys() - live):
                self.cost -= self.files.pop(orphan).cost
            self.cost = max(0, self.cost)
            items.sort(key=lambda item: (item["updated_at"], item["task_id"]), reverse=True)
            self.stamps = scan_stamps
            self.page_key, self.results = (token, needle), items
            self.expires = time.monotonic() + 10
            return items


def search_documents(controller, query, *, continuation=False):
    index = controller.__dict__.setdefault("_document_index", DocumentIndex())
    return index.search(controller, query, continuation=continuation)
