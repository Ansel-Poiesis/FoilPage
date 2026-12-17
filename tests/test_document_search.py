# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Synthetic documents only. Exercise both views of the same in-memory index."""
import json
from pathlib import Path

import pytest

from app.agent_control import AgentControl, AgentControlError
from app.bridge import Bridge
from app.controller import AppController
from app.maintenance import export_backup, import_backup
from engine.settings import SettingsStore
from test_agent_control import completed


@pytest.fixture
def library(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "library")
    controller = AppController(store)
    try:
        yield controller, Bridge(controller, None, store, lambda: None, lambda: None), AgentControl(controller, None)
    finally:
        controller.close()


def _slice(source, start, end):
    return source.encode("utf-16-le")[start * 2:end * 2].decode("utf-16-le")


def test_fulltext_uses_the_readers_utf16_offsets_and_no_internal_paths(library, tmp_path):
    controller, bridge, agent = library
    body = "😀开头\r\n" + "长文" * 500 + "尾部**关键词**与 Straße，FoILPage 及另一处尾部关键词"
    task, _, raw = completed(controller, text=body)
    raw.write_text("原始记录 🪶 羽", encoding="utf-8")
    hits = bridge.search_documents("尾部关键词")
    assert hits["ok"] and hits["total"] == 1 and not hits["has_more"]
    item = hits["items"][0]
    assert item["task_id"] == task and not item["metadata_match"] and not item["has_more_matches"]
    first, second = item["matches"]
    assert first["tab"] == "final" and first["version_id"] == ""
    assert _slice(body, first["start"], first["end"]) == "尾部**关键词"
    assert _slice(first["snippet"], first["match_start"], first["match_end"]) == "尾部关键词"
    assert _slice(body, second["start"], second["end"]) == "尾部关键词"
    assert bridge.search_documents("羽")["items"][0]["matches"][0]["tab"] == "raw"
    assert bridge.get_documents("foilpage")[0]["task_id"] == task
    folded = bridge.search_documents("STRASSE")["items"][0]["matches"][0]
    assert _slice(body, folded["start"], folded["end"]) == "Straße"
    public = agent.call("documents.list", {"query": "尾部关键词"})["items"][0]
    assert {k: public[k] for k in item} == item
    assert tmp_path.name not in json.dumps([item, public], ensure_ascii=False)
    assert "path" not in json.dumps([item, public])


def test_distill_history_is_diversified_and_read_only(library):
    controller, bridge, agent = library
    task, final, _ = completed(controller, text="命中" * 8)
    versions = []
    for idx in range(2):
        path = final.with_name(f"short{idx}.md")
        path.write_text(f"命中历史第{idx}篇", encoding="utf-8")
        versions.append({"path": str(path), "run_id": f"{idx:024x}", "mode": "essence"})
    manifest = controller.queue.get_manifest(task[4:])
    manifest.update(distill_status="done", distill_path=versions[0]["path"], distill_versions=versions)
    controller.queue.replace_manifest(manifest)
    item = bridge.search_documents("命中")["items"][0]
    assert len(item["matches"]) == 6 and item["has_more_matches"]
    assert [m["tab"] for m in item["matches"][:4]] == ["final", "raw", "distill", "distill"]
    result = agent.call("documents.list", {"query": "历史第1篇"})["items"][0]["matches"][0]
    assert result["version_id"] == versions[1]["run_id"] and result["version_label"]
    params = {"task_id": task, "tab": "distill", "version_id": result["version_id"]}
    document = agent.call("documents.read", params)
    assert document["text"] == "命中历史第1篇" and document["readonly"] and "path" not in document
    assert bridge.get_reader(task, "distill", version_id=result["version_id"])["revision"] == document["revision"]
    with pytest.raises(AgentControlError):
        agent.call("documents.update", {"task_id": task, "tab": "distill", "text": "覆盖", "expected_revision": document["revision"]})
    with pytest.raises(AgentControlError):
        agent.call("documents.read", dict(params, version_id="../../notes"))
    Path(versions[1]["path"]).unlink()
    assert bridge.search_documents("历史第1篇")["total"] == 0
    assert bridge.search_documents("历史第0篇")["total"] == 1


def test_edit_remove_and_restore_cannot_reuse_stale_search_results(library, tmp_path):
    controller, bridge, agent = library
    task, _, raw = completed(controller, text="备份前的字句")
    archive = tmp_path / "backup.zip"
    assert export_backup(controller, controller.settings_store, str(archive))["ok"]
    assert bridge.search_documents("备份前")["total"] == 1
    revision = agent.call("documents.read", {"task_id": task})["revision"]
    agent.call("documents.update", {"task_id": task, "tab": "final", "text": "修改后新正文", "expected_revision": revision})
    assert bridge.search_documents("修改后")["total"] == 1
    assert [m["tab"] for m in bridge.search_documents("备份前")["items"][0]["matches"]] == ["raw"]
    raw.write_text("外部修改", encoding="utf-8")
    assert agent.call("documents.list", {"query": "外部修改"})["total"] == 1
    assert bridge.search_documents("备份前")["total"] == 0
    assert controller.delete_texts([task[4:]]) == [task[4:]]
    assert bridge.search_documents("修改后")["total"] == 0
    assert import_backup(controller, controller.settings_store, str(archive))["ok"]
    assert bridge.search_documents("备份前")["total"] == 1
    assert agent.call("documents.list", {"query": "修改后"})["total"] == 0


def test_unregistered_external_files_and_paths_are_not_searchable(library, tmp_path):
    controller, bridge, agent = library
    task, _, _ = completed(controller)
    forbidden = tmp_path / "not-a-document.txt"
    forbidden.write_text("越界正文", encoding="utf-8")
    manifest = controller.queue.get_manifest(task[4:])
    manifest.update(raw_path=str(forbidden), distill_status="done", distill_path=str(forbidden))
    controller.queue.replace_manifest(manifest)
    assert not bridge.search_documents("越界正文")["items"]
    assert not agent.call("documents.list", {"query": "越界正文"})["items"]


def test_empty_listing_stays_lazy_and_pages_reuse_one_snapshot(library, monkeypatch):
    controller, bridge, agent = library
    for i in range(4):
        completed(controller, f"{i:012x}", text="分页检索")
    assert len(bridge.get_documents()) == 4
    assert agent.call("documents.list", {})["total"] == 4
    assert not hasattr(controller, "_document_index")
    first = bridge.search_documents("分页", 0, 2)
    assert first["total"] == 4 and first["has_more"]
    with monkeypatch.context() as patch:
        patch.setattr(controller, "task_rows", lambda **kwargs: pytest.fail("pagination rescanned library"))
        second = bridge.search_documents("分页", 2, 2)
    assert not second["has_more"]
    assert len({item["task_id"] for item in first["items"] + second["items"]}) == 4
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *a, **kw: pytest.fail("unchanged document was reread"))
        assert bridge.search_documents("检索")["total"] == 4
    meta = bridge.search_documents("文稿标题")["items"][0]
    assert meta["metadata_match"] and not meta["matches"]
    assert bridge.search_documents("   ")["total"] == 0
    for args in [(None,), ("字" * 1001,), ("字", -1), ("字", 0, 201), ("字", True)]:
        assert bridge.search_documents(*args)["ok"] is False


def test_editing_between_pages_invalidates_continuation_even_without_sql_updates(library):
    controller, bridge, agent = library
    for i in range(2):
        task, final, _ = completed(controller, f"{i:012x}", text="原始")
        final.write_text("唯一关键词", encoding="utf-8")
    params = {"query": "唯一关键词", "limit": 1}
    first = agent.call("documents.list", params)
    removed = first["items"][0]["task_id"]
    read = agent.call("documents.read", {"task_id": removed})
    agent.call("documents.update", {"task_id": removed, "tab": "final", "text": "等长新文字", "expected_revision": read["revision"]})
    with pytest.raises(AgentControlError) as stale:
        agent.call("documents.list", {**params, "cursor": first["next_cursor"]})
    assert stale.value.code == "cursor_stale"
    assert bridge.search_documents("唯一关键词")["total"] == 1


def test_retained_asr_segments_replace_a_cleaned_raw_asset_without_recreating_it(library):
    controller, bridge, agent = library
    task, final, raw = completed(controller, text="整理内容")
    segments = final.with_name("article_segments.json")
    segments.write_text(json.dumps([
        {"start": 0, "end": 0.4, "text": " 开场😀 "},
        {"start": 0.4, "end": 1.0, "text": "逐字原话"},
    ]), encoding="utf-8")
    manifest = controller.queue.get_manifest(task[4:])
    manifest.update(segments_path=str(segments))
    controller.queue.replace_manifest(manifest)
    assert bridge.search_documents("逐字原话")["total"] == 0
    raw.unlink()
    hit = bridge.search_documents("逐字原话")["items"][0]["matches"][0]
    assert hit["tab"] == "timeline" and hit["version_id"] == ""
    assert agent.call("documents.list", {"query": "逐字原话"})["items"][0]["matches"][0] == hit
    result = agent.call("documents.read", {"task_id": task, "tab": "timeline"})
    assert result["readonly"] and result["revision"] is None and "path" not in result
    assert result["text"] == "开场😀\n逐字原话"
    assert bridge.get_transcript_timeline(task)["text"] == result["text"]
    assert _slice(result["text"], hit["start"], hit["end"]) == "逐字原话"
    with pytest.raises(AgentControlError):
        agent.call("documents.update", {"task_id": task, "tab": "timeline", "text": "覆盖", "expected_revision": "a" * 64})
    assert not raw.exists()
    segments.write_text("bad json", encoding="utf-8")
    assert bridge.search_documents("逐字原话")["total"] == 0
    with pytest.raises(AgentControlError) as unavailable:
        agent.call("documents.read", {"task_id": task, "tab": "timeline"})
    assert unavailable.value.code == "document_unavailable"
