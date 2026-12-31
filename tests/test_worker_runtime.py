# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Fast Worker/run_engine behavior tests with the ASR backend replaced by fakes."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

from app import worker  # noqa: E402
from engine import queue_store  # noqa: E402
from engine.contracts import EngineError  # noqa: E402
from engine.model_manager import ModelManager  # noqa: E402
from engine.settings import SettingsError, SettingsStore  # noqa: E402
import run_engine  # noqa: E402
from account_auth_fixtures import grant_account  # noqa: E402
from model_cache_fixture import create_model_cache  # noqa: E402


def _ts() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_store() -> tuple[queue_store.QueueStore, str]:
    path = str(Path(tempfile.mkdtemp(prefix="worker_account_")) / "queue.db")
    return queue_store.QueueStore(path), path


def _cleanup(store: queue_store.QueueStore, path: str) -> None:
    store.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass
    (Path(path).parent / "device.id").unlink(missing_ok=True)
    Path(path).parent.rmdir()


def _enqueue(
    store: queue_store.QueueStore,
    source: str,
    output: str,
    *,
    model: str = "small",
    language: str = "auto",
    max_attempts: int = 3,
) -> str:
    job_id = uuid.uuid4().hex[:12]
    store.enqueue({
        "id": job_id,
        "source_path": source,
        "output_dir": output,
        "status": "queued",
        "whisper_model": model,
        "device": "cpu",
        "language": language,
        "content_mode": "raw",
        "created_at": _ts(),
        "updated_at": _ts(),
        "max_attempts": max_attempts,
    })
    return job_id


def _manifest(job_id: str, source: str, output: str) -> dict:
    job_dir = Path(output) / job_id
    return {
        "job_id": job_id,
        "source_path": source,
        "source_sha256": "abc",
        "backend": "local",
        "model": "small",
        "language": "en",
        "duration_sec": 1.0,
        "raw_path": str(job_dir / "same_raw.md"),
        "final_path": str(job_dir / "same.md"),
        "content_mode": "raw",
        "prompt_version": "v1",
        "created_at": _ts(),
    }


def _fake_result(text: str = "hello") -> dict:
    return {
        "text": text,
        "language": "en",
        "language_probability": 0.99,
        "duration_sec": 1.0,
        "avg_logprob": -0.1,
        "no_speech_prob": 0.01,
        "backend": "local",
        "model": "tiny",
    }


def _local_settings(tmp_path: Path) -> SettingsStore:
    settings = SettingsStore(base_dir=tmp_path / "profile")
    settings.update(agent_enabled=False, title_optimization_enabled=False, agent_billing_mode="byok",
                    model_dir=str(tmp_path / "old"), whisper_model="small")
    return settings


@pytest.mark.parametrize("cancel", [False, True])
def test_settings_failure_after_claim_releases_lease_and_heartbeat(tmp_path, cancel):
    settings = _local_settings(tmp_path)
    with closing(queue_store.QueueStore(str(tmp_path / "jobs.db"))) as store:
        job_id = _enqueue(store, str(tmp_path / "speech.wav"), str(tmp_path), max_attempts=1)
        runner = worker.Worker(store, settings_store=settings, heartbeat_interval=0.01)
        assert runner._account_ready()
        job = store.claim_next("slot")

        def unavailable():
            if cancel:
                store.request_cancel(job_id)
            raise SettingsError("settings changed during claim")

        with mock.patch.object(settings, "load", side_effect=unavailable):
            runner._run_job(job, worker_id="slot")
        row = store.get_job(job_id)
        assert not any(t.name == f"heartbeat-{job_id}" for t in threading.enumerate())
        assert row["worker_id"] is row["heartbeat_at"] is None
        assert row["status"] == ("cancelled" if cancel else "queued")
        assert row["attempts"] == 0
        if not cancel:
            assert row["error"]["code"] == "settings_unavailable"
            assert store.claim_next("other")["attempts"] == 1


def test_worker_reads_changed_and_cleared_model_dir_unless_overridden(tmp_path):
    settings = _local_settings(tmp_path)
    with closing(queue_store.QueueStore(str(tmp_path / "jobs.db"))) as store:
        runner = worker.Worker(store, settings_store=settings)
        fixed = worker.Worker(store, settings_store=settings, model_dir="explicit")
        for instance, configured, expected in (
            (runner, str(tmp_path / "new"), str(tmp_path / "new")),
            (runner, "", ""),
            (fixed, str(tmp_path / "new"), "explicit"),
        ):
            settings.update(model_dir=configured)
            source = str(tmp_path / "audio.wav")
            job_id = _enqueue(store, source, str(tmp_path))
            with mock.patch.object(run_engine, "run", return_value=_manifest(job_id, source, str(tmp_path))) as run:
                assert instance.step()
            assert run.call_args.args[5] == expected
            assert store.get_job(job_id)["status"] == "done"


@pytest.mark.parametrize("ready_model", ["small", "base"])
def test_missing_model_wait_survives_restart_lets_ready_work_pass_and_resumes(tmp_path, ready_model):
    settings = _local_settings(tmp_path)
    db = str(tmp_path / "jobs.db")
    source = str(tmp_path / "speech.wav")
    with closing(queue_store.QueueStore(db)) as store:
        job_id = _enqueue(store, source, str(tmp_path), max_attempts=1)
        runner = worker.Worker(store, settings_store=settings)
        with mock.patch.object(run_engine, "run", side_effect=EngineError("model_missing", "missing")):
            assert runner.step()
        row = store.get_job(job_id)
        assert row["status"] == "queued" and row["attempts"] == row["progress"] == 0
        assert row["worker_id"] is row["heartbeat_at"] is None
        assert row["error"]["code"] == "model_missing" and row["error"]["model"] == "small"

    with closing(queue_store.QueueStore(db)) as store:
        assert store.waiting_models() == [("small", "small")]
        assert store.claim_next("other") is None
        runner = worker.Worker(store, settings_store=settings)
        next_source = str(tmp_path / "other.wav")
        other = _enqueue(store, next_source, str(tmp_path), model="tiny")
        with mock.patch.object(run_engine, "run", return_value=_manifest(other, next_source, str(tmp_path))) as run:
            assert runner.step()
            assert run.call_args.args[2] == "tiny"
            assert store.get_job(other)["status"] == "done"
            assert not runner.step()  # empty isolated model cache
            assert run.call_count == 1

        new_dir = tmp_path / "cached"
        settings.update(whisper_model=ready_model, model_dir=str(new_dir))
        # Use real local ModelManager verification with a tiny structural fixture.
        create_model_cache(new_dir, ready_model)
        manifest = {**_manifest(job_id, source, str(tmp_path)), "model": ready_model}
        with mock.patch.object(run_engine, "run", return_value=manifest) as run:
            assert runner.step()
            assert run.call_args.args[2] == ready_model and run.call_args.args[5] == str(new_dir)
        done = store.get_job(job_id)
        assert done["whisper_model"] == ready_model and done["status"] == "done"
        assert done["attempts"] == 1 and not done["error"]
        assert not store.waiting_models()


def test_cancel_during_model_probe_is_not_undone(tmp_path):
    db = str(tmp_path / "jobs.db")
    with closing(queue_store.QueueStore(db)) as store, closing(queue_store.QueueStore(db)) as other:
        job_id = _enqueue(store, str(tmp_path / "speech.wav"), str(tmp_path))
        runner = worker.Worker(store, settings_store=_local_settings(tmp_path))
        with mock.patch.object(run_engine, "run", side_effect=EngineError("model_missing", "missing")) as run:
            assert runner.step()

            def cancel(*_):
                assert not store._conn.in_transaction
                other.request_cancel(job_id)
                return mock.Mock(verified=True)

            with mock.patch.object(ModelManager, "state", cancel):
                assert not runner.step()
            assert run.call_count == 1
        assert store.get_job(job_id)["status"] == "cancelled"


def test_source_cleanup_without_database_preserves_all_files() -> None:
    with tempfile.TemporaryDirectory(prefix="worker_source_cleanup_") as temp:
        root = Path(temp)
        download_dir = root / "downloads"
        download_dir.mkdir()
        downloaded = download_dir / "browser.mp4"
        imported = root / "manual.mp4"
        downloaded.write_bytes(b"video")
        imported.write_bytes(b"video")
        settings = {"download_dir": str(download_dir), "database_path": ""}

        worker.Worker._delete_downloaded_source(str(downloaded), settings)
        worker.Worker._delete_downloaded_source(str(imported), settings)

        assert downloaded.exists()
        assert imported.exists()


def test_worker_uses_job_parameters_unless_overridden() -> None:
    store, db_path = _new_store()
    source = "C:/media/same.wav"
    output = tempfile.mkdtemp(prefix="worker_params_")
    try:
        job_id = _enqueue(store, source, output, model="small", language="auto")
        calls: list[tuple] = []

        def fake_run(*args, **kwargs):
            calls.append((args, kwargs))
            return _manifest(job_id, source, output)

        with mock.patch.object(run_engine, "run", side_effect=fake_run):
            assert worker.Worker(store, worker_id="w1", agent_settings=grant_account({}, Path(db_path).parent)).step()
        args, _kwargs = calls[0]
        assert args[2:5] == ("small", "cpu", "auto")

        job_id_2 = _enqueue(store, source, output, model="small", language="auto")
        with mock.patch.object(
            run_engine,
            "run",
            return_value=_manifest(job_id_2, source, output),
        ) as patched:
            worker.Worker(
                store, model="tiny", language="en", worker_id="w2",
                agent_settings=grant_account({}, Path(db_path).parent)
            ).step()
        assert patched.call_args.args[2:5] == ("tiny", "cpu", "en")
    finally:
        _cleanup(store, db_path)


def test_worker_persists_throttled_engine_progress() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_progress_")
    source = "C:/media/progress.wav"
    try:
        job_id = _enqueue(store, source, output)

        def fake_run(*_args, progress, **_kwargs):
            for value in (0.2, 0.205, 0.35, 1.0):
                progress(value)
            return _manifest(job_id, source, output)

        with (
            mock.patch.object(run_engine, "run", side_effect=fake_run),
            mock.patch.object(store, "update_progress", wraps=store.update_progress) as update,
        ):
            worker.Worker(store, worker_id="progress-worker", agent_settings=grant_account({}, Path(db_path).parent)).step()
        assert [call.args[1] for call in update.call_args_list] == [0.2, 0.35, 1.0]
        assert store.get_job(job_id)["progress"] == 1.0
    finally:
        _cleanup(store, db_path)


def test_worker_cooperative_cancel() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_cancel_")
    source = "C:/media/same.wav"
    started = threading.Event()
    try:
        job_id = _enqueue(store, source, output)

        def fake_run(*_args, cancel_check, **_kwargs):
            started.set()
            while not cancel_check():
                time.sleep(0.01)
            raise EngineError("cancelled", "作业已取消")

        with mock.patch.object(run_engine, "run", side_effect=fake_run):
            instance = worker.Worker(
                store, worker_id="cancel-worker", heartbeat_interval=0.05,
                agent_settings=grant_account({}, Path(db_path).parent)
            )
            thread = threading.Thread(target=instance.step)
            thread.start()
            assert started.wait(2)
            store.request_cancel(job_id)
            thread.join(5)
            assert not thread.is_alive()
        cancelled = store.get_job(job_id)
        assert cancelled and cancelled["status"] == "cancelled"
        assert store.get_manifest(job_id) is None
    finally:
        _cleanup(store, db_path)


def test_cancel_race_before_manifest_is_not_marked_done() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_cancel_race_")
    source = "C:/media/same.wav"
    try:
        job_id = _enqueue(store, source, output)

        def fake_run(*_args, **_kwargs):
            store.request_cancel(job_id)
            return _manifest(job_id, source, output)

        with mock.patch.object(run_engine, "run", side_effect=fake_run):
            worker.Worker(store, worker_id="race-worker", agent_settings=grant_account({}, Path(db_path).parent)).step()
        assert store.get_job(job_id)["status"] == "cancelled"
        assert store.get_manifest(job_id) is None
    finally:
        _cleanup(store, db_path)


def test_retryable_error_respects_max_attempts() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_retry_")
    try:
        source = "C:/media/same.wav"
        first = _enqueue(store, source, output, max_attempts=2)
        failure = EngineError("model_load_failed", "temporary")
        with mock.patch.object(run_engine, "run", side_effect=failure):
            worker.Worker(store, worker_id="retry-worker", agent_settings=grant_account({}, Path(db_path).parent)).step()
            last = _enqueue(store, source, output, max_attempts=1)
            worker.Worker(store, worker_id="last-worker", agent_settings=grant_account({}, Path(db_path).parent)).step()
        assert store.get_job(first)["status"] == "retryable"
        assert store.get_job(last)["status"] == "failed"
    finally:
        _cleanup(store, db_path)


def test_model_cache_and_same_name_output_isolation() -> None:
    run_engine.clear_model_cache()
    with tempfile.TemporaryDirectory(prefix="engine_runtime_") as temp:
        root = Path(temp)
        source_a = root / "a" / "same.wav"
        source_b = root / "b" / "same.wav"
        source_a.parent.mkdir()
        source_b.parent.mkdir()
        source_a.write_bytes(b"RIFF-a")
        source_b.write_bytes(b"RIFF-b")
        output = root / "out"

        with (
            mock.patch.object(run_engine.dll, "add_runtime_dll_dirs"),
            mock.patch.object(
                run_engine.asr, "load_whisper_model", return_value=(object(), "cpu")
            ) as load,
            mock.patch.object(
                run_engine.asr, "transcribe_audio", return_value=_fake_result()
            ),
            mock.patch.object(
                run_engine.text, "convert_to_simplified", side_effect=lambda value: value
            ),
        ):
            first = run_engine.run(
                str(source_a), str(output), "tiny", "cpu", "en", "", "job-a"
            )
            second = run_engine.run(
                str(source_b), str(output), "tiny", "cpu", "en", "", "job-b"
            )

        assert load.call_count == 1
        assert Path(first["raw_path"]).parent.name == "job-a"
        assert Path(second["raw_path"]).parent.name == "job-b"
        assert first["raw_path"] != second["raw_path"]
        assert Path(first["raw_path"]).read_text(encoding="utf-8") == "hello"
        meta = Path(first["raw_path"]).parent / "same_manifest.json"
        assert json.loads(meta.read_text(encoding="utf-8"))["job_id"] == "job-a"
        assert not any(path.name.startswith(".") for path in output.iterdir())
    run_engine.clear_model_cache()


def test_cuda_load_failure_falls_back_to_cpu_once() -> None:
    run_engine.clear_model_cache()
    with (
        mock.patch.object(
            run_engine,
            "_load_model_cached",
            side_effect=[
                EngineError("cuda_unavailable", "missing cudnn"),
                (object(), "cpu"),
            ],
        ) as load,
        mock.patch.object(
            run_engine.asr, "transcribe_audio", return_value=_fake_result()
        ) as transcribe,
    ):
        result, actual_device = run_engine._transcribe_with_device_fallback(
            "sample.wav", "tiny", "cuda", "zh", "", None
        )
    assert result["text"] == "hello"
    assert actual_device == "cpu"
    assert load.call_args_list[0].args[1] == "cuda"
    assert load.call_args_list[1].args[1] == "cpu"
    assert transcribe.call_count == 1


def test_cuda_inference_failure_falls_back_to_cpu_once() -> None:
    run_engine.clear_model_cache()
    with (
        mock.patch.object(
            run_engine,
            "_load_model_cached",
            side_effect=[(object(), "cuda"), (object(), "cpu")],
        ),
        mock.patch.object(
            run_engine.asr,
            "transcribe_audio",
            side_effect=[RuntimeError("cudnn missing"), _fake_result()],
        ) as transcribe,
    ):
        _result, actual_device = run_engine._transcribe_with_device_fallback(
            "sample.wav", "tiny", "cuda", "zh", "", None
        )
    assert actual_device == "cpu"
    assert transcribe.call_count == 2


def test_cuda_does_not_mask_business_errors() -> None:
    with (
        mock.patch.object(
            run_engine, "_load_model_cached", return_value=(object(), "cuda")
        ),
        mock.patch.object(
            run_engine.asr,
            "transcribe_audio",
            side_effect=EngineError("cancelled", "作业已取消"),
        ),
    ):
        with pytest.raises(EngineError) as raised:
            run_engine._transcribe_with_device_fallback(
                "sample.wav", "tiny", "cuda", "zh", "", None
            )
    assert raised.value.code == "cancelled"




def test_worker_survives_force_deleted_job_during_run() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_deleted_")
    source = "C:/media/same.wav"
    started = threading.Event()
    try:
        job_id = _enqueue(store, source, output)

        def fake_run(*_args, cancel_check, **_kwargs):
            started.set()
            # 模拟运行中被用户强制删除：行没了，下一检查点视为取消
            store.delete_job(job_id, force=True)
            while not cancel_check():
                time.sleep(0.01)
            raise EngineError("cancelled", "作业已取消")

        with mock.patch.object(run_engine, "run", side_effect=fake_run):
            instance = worker.Worker(store, worker_id="delete-worker", heartbeat_interval=0.05,
                                     agent_settings=grant_account({}, Path(db_path).parent))
            thread = threading.Thread(target=instance.step)
            thread.start()
            assert started.wait(2)
            thread.join(5)
            # worker 不能崩溃：行已删除时应静默收尾
            assert not thread.is_alive()
        assert store.get_job(job_id) is None
    finally:
        _cleanup(store, db_path)


def test_worker_survives_force_deleted_job_before_manifest() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_deleted_manifest_")
    source = "C:/media/same.wav"
    try:
        job_id = _enqueue(store, source, output)

        def fake_run(*_args, **_kwargs):
            # 引擎跑完后行已被删：save_manifest 应被容忍，不抛到外层
            store.delete_job(job_id, force=True)
            return _manifest(job_id, source, output)

        with mock.patch.object(run_engine, "run", side_effect=fake_run):
            worker.Worker(store, worker_id="delete-worker-2", agent_settings=grant_account({}, Path(db_path).parent)).step()
        assert store.get_job(job_id) is None
        assert store.get_manifest(job_id) is None
    finally:
        _cleanup(store, db_path)




def test_worker_stop_signal_requeues_running_job_without_burning_attempts() -> None:
    """先生 2026-11-16：退出信号触发的协作取消必须回队而非终态取消。

    硬杀丢租约要等 lease_timeout 回收；协作排干让任务在段边界退出并直接
    置回 queued（不吃尝试次数），下次启动续跑。用户取消仍走 cancelled
    终态（test_worker_cooperative_cancel 覆盖）。
    """
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_stop_requeue_")
    source = "C:/media/stop.wav"
    started = threading.Event()
    try:
        job_id = _enqueue(store, source, output)

        def fake_run(*_args, cancel_check, **_kwargs):
            started.set()
            deadline = time.time() + 5
            while not cancel_check() and time.time() < deadline:
                time.sleep(0.01)
            if cancel_check():
                raise EngineError("cancelled", "作业已取消")
            return _manifest(job_id, source, output)

        with mock.patch.object(run_engine, "run", side_effect=fake_run):
            instance = worker.Worker(
                store, worker_id="stop-requeue-worker", heartbeat_interval=0.05,
                agent_settings=grant_account({}, Path(db_path).parent),
            )
            thread = threading.Thread(target=instance.step)
            thread.start()
            assert started.wait(2)
            attempts_before = store.get_job(job_id)["attempts"]
            instance._stop = True  # 模拟退出信号：不是用户取消。
            thread.join(5)
            assert not thread.is_alive()
        job = store.get_job(job_id)
        assert job is not None
        assert job["status"] == "queued", job
        assert job["attempts"] == attempts_before - 1, job
        assert not job["worker_id"], job
    finally:
        _cleanup(store, db_path)


def test_requeue_interrupted_only_touches_running_rows() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="requeue_only_running_")
    try:
        first_id = _enqueue(store, "C:/media/a.wav", output)
        second_id = _enqueue(store, "C:/media/b.wav", output)
        # 同秒入队时 claim 顺序按 id 摇号——断言不得依赖具体是谁先被领。
        claimed = store.claim_next("requeue-worker")
        assert claimed is not None
        running_id, queued_id = claimed["id"], second_id if claimed["id"] == first_id else first_id
        assert store.requeue_interrupted(queued_id) is False  # 非 running：无操作
        assert store.get_job(queued_id)["status"] == "queued"

        assert store.requeue_interrupted(running_id) is True
        job = store.get_job(running_id)
        assert job["status"] == "queued"
        assert (job.get("error") or {}).get("code") == "worker_shutdown_requeued"
    finally:
        _cleanup(store, db_path)


@pytest.mark.parametrize("max_attempts", [1, 3])
def test_repeated_shutdowns_preserve_the_transient_failure_budget(max_attempts) -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_shutdown_budget_")
    try:
        job_id = _enqueue(store, "C:/media/interrupted.wav", output, max_attempts=max_attempts)
        settings = grant_account({}, Path(db_path).parent)
        for _ in range(2):
            instance = worker.Worker(store, worker_id="shutdown-worker", agent_settings=settings)

            def stop_engine(*_args, **_kwargs):
                instance._stop = True
                raise EngineError("cancelled", "应用退出")

            with mock.patch.object(run_engine, "run", side_effect=stop_engine):
                assert instance.step()
            assert store.get_job(job_id)["status"] == "queued"
            assert store.get_job(job_id)["attempts"] == 0

        with mock.patch.object(run_engine, "run", side_effect=EngineError("model_load_failed", "temporary")):
            assert worker.Worker(store, worker_id="resumed-worker", agent_settings=settings).step()
        result = store.get_job(job_id)
        assert result["attempts"] == 1
        assert result["status"] == ("failed" if max_attempts == 1 else "retryable")
    finally:
        _cleanup(store, db_path)


def test_shutdown_requeue_respects_lease_owner_and_user_cancel() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_shutdown_owner_")
    try:
        job_id = _enqueue(store, "C:/media/owned.wav", output)
        store.claim_next("current-worker")
        assert store.requeue_interrupted(job_id, worker_id="former-worker") is False
        assert store.get_job(job_id)["attempts"] == 1
        store.request_cancel(job_id)
        assert store.requeue_interrupted(job_id, worker_id="current-worker") is False
        assert store.get_job(job_id)["cancel_requested"] is True
    finally:
        _cleanup(store, db_path)


def test_resumed_ai_stages_use_fresh_operations_after_attempt_refunds() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_shutdown_operations_")
    source = "C:/media/ai-resume.wav"
    operations = []
    try:
        job_id = _enqueue(store, source, output)
        settings = grant_account({"agent_enabled": True, "title_optimization_enabled": True}, Path(db_path).parent)

        def translate(manifest, effective_settings, **_kwargs):
            operations.append(effective_settings["_agent_operation_id"])
            return manifest

        for _ in range(2):
            instance = worker.Worker(store, worker_id="resumed-ai-worker", agent_settings=settings)

            def stop_title(*_args, **_kwargs):
                instance._stop = True
                raise EngineError("cancelled", "应用退出")

            with mock.patch.object(run_engine, "run", return_value=_manifest(job_id, source, output)), \
                    mock.patch("app.agent_service.apply_agent_translation", side_effect=translate), \
                    mock.patch("app.agent_service.apply_title_optimization", side_effect=stop_title):
                assert instance.step()
            assert store.get_job(job_id)["status"] == "queued"
            assert store.get_job(job_id)["attempts"] == 0
        assert len(operations) == 2 and len(set(operations)) == 2
    finally:
        _cleanup(store, db_path)


def test_legacy_exhausted_shutdown_row_can_be_claimed_and_refunded_once() -> None:
    store, db_path = _new_store()
    output = tempfile.mkdtemp(prefix="worker_legacy_shutdown_")
    try:
        job_id = _enqueue(store, "C:/media/legacy.wav", output, max_attempts=3)
        with store._conn:
            store._conn.execute("UPDATE jobs SET attempts=3,error=? WHERE id=?",
                                (json.dumps({"code": "worker_shutdown_requeued"}), job_id))
        claimed = store.claim_next("upgraded-worker")
        assert claimed is not None and claimed["id"] == job_id
        assert claimed["attempts"] == 3
        assert store.requeue_interrupted(job_id, worker_id="upgraded-worker")
        assert store.get_job(job_id)["attempts"] == 2
        assert store.claim_next("upgraded-worker")["attempts"] == 3
    finally:
        _cleanup(store, db_path)


if __name__ == "__main__":
    test_worker_uses_job_parameters_unless_overridden()
    test_worker_cooperative_cancel()
    test_worker_survives_force_deleted_job_during_run()
    test_worker_survives_force_deleted_job_before_manifest()
    test_worker_stop_signal_requeues_running_job_without_burning_attempts()
    test_requeue_interrupted_only_touches_running_rows()
    test_cancel_race_before_manifest_is_not_marked_done()
    test_retryable_error_respects_max_attempts()
    test_model_cache_and_same_name_output_isolation()
    print("OK Worker runtime tests passed")
