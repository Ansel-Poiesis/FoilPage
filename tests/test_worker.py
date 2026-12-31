# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""worker 执行链自测。

覆盖：
1. classify_error：终态失败 / 可重试分类（含 allowlist 钩子）。
2. 端到端成功：enqueue 真实 MP4 作业 → Worker.step() → status=done + manifest 入 DB + 产物文件存在。
   （需 HF_HOME 指向已缓存 tiny 模型，免联网；见运行命令。）
3. 失败路径：不存在的源文件 → status=failed 且 error code 落库。
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

from app import worker
from engine import queue_store
from account_auth_fixtures import grant_account


def _ts() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_store():
    path = str(Path(tempfile.mkdtemp(prefix="worker_account_")) / "queue.db")
    return queue_store.QueueStore(path), path


def _cleanup(store: queue_store.QueueStore, db_path: str) -> None:
    store.close()
    for p in (db_path, db_path + "-wal", db_path + "-shm"):
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass
    (Path(db_path).parent / "device.id").unlink(missing_ok=True)
    Path(db_path).parent.rmdir()


def _enqueue(store: queue_store.QueueStore, source: str, output_dir: str, language: str = "en") -> str:
    jid = uuid.uuid4().hex[:12]
    store.enqueue({
        "id": jid,
        "source_path": source,
        "output_dir": output_dir,
        "status": "queued",
        "whisper_model": "tiny",
        "device": "cpu",
        "language": language,
        "content_mode": "raw",
        "created_at": _ts(),
        "updated_at": _ts(),
    })
    return jid


# ---- 1. 分类 ----
def test_classify_default_failed():
    assert worker.classify_error("ffmpeg_missing") == "failed"
    assert worker.classify_error("corrupt_media") == "failed"
    assert worker.classify_error("cuda_unavailable") == "failed"


def test_classify_media_timeout_retryable():
    # ffmpeg 有界执行超限（00-待办 #4）：挂死进程释放槽位后重试通常恢复。
    assert worker.classify_error("media_timeout") == "retryable"


def test_classify_retryable_when_allowed():
    saved = worker._RETRYABLE_CODES
    worker._RETRYABLE_CODES = frozenset({"corrupt_media"})
    try:
        assert worker.classify_error("corrupt_media") == "retryable"
        assert worker.classify_error("ffmpeg_missing") == "failed"
    finally:
        worker._RETRYABLE_CODES = saved


# ---- 2. 端到端成功 ----
def test_end_to_end_success():
    source = str(ROOT / "assets" / "sample.mp4")
    assert Path(source).exists(), f"缺测试素材: {source}"
    out_dir = tempfile.mkdtemp(prefix="wtest_out_")
    store, db_path = _new_store()
    try:
        jid = _enqueue(store, source, out_dir, language="en")
        w = worker.Worker(store, model="tiny", device="cpu", language="en", worker_id="t1",
                          agent_settings=grant_account({}, Path(db_path).parent))
        assert w.step() is True

        job = store.get_job(jid)
        assert job is not None, "作业应存在"
        assert job["status"] == "done", f"期望 done，实际 {job['status']}"
        assert job["raw_path"] and job["final_path"]

        man = store.get_manifest(jid)
        assert man is not None, "manifest 应入 DB"
        assert man["backend"] == "local"

        raw_file = Path(job["raw_path"])
        assert raw_file.exists(), f"产物缺失: {raw_file}"
        text = raw_file.read_text(encoding="utf-8").strip()
        assert "moon" in text.lower(), f"转写异常: {text!r}"
    finally:
        _cleanup(store, db_path)


# ---- 3. 失败路径 ----
def test_failure_path_missing_source():
    store, db_path = _new_store()
    try:
        jid = _enqueue(store, "C:/no/such/file.mp4", tempfile.mkdtemp(prefix="wtest_fail_"))
        w = worker.Worker(store, model="tiny", device="cpu", language="en",
                          agent_settings=grant_account({}, Path(db_path).parent))
        w.step()
        job = store.get_job(jid)
        assert job["status"] == "failed", f"期望 failed，实际 {job['status']}"
        assert job["error"] and job["error"]["code"] == "corrupt_media"
    finally:
        _cleanup(store, db_path)


# ---- 4. 转写完成后清理 ----
def test_delete_process_files_keeps_final_and_manifest():
    job_dir = Path(tempfile.mkdtemp(prefix="wtest_proc_"))
    try:
        raw = job_dir / "样片_raw.md"
        final = job_dir / "样片.md"
        manifest = job_dir / "样片_manifest.json"
        segments = job_dir / "样片_segments.json"
        extra = job_dir / "样片.wav"
        for path in (raw, final, manifest, segments, extra):
            path.write_text("x", encoding="utf-8")

        worker.Worker._delete_process_files({
            "raw_path": str(raw),
            "final_path": str(final),
        })

        assert raw.exists(), "已登记原稿必须保留"
        assert not extra.exists(), "中间音频应被删除"
        assert final.exists(), "最终稿应保留"
        assert manifest.exists(), "manifest 应保留"
        assert segments.exists(), "字幕时间轴是资产，应保留"
    finally:
        import shutil
        shutil.rmtree(job_dir, ignore_errors=True)


def test_delete_process_files_agent_article_keeps_article():
    job_dir = Path(tempfile.mkdtemp(prefix="wtest_proc_agent_"))
    try:
        raw = job_dir / "样片_raw.md"
        article = job_dir / "新标题_文章.md"
        manifest = job_dir / "样片_manifest.json"
        for path in (raw, article, manifest):
            path.write_text("x", encoding="utf-8")

        worker.Worker._delete_process_files({
            "raw_path": str(raw),
            "final_path": str(article),
        })

        assert raw.exists(), "整理后仍须保留原始稿"
        assert article.exists(), "Agent 文章应保留"
        assert manifest.exists(), "manifest 应保留"
    finally:
        import shutil
        shutil.rmtree(job_dir, ignore_errors=True)


def test_worker_main_uses_custom_route_from_environment_snapshot(monkeypatch, tmp_path):
    database = tmp_path / "queue.db"
    database.write_bytes(b"fixture")
    settings_store = mock.Mock(base_dir=tmp_path)
    settings_store.load.return_value = {
        "database_path": str(database),
        "download_proxy_url": "http://127.0.0.1:9999",
    }
    monkeypatch.setenv("FOILPAGE_WORKER_NETWORK_POLICY", "custom")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:7890")
    store = mock.Mock()
    worker_instance = mock.Mock()
    with (
        mock.patch("app.worker.SettingsStore", return_value=settings_store),
        mock.patch("app.worker.preflight_library"),
        mock.patch("app.worker.validate_storage_path", side_effect=lambda value: Path(value).expanduser().resolve()),
        mock.patch("app.worker.queue_store.QueueStore", return_value=store),
        mock.patch("app.worker.Worker", return_value=worker_instance) as worker_class,
    ):
        assert worker.main(["--settings-dir", str(tmp_path)]) == 0

    policy = worker_class.call_args.kwargs["network_policy"]
    assert policy.mode == "custom"
    assert policy.proxy_route == "http://127.0.0.1:7890"
    worker_instance.run_forever.assert_called_once_with()
    store.close.assert_called_once_with()


if __name__ == "__main__":
    test_classify_default_failed()
    test_classify_retryable_when_allowed()
    test_end_to_end_success()
    test_failure_path_missing_source()
    test_delete_process_files_keeps_final_and_manifest()
    test_delete_process_files_agent_article_keeps_article()
    print("OK worker 自测通过")


# ---- 4. 独立标题优化后的标题回写开关 ----
def _agent_manifest(jid: str, source: str, out_dir: str) -> dict:
    return {
        "job_id": jid,
        "source_path": source,
        "source_sha256": "0" * 64,
        "backend": "local",
        "model": "tiny",
        "language": "en",
        "duration_sec": 0.0,
        "raw_path": str(Path(out_dir) / "raw.md"),
        "final_path": str(Path(out_dir) / "final.md"),
        "content_mode": "raw",
        "prompt_version": "v1",
        "created_at": _ts(),
        "source_title": "NEW TITLE",
        "agent_status": "done",
        "agent_tags": ["复盘", "访谈"],
    }


def _run_agent_job(monkeypatch, store, db_path, *, backfill_enabled: bool) -> str:
    import app.worker as worker_mod
    source = str(ROOT / "assets" / "sample.mp4")
    out_dir = tempfile.mkdtemp(prefix="wtest_agent_")
    jid = _enqueue(store, source, out_dir, language="en")
    store.set_source_title(jid, "ORIGINAL TITLE")
    claimed = store.claim_next("test-agent")
    assert claimed and claimed["id"] == jid
    job = store.get_job(jid)

    def fake_run(*_a, **_k):
        return dict(_agent_manifest(jid, source, out_dir))

    def fake_agent(manifest, *_a, **_k):
        out = dict(manifest)
        out["source_title"] = "ORIGINAL TITLE"
        out["agent_status"] = "done"
        out["agent_tags"] = ["复盘", "访谈"]
        return out

    monkeypatch.setattr("run_engine.run", fake_run)
    monkeypatch.setattr("app.agent_service.apply_agent_translation", fake_agent)
    def fake_title(manifest, *_a, **_k):
        return {**manifest, "source_title": "NEW TITLE", "optimized_source_title": "NEW TITLE",
                "title_status": "done", "title_enabled_snapshot": True}
    monkeypatch.setattr("app.agent_service.apply_title_optimization", fake_title)

    w = worker_mod.Worker(
        store, model="tiny", device="cpu", language="en", worker_id="test-agent",
        agent_settings=grant_account({
            "agent_enabled": True,
            "title_optimization_enabled": True,
            "update_title_after_transcribe": backfill_enabled,
            "delete_source_after_translation": False,
        }, Path(db_path).parent),
    )
    w._run_job(job)
    return jid


def test_worker_title_backfill_respects_setting(monkeypatch):
    store, db_path = _new_store()
    try:
        jid_on = _run_agent_job(monkeypatch, store, db_path, backfill_enabled=True)
        assert store.get_job(jid_on)["source_title"] == "NEW TITLE"
        assert store.get_job(jid_on)["tags"] == ["复盘", "访谈"]

        store2, db2 = _new_store()
        try:
            jid_off = _run_agent_job(monkeypatch, store2, db2, backfill_enabled=False)
            assert store2.get_job(jid_off)["source_title"] != "NEW TITLE"
        finally:
            _cleanup(store2, db2)
    finally:
        _cleanup(store, db_path)


def test_worker_decouples_asr_semaphore_from_high_concurrency_agent_and_auto_verify(tmp_path, monkeypatch):
    """ASR 受 asr_concurrency 保护防显存争抢，同时 Agent 与自动复核可高并发重叠执行。"""
    import threading
    import time

    db_path = str(tmp_path / "queue.db")
    store = queue_store.QueueStore(db_path)
    try:
        out_dir = tmp_path / "out"
        out_dir.mkdir(exist_ok=True)
        sources = []
        jids = []
        for idx in range(3):
            src = tmp_path / f"clip_{idx}.mp4"
            src.write_bytes(b"mp4")
            sources.append(src)
            jid = f"pipe00{idx}"
            jids.append(jid)
            store.enqueue({
                "id": jid, "source_path": str(src), "output_dir": str(out_dir),
                "status": "queued", "whisper_model": "tiny", "device": "cpu",
                "language": "zh", "content_mode": "raw",
                "created_at": "2026-01-01T00:00:00", "updated_at": "2026-01-01T00:00:00",
                "error": None, "raw_path": None, "final_path": None,
            })

        state_lock = threading.Lock()
        asr_active = 0
        asr_peak = 0
        agent_barrier = threading.Barrier(3)
        verify_flags: list[bool] = []

        def fake_run(_src, _out, _m, _d, _l, _mdir, job_id, **_k):
            nonlocal asr_active, asr_peak
            with state_lock:
                asr_active += 1
                asr_peak = max(asr_peak, asr_active)
            try:
                time.sleep(0.05)
                idx = int(job_id[-1])
                # Real runs give each job its own sidecar path.
                job_dir = out_dir / job_id
                job_dir.mkdir()
                return _agent_manifest(job_id, str(sources[idx]), str(job_dir))
            finally:
                with state_lock:
                    asr_active -= 1

        def fake_agent(manifest, *_a, **_k):
            # 3 个任务必须同时进入 Agent 阶段，证明 ASR=1 没有阻塞总并发=4 的 LLM 阶段
            agent_barrier.wait(timeout=3)
            return {**manifest, "agent_status": "done", "body_status": "done"}

        def fake_verify(manifest, *_a, **kwargs):
            with state_lock:
                verify_flags.append(bool(kwargs.get("auto_apply_fixes")))
            return {**manifest, "verify_status": "done", "verify_verdict": "pass", "verify_auto_fixed_count": 1}

        monkeypatch.setattr("run_engine.run", fake_run)
        monkeypatch.setattr("app.agent_service.apply_agent_translation", fake_agent)
        monkeypatch.setattr("app.agent_service.apply_agent_verification", fake_verify)

        w = worker.Worker(
            store, model="tiny", device="cpu", language="zh", worker_id="pipe-w",
            concurrency=4, asr_concurrency=1, poll=0.02,
            agent_settings=grant_account({
                "agent_enabled": True,
                "agent_verify_enabled": True,
                "title_optimization_enabled": False,
                "delete_source_after_translation": False,
            }, tmp_path),
        )
        t = threading.Thread(target=w._run_forever_concurrent, daemon=True)
        t.start()
        try:
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if all(store.get_job(j)["status"] == "done" for j in jids):
                    break
                time.sleep(0.05)
        finally:
            w._request_stop()
            t.join(timeout=3)

        assert all(store.get_job(j)["status"] == "done" for j in jids)
        assert asr_peak == 1
        assert verify_flags == [True, True, True]
    finally:
        store.close()
