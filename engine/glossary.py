# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Personal correction glossary with bounded self-learning for ASR & Agent passes.

Only clean term/phrase pairs (2-16 chars for auto-learning, 2-24 chars for manual
entries) are stored. Entries stay small, inspectable, and completely local inside
settings.json.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Mapping, Sequence

MAX_GLOSSARY_ENTRIES = 200
_GLOSSARY_SOURCES = frozenset({"auto", "manual"})
_SENTENCE_PUNCT_RE = re.compile(r"[。！？!?；;，,：:\r\n]")
_DIGITS_ONLY_RE = re.compile(r"^[\d\s.%+-]+$")


def _clean_term(value: object) -> str:
    return " ".join(str(value or "").replace("\x00", "").split()).strip()


def _valid_term(term: str, *, max_len: int) -> bool:
    if not (2 <= len(term) <= max_len):
        return False
    if "\n" in term or "\r" in term:
        return False
    if _DIGITS_ONLY_RE.match(term):
        return False
    return True


def normalize_glossary(entries: object, *, max_entries: int = MAX_GLOSSARY_ENTRIES) -> list[dict[str, object]]:
    """Validate, deduplicate, and bound a raw glossary list from settings or RPC."""
    if not isinstance(entries, (list, tuple)):
        return []
    cap = max(1, min(int(max_entries), MAX_GLOSSARY_ENTRIES))
    by_key: dict[str, dict[str, object]] = {}
    for raw in entries:
        if not isinstance(raw, Mapping):
            continue
        wrong = _clean_term(raw.get("wrong"))
        right = _clean_term(raw.get("right"))
        if not _valid_term(wrong, max_len=24) or not _valid_term(right, max_len=24):
            continue
        if wrong.casefold() == right.casefold():
            continue
        raw_count = raw.get("count", 1)
        try:
            count = max(1, int(raw_count))
        except (TypeError, ValueError):
            count = 1
        source = str(raw.get("source") or "manual").strip().lower()
        if source not in _GLOSSARY_SOURCES:
            source = "manual"
        updated_at = str(raw.get("updated_at") or "").strip()[:32]
        key = wrong.casefold()
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = {
                "wrong": wrong,
                "right": right,
                "count": count,
                "source": source,
                "updated_at": updated_at,
            }
        else:
            # Manual entries win over auto entries; otherwise keep higher count.
            existing_manual = existing["source"] == "manual"
            new_manual = source == "manual"
            if (new_manual and not existing_manual) or (
                new_manual == existing_manual and count > int(existing["count"])
            ):
                existing["wrong"] = wrong
                existing["right"] = right
                existing["source"] = source
                existing["updated_at"] = updated_at or str(existing["updated_at"])
            existing["count"] = max(int(existing["count"]), count)

    ordered = sorted(
        by_key.values(),
        key=lambda item: (
            0 if item["source"] == "manual" else 1,
            -int(item["count"]),
            str(item["updated_at"]),
            str(item["wrong"]).casefold(),
        ),
    )
    return ordered[:cap]


def record_glossary_corrections(
    entries: object,
    pairs: Sequence[tuple[str, str]],
    *,
    source: str = "auto",
    max_entries: int = MAX_GLOSSARY_ENTRIES,
) -> tuple[list[dict[str, object]], int]:
    """Merge clean ``(wrong, right)`` correction pairs into the glossary.

    Auto-learning enforces stricter length/punctuation bounds so sentence-level
    rewrites or deletions never pollute the personal term dictionary.
    """
    src = source if source in _GLOSSARY_SOURCES else "auto"
    max_len = 24 if src == "manual" else 16
    current = normalize_glossary(entries, max_entries=max_entries)
    by_key: dict[str, dict[str, object]] = {
        str(item["wrong"]).casefold(): dict(item) for item in current
    }
    now = datetime.now().isoformat(timespec="seconds")
    changed = 0

    for raw_wrong, raw_right in pairs:
        wrong = _clean_term(raw_wrong)
        right = _clean_term(raw_right)
        if not _valid_term(wrong, max_len=max_len) or not _valid_term(right, max_len=max_len):
            continue
        if wrong.casefold() == right.casefold():
            continue
        if src == "auto" and (_SENTENCE_PUNCT_RE.search(wrong) or _SENTENCE_PUNCT_RE.search(right)):
            continue
        key = wrong.casefold()
        existing = by_key.get(key)
        if existing is not None:
            if existing["source"] == "manual" and src == "auto":
                if str(existing["right"]).casefold() == right.casefold():
                    existing["count"] = int(existing["count"]) + 1
                    existing["updated_at"] = now
                    changed += 1
                continue
            existing["wrong"] = wrong
            existing["right"] = right
            existing["count"] = int(existing["count"]) + 1
            existing["source"] = "manual" if (src == "manual" or existing["source"] == "manual") else "auto"
            existing["updated_at"] = now
            changed += 1
        else:
            by_key[key] = {
                "wrong": wrong,
                "right": right,
                "count": 1,
                "source": src,
                "updated_at": now,
            }
            changed += 1

    merged = sorted(
        by_key.values(),
        key=lambda item: (
            0 if item["source"] == "manual" else 1,
            -int(item["count"]),
            str(item["updated_at"]),
            str(item["wrong"]).casefold(),
        ),
    )
    cap = max(1, min(int(max_entries), MAX_GLOSSARY_ENTRIES))
    return merged[:cap], changed


def delete_glossary_entry(entries: object, wrong: str) -> tuple[list[dict[str, object]], bool]:
    """Remove a single entry matching ``wrong`` (case-insensitive)."""
    needle = _clean_term(wrong).casefold()
    current = normalize_glossary(entries)
    if not needle:
        return current, False
    kept = [item for item in current if str(item["wrong"]).casefold() != needle]
    return kept, len(kept) != len(current)


def glossary_hotwords(entries: object, *, limit: int = 24, max_chars: int = 160) -> str:
    """Return space-separated target terms for Whisper ``hotwords`` decoding."""
    normalized = normalize_glossary(entries)
    if not normalized:
        return ""
    tokens: list[str] = []
    seen: set[str] = set()
    cap_chars = max(16, int(max_chars))
    cap_items = max(1, int(limit))
    for item in normalized:
        right = str(item["right"]).strip()
        key = right.casefold()
        if not right or key in seen:
            continue
        candidate = " ".join((*tokens, right))
        if len(candidate) > cap_chars or len(tokens) >= cap_items:
            break
        seen.add(key)
        tokens.append(right)
    return " ".join(tokens)


def glossary_prompt_block(entries: object, *, limit: int = 40) -> str:
    """Render a concise Agent prompt block for personal recurring misrecognitions."""
    normalized = normalize_glossary(entries)
    if not normalized:
        return ""
    pairs = [
        f"{item['wrong']}→{item['right']}"
        for item in normalized[: max(1, int(limit))]
    ]
    if not pairs:
        return ""
    return (
        "\n\n常见易错词参考（仅在原文出现对应误听时参考，不得凭空插入）："
        + "、".join(pairs)
    )
