# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for personal auto-learning ASR/Agent correction glossary and Bridge RPCs."""
from __future__ import annotations

from app.bridge import Bridge
from app.controller import AppController
from engine.glossary import (
    MAX_GLOSSARY_ENTRIES,
    delete_glossary_entry,
    glossary_hotwords,
    glossary_prompt_block,
    normalize_glossary,
    record_glossary_corrections,
)
from engine.settings import SettingsStore


def test_normalize_and_record_glossary_respects_bounds_and_priority():
    entries, changed = record_glossary_corrections(
        [],
        [
            ("地普赛克", "DeepSeek"),
            ("太长的一整句话带句号。", "不应入库"),
            ("1234", "5678"),
            ("a", "b"),
            ("同词", "同词"),
            ("古点", "鼓点"),
        ],
        source="auto",
    )
    assert changed == 2
    assert {e["wrong"]: e["right"] for e in entries} == {"地普赛克": "DeepSeek", "古点": "鼓点"}

    # Manual entry wins over auto entry and cannot be overwritten by auto learning.
    entries, changed = record_glossary_corrections(
        entries,
        [("地普赛克", "DeepSeek-V3")],
        source="manual",
    )
    assert changed == 1
    by_wrong = {e["wrong"]: e for e in entries}
    assert by_wrong["地普赛克"]["source"] == "manual"
    assert by_wrong["地普赛克"]["right"] == "DeepSeek-V3"
    assert by_wrong["地普赛克"]["count"] == 2

    entries, _ = record_glossary_corrections(
        entries,
        [("地普赛克", "其他写法")],
        source="auto",
    )
    assert {e["wrong"]: e["right"] for e in entries}["地普赛克"] == "DeepSeek-V3"

    # Auto matching same manual target increments count without overwriting source.
    entries, changed = record_glossary_corrections(
        entries,
        [("地普赛克", "deepseek-v3")],
        source="auto",
    )
    assert changed == 1
    assert {e["wrong"]: e["count"] for e in entries}["地普赛克"] == 3


def test_glossary_cap_hotwords_prompt_and_delete():
    pairs = [(f"误词{idx:03d}", f"正词{idx:03d}") for idx in range(MAX_GLOSSARY_ENTRIES + 25)]
    merged, changed = record_glossary_corrections([], pairs, source="auto")
    assert changed == MAX_GLOSSARY_ENTRIES + 25
    assert len(merged) == MAX_GLOSSARY_ENTRIES
    assert len(normalize_glossary(merged)) == MAX_GLOSSARY_ENTRIES

    hw = glossary_hotwords(merged, limit=10, max_chars=80)
    assert hw and len(hw) <= 80
    block = glossary_prompt_block(merged, limit=5)
    assert "常见易错词参考" in block and "→" in block

    kept, removed = delete_glossary_entry(merged, merged[0]["wrong"])
    assert removed is True
    assert len(kept) == MAX_GLOSSARY_ENTRIES - 1


def test_bridge_glossary_rpc_roundtrip(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    bridge = Bridge(controller, None, store, lambda: None, lambda: None)
    try:
        initial = bridge.get_glossary()
        assert initial["ok"] is True
        assert initial["enabled"] is True
        assert initial["entries"] == []

        bad = bridge.save_glossary_entry("a", "b")
        assert bad["ok"] is False

        saved = bridge.save_glossary_entry("地普赛克", "DeepSeek")
        assert saved["ok"] is True
        assert len(saved["entries"]) == 1
        assert saved["entries"][0]["source"] == "manual"

        reloaded = bridge.get_glossary()
        assert len(reloaded["entries"]) == 1
        assert reloaded["entries"][0]["right"] == "DeepSeek"

        deleted = bridge.delete_glossary_entry("地普赛克")
        assert deleted["ok"] is True
        assert deleted["removed"] is True
        assert deleted["entries"] == []
    finally:
        bridge.close_postprocessing()
        controller.close()
