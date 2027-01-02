# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""队列 worker（阶段 2 执行链）：从 SQLite 领取 queued 作业并驱动引擎落库。

状态机：queued --claim_next--> running --run_engine--> done | failed | retryable | cancelled

职责：
- `claim_next` 用 `BEGIN IMMEDIATE` 原子抢占，并写入租约、心跳和尝试次数。
- 调用 `app/run_engine.run`（阶段 1 已接运行时校验：落盘前过 validate）。
- 成功：`store.save_manifest(manifest)` → jobs 行置 done 并写回产物路径。
- 缺模型时退回 queued 并标记等待，模型就绪再领取，不消耗重试次数。
- 其余 EngineError 按 code 和最大次数分终态失败 / 可重试，取消单独收敛。
- 其他未预期异常：终态失败（code=unexpected）。
- 常驻模式支持心跳、崩溃恢复和 SIGINT/SIGTERM/SIGBREAK 优雅退出。

注意：worker 不负责模型下载，只使用 model_dir 或本机已有 Hugging Face 缓存；
发布时模型获取方式见 SPIKE-报告（非阻塞发布门槛）。
"""
from __future__ import annotations

import argparse
import copy
import gc
import inspect
import json
import logging
import os
import secrets
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Mapping

# 让 worker 能 import 项目根的 engine 包，以及同目录的 run_engine 入口。
_ROOT = Path(__file__).resolve().parent.parent
_APP = Path(__file__).resolve().parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_APP))

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from engine import queue_store, service_http
from engine.power import keep_awake
from engine.contracts import EngineError, Job
from engine.settings import SettingsError, SettingsStore
from engine.library_location import LibraryLocationError, preflight_library, validate_storage_path
from app.backup_restore import (
    BackupRestoreError, RECOVERY_DIRECTORY,
)

# 可瞬时重试的 EngineError code（环境抖动/资源暂不可用）。
# 其余 EngineError 视为终态失败。团队可按真实错误码扩展本集合。
_RETRYABLE_CODES: frozenset[str] = frozenset({"model_load_failed", "llm_failed", "media_timeout"})


def classify_error(code: str) -> str:
    """把 EngineError code 映射到终态：retryable / failed。"""
    return "retryable" if code in _RETRYABLE_CODES else "failed"


def _lease_lost_errors() -> tuple[type[BaseException], ...]:
    """Return QueueStore.LeaseLostError when available (compatible across upgrades)."""
    err = getattr(queue_store, "LeaseLostError", None)
    return (err,) if isinstance(err, type) and issubclass(err, BaseException) else ()


def _loaded_run_engine_modules() -> list[object]:
    """Return already-imported run_engine module aliases without triggering heavy imports."""
    modules: list[object] = []
    for name in ("run_engine", "app.run_engine"):
        mod = sys.modules.get(name)
        if mod is not None and mod not in modules:
            modules.append(mod)
    return modules


def _require_restore_ready(database, settings_store=None) -> None:
    if settings_store is not None:
        directory = settings_store.base_dir / RECOVERY_DIRECTORY
    else:
        value = str(database)
        if value == ":memory:" or value.startswith("file:"):
            return
        # This only identifies a log beside the explicitly selected DB. A
        # custom database path cannot establish some other settings root.
        directory = Path(value).expanduser().resolve().parent / RECOVERY_DIRECTORY
    if directory.exists() or directory.is_symlink():
        raise BackupRestoreError("备份导入待恢复，Worker已停止；请关闭当前实例并重启FoilPage完成恢复后再启动Worker（原设置根由 --settings-dir 指定）")


class Worker:
    def __init__(
        self,
        store: queue_store.QueueStore,
        *,
        model: str | None = None,
        device: str | None = None,
        language: str | None = None,
        model_dir: str = "",
        worker_id: str = "worker-0",
        poll: float = 2.0,
        heartbeat_interval: float = 5.0,
        lease_timeout: float = 300.0,
        agent_settings: Mapping[str, object] | None = None,
        settings_store: SettingsStore | None = None,
        concurrency: int = 1,
        asr_concurrency: int | None = None,
        network_policy: service_http.NetworkPolicy | None = None,
        idle_model_unload_seconds: float = 300.0,
    ) -> None:
        self.store = store
        self.model = model
        self.device = device
        self.language = language
        self.model_dir = model_dir
        self.worker_id = worker_id
        self.poll = poll
        self.heartbeat_interval = heartbeat_interval
        self.lease_timeout = lease_timeout
        self.agent_settings = dict(agent_settings or {})
        self.settings_store = settings_store
        self.network_policy = network_policy
        self.idle_model_unload_seconds = max(0.0, float(idle_model_unload_seconds))
        if settings_store is not None:
            _require_restore_ready("", settings_store)
        # 并发档位：总槽位驱动高并发 LLM/复核流水线，独立 ASR 信号量（默认 <=2）保护单卡 GPU 显存不抖动。
        self.concurrency = max(1, int(concurrency))
        resolved_asr = int(asr_concurrency or 0)
        if resolved_asr <= 0:
            try:
                src_settings = settings_store.load() if settings_store is not None else self.agent_settings
                resolved_asr = int(src_settings.get("asr_concurrency") or 0)
            except Exception:
                resolved_asr = 0
        self.asr_concurrency = (
            max(1, min(self.concurrency, resolved_asr))
            if resolved_asr > 0
            else max(1, min(2, self.concurrency))
        )
        self._asr_sem = threading.Semaphore(self.asr_concurrency)
        self._stop = False
        self._stop_event = threading.Event()
        self._slot_cond = threading.Condition()
        self._clock = time.monotonic
        self._last_job_finished_at: float | None = None
        self._settings_stat_cache: tuple[int, int, int] | None = None
        self._settings_valid_cache = False
        self.account_waiting = False
        self._last_model_wake: float | None = None

    def _account_ready(self) -> bool:
        _require_restore_ready(self.store.db_path, self.settings_store)
        if self.settings_store is not None:
            path = self.settings_store.path
            try:
                st = path.stat()
            except FileNotFoundError:
                sig: tuple[int, int, int] | None = None
            except OSError:
                self._settings_stat_cache = None
                self._settings_valid_cache = False
                if not self.account_waiting:
                    self.account_waiting = True
                    print("[worker] 设置文件不可读，已暂停领取队列（不改写原设置与任务）", flush=True)
                return False
            else:
                sig = (st.st_mtime_ns, st.st_size, st.st_ino)
            if not (sig is not None and self._settings_stat_cache == sig and self._settings_valid_cache):
                try:
                    self.settings_store.load()
                except (OSError, SettingsError, LibraryLocationError, ValueError):
                    # Never cache failed/transient reads; pause claiming until settings validate cleanly.
                    self._settings_stat_cache = None
                    self._settings_valid_cache = False
                    if not self.account_waiting:
                        self.account_waiting = True
                        print("[worker] 设置文件不可读，已暂停领取队列（不改写原设置与任务）", flush=True)
                    return False
                try:
                    after = path.stat()
                    self._settings_stat_cache = (after.st_mtime_ns, after.st_size, after.st_ino)
                    self._settings_valid_cache = True
                except OSError:
                    self._settings_stat_cache = None
                    self._settings_valid_cache = False
        # 2026-11-29：本地 Whisper 语音转写与 BYOK 整理向游客模式开放，不再因未登录阻塞队列；
        # 云端托管 AI 阶段仍由 AgentStage 在服务端核验登录会话与积分，未登录时自动保留本地原稿。
        if self.account_waiting:
            self.account_waiting = False
            print("[worker] 队列已就绪（支持游客本地转写）", flush=True)
        return True

    def _claim_next(self, worker_id: str) -> Job | None:
        job = self.store.claim_next(worker_id)
        if job:
            return job
        # Probe each missing model once per idle poll, with no SQLite write lock
        # during file verification. A damaged runtime must not spin on a cache
        # that passed the structural checks but could not be opened by Whisper.
        now = self._clock()
        if self._last_model_wake is not None and now - self._last_model_wake < self.poll:
            return None
        waiting = self.store.waiting_models()
        if not waiting:
            return None
        from engine.model_manager import ModelManager, ModelManagerError

        try:
            settings = self.settings_store.load() if self.settings_store else self.agent_settings
            manager = ModelManager(self.model_dir or settings.get("model_dir") or None)
        except (OSError, SettingsError, LibraryLocationError, ValueError):
            self._settings_valid_cache = False
            return None
        verified = {}
        resumed = 0
        for requested, selected_at_wait in waiting:
            # A job may explicitly request a different model than the default.
            # Only a subsequent settings change may replace that choice.
            selected = settings.get("whisper_model") or requested
            options = (self.model or requested,)
            if not self.model and selected not in (requested, selected_at_wait):
                options = (selected, requested)
            for name in options:
                if name not in verified:
                    try:
                        verified[name] = manager.state(name).verified
                    except (OSError, ModelManagerError):
                        verified[name] = False
                if verified[name]:
                    resumed += self.store.resume_waiting_model(requested, selected_at_wait, name)
                    break
        if resumed:
            self._last_model_wake = now
            return self.store.claim_next(worker_id)
        return None

    def _maybe_unload_idle_model(self) -> bool:
        """Unload cached Whisper weights after prolonged queue idleness to free RAM/VRAM."""
        if self.idle_model_unload_seconds <= 0 or self._last_job_finished_at is None:
            return False
        if (float(self._clock()) - self._last_job_finished_at) < self.idle_model_unload_seconds:
            return False
        modules = _loaded_run_engine_modules()
        loaded_modules: list[object] = []
        for mod in modules:
            has_model = getattr(mod, "has_loaded_model", None)
            if callable(has_model):
                if has_model():
                    loaded_modules.append(mod)
                continue
            cached = getattr(mod, "_load_model_cached", None)
            if cached is not None and hasattr(cached, "cache_info") and cached.cache_info().currsize > 0:
                loaded_modules.append(mod)
        if not loaded_modules:
            self._last_job_finished_at = None
            return False
        for mod in loaded_modules:
            clear_fn = getattr(mod, "clear_model_cache", None)
            if callable(clear_fn):
                clear_fn()
        gc.collect()
        try:
            from app.resource_guard import trim_process_working_set

            trim_process_working_set()
        except Exception:
            pass
        self._last_job_finished_at = None
        print("[worker] 队列持续空闲，已自动卸载模型并回收内存", flush=True)
        return True

    def _run_job(self, job: Job, *, worker_id: str | None = None) -> None:
        _require_restore_ready(self.store.db_path, self.settings_store)
        effective_worker_id = worker_id or self.worker_id
        raw_epoch = job.get("epoch")
        epoch: int | None = (
            raw_epoch if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) else None
        )
        lease_lost = threading.Event()
        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat_loop,
            args=(job["id"], heartbeat_stop, effective_worker_id, epoch, lease_lost),
            name=f"heartbeat-{job['id']}",
            daemon=True,
        )
        heartbeat.start()
        try:
            self._process_claim(job, effective_worker_id, epoch, lease_lost)
        finally:
            # Initial settings reads and settlement can both fail outside ASR.
            # A released pool slot must never keep renewing an abandoned claim.
            heartbeat_stop.set()
            heartbeat.join(timeout=max(self.heartbeat_interval * 2, 0.2))
            self._last_job_finished_at = float(self._clock())

    def _process_claim(
        self, job: Job, effective_worker_id: str, epoch: int | None, lease_lost: threading.Event,
    ) -> None:
        from run_engine import run as run_engine_run

        last_progress = 0.0
        try:
            agent_settings = copy.deepcopy(self.settings_store.load() if self.settings_store else self.agent_settings)
        except (OSError, SettingsError, LibraryLocationError, ValueError):
            # The file can become unavailable between the poll and the claim.
            self._settings_valid_cache = False
            self.store.requeue_interrupted(
                job["id"], worker_id=effective_worker_id, epoch=epoch,
                deferred={"code": "settings_unavailable", "message": "设置暂不可读，任务已重新排队"},
            )
            print(f"[worker] 设置暂不可读，已释放任务 {job['id']}", flush=True)
            return
        if self.network_policy is not None:
            agent_settings["_proxy_route"] = self.network_policy.proxy_route
        # A resumed run needs a fresh hosted operation even when its retry
        # allowance was restored after a graceful shutdown.
        agent_settings["_agent_operation_id"] = uuid.uuid4().hex
        # TASK-8.24：重新转写可按单任务覆盖 Agent 整理开关（None=沿用全局）。
        body_override = job.get("body_enabled_override")
        if isinstance(body_override, bool):
            agent_settings["agent_enabled"] = body_override
            if not body_override:
                # An explicit transcript-only run must not start a billable
                # title request even when the global title switch is enabled.
                agent_settings["title_optimization_enabled"] = False
        # 2026-11-02：重新转写可按单任务覆盖整理力度（空=沿用全局设置）。
        level_override = str(job.get("agent_level_override") or "").strip()
        if level_override:
            agent_settings["agent_editing_level"] = level_override
        settlements = []
        agent_settings["_agent_stage_settlements"] = settlements
        if agent_settings.get("agent_billing_mode") == "hosted" and self.settings_store:
            from engine.device import device_id
            agent_settings["_agent_device_id"] = device_id(self.settings_store.base_dir)
        original_title = str(job.get("source_title") or "")
        stage_state = {"body_enabled_snapshot": bool(agent_settings.get("agent_enabled")),
            "title_enabled_snapshot": bool(agent_settings.get("title_optimization_enabled")),
            "original_source_title": original_title, "optimized_source_title": ""}
        for stage, enabled in (("body", stage_state["body_enabled_snapshot"]), ("title", stage_state["title_enabled_snapshot"])):
            stage_state.update({stage + "_status": "pending" if enabled else "disabled",
                stage + "_billing_mode": str(agent_settings.get("agent_billing_mode") or "byok") if enabled else "none",
                stage + "_usage_units": 0, stage + "_request_count": 0})

        def persist_stages(changes):
            stage_state.update(queue_store._stage_metadata(changes, strict=True))
            try:
                if epoch is not None:
                    self.store.set_stage_metadata(
                        job["id"], stage_state, worker_id=effective_worker_id, epoch=epoch,
                    )
                else:
                    self.store.set_stage_metadata(
                        job["id"], stage_state, worker_id=effective_worker_id,
                    )
            except _lease_lost_errors():
                lease_lost.set()
                raise

        def verify_lease() -> None:
            """Re-verify SQLite lease ownership before committing outputs or sidecars."""
            if lease_lost.is_set():
                raise queue_store.LeaseLostError(
                    f"Worker 租约代次已失效: job_id={job['id']}, epoch={epoch}"
                )
            if epoch is None:
                return
            hb = getattr(self.store, "heartbeat", None)
            if not callable(hb):
                return
            try:
                alive = hb(job["id"], effective_worker_id, epoch=epoch)
            except _lease_lost_errors():
                lease_lost.set()
                raise
            if not alive:
                lease_lost.set()
                raise queue_store.LeaseLostError(
                    f"Worker 租约代次已失效: job_id={job['id']}, epoch={epoch}"
                )

        # 先生 2026-11-16：退出排干。停止信号与用户取消同样触发引擎的协作
        # 取消检查点（ASR 在段边界快速退出），但结果分流：用户取消=终态
        # cancelled；退出中断=置回 queued（不吃尝试次数，见
        # QueueStore.requeue_interrupted），下次启动继续处理。
        def interrupt_check() -> bool:
            return self._stop or lease_lost.is_set() or self.store.is_cancel_requested(job["id"])

        def persist_progress(value: float) -> None:
            nonlocal last_progress
            value = min(1.0, max(last_progress, float(value)))
            if value < 1.0 and value - last_progress < 0.01:
                return
            try:
                if epoch is not None:
                    self.store.update_progress(job["id"], value, effective_worker_id, epoch=epoch)
                else:
                    self.store.update_progress(job["id"], value, effective_worker_id)
            except _lease_lost_errors():
                lease_lost.set()
                raise
            last_progress = value

        def mark_terminal(status: str, error: dict) -> None:
            """写终态；若行已被强制删除或租约换代则静默跳过。"""
            if lease_lost.is_set():
                return
            try:
                pending = {stage + "_status": "cancelled" if status == "cancelled" else "skipped"
                           for stage in ("body", "title")
                           if stage_state[stage + "_status"] in ("running", "pending")}
                persist_stages(pending)
                if epoch is not None:
                    self.store.update_status(
                        job["id"], status, error, worker_id=effective_worker_id, epoch=epoch,
                    )
                else:
                    self.store.update_status(
                        job["id"], status, error, worker_id=effective_worker_id,
                    )
            except (queue_store.JobNotFoundError, *_lease_lost_errors()):
                pass

        try:
            persist_stages({})
            if lease_lost.is_set():
                print(f"[worker] 租约已失效，干净中止 {job['id']}", flush=True)
                return
            if self.store.is_cancel_requested(job["id"]):
                raise EngineError("cancelled", "作业已取消")
            engine_progress = (
                (lambda value: persist_progress(float(value) * 0.9))
                if agent_settings.get("agent_enabled") or agent_settings.get("title_optimization_enabled") else persist_progress
            )
            glossary_hw = ""
            if agent_settings.get("asr_glossary_enabled", True):
                try:
                    from engine.glossary import glossary_hotwords
                    glossary_hw = glossary_hotwords(agent_settings.get("asr_glossary"))
                except Exception:
                    glossary_hw = ""
            run_kwargs: dict[str, object] = {
                "source_title": job.get("source_title", ""),
                "cancel_check": interrupt_check,
                "progress": engine_progress,
                "initial_prompt": str(agent_settings.get("asr_initial_prompt") or "").strip() or None,
                "hotwords": str(agent_settings.get("asr_hotwords") or ""),
                "use_batched": (
                    bool(agent_settings.get("asr_batched_enabled", True))
                    and (self.device or job["device"]) == "cuda"
                ),
            }
            try:
                sig = inspect.signature(run_engine_run)
                has_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                if has_var_kw or "pre_commit_check" in sig.parameters:
                    run_kwargs["pre_commit_check"] = verify_lease
                if has_var_kw or "glossary_hotwords" in sig.parameters:
                    run_kwargs["glossary_hotwords"] = glossary_hw
                if has_var_kw or "subtitle_anchor_enabled" in sig.parameters:
                    run_kwargs["subtitle_anchor_enabled"] = bool(
                        agent_settings.get("subtitle_anchor_enabled", True)
                    )
                if has_var_kw or "speaker_diarization_enabled" in sig.parameters:
                    run_kwargs["speaker_diarization_enabled"] = bool(
                        agent_settings.get("speaker_diarization_enabled", True)
                    )
                if has_var_kw or "word_timestamps" in sig.parameters:
                    run_kwargs["word_timestamps"] = bool(
                        agent_settings.get("asr_word_timestamps_enabled", True)
                    )
            except (TypeError, ValueError):
                pass
            # GPU/CPU 语音识别受独立信号量有界控制，完成后立刻释放给下一条作业，
            # 后续纯网络 I/O 的 Agent 整理、视觉校准与复核全速并行推进。
            with self._asr_sem:
                if lease_lost.is_set():
                    print(f"[worker] 租约已失效，干净中止 {job['id']}", flush=True)
                    return
                if interrupt_check():
                    raise EngineError("cancelled", "作业已取消")
                manifest = run_engine_run(
                    job["source_path"],
                    job["output_dir"],
                    self.model or job["whisper_model"],
                    self.device or job["device"],
                    self.language or job["language"],
                    self.model_dir or str(agent_settings.get("model_dir") or ""),
                    job["id"],  # 队列拥有 job_id，回写时与 jobs 行对齐
                    **run_kwargs,
                )
            manifest.update(stage_state)
            if original_title:
                manifest["source_title"] = original_title
            learned_pairs: list[tuple[str, str]] = []
            if stage_state["body_enabled_snapshot"]:
                try:
                    from app.agent_service import apply_agent_translation
                    persist_stages({"body_status": "running"})
                    trans_kwargs: dict[str, object] = {
                        "source_title": job.get("source_title", ""),
                        "cancel_check": interrupt_check,
                    }
                    try:
                        tsig = inspect.signature(apply_agent_translation)
                        if "learned_out" in tsig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in tsig.parameters.values()
                        ):
                            trans_kwargs["learned_out"] = learned_pairs
                    except (TypeError, ValueError):
                        pass
                    manifest = apply_agent_translation(
                        manifest, agent_settings,
                        **trans_kwargs,
                    )
                    persist_stages({**queue_store._stage_metadata(manifest), "body_status": "done"})
                    persist_progress(0.98)
                    print(f"[agent] 完成 {job['id']} ({manifest.get('agent_profile', '')})", flush=True)
                except Exception as exc:  # Agent failure must not discard usable ASR output.
                    if lease_lost.is_set() or isinstance(exc, _lease_lost_errors()):
                        lease_lost.set()
                        raise
                    if self._stop and not self.store.is_cancel_requested(job["id"]):
                        raise EngineError("cancelled", "作业已取消") from exc
                    from engine.agent_client import agent_failure_metadata
                    failure = agent_failure_metadata(exc, "body")
                    agent_settings["_agent_body_failed"] = True
                    persist_stages({"body_status": "cancelled" if self.store.is_cancel_requested(job["id"]) else "skipped",
                                    "body_usage_units": 0,
                                    "body_quota_exceeded": getattr(exc, "code", "") == "quota_exceeded",
                                    **getattr(exc, "stage_metadata", {}), **failure})
                    if self.store.is_cancel_requested(job["id"]):
                        raise EngineError("cancelled", "作业已取消") from exc
                    manifest.update(stage_state)
                    manifest["agent_status"] = "skipped"
                    print(f"[agent] 跳过 {job['id']}: {failure['body_error_code']}", flush=True)
            if stage_state["title_enabled_snapshot"]:
                from app.agent_service import apply_title_optimization
                persist_stages({"title_status": "running"})
                manifest = apply_title_optimization(manifest, agent_settings,
                    cancel_check=interrupt_check)
                persist_stages(manifest)
            body_failed = (
                stage_state["body_enabled_snapshot"]
                and stage_state.get("body_status") not in ("done", "disabled")
            )
            if (
                agent_settings.get("agent_enabled")
                and agent_settings.get("agent_verify_enabled")
                and not body_failed
                and not manifest.get("body_quota_exceeded")
                and not interrupt_check()
            ):
                from app.agent_service import apply_agent_verification
                try:
                    verify_kwargs: dict[str, object] = {
                        "cancel_check": interrupt_check,
                        "write_manifest_file": False,
                        "auto_apply_fixes": True,
                    }
                    try:
                        vsig = inspect.signature(apply_agent_verification)
                        if "learned_out" in vsig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in vsig.parameters.values()
                        ):
                            verify_kwargs["learned_out"] = learned_pairs
                    except (TypeError, ValueError):
                        pass
                    manifest = apply_agent_verification(
                        manifest, agent_settings, **verify_kwargs,
                    )
                except EngineError:
                    if interrupt_check():
                        raise
                    manifest["verify_status"] = "skipped"
                    manifest["verify_error"] = "转写核验未完成"
                except Exception as exc:
                    if lease_lost.is_set() or isinstance(exc, _lease_lost_errors()):
                        lease_lost.set()
                        raise
                    if interrupt_check():
                        raise EngineError("cancelled", "作业已取消") from None
                    manifest["verify_status"] = "skipped"
                    manifest["verify_error"] = "转写核验未完成"
            if lease_lost.is_set():
                print(f"[worker] 租约已失效，干净中止 {job['id']}", flush=True)
                return
            verify_lease()
            if self.store.is_cancel_requested(job["id"]):
                raise queue_store.CancellationRequestedError("作业已请求取消，拒绝保存 manifest")
            manifest.update(stage_state)
            from app.agent_service import _write_manifest_file
            _write_manifest_file(manifest)
            if epoch is not None:
                self.store.save_manifest(manifest, worker_id=effective_worker_id, epoch=epoch)
            else:
                self.store.save_manifest(manifest, worker_id=effective_worker_id)
            if (manifest.get("title_status") == "done" and agent_settings.get("update_title_after_transcribe", True)
                    and manifest.get("source_title")):
                if epoch is not None:
                    self.store.set_source_title(
                        job["id"], str(manifest["source_title"]),
                        worker_id=effective_worker_id, epoch=epoch,
                    )
                else:
                    self.store.set_source_title(job["id"], str(manifest["source_title"]))
            if learned_pairs and self.settings_store is not None:
                from app.agent_service import record_learned_glossary
                record_learned_glossary(self.settings_store, learned_pairs)
            from engine.agent_client import settle_agent_stages
            billing_metadata = settle_agent_stages(settlements, success=True)
            if billing_metadata:
                try:
                    self.store.merge_settlement(manifest, billing_metadata, epoch=epoch)
                except queue_store.QueueStoreError:
                    print(f"[agent] 结算结果待账户同步 {job['id']}", flush=True)
            if agent_settings.get("delete_video_after_transcribe"):
                self._delete_downloaded_source(job["source_path"], agent_settings)
            if agent_settings.get("delete_process_files_after_transcribe"):
                self._delete_process_files(manifest)
            if (
                agent_settings.get("delete_source_after_translation")
                and manifest.get("agent_status") == "done"
                and manifest.get("body_status") == "done"
            ):
                self._delete_downloaded_source(job["source_path"], agent_settings)
            print(f"[worker] 完成 {job['id']}", flush=True)
        except _lease_lost_errors() as exc:
            lease_lost.set()
            print(f"[worker] 租约已失效，干净中止 {job['id']}: {exc}", flush=True)
        except queue_store.JobNotFoundError:
            # 用户已强制删除该任务：无需再写任何状态，直接静默收尾。
            print(f"[worker] {job['id']} 已从队列删除，停止处理", flush=True)
        except queue_store.CancellationRequestedError:
            if lease_lost.is_set():
                print(f"[worker] 租约已失效，干净中止 {job['id']}", flush=True)
                return
            mark_terminal(
                "cancelled",
                {"code": "cancelled", "message": "作业已取消"},
            )
            print(f"[worker] 已取消 {job['id']}", flush=True)
        except EngineError as e:
            if lease_lost.is_set():
                print(f"[worker] 租约已失效，干净中止 {job['id']}", flush=True)
                return
            if e.code == "model_missing":
                model = self.model or job["whisper_model"]
                self.store.requeue_interrupted(
                    job["id"], worker_id=effective_worker_id, epoch=epoch,
                    deferred={"code": "model_missing", "model": model,
                              "selected_model": agent_settings.get("whisper_model") or model,
                              "message": f"等待转写模型 {model}，准备好后自动继续"},
                )
                return
            # 先生 2026-11-16：停止信号触发的协作取消不是用户取消——任务
            # 置回 queued（不吃尝试次数），本次退出即排干、下次启动续跑。
            if (
                e.code == "cancelled"
                and self._stop
                and not self.store.is_cancel_requested(job["id"])
                and (
                    self.store.requeue_interrupted(job["id"], worker_id=effective_worker_id, epoch=epoch)
                    if epoch is not None
                    else self.store.requeue_interrupted(job["id"], worker_id=effective_worker_id)
                )
            ):
                print(f"[worker] 退出中断，任务返回队列 {job['id']}", flush=True)
                return
            status = "cancelled" if e.code == "cancelled" else classify_error(e.code)
            if status == "retryable" and job.get("attempts", 0) >= job.get("max_attempts", 3):
                status = "failed"
            mark_terminal(
                status,
                {"code": e.code, "message": e.message},
            )
            print(f"[worker] {status} {job['id']}: {e.code}: {e.message}", flush=True)
        except Exception as e:  # noqa: BLE001
            if lease_lost.is_set():
                print(f"[worker] 租约已失效，干净中止 {job['id']}", flush=True)
                return
            mark_terminal(
                "failed",
                {"code": "unexpected", "message": f"{type(e).__name__}: {e}"},
            )
            print(f"[worker] failed {job['id']}: {type(e).__name__}: {e}", flush=True)
        finally:
            if settlements:
                from engine.agent_client import settle_agent_stages
                billing_metadata = settle_agent_stages(settlements, success=False)
                if billing_metadata and not lease_lost.is_set():
                    try:
                        if epoch is not None:
                            self.store.set_stage_metadata(
                                job["id"], billing_metadata, worker_id=effective_worker_id, epoch=epoch,
                            )
                        else:
                            self.store.set_stage_metadata(
                                job["id"], billing_metadata, worker_id=effective_worker_id,
                            )
                    except (queue_store.JobNotFoundError, queue_store.QueueStateError, *_lease_lost_errors()):
                        pass

    def _heartbeat_loop(
        self,
        job_id: str,
        stop: threading.Event,
        worker_id: str | None = None,
        epoch: int | None = None,
        lease_lost: threading.Event | None = None,
    ) -> None:
        effective_worker_id = worker_id or self.worker_id
        interval = max(self.heartbeat_interval, 0.05)
        while not stop.wait(interval):
            try:
                if epoch is not None:
                    alive = self.store.heartbeat(job_id, effective_worker_id, epoch=epoch)
                else:
                    alive = self.store.heartbeat(job_id, effective_worker_id)
            except _lease_lost_errors():
                if lease_lost is not None:
                    lease_lost.set()
                return
            if not alive:
                if lease_lost is not None:
                    lease_lost.set()
                return

    @staticmethod
    def _delete_downloaded_source(source_path: str, settings: Mapping[str, object]) -> None:
        """Remove only a completed browser download; never delete imported media."""
        import sqlite3
        from contextlib import closing
        from engine.media_store import MediaStore, MediaStoreError, media_file_matches_record

        database_path = str(settings.get("database_path") or "")
        if not database_path or not settings.get("download_dir"):
            return
        try:
            candidate = Path(source_path)
            source = candidate.resolve(strict=True)
            if candidate.is_symlink() or source != candidate.absolute():
                return
            source.relative_to(Path(str(settings["download_dir"])).expanduser().resolve(strict=True))
            # A local import inside the download folder is not a managed download.
            uri = Path(database_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
                db.row_factory = sqlite3.Row
                record = db.execute(
                    """SELECT m.*,d.options FROM download_jobs d JOIN media m ON m.id=d.media_id
                       WHERE d.downloaded_path=? AND m.source_path=? LIMIT 1""",
                    (source_path, source_path),
                ).fetchone()
            if not record:
                return
            options = json.loads(record["options"])
            expected = options.get("download_content_sha256") or record["original_content_sha256"]
            if not expected or expected != record["content_sha256"]:
                return
            # Omit modified_ns to require an actual hash even for large files.
            before = source.stat()
            if not media_file_matches_record(source, {"content_sha256": expected, "size_bytes": record["size_bytes"]}):
                return
            after = source.stat()
            if (before.st_ino != after.st_ino or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_size != after.st_size or candidate.resolve(strict=True) != source or candidate.is_symlink()):
                return
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            return
        try:
            source.unlink()
            # Preserve library provenance while accurately reflecting removal.
            with closing(MediaStore(database_path)) as media:
                media.refresh_missing()
            print(f"[worker] 已删除已转译下载源文件: {source.name}", flush=True)
        except (OSError, sqlite3.Error, MediaStoreError) as exc:
            # Output is durable; cleanup must not turn successful work into failure.
            print(f"[worker] 删除下载源文件失败: {source.name}: {exc}", flush=True)

    @staticmethod
    def _delete_process_files(manifest: Mapping[str, object]) -> None:
        """Only remove an intermediate WAV. Drafts and sidecars remain backup assets."""
        raw_value = manifest.get("raw_path")
        final_value = manifest.get("final_path")
        if not raw_value:
            return
        try:
            raw = Path(str(raw_value)).expanduser()
            if raw.is_symlink() or not final_value or Path(str(final_value)).expanduser().is_symlink():
                return
            job_dir = raw.resolve().parent
            final = Path(str(final_value)).expanduser().resolve() if final_value else None
        except OSError:
            return
        if not job_dir.is_dir() or not final or not final.is_file():
            return
        try:
            if manifest.get("job_id") and job_dir.name != manifest["job_id"]:
                return
            if final.parent != job_dir or not final.read_text(encoding="utf-8-sig").strip():
                return
            original = Path(str(manifest["source_path"])).resolve() if manifest.get("source_path") else None
            candidate = job_dir / (raw.stem.removesuffix("_raw") + ".wav")
            if candidate in (raw, final, original) or candidate.is_symlink() or not candidate.is_file():
                return
            candidate.unlink()
            print(f"[worker] 已删除中间音频: {candidate.name}", flush=True)
        except (OSError, UnicodeError):
            return

    def step(self) -> bool:
        """领取并处理一条作业；队列空返回 False。"""
        _require_restore_ready(self.store.db_path, self.settings_store)
        self.store.recover_stale_jobs(self.lease_timeout)
        if not self._account_ready():
            return False
        job = self._claim_next(self.worker_id)
        if job is None:
            return False
        print(f"[worker] 领取 {job['id']} <- {job['source_path']}", flush=True)
        # 本地转写是长任务：期间系统休眠会无声挂起作业（用户视角=卡死）。
        # 持线程级执行锁覆盖整个 _run_job（识别→整理→落库）。
        with keep_awake(f"asr:{job['id']}"):
            self._run_job(job)
        return True

    def run_forever(self) -> None:
        self._install_signal_handlers()
        self._start_stop_watchers()
        print(
            f"[worker] 启动 id={self.worker_id} 并发={self.concurrency}，Ctrl+C 停止",
            flush=True,
        )
        if self.concurrency > 1:
            self._run_forever_concurrent()
            return
        max_poll = max(self.poll, min(self.poll * 4.0, 8.0))
        current_poll = self.poll
        while not self._stop:
            if self.step():
                current_poll = self.poll
            else:
                self._maybe_unload_idle_model()
                self._stop_event.wait(current_poll)
                current_poll = min(max_poll, current_poll * 1.5)
        print("[worker] 已停止", flush=True)

    def _run_forever_concurrent(self) -> None:
        """线程池并发：Condition 事件阻塞等待空闲槽位，为每个槽位分配独立 worker_id。"""
        from concurrent.futures import ThreadPoolExecutor

        free_slots = list(range(self.concurrency))
        active_jobs = 0
        max_poll = max(self.poll, min(self.poll * 4.0, 8.0))
        current_poll = self.poll

        def release_slot(slot_idx: int) -> None:
            nonlocal active_jobs
            with self._slot_cond:
                active_jobs = max(0, active_jobs - 1)
                free_slots.append(slot_idx)
                self._slot_cond.notify_all()

        def run_and_release(job: Job, slot_idx: int, slot_worker_id: str) -> None:
            try:
                print(f"[worker] 领取 {job['id']} ({slot_worker_id}) <- {job['source_path']}", flush=True)
                # 与 step() 同款防休眠；并发池里各线程各持各的线程级状态。
                with keep_awake(f"asr:{job['id']}"):
                    self._run_job(job, worker_id=slot_worker_id)
            except Exception:
                import traceback

                traceback.print_exc()
            finally:
                release_slot(slot_idx)

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            while not self._stop:
                with self._slot_cond:
                    while not self._stop and not free_slots:
                        self._slot_cond.wait()
                    if self._stop:
                        break
                    slot_idx = free_slots.pop(0)
                    active_jobs += 1
                try:
                    _require_restore_ready(self.store.db_path, self.settings_store)
                    self.store.recover_stale_jobs(self.lease_timeout)
                    if not self._account_ready():
                        release_slot(slot_idx)
                        with self._slot_cond:
                            is_idle = active_jobs == 0
                        if is_idle:
                            self._maybe_unload_idle_model()
                        self._stop_event.wait(current_poll)
                        current_poll = min(max_poll, current_poll * 1.5)
                        continue
                    slot_worker_id = f"{self.worker_id}-s{slot_idx}-{secrets.token_hex(3)}"
                    job = self._claim_next(slot_worker_id)
                except BaseException:
                    release_slot(slot_idx)
                    raise
                if job is None:
                    release_slot(slot_idx)
                    with self._slot_cond:
                        is_idle = active_jobs == 0
                    if is_idle:
                        self._maybe_unload_idle_model()
                    self._stop_event.wait(current_poll)
                    current_poll = min(max_poll, current_poll * 1.5)
                    continue
                current_poll = self.poll
                pool.submit(run_and_release, job, slot_idx, slot_worker_id)
        print("[worker] 已停止", flush=True)

    def _request_stop(self) -> None:
        self._stop = True
        self._stop_event.set()
        with self._slot_cond:
            self._slot_cond.notify_all()

    def _start_stop_watchers(self) -> None:
        """Listen for parent-managed stop signals without needing a console window."""
        if os.name != "nt":
            return
        # On Windows, venv launchers (.venv\Scripts\python.exe) spawn the real
        # interpreter as a child process, so process.pid in the parent equals
        # either our own PID (frozen EXE) or our immediate launcher PID (venv).
        pids = dict.fromkeys((os.getpid(), os.getppid()))
        event_names = [f"Local\\FoilPageWorkerStop-PID-{pid}" for pid in pids if pid > 0]
        if not event_names:
            return

        def _watch_windows_event() -> None:
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
            kernel.CreateEventW.restype = wintypes.HANDLE
            kernel.WaitForMultipleObjects.argtypes = [
                wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
            ]
            kernel.WaitForMultipleObjects.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.restype = wintypes.BOOL
            handles = [
                handle for name in event_names
                if (handle := kernel.CreateEventW(None, True, False, name))
            ]
            if not handles:
                return
            try:
                array = (wintypes.HANDLE * len(handles))(*handles)
                # bWaitAll=False, dwMilliseconds=INFINITE (0xFFFFFFFF)
                kernel.WaitForMultipleObjects(len(handles), array, False, 0xFFFFFFFF)
            finally:
                for handle in handles:
                    kernel.CloseHandle(handle)
            self._request_stop()

        threading.Thread(target=_watch_windows_event, name="worker-stop-event", daemon=True).start()

    def _install_signal_handlers(self) -> None:
        signals = [signal.SIGINT, signal.SIGTERM]
        sigbreak = getattr(signal, "SIGBREAK", None)
        if sigbreak is not None:
            signals.append(sigbreak)
        for stop_signal in signals:
            signal.signal(stop_signal, lambda *_: self._request_stop())


def _route_agent_logs_to_stdout() -> None:
    """Worker 进程不配置全局日志；保真降级等 agent 诊断行经 stdout 进入桌面端日志。"""
    target = logging.getLogger("shengjian.agent")
    if any(getattr(handler, "_worker_stdout", False) for handler in target.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler._worker_stdout = True
    target.addHandler(handler)
    target.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FoilPage 队列 worker")
    parser.add_argument("--db", default=None, help="已存在的 SQLite 数据库；默认沿用应用资料库")
    parser.add_argument("--model", default=None, help="显式覆盖作业 whisper 模型")
    parser.add_argument("--device", default=None, choices=["cpu", "cuda"], help="显式覆盖作业设备")
    parser.add_argument("--language", default=None, help="显式覆盖作业语言")
    parser.add_argument("--model-dir", default="", help="模型缓存根目录（空=HF 默认）")
    parser.add_argument("--settings-dir", default="", help="应用设置目录（验证登录并自动恢复队列）")
    parser.add_argument("--poll", type=float, default=2.0, help="空闲轮询间隔(秒)")
    parser.add_argument("--oneshot", action="store_true", help="只处理一条即退出")
    parser.add_argument("--worker-id", default="worker-0")
    parser.add_argument("--heartbeat", type=float, default=5.0, help="心跳间隔(秒)")
    parser.add_argument("--lease-timeout", type=float, default=300.0, help="租约超时(秒)")
    parser.add_argument("--concurrency", type=int, default=1, help="并发处理作业数（BYOK 默认高并发流水线，托管走订阅档位）")
    parser.add_argument("--asr-concurrency", type=int, default=0, help="语音识别并发上限（0=自动，默认<=2保护显存）")
    parser.add_argument("--probe-gpu", action="store_true", help="输出 CUDA 能力报告后退出")
    args = parser.parse_args(argv)
    _route_agent_logs_to_stdout()

    if args.probe_gpu:
        from engine.asr import probe_cuda

        print(json.dumps(probe_cuda(), ensure_ascii=False), flush=True)
        return 0

    settings_store = None
    settings: dict[str, object] = {}
    try:
        if args.settings_dir or not args.db:
            settings_store = SettingsStore(base_dir=args.settings_dir) if args.settings_dir else SettingsStore()
        if settings_store is not None:
            # Another process may still be publishing this set. Only the
            # application's exclusive startup can decide to roll it back.
            _require_restore_ready("", settings_store)
            settings = settings_store.load()
            preflight_library(settings_store, settings)
            selected = validate_storage_path(settings["database_path"])
            if args.db and validate_storage_path(Path(args.db).expanduser().resolve()) != selected:
                raise LibraryLocationError("Worker 数据库与应用记录的资料库位置不同，已停止启动")
            args.db = str(selected)
        else:
            _require_restore_ready(args.db)
        try:
            network_policy = service_http.worker_network_policy(os.environ)
        except ValueError as exc:
            raise SettingsError(str(exc)) from None
        database = validate_storage_path(Path(args.db).expanduser().resolve())
        if not database.is_file():
            raise LibraryLocationError("原资料库暂不可用，Worker 不会创建空库；请先启动 FoilPage")
        args.db = str(database)
    except (BackupRestoreError, LibraryLocationError, SettingsError, OSError) as exc:
        print(f"[worker] 无法启动: {exc}", file=sys.stderr, flush=True)
        return 2
    store = queue_store.QueueStore(args.db)
    try:
        w = Worker(
            store,
            model=args.model,
            device=args.device,
            language=args.language,
            model_dir=args.model_dir,
            worker_id=args.worker_id,
            poll=args.poll,
            heartbeat_interval=args.heartbeat,
            lease_timeout=args.lease_timeout,
            settings_store=settings_store,
            concurrency=args.concurrency,
            asr_concurrency=args.asr_concurrency,
            network_policy=network_policy,
        )
        if args.oneshot:
            w.step()
            return 0
        w.run_forever()
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
