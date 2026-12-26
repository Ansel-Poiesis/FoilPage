# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Regression tests for concurrent revisions, symbol search, storage resilience, and worker shutdown."""
from __future__ import annotations

import json
import threading
import zipfile
from pathlib import Path
from unittest import mock

from app import agent_service, corpus_export, run_engine, worker
from app.bridge import Bridge
from app.controller import AppController
from engine import postprocess_store, queue_store, subtitles
from engine.agent_protocol import DocumentRevisionConflict
from engine.contracts import EngineError
from engine.settings import SettingsStore


def _seed_job(
    controller: AppController,
    job_id: str,
    *,
    title: str = "测试文稿",
    final_text: str = "# 测试文稿\n\n整理正文。",
    raw_text: str = "原始转写。",
    distill_text: str | None = None,
    segments: list[dict] | None = None,
) -> dict:
    out_dir = Path(controller.settings["output_dir"])
    job_dir = out_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    src = Path(controller.settings["download_dir"]) / f"{job_id}.mp4"
    src.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        src.write_bytes(b"media-" + job_id.encode("ascii"))
    raw_path = job_dir / "article_raw.md"
    final_path = job_dir / "article.md"
    raw_path.write_text(raw_text, encoding="utf-8")
    final_path.write_text(final_text, encoding="utf-8")
    now = "2026-12-26T10:00:00"
    controller.queue.enqueue({
        "id": job_id,
        "source_path": str(src),
        "output_dir": str(out_dir),
        "status": "queued",
        "whisper_model": "tiny",
        "device": "cpu",
        "language": "zh",
        "content_mode": "raw",
        "source_title": title,
        "created_at": now,
        "updated_at": now,
    })
    claimed = controller.queue.claim_next("reg-worker")
    assert claimed is not None
    manifest: dict = {
        "job_id": job_id,
        "source_path": str(src),
        "source_sha256": "0" * 64,
        "backend": "local",
        "model": "tiny",
        "language": "zh",
        "duration_sec": 20.0,
        "raw_path": str(raw_path),
        "final_path": str(final_path),
        "content_mode": "article",
        "prompt_version": "v1",
        "created_at": now,
        "source_title": title,
    }
    if segments is not None:
        seg_path = job_dir / "article_segments.json"
        seg_path.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
        manifest["segments_path"] = str(seg_path)
    if distill_text is not None:
        run_id = "1" * 24
        d_path = job_dir / f"article_精简.{run_id}.md"
        d_path.write_text(distill_text, encoding="utf-8")
        manifest.update({
            "distill_status": "done",
            "distill_mode": "essence",
            "distill_path": str(d_path),
            "distill_run_id": run_id,
            "distill_actual_chars": len(distill_text),
            "distill_versions": [{
                "run_id": run_id,
                "mode": "essence",
                "target_chars": 0,
                "actual_chars": len(distill_text),
                "profile": "knowledge",
                "instruction": "",
                "path": str(d_path),
                "source_tab": "raw",
                "created_at": now,
            }],
        })
    controller.queue.save_manifest(manifest, worker_id="reg-worker", epoch=claimed["epoch"])
    return {"job_id": job_id, "task_id": f"job:{job_id}", "job_dir": job_dir, "final_path": final_path}


def test_batch_agent_publishes_when_glossary_pairs_learned(tmp_path) -> None:
    store = SettingsStore(base_dir=tmp_path / "lib")
    controller = AppController(store)
    try:
        info = _seed_job(controller, "100000000001")
        out_file = info["job_dir"] / "article_文章.foilpage-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.md"

        def fake_apply(manifest, settings, **kwargs):
            out_file.write_text("# 新稿\n\n正文", encoding="utf-8")
            if isinstance(kwargs.get("learned_out"), list):
                kwargs["learned_out"].append(("误词", "正词"))
            return {**manifest, "final_path": str(out_file), "content_mode": "article", "body_status": "done"}

        with mock.patch("app.agent_service.apply_agent_translation", side_effect=fake_apply):
            res = agent_service.batch_apply_agent_translation(
                [info["job_id"]], controller.queue,
                {"agent_billing_mode": "byok", "update_title_after_transcribe": False},
                settings_store=store,
            )
        manifest = controller.queue.get_manifest(info["job_id"])
        assert res["done"] == 1 and res["failed"] == 0
        assert manifest is not None and manifest["final_path"] == str(out_file)
        assert out_file.is_file()
    finally:
        controller.close()


def test_batch_agent_preserves_concurrent_manifest_and_rejects_edited_final(tmp_path) -> None:
    store = SettingsStore(base_dir=tmp_path / "lib")
    controller = AppController(store)
    try:
        j1 = _seed_job(controller, "100000000002")
        j2 = _seed_job(controller, "100000000003", final_text="# 旧正文")
        out1 = j1["job_dir"] / "reorg1.md"
        out2_holder: list[Path] = []
        distill_file = j1["job_dir"] / "article_精简.222222222222222222222222.md"

        def fake_apply(manifest, settings, **kwargs):
            if manifest["job_id"] == j1["job_id"]:
                distill_file.write_text("# 精简稿", encoding="utf-8")
                latest = controller.queue.get_manifest(j1["job_id"])
                assert latest is not None
                latest.update(distill_status="done", distill_path=str(distill_file), open_count=5)
                controller.queue.replace_manifest(latest)
                out1.write_text("# 重整1", encoding="utf-8")
                return {**manifest, "final_path": str(out1), "content_mode": "article", "body_status": "done"}
            cur = controller.read_document_text(j2["job_id"], "final")
            controller.update_document_text(j2["job_id"], "final", "# 用户精修稿", expected_revision=cur["revision"])
            run_id = kwargs.get("output_run_id", "")
            out2 = j2["job_dir"] / f"reorg2.foilpage-{run_id}.md"
            out2.write_text("# 覆盖稿", encoding="utf-8")
            out2_holder.append(out2)
            return {**manifest, "final_path": str(out2), "content_mode": "article", "body_status": "done"}

        with mock.patch("app.agent_service.apply_agent_translation", side_effect=fake_apply):
            res = agent_service.batch_apply_agent_translation(
                [j1["job_id"], j2["job_id"]], controller.queue,
                {"agent_billing_mode": "byok", "update_title_after_transcribe": False},
            )
        m1 = controller.queue.get_manifest(j1["job_id"])
        assert res["done"] == 1 and res["failed"] == 1
        assert m1 is not None and m1.get("distill_status") == "done" and m1.get("open_count") == 5
        assert controller.read_document_text(j2["job_id"], "final")["text"] == "# 用户精修稿"
        assert out2_holder and not out2_holder[0].exists()
    finally:
        controller.close()


def test_cross_controller_document_save_serializes_optimistic_revision(tmp_path) -> None:
    base = tmp_path / "lib"
    c1 = AppController(SettingsStore(base_dir=base))
    c2 = AppController(SettingsStore(base_dir=base))
    try:
        info = _seed_job(c1, "100000000004", final_text="初始正文")
        r1 = c1.read_document_text(info["job_id"], "final")["revision"]
        barrier = threading.Barrier(2, timeout=2.0)
        outcomes: list[str] = []
        lock = threading.Lock()

        def wrap_read(ctrl):
            orig = ctrl.read_document_text
            hit = {"done": False}

            def hooked(*a, **kw):
                res = orig(*a, **kw)
                if not hit["done"]:
                    hit["done"] = True
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                return res

            ctrl.read_document_text = hooked

        wrap_read(c1)
        wrap_read(c2)

        def write_one(ctrl, text):
            try:
                ctrl.update_document_text(info["job_id"], "final", text, expected_revision=r1)
                with lock:
                    outcomes.append("ok")
            except DocumentRevisionConflict:
                with lock:
                    outcomes.append("conflict")

        t1 = threading.Thread(target=write_one, args=(c1, "版本A"))
        t2 = threading.Thread(target=write_one, args=(c2, "版本B"))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert sorted(outcomes) == ["conflict", "ok"]
    finally:
        c1.close()
        c2.close()


def test_distill_edit_updates_top_level_actual_chars(tmp_path) -> None:
    controller = AppController(SettingsStore(base_dir=tmp_path / "lib"))
    try:
        info = _seed_job(controller, "100000000005", distill_text="# 精简\n\n短稿")
        rev = controller.read_document_text(info["job_id"], "distill")["revision"]
        new_body = "# 精简\n\n" + ("中文字数核对" * 15)
        controller.update_document_text(info["job_id"], "distill", new_body, expected_revision=rev)
        manifest = controller.queue.get_manifest(info["job_id"])
        assert manifest is not None
        assert manifest["distill_actual_chars"] == len("中文字数核对" * 15)
        assert manifest["distill_versions"][0]["actual_chars"] == manifest["distill_actual_chars"]
    finally:
        controller.close()


def test_search_matches_regex_metachars_and_markdown_symbols_across_versions(tmp_path) -> None:
    store = SettingsStore(base_dir=tmp_path / "lib")
    controller = AppController(store)
    bridge = Bridge(controller, None, store, lambda: None, lambda: None)
    try:
        info = _seed_job(
            controller,
            "100000000006",
            final_text="使用正则 a.*b 与 __init__ 以及 <img src=x onerror=alert(1)>。",
            raw_text="原始口述 `npm test` 与 2*3=6 还有 ~~旧方案~~。",
            distill_text="精简稿命中 a.*b。",
        )
        for query, expected in (
            ("a.*b", {"final", "distill"}),
            ("__init__", {"final"}),
            ("`npm test`", {"raw"}),
            ("2*3=6", {"raw"}),
            ("~~旧方案~~", {"raw"}),
            ("<img src=x onerror=alert(1)>", {"final"}),
        ):
            res = bridge.search_documents(query)
            assert res["ok"] and res["total"] == 1
            tabs = {m["tab"] for m in res["items"][0]["matches"]}
            assert expected.issubset(tabs), f"{query}: {tabs}"
            assert res["items"][0]["task_id"] == info["task_id"]
    finally:
        controller.close()


def test_corrupt_json_rows_are_isolated_in_stores(tmp_path) -> None:
    base = tmp_path / "lib"
    store = SettingsStore(base_dir=base)
    controller = AppController(store)
    pp = postprocess_store.PostprocessStore(str(base / "pp.db"))
    try:
        j1 = _seed_job(controller, "100000000007")
        with controller.queue._conn:
            controller.queue._conn.execute(
                "UPDATE jobs SET error='{bad', tags='[bad' WHERE id=?", (j1["job_id"],)
            )
        dl = controller.downloads.create("https://www.bilibili.com/video/BV1test000001", "标题", "bilibili", {})
        with controller.downloads._conn:
            controller.downloads._conn.execute(
                "UPDATE download_jobs SET options='{bad', error='{bad' WHERE id=?", (dl["id"],)
            )
        with pp._conn:
            pp._conn.execute(
                "INSERT INTO postprocess_runs(run_id,kind,subject,status,state_json,updated_at) VALUES(?,?,?,?,?,?)",
                ("abcdef0123456789abcdef01", "distill", j1["job_id"], "running", "{bad", "2026-12-26T00:00:00Z"),
            )
        assert len(controller.queue.list_jobs()) == 1
        assert len(controller.downloads.list(limit=None)) == 1
        assert pp.unfinished("distill") == []
        assert pp.latest("distill", j1["job_id"]) is None
        pp.interrupt_running()
    finally:
        pp.close()
        controller.close()


def test_subtitles_bom_nan_inf_and_path_traversal_guards(tmp_path) -> None:
    seg = tmp_path / "bom_segments.json"
    seg.write_bytes(
        "\ufeff".encode("utf-8")
        + b'[{"start":"bad","end":1,"text":"skip"},{"start":1e309,"end":2,"text":"skip2"},'
        + b'{"start":NaN,"end":2,"text":"skip3"},{"start":0.5,"end":2.0,"text":"valid"}]'
    )
    rows = subtitles.load_segments_file(seg)
    assert len(rows) == 1 and rows[0]["text"] == "valid"
    srt, _ = subtitles.build_subtitles(rows, "srt")
    assert "valid" in srt

    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    corpus_export.export_document_to_corpus(
        corpus_dir, title="重名", markdown="a", metadata={"job_id": "aaaa1111bbbb", "created_at": "2026-12-26T10:00:00"}
    )
    p2 = corpus_export.export_document_to_corpus(
        corpus_dir, title="重名", markdown="b", metadata={"job_id": "/../..", "created_at": "2026-12-26T10:00:00"}
    )
    assert p2.resolve().is_relative_to(corpus_dir.resolve())

    for nasty in ("CON", "LPT9.txt", "A" * 200 + "\x07\x1b<>:\""):
        art = agent_service._article_filename(tmp_path / "x_raw.md", nasty)
        stem = run_engine._safe_output_stem(nasty)
        assert not Path(art).is_reserved() and not any(ord(c) < 32 for c in art)
        assert not (stem and Path(stem).is_reserved()) and not any(ord(c) < 32 for c in stem)

    store = SettingsStore(base_dir=tmp_path / "lib")
    controller = AppController(store)
    bridge = Bridge(controller, None, store, lambda: None, lambda: None)
    try:
        info = _seed_job(controller, "100000000008", title="CON", segments=[{"start": 0.0, "end": 1.0, "text": "ok"}])
        zpath = tmp_path / "out.zip"
        assert bridge.export_documents_zip([info["task_id"]], str(zpath))["ok"]
        with zipfile.ZipFile(zpath) as zf:
            assert all(not Path(name).is_reserved() for name in zf.namelist())
        assert not bridge.export_documents_zip([info["task_id"]], r"\\evil\share\x.zip")["ok"]
        assert not bridge.export_subtitles(info["task_id"], "srt", "")["ok"]
        assert not bridge.export_subtitles(info["task_id"], "srt", r"\\evil\share\a.srt")["ok"]
    finally:
        controller.close()


def test_worker_shutdown_during_agent_stage_requeues_job(tmp_path) -> None:
    db_path = tmp_path / "library.db"
    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    src = tmp_path / "sample.mp4"
    src.write_bytes(b"video")
    qs = queue_store.QueueStore(str(db_path))
    try:
        job_id = "100000000009"
        now = "2026-12-26T10:00:00"
        qs.enqueue({
            "id": job_id, "source_path": str(src), "output_dir": str(out_dir),
            "status": "queued", "whisper_model": "tiny", "device": "cpu",
            "language": "zh", "content_mode": "raw", "created_at": now, "updated_at": now,
        })
        w = worker.Worker(
            qs, worker_id="w-stop",
            agent_settings={"agent_enabled": True, "title_optimization_enabled": False, "agent_billing_mode": "byok"},
        )
        raw_file = out_dir / job_id / "sample_raw.md"
        final_file = out_dir / job_id / "sample.md"

        def fake_run(*args, **kwargs):
            raw_file.parent.mkdir(parents=True, exist_ok=True)
            raw_file.write_text("原始稿", encoding="utf-8")
            final_file.write_text("原始稿", encoding="utf-8")
            return {
                "job_id": job_id, "source_path": str(src), "source_sha256": "0" * 64,
                "backend": "local", "model": "tiny", "language": "zh", "duration_sec": 10.0,
                "raw_path": str(raw_file), "final_path": str(final_file),
                "content_mode": "raw", "prompt_version": "v1", "created_at": now,
            }

        def fake_agent(manifest, settings, **kwargs):
            w._stop = True
            if kwargs.get("cancel_check") and kwargs["cancel_check"]():
                raise EngineError("cancelled", "作业已取消")
            return manifest

        with (
            mock.patch("run_engine.run", side_effect=fake_run),
            mock.patch("app.agent_service.apply_agent_translation", side_effect=fake_agent),
        ):
            assert w.step() is True
        after = qs.get_job(job_id)
        assert after is not None and after["status"] == "queued" and after["attempts"] == 0
    finally:
        qs.close()
