# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Desktop translation and batch-processing lifecycle behind the Bridge."""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path


def _prefixed_ids(task_ids: list, prefix: str) -> list[str]:
    if not task_ids:
        return []
    return [t[len(prefix):] for t in task_ids if isinstance(t, str) and t.startswith(prefix)]


def _verification_inputs(manifest: dict) -> tuple:
    """Fingerprint the inputs that can be edited while the model is running."""
    inputs = []
    for key in ("raw_path", "final_path", "segments_path"):
        path = Path(manifest.get(key) or "").expanduser()
        if path.is_file():
            with path.open("rb") as stream:
                inputs.append(hashlib.file_digest(stream, "sha256").digest())
        else:
            inputs.append(None)
    return tuple(inputs)


class _DualLock:
    """Acquire two locks in a fixed order across repeated ``with`` blocks."""

    def __init__(self, first, second) -> None:
        self._first = first
        self._second = second

    def __enter__(self):
        self._first.acquire()
        if self._second is not None:
            try:
                self._second.acquire()
            except BaseException:
                self._first.release()
                raise
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._second is not None:
                self._second.release()
        finally:
            self._first.release()
        return False


class PostprocessBridgeMixin:
    def _get_busy_docs_lock(self) -> threading.Lock:
        lock = self.__dict__.get("_busy_docs_lock")
        if lock is None:
            lock = threading.Lock()
            self.__dict__["_busy_docs_lock"] = lock
        return lock

    @property
    def _batch_agent(self) -> dict:
        return self.__dict__.get("_batch_agent_state", {})

    @_batch_agent.setter
    def _batch_agent(self, value: dict) -> None:
        with self._get_busy_docs_lock():
            self.__dict__["_batch_agent_state"] = value

    @property
    def _translation(self) -> dict:
        return self.__dict__.get("_translation_state", {})

    @_translation.setter
    def _translation(self, value: dict) -> None:
        with self._get_busy_docs_lock():
            self.__dict__["_translation_state"] = value

    @property
    def _distill(self) -> dict:
        return self.__dict__.get("_distill_state", {})

    @_distill.setter
    def _distill(self, value: dict) -> None:
        with self._get_busy_docs_lock():
            self.__dict__["_distill_state"] = value

    @property
    def _verify(self) -> dict:
        return self.__dict__.get("_verify_state", {})

    @_verify.setter
    def _verify(self, value: dict) -> None:
        with self._get_busy_docs_lock():
            self.__dict__["_verify_state"] = value

    @property
    def _synthesis(self) -> dict:
        return self.__dict__.get("_synthesis_state", {})

    @_synthesis.setter
    def _synthesis(self, value: dict) -> None:
        with self._get_busy_docs_lock():
            self.__dict__["_synthesis_state"] = value

    def _publish_result(self, updated: dict, prefix: str) -> None:
        # Caller holds both publication locks. Model work runs outside those
        # locks, so another tab may already have published a newer result.
        current = self.controller.queue.get_manifest(updated["job_id"])
        if not current or current.get("text_outputs_cleared") or any(
            current.get(key) != updated.get(key) for key in ("raw_path", "final_path", "segments_path")
        ):
            raise RuntimeError("文稿来源已变更，请重新执行")
        current.update((key, value) for key, value in updated.items() if key.startswith(prefix))
        self.controller.queue.replace_manifest(current)

    def _init_postprocessing(self, postprocess_store) -> None:
        from engine.postprocess_store import PostprocessStore

        self._postprocess = postprocess_store if postprocess_store is not None else PostprocessStore()
        self._busy_docs_lock = threading.Lock()
        self._recover_postprocess()
        self._postprocess_stop = threading.Event()
        self._postprocess_threads: list[threading.Thread] = []
        self._postprocess_closed = False
        self._batch_agent = self._postprocess.latest("batch") or {
            "running": False, "done": 0, "skipped": 0, "failed": 0, "errors": [], "message": "",
        }
        self._translation: dict = self._postprocess.latest("translation") or {
            "running": False, "task_id": "", "status": "", "error": "", "lang": "",
        }
        self._translation_failures: dict[str, str] = {}
        self._distill: dict = self._postprocess.latest("distill") or {
            "running": False, "task_id": "", "status": "", "error": "", "mode": "", "target_chars": 0,
        }
        self._distill_failures: dict[str, str] = {}
        self._verify: dict = self._postprocess.latest("verify") or {
            "running": False, "task_id": "", "status": "", "error": "", "verdict": "", "score": 0,
        }
        self._verify_failures: dict[str, str] = {}
        self._synthesis: dict = {
            "running": False, "run_id": "", "status": "", "mode": "", "doc_count": 0,
            "title": "", "markdown": "", "source_titles": [], "model": "", "error": "",
        }

    def _recover_postprocess(self) -> None:
        # Publishing the manifest can finish just before the desktop exits.
        # Its run identity proves delivery even if the receipt was not updated.
        for pending in self._postprocess.unfinished("translation"):
            manifest = self.controller.queue.get_manifest(pending["subject"])
            if (isinstance(manifest, dict) and manifest.get("translation_run_id") == pending["run_id"]
                    and all(Path(str(manifest.get(key) or "")).is_file()
                            for key in ("translation_path", "translation_segments_path"))):
                self._postprocess.update(pending["run_id"], running=False, status="done", error="",
                                         code="", retryable=False, lang=manifest.get("translation_lang", ""))
        for pending in self._postprocess.unfinished("distill"):
            manifest = self.controller.queue.get_manifest(pending["subject"])
            if (isinstance(manifest, dict) and manifest.get("distill_run_id") == pending["run_id"]
                    and Path(str(manifest.get("distill_path") or "")).is_file()):
                self._postprocess.update(
                    pending["run_id"], running=False, status="done", error="",
                    code="", retryable=False, mode=str(manifest.get("distill_mode") or ""),
                )
        for pending in self._postprocess.unfinished("verify"):
            manifest = self.controller.queue.get_manifest(pending["subject"])
            if (isinstance(manifest, dict) and manifest.get("verify_run_id") == pending["run_id"]
                    and manifest.get("verify_status") == "done"):
                issues = list(manifest.get("verify_issues") or [])
                self._postprocess.update(
                    pending["run_id"], running=False, status="done", error="",
                    code="", retryable=False,
                    verdict=str(manifest.get("verify_verdict") or ""),
                    score=int(manifest.get("verify_score") or 0),
                    issue_count=len(issues),
                    summary=str(manifest.get("verify_summary") or ""),
                    checked_at=str(manifest.get("verify_checked_at") or ""),
                )
        if self._restore_entry_error() is None:
            self._postprocess.interrupt_running()


    def _register_postprocess_thread(self, thread: threading.Thread) -> None:
        self._postprocess_threads = [t for t in self._postprocess_threads if t.is_alive()]
        self._postprocess_threads.append(thread)

    def close_postprocessing(self) -> None:
        with self._lock:
            if self._postprocess_closed:
                return
            self._postprocess_stop.set()
            threads = list(self._postprocess_threads)
            accepted = bool(
                self._translation.get("running")
                or self._batch_agent.get("running")
                or self._distill.get("running")
                or self._verify.get("running")
                or self._synthesis.get("running")
            )
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=2)
        if self._restore_entry_error() is None:
            self._postprocess.interrupt_running()
        if (not accepted or threads) and not any(thread.is_alive() for thread in threads):
            self._postprocess.close()
            self._postprocess_closed = True


    def translate_text(self, task_id: str, direction: str = "auto") -> dict:
        """对单篇已完成文本发起中英翻译（先生 2026-10-25）。

        托管模式计费搭既有 body 阶段积分；BYOK 走用户自配 API。同一时间仅
        一个翻译在跑，进度经 get_translation_status 轮询。
        """
        with self._lock:
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再翻译"}
            bare = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else task_id
            if not isinstance(bare, str) or not bare:
                return {"ok": False, "error": "任务不存在"}
            if direction not in ("auto", "zh-en", "en-zh"):
                return {"ok": False, "error": "翻译方向无效"}
            job = self.controller.queue.get_job(bare)
            if job is None or job.get("status") != "done":
                return {"ok": False, "error": "只有已完成的文本才能翻译"}
            manifest = self.controller.queue.get_manifest(bare)
            if not manifest or not (manifest.get("final_path") or manifest.get("raw_path")):
                return {"ok": False, "error": "未找到可翻译的文本"}
            settings = self.controller.settings
            if not settings.get("agent_enabled"):
                return {"ok": False, "error": "请先在设置 - 整理与转译中启用 Agent 转译"}
            if settings.get("agent_billing_mode") == "hosted":
                if self._work_entry_error() is not None:
                    return {"ok": False, "code": "login_required", "error": "云端托管 AI 需要先登录 FoilPage 账号；也可在「设置 → 文本整理」改用自带密钥（BYOK）"}
                if not self.get_subscription_status().get("hosted_agent_ready"):
                    return {"ok": False, "error": "云端托管暂不可用或积分不足，请前往「订阅」页检查余额，或改用自带密钥（BYOK）"}
            elif not str(settings.get("agent_api_key") or "").strip():
                return {"ok": False, "error": "请先在设置 - 整理与转译中配置 API Key"}
            if self._translation.get("running"):
                return {"ok": False, "error": "已有翻译进行中，请稍候"}
            if self._batch_agent.get("running") and f"job:{bare}" in self._batch_agent.get("task_ids", []):
                return {"ok": False, "error": "该文稿正在批量整理，请结束后再翻译"}
            self._translation_failures.pop(bare, None)
            self._translation = self._postprocess.start("translation", bare, {
                "task_id": bare, "direction": direction, "error": "", "lang": "",
            })
            run_id = self._translation["run_id"]
        thread = threading.Thread(
            target=self._translation_worker, args=(bare, direction, run_id), daemon=True,
            name=f"translate-{bare}",
        )
        with self._lock:
            if self._postprocess_stop.is_set():
                self._postprocess.interrupt_running()
                return {"ok": False, "error": "应用正在退出，请重新打开后再翻译"}
            thread.start()
            self._register_postprocess_thread(thread)
        return {"ok": True, "started": True, "run_id": run_id}


    def get_translation_status(self, task_id: str) -> dict:
        bare = task_id.removeprefix("job:") if isinstance(task_id, str) else ""
        with self._lock:
            manifest = self.controller.queue.get_manifest(bare) if bare else None
            previous_failure = self._translation_failures.get(bare)
            if bare and self._translation.get("task_id") == bare:
                state = dict(self._translation)
            else:
                state = self._postprocess.latest("translation", bare) or {
                    "running": False, "task_id": bare, "status": "failed" if previous_failure else "",
                    "error": previous_failure or "", "lang": ""}
        if manifest and manifest.get("translation_status") == "done":
            state.update({
                "lang": str(manifest.get("translation_lang") or ""),
                "direction": str(manifest.get("translation_direction") or ""),
                "has_translation": self._translation_exists(manifest),
            })
            if not state["status"]:
                state["status"] = "done"
        return state


    @staticmethod
    def _translation_exists(manifest: dict) -> bool:
        artifact = manifest.get("translation_path")
        return manifest.get("translation_status") == "done" and bool(
            artifact and Path(artifact).expanduser().is_file()
        )


    def _record_translation(self, run_id: str, **changes) -> dict:
        value = self._postprocess.update(run_id, **changes)
        # A published run may still be settling while the user starts another.
        if self._translation.get("run_id") == run_id:
            self._translation = value
        return value


    def _translation_worker(self, job_id: str, direction: str, run_id: str = "") -> None:
        from app.translation_service import discard_translation, settle_agent_stages, translate_article

        settlements: list = []
        settings = dict(self.controller.settings)
        with self._lock:
            if not run_id:
                self._translation = self._postprocess.start("translation", job_id, {
                    "task_id": job_id, "direction": direction, "error": "", "lang": "",
                })
                run_id = self._translation["run_id"]
        settings["_agent_operation_id"] = f"translate:{run_id}"
        settings["_translation_run_id"] = run_id
        settings["_cancel_check"] = self._postprocess_stop.is_set
        settings["_translation_checkpoint"] = lambda **values: self._postprocess.update(run_id, **values)
        settings["_agent_stage_settlements"] = settlements
        if settings.get("agent_billing_mode") == "hosted":
            from engine.device import device_id
            settings["_agent_device_id"] = device_id(str(self.settings_store.base_dir))
        updated = None
        published = False
        try:
            with self._lock:
                manifest = self.controller.queue.get_manifest(job_id)
            if not manifest:
                raise RuntimeError("任务不存在")
            updated = translate_article(manifest, settings, direction)
            with _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)):
                if self._postprocess_stop.is_set():
                    raise RuntimeError("应用退出中，翻译已中断，可重新执行")
                if self._restore_entry_error() is not None:
                    raise RuntimeError("备份恢复尚未完成")
                if source_revision := updated.get("translation_source_revision"):
                    source_path = Path(str(updated.get(f"{updated['translation_source_tab']}_path") or ""))
                    current = source_path.read_text(encoding="utf-8")
                    if hashlib.sha256(current.encode("utf-8")).hexdigest() != source_revision:
                        raise RuntimeError("翻译期间原文已修改，请重新翻译当前版本")
                self._publish_result(updated, "translation_")
                published = True
                self._record_translation(run_id, running=False, status="done",
                    error="", code="", retryable=False, lang=str(updated.get("translation_lang") or ""))
            settle_agent_stages(settlements, success=True)
            discard_translation(manifest)
            with self._lock:
                self._translation_failures.pop(job_id, None)
                self._record_translation(run_id, running=False, status="done",
                    error="", code="", retryable=False, lang=str(updated.get("translation_lang") or ""))
                title_hint = str((self.controller.queue.get_job(job_id) or {}).get("source_title") or "文稿")
            self._emit_notification(
                "文稿翻译完成", title_hint,
                kind="translation", task_id=f"job:{job_id}", failed=False,
                target_view="library", target_tab="translation", system_category="postprocess",
            )
        except Exception as exc:  # 失败不落 manifest，保留上一次的可用译文
            if updated is not None and not published:
                discard_translation(updated)
            if settlements:
                settle_agent_stages(settlements, success=False)
            message = str(getattr(exc, "message", "") or exc)[:300] or "翻译失败"
            with self._lock:
                self._translation_failures[job_id] = message
                self._record_translation(run_id, running=False, status="failed",
                    error=message, retryable=True, lang="")
            if not self._postprocess_stop.is_set():
                self._emit_notification(
                    "文稿翻译失败", message,
                    kind="translation", task_id=f"job:{job_id}", failed=True,
                    target_view="library", target_tab="final", system_category="postprocess",
                )


    @staticmethod
    def _distill_exists(manifest: dict) -> bool:
        artifact = manifest.get("distill_path")
        return manifest.get("distill_status") == "done" and bool(
            artifact and Path(artifact).expanduser().is_file()
        )

    def _record_distill(self, run_id: str, **changes) -> dict:
        value = self._postprocess.update(run_id, **changes)
        if self._distill.get("run_id") == run_id:
            self._distill = value
        return value

    def distill_text(
        self,
        task_id: str,
        mode: str = "essence",
        target_chars: int = 0,
        profile: str = "",
        instruction: str = "",
        selection: str | None = None,
    ) -> dict:
        """Secondary AI distillation (essence extraction or target-length rewrite).

        Runs directly on saved transcript/article text without needing the
        original video file, storing output in an independent tab without
        overwriting the main edited draft.
        """
        from app.distill_service import MAX_TARGET_CHARS, MIN_TARGET_CHARS, VALID_DISTILL_MODES

        with self._lock:
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再执行"}
            bare = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else task_id
            if not isinstance(bare, str) or not bare:
                return {"ok": False, "error": "任务不存在"}
            if mode not in VALID_DISTILL_MODES:
                return {"ok": False, "error": "提炼/改写模式无效"}
            resolved_chars = 0
            if mode == "rewrite_length":
                try:
                    resolved_chars = int(target_chars)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "目标字数必须是整数"}
                if resolved_chars < MIN_TARGET_CHARS or resolved_chars > MAX_TARGET_CHARS:
                    return {"ok": False, "error": f"目标字数需在 {MIN_TARGET_CHARS}–{MAX_TARGET_CHARS} 字之间"}
            clean_profile = str(profile or "").strip()
            valid_profiles = {"", "auto", "emotional_copy", "consulting", "knowledge"}
            if clean_profile and clean_profile not in valid_profiles and not clean_profile.startswith("custom:"):
                return {"ok": False, "error": "写作风格无效"}
            clean_instruction = str(instruction or "").strip()[:300]
            if selection is not None and (not isinstance(selection, str) or not selection.strip()):
                return {"ok": False, "error": "请重新选择要提炼的文字"}
            job = self.controller.queue.get_job(bare)
            if job is None or job.get("status") != "done":
                return {"ok": False, "error": "只有已完成的文稿才能提炼或改写"}
            manifest = self.controller.queue.get_manifest(bare)
            if not manifest or not (manifest.get("raw_path") or manifest.get("segments_path") or manifest.get("final_path")):
                return {"ok": False, "error": "未找到可用的文稿文本"}
            settings = self.controller.settings
            if not settings.get("agent_enabled"):
                return {"ok": False, "error": "请先在设置 - 文本整理中启用 AI 整理"}
            if settings.get("agent_billing_mode") == "hosted":
                if self._work_entry_error() is not None:
                    return {"ok": False, "code": "login_required", "error": "云端托管 AI 需要先登录 FoilPage 账号；也可在「设置 → 文本整理」改用自带密钥（BYOK）"}
                if not self.get_subscription_status().get("hosted_agent_ready"):
                    return {"ok": False, "error": "云端托管暂不可用或积分不足，请前往「订阅」页检查余额，或改用自带密钥（BYOK）"}
            elif not str(settings.get("agent_api_key") or "").strip():
                return {"ok": False, "error": "请先在设置 - 文本整理中配置 API Key"}
            if self._distill.get("running"):
                return {"ok": False, "error": "已有 AI 提炼/改写正在进行，请稍候"}
            if self._batch_agent.get("running") and f"job:{bare}" in self._batch_agent.get("task_ids", []):
                return {"ok": False, "error": "该文稿正在批量整理，请结束后再操作"}
            self._distill_failures.pop(bare, None)
            self._distill = self._postprocess.start("distill", bare, {
                "task_id": bare, "mode": mode, "target_chars": resolved_chars,
                "profile": clean_profile, "error": "",
            })
            run_id = self._distill["run_id"]
        thread = threading.Thread(
            target=self._distill_worker,
            args=(bare, mode, resolved_chars, clean_profile, clean_instruction, run_id, selection),
            daemon=True,
            name=f"distill-{bare}",
        )
        with self._lock:
            if self._postprocess_stop.is_set():
                self._postprocess.interrupt_running()
                return {"ok": False, "error": "应用正在退出，请重新打开后再执行"}
            thread.start()
            self._register_postprocess_thread(thread)
        return {"ok": True, "started": True, "run_id": run_id}

    def get_distill_status(self, task_id: str) -> dict:
        bare = task_id.removeprefix("job:") if isinstance(task_id, str) else ""
        with self._lock:
            manifest = self.controller.queue.get_manifest(bare) if bare else None
            previous_failure = self._distill_failures.get(bare)
            if bare and self._distill.get("task_id") == bare:
                state = dict(self._distill)
            else:
                state = self._postprocess.latest("distill", bare) or {
                    "running": False, "task_id": bare, "status": "failed" if previous_failure else "",
                    "error": previous_failure or "", "mode": "", "target_chars": 0,
                }
        if manifest and manifest.get("distill_status") == "done":
            raw_chars = str(manifest.get("distill_target_chars") or "")
            state.update({
                "mode": str(manifest.get("distill_mode") or state.get("mode") or ""),
                "target_chars": int(raw_chars) if raw_chars.isdigit() else 0,
                "has_distill": self._distill_exists(manifest),
            })
            if not state["status"]:
                state["status"] = "done"
        return state

    def _distill_worker(
        self,
        job_id: str,
        mode: str,
        target_chars: int,
        profile: str,
        instruction: str,
        run_id: str = "",
        selection: str | None = None,
    ) -> None:
        from app.distill_service import (
            _resolve_source_text,
            discard_distill,
            distill_article,
            prune_overflow_distill_files,
            settle_agent_stages,
        )

        settlements: list = []
        settings = dict(self.controller.settings)
        with self._lock:
            if not run_id:
                self._distill = self._postprocess.start("distill", job_id, {
                    "task_id": job_id, "mode": mode, "target_chars": target_chars,
                    "profile": profile, "error": "",
                })
                run_id = self._distill["run_id"]
        settings["_agent_operation_id"] = f"distill:{run_id}"
        settings["_distill_run_id"] = run_id
        settings["_cancel_check"] = self._postprocess_stop.is_set
        settings["_distill_checkpoint"] = lambda **values: self._postprocess.update(run_id, **values)
        settings["_agent_stage_settlements"] = settlements
        if settings.get("agent_billing_mode") == "hosted":
            from engine.device import device_id
            settings["_agent_device_id"] = device_id(str(self.settings_store.base_dir))
        updated = None
        published = False
        try:
            with self._lock:
                manifest = self.controller.queue.get_manifest(job_id)
            if not manifest:
                raise RuntimeError("任务不存在")
            updated = distill_article(
                manifest, settings,
                mode=mode, target_chars=target_chars, profile=profile, instruction=instruction,
                selection=selection,
            )
            with _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)):
                if self._postprocess_stop.is_set():
                    raise RuntimeError("应用退出中，AI 提炼/改写已中断，可重新执行")
                if self._restore_entry_error() is not None:
                    raise RuntimeError("备份恢复尚未完成")
                if revision := updated.get("distill_source_revision"):
                    tab, text, _ = _resolve_source_text(manifest)
                    if tab != updated["distill_source_tab"] or hashlib.sha256(text.encode("utf-8")).hexdigest() != revision:
                        raise RuntimeError("提炼期间原文已修改，请重新提炼当前版本")
                self._publish_result(updated, "distill_")
                published = True
                self._record_distill(
                    run_id, running=False, status="done", error="", code="",
                    retryable=False, mode=mode, target_chars=target_chars,
                )
            settle_agent_stages(settlements, success=True)
            prune_overflow_distill_files(manifest, list(updated.get("distill_versions") or []))
            with self._lock:
                self._distill_failures.pop(job_id, None)
                self._record_distill(
                    run_id, running=False, status="done", error="", code="",
                    retryable=False, mode=mode, target_chars=target_chars,
                )
                title_hint = str((self.controller.queue.get_job(job_id) or {}).get("source_title") or "文稿")
            label = "AI 改写完成" if mode == "rewrite_length" else "精华提炼完成"
            self._emit_notification(
                label, title_hint,
                kind="distill", task_id=f"job:{job_id}", failed=False,
                target_view="library", target_tab="distill", system_category="postprocess",
            )
        except Exception as exc:
            if updated is not None and not published:
                discard_distill(updated)
            if settlements:
                settle_agent_stages(settlements, success=False)
            message = str(getattr(exc, "message", "") or exc)[:300] or "AI 提炼/改写失败"
            with self._lock:
                self._distill_failures[job_id] = message
                self._record_distill(
                    run_id, running=False, status="failed",
                    error=message, retryable=True, mode=mode, target_chars=target_chars,
                )
            if not self._postprocess_stop.is_set():
                self._emit_notification(
                    "AI 提炼/改写失败", message,
                    kind="distill", task_id=f"job:{job_id}", failed=True,
                    target_view="library", target_tab="final", system_category="postprocess",
                )


    def _record_verify(self, run_id: str, **changes) -> dict:
        value = self._postprocess.update(run_id, **changes)
        if self._verify.get("run_id") == run_id:
            self._verify = value
        return value

    def verify_transcript_text(self, task_id: str) -> dict:
        """Run an on-demand Agent secondary verification pass on a completed document."""
        with self._lock:
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再核验"}
            bare = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else task_id
            if not isinstance(bare, str) or not bare:
                return {"ok": False, "error": "任务不存在"}
            job = self.controller.queue.get_job(bare)
            if job is None or job.get("status") != "done":
                return {"ok": False, "error": "只有已完成的文稿才能执行转写核验"}
            manifest = self.controller.queue.get_manifest(bare)
            if not manifest or not (manifest.get("raw_path") or manifest.get("segments_path") or manifest.get("final_path")):
                return {"ok": False, "error": "未找到可供核验的文稿文本"}
            settings = self.controller.settings
            if not settings.get("agent_enabled"):
                return {"ok": False, "error": "请先在设置 - 文本整理中启用 AI 整理"}
            if settings.get("agent_billing_mode") == "hosted":
                if self._work_entry_error() is not None:
                    return {"ok": False, "code": "login_required", "error": "云端托管 AI 需要先登录 FoilPage 账号；也可在「设置 → 文本整理」改用自带密钥（BYOK）"}
                if not self.get_subscription_status().get("hosted_agent_ready"):
                    return {"ok": False, "error": "云端托管暂不可用或积分不足，请前往「订阅」页检查余额，或改用自带密钥（BYOK）"}
            elif not str(settings.get("agent_api_key") or "").strip():
                return {"ok": False, "error": "请先在设置 - 文本整理中配置 API Key"}
            if self._verify.get("running"):
                return {"ok": False, "error": "已有转写核验正在进行，请稍候"}
            if self._batch_agent.get("running") and f"job:{bare}" in self._batch_agent.get("task_ids", []):
                return {"ok": False, "error": "该文稿正在批量整理，请结束后再核验"}
            self._verify_failures.pop(bare, None)
            self._verify = self._postprocess.start("verify", bare, {
                "task_id": bare, "verdict": "", "score": 0, "issue_count": 0, "summary": "", "error": "",
            })
            run_id = self._verify["run_id"]
        thread = threading.Thread(
            target=self._verify_worker,
            args=(bare, run_id),
            daemon=True,
            name=f"verify-{bare}",
        )
        with self._lock:
            if self._postprocess_stop.is_set():
                self._postprocess.interrupt_running()
                return {"ok": False, "error": "应用正在退出，请重新打开后再核验"}
            thread.start()
            self._register_postprocess_thread(thread)
        return {"ok": True, "started": True, "run_id": run_id}

    def get_verify_status(self, task_id: str) -> dict:
        bare = task_id.removeprefix("job:") if isinstance(task_id, str) else ""
        with self._lock:
            manifest = self.controller.queue.get_manifest(bare) if bare else None
            previous_failure = self._verify_failures.get(bare)
            if bare and self._verify.get("task_id") == bare:
                state = dict(self._verify)
            else:
                state = self._postprocess.latest("verify", bare) or {
                    "running": False, "task_id": bare,
                    "status": "failed" if previous_failure else "",
                    "error": previous_failure or "", "verdict": "", "score": 0, "summary": "",
                }
        if manifest and manifest.get("verify_status") == "done":
            issues = list(manifest.get("verify_issues") or [])
            state.update({
                "verdict": str(manifest.get("verify_verdict") or ""),
                "score": int(manifest.get("verify_score") or 0),
                "summary": str(manifest.get("verify_summary") or ""),
                "issues": issues,
                "issue_count": len(issues),
                "checked_at": str(manifest.get("verify_checked_at") or ""),
                "model": str(manifest.get("verify_model") or ""),
            })
            if not state["status"]:
                state["status"] = "done"
        return state

    def resolve_verify_issue(
        self,
        task_id: str,
        issue_index: int = -1,
        action: str = "dismiss",
        replacement: str = "",
    ) -> dict:
        """Apply a suggested fix to final.md or dismiss verified doubt items."""
        from engine.agent_client import _DOUBT_SECTION_RE, has_doubt_section, prune_doubt_item

        mode = str(action or "dismiss").strip().lower()
        if mode not in ("apply", "dismiss", "dismiss_all"):
            return {"ok": False, "error": "不支持的存疑处理方式"}
        bare = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else str(task_id or "").strip()
        if not bare:
            return {"ok": False, "error": "任务不存在"}
        with _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)):
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再操作"}
            if self._verify.get("running") and self._verify.get("task_id") == bare:
                return {"ok": False, "error": "该文稿正在核验，请完成后再处理"}
            if self._batch_agent.get("running") and f"job:{bare}" in self._batch_agent.get("task_ids", []):
                return {"ok": False, "error": "该文稿正在批量整理，请结束后再处理"}
            manifest = self.controller.queue.get_manifest(bare)
            if not manifest or manifest.get("verify_status") != "done":
                return {"ok": False, "error": "当前文稿没有可处理的核验记录"}
            issues = [dict(item) for item in (manifest.get("verify_issues") or []) if isinstance(item, dict)]
            updated_text: str | None = None
            new_revision: str | None = None
            replaced_count = 0

            if mode == "dismiss_all":
                remaining: list[dict] = []
            else:
                if not isinstance(issue_index, int) or isinstance(issue_index, bool) or not (0 <= issue_index < len(issues)):
                    return {"ok": False, "error": "该存疑条目不存在或已处理"}
                if mode == "apply":
                    target = issues[issue_index]
                    quote = str(target.get("quote") or "").strip()
                    new_val = str(replacement or target.get("replacement") or "").strip()
                    if not quote or not new_val or quote == new_val:
                        return {"ok": False, "error": "该条目缺少可直接替换的建议文本"}
                    try:
                        current = self.controller.read_document_text(bare, "final")
                    except Exception as exc:  # noqa: BLE001 - bridge returns user-safe errors
                        return {"ok": False, "error": str(exc)}
                    current_text = str(current["text"])
                    doubt_match = _DOUBT_SECTION_RE.search(current_text)
                    body_part = current_text[:doubt_match.start()] if doubt_match else current_text
                    doubt_part = current_text[doubt_match.start():] if doubt_match else ""
                    if quote not in body_part:
                        return {
                            "ok": False,
                            "code": "quote_not_found",
                            "error": "整理稿正文中未找到对应片段，可能已手动修改",
                        }
                    replaced_count = body_part.count(quote)
                    recombined = body_part.replace(quote, new_val) + doubt_part
                    new_text = prune_doubt_item(recombined, quote)
                    try:
                        write_res = self.controller.update_document_text(
                            bare, "final", new_text, expected_revision=current["revision"],
                        )
                    except Exception as exc:  # noqa: BLE001 - bridge returns user-safe errors
                        return {"ok": False, "error": str(exc)}
                    self._invalidate_preview_cache(write_res.get("path"))
                    updated_text = new_text
                    new_revision = str(write_res.get("revision") or "")
                    try:
                        if self.controller.settings.get("asr_glossary_enabled", True):
                            from engine.glossary import record_glossary_corrections
                            merged, changed = record_glossary_corrections(
                                self.controller.settings.get("asr_glossary"),
                                [(quote, new_val)],
                                source="auto",
                            )
                            if changed > 0:
                                self.controller.save_settings({"asr_glossary": merged})
                    except Exception:
                        pass
                remaining = [item for idx, item in enumerate(issues) if idx != issue_index]

            manifest["verify_issues"] = remaining
            if not remaining:
                manifest["verify_verdict"] = "pass"
                manifest["verify_score"] = max(int(manifest.get("verify_score") or 0), 95)
                manifest["verify_summary"] = "所有核验存疑项均已确认处理完毕。"
            else:
                manifest["verify_summary"] = f"剩余 {len(remaining)} 处待确认问题，建议重点抽查。"
            try:
                self.controller.queue.replace_manifest(manifest)
            except Exception as exc:  # noqa: BLE001 - bridge returns user-safe errors
                return {"ok": False, "error": str(exc)}
            if self._verify.get("task_id") == bare and not self._verify.get("running"):
                self._verify = {
                    **self._verify,
                    "verdict": str(manifest.get("verify_verdict") or "pass"),
                    "score": int(manifest.get("verify_score") or 95),
                    "issue_count": len(remaining),
                    "summary": str(manifest.get("verify_summary") or ""),
                }
            result: dict = {
                "ok": True,
                "task_id": f"job:{bare}",
                "verify_status": str(manifest.get("verify_status") or "done"),
                "verify_verdict": str(manifest.get("verify_verdict") or "pass"),
                "verify_score": int(manifest.get("verify_score") or 95),
                "verify_summary": str(manifest.get("verify_summary") or ""),
                "verify_issues": remaining,
                "issue_count": len(remaining),
            }
            if updated_text is not None:
                result["text"] = updated_text
                result["revision"] = new_revision
                result["replaced_count"] = replaced_count
                result["has_doubt_section"] = has_doubt_section(updated_text)
            return result

    def strip_doubt_section(self, task_id: str) -> dict:
        """Remove a resolved trailing ## 存疑 checklist from final.md."""
        from engine.agent_client import strip_doubt_section_text

        bare = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else str(task_id or "").strip()
        if not bare:
            return {"ok": False, "error": "任务不存在"}
        with _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)):
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再操作"}
            if self._batch_agent.get("running") and f"job:{bare}" in self._batch_agent.get("task_ids", []):
                return {"ok": False, "error": "该文稿正在批量整理，请结束后再操作"}
            try:
                current = self.controller.read_document_text(bare, "final")
            except Exception as exc:  # noqa: BLE001 - bridge returns user-safe errors
                return {"ok": False, "error": str(exc)}
            cleaned, removed = strip_doubt_section_text(str(current["text"]))
            revision = str(current["revision"])
            if removed:
                try:
                    write_res = self.controller.update_document_text(
                        bare, "final", cleaned, expected_revision=revision,
                    )
                except Exception as exc:  # noqa: BLE001 - bridge returns user-safe errors
                    return {"ok": False, "error": str(exc)}
                self._invalidate_preview_cache(write_res.get("path"))
                revision = str(write_res.get("revision") or revision)
            return {
                "ok": True,
                "task_id": f"job:{bare}",
                "removed": removed,
                "text": cleaned,
                "revision": revision,
                "has_doubt_section": False,
            }

    def batch_clear_doubts(self, task_ids: list[str]) -> dict:
        """Batch-dismiss verification warnings and strip trailing ## 存疑 sections."""
        from engine.agent_client import strip_doubt_section_text

        if not isinstance(task_ids, list) or not task_ids or len(task_ids) > 500:
            return {"ok": False, "error": "请选择要处理的文稿（单次最多 500 篇）"}
        bare_ids: list[str] = []
        for raw in task_ids:
            if not isinstance(raw, str):
                continue
            cleaned = raw[4:] if raw.startswith("job:") else ("" if raw.startswith("dl:") else raw.strip())
            if cleaned:
                bare_ids.append(cleaned)
        bare_ids = list(dict.fromkeys(bare_ids))
        if not bare_ids:
            return {"ok": False, "error": "请选择要处理的文稿"}
        with _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)):
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再操作"}
            updated_ids: list[str] = []
            stripped = 0
            skipped = 0
            active_batch = (
                set(self._batch_agent.get("task_ids", []))
                if self._batch_agent.get("running")
                else set()
            )
            active_verify = self._verify.get("task_id") if self._verify.get("running") else ""
            for bare in bare_ids:
                if bare == active_verify or f"job:{bare}" in active_batch:
                    skipped += 1
                    continue
                did_change = False
                manifest = self.controller.queue.get_manifest(bare)
                if manifest and manifest.get("verify_status") == "done" and (
                    manifest.get("verify_issues") or manifest.get("verify_verdict") in ("warning", "fail")
                ):
                    manifest = dict(manifest)
                    manifest["verify_issues"] = []
                    manifest["verify_verdict"] = "pass"
                    manifest["verify_score"] = max(int(manifest.get("verify_score") or 0), 95)
                    manifest["verify_summary"] = "所有核验存疑项均已确认处理完毕。"
                    try:
                        self.controller.queue.replace_manifest(manifest)
                        did_change = True
                        if self._verify.get("task_id") == bare and not self._verify.get("running"):
                            self._verify = {
                                **self._verify,
                                "verdict": "pass",
                                "score": int(manifest["verify_score"]),
                                "issue_count": 0,
                                "summary": manifest["verify_summary"],
                            }
                    except Exception:  # noqa: BLE001
                        skipped += 1
                        continue
                try:
                    current = self.controller.read_document_text(bare, "final")
                except Exception:  # noqa: BLE001
                    current = None
                if current and isinstance(current.get("text"), str):
                    cleaned_text, removed = strip_doubt_section_text(current["text"])
                    if removed:
                        try:
                            write_res = self.controller.update_document_text(
                                bare, "final", cleaned_text, expected_revision=str(current["revision"]),
                            )
                            self._invalidate_preview_cache(write_res.get("path"))
                            stripped += 1
                            did_change = True
                        except Exception:  # noqa: BLE001
                            skipped += 1
                            continue
                if did_change:
                    updated_ids.append(f"job:{bare}")
            return {
                "ok": True,
                "updated": len(updated_ids),
                "stripped": stripped,
                "skipped": skipped,
                "updated_ids": updated_ids,
            }

    def _verify_worker(self, job_id: str, run_id: str = "") -> None:
        from app.agent_service import apply_agent_verification
        from engine.agent_client import settle_agent_stages

        settlements: list = []
        settings = dict(self.controller.settings)
        with self._lock:
            if not run_id:
                self._verify = self._postprocess.start("verify", job_id, {
                    "task_id": job_id, "verdict": "", "score": 0, "issue_count": 0, "summary": "", "error": "",
                })
                run_id = self._verify["run_id"]
        settings["_verify_operation_id"] = f"verify:{run_id}"
        settings["_verify_run_id"] = run_id
        settings["_agent_stage_settlements"] = settlements
        if settings.get("agent_billing_mode") == "hosted":
            from engine.device import device_id
            settings["_agent_device_id"] = device_id(str(self.settings_store.base_dir))
        try:
            with self._lock:
                manifest = self.controller.queue.get_manifest(job_id)
            if not manifest:
                raise RuntimeError("任务不存在")
            source_revision = _verification_inputs(manifest)
            updated = apply_agent_verification(
                manifest, settings,
                cancel_check=self._postprocess_stop.is_set,
                write_manifest_file=False,
            )
            if updated.get("verify_status") != "done":
                raise RuntimeError(str(updated.get("verify_error") or "转写核验未完成"))
            with _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)):
                if self._postprocess_stop.is_set():
                    raise RuntimeError("应用退出中，核验已中断，可重新执行")
                if self._restore_entry_error() is not None:
                    raise RuntimeError("备份恢复尚未完成")
                if _verification_inputs(manifest) != source_revision:
                    raise RuntimeError("核验期间文稿已修改，请重新核验当前版本")
                self._publish_result(updated, "verify_")
                issues = list(updated.get("verify_issues") or [])
                verdict = str(updated.get("verify_verdict") or "pass")
                score = int(updated.get("verify_score") or 0)
                summary = str(updated.get("verify_summary") or "")
                self._verify_failures.pop(job_id, None)
                self._record_verify(
                    run_id, running=False, status="done", error="", code="",
                    retryable=False, verdict=verdict, score=score,
                    issue_count=len(issues), summary=summary,
                    checked_at=str(updated.get("verify_checked_at") or ""),
                )
                title_hint = str((self.controller.queue.get_job(job_id) or {}).get("source_title") or "文稿")
            settle_agent_stages(settlements, success=True)
            if verdict == "pass":
                n_title = "转写核验通过"
            elif verdict == "warning":
                n_title = f"转写核验发现 {len(issues)} 处存疑" if issues else "转写核验存疑"
            else:
                n_title = "转写核验异常，建议复核"
            self._emit_notification(
                n_title, title_hint,
                kind="verify", task_id=f"job:{job_id}", failed=(verdict == "fail"),
                target_view="library", target_tab="final", system_category="postprocess",
            )
        except Exception as exc:
            if settlements:
                settle_agent_stages(settlements, success=False)
            message = str(getattr(exc, "message", "") or exc)[:300] or "转写核验失败"
            with self._lock:
                self._verify_failures[job_id] = message
                self._record_verify(
                    run_id, running=False, status="failed",
                    error=message, retryable=True, verdict="", score=0,
                )
            if not self._postprocess_stop.is_set():
                self._emit_notification(
                    "转写核验失败", message,
                    kind="verify", task_id=f"job:{job_id}", failed=True,
                    target_view="library", target_tab="final", system_category="postprocess",
                )

    def batch_agent_translate(self, task_ids: list[str], editing_level: str = "", profile: str = "") -> dict:
        return self._start_article_batch(task_ids, editing_level, profile)

    def retry_refinement_stage(self, task_id: str, stage: str) -> dict:
        """Single desktop action. The worker rechecks eligibility before billing."""
        if not isinstance(task_id, str) or not task_id.startswith("job:") or stage not in ("body", "title"):
            return {"ok": False, "error": "无效的任务操作"}
        return self._start_article_batch([task_id], "", "", retry_stage=stage)

    def _start_article_batch(self, task_ids: list[str], editing_level: str, profile: str,
                             *, retry_stage: str = "") -> dict:
        """对选中的已完成任务批量生成文章；可指定整理力度/画像重跑（先生
        2026-11-02：文本库中可重新选择模式再转写）。空串表示沿用当前设置。"""
        if editing_level and editing_level not in ("auto", "light", "balanced", "structured", "rewrite"):
            return {"ok": False, "error": "整理力度无效"}
        valid_profiles = {"", "auto", "emotional_copy", "consulting", "knowledge"}
        if profile and (profile not in valid_profiles and not profile.startswith("custom:")):
            return {"ok": False, "error": "内容策略无效"}
        with self._lock:
            if error := self._processing_entry_error():
                return error
            if self._batch_agent.get("running"):
                return {"ok": False, "error": "已有批量整理进行中，请稍候"}
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再整理"}
            jobs = _prefixed_ids(task_ids, "job:")
            if self._translation.get("running") and self._translation.get("task_id") in jobs:
                return {"ok": False, "error": "该文稿正在翻译，请结束后再整理"}
            if self._distill.get("running") and self._distill.get("task_id") in jobs:
                return {"ok": False, "error": "该文稿正在提炼或改写，请结束后再整理"}
            if self._verify.get("running") and self._verify.get("task_id") in jobs:
                return {"ok": False, "error": "该文稿正在核验，请结束后再整理"}
            settings = dict(self.controller.settings)
            if retry_stage:
                job = self.controller.queue.get_job(jobs[0]) if len(jobs) == 1 else None
                if (not job or job.get("status") != "done"
                        or job.get(f"{retry_stage}_status") not in ("skipped", "failed")
                        or not job.get(f"{retry_stage}_enabled_snapshot")):
                    return {"ok": False, "error": "任务状态已改变，请刷新后重试"}
                if retry_stage == "title" and not settings.get("title_optimization_enabled"):
                    return {"ok": False, "error": "请先在设置中启用标题优化"}
                settings["_retry_refinement_stage"] = retry_stage
            if editing_level:
                settings["agent_editing_level"] = editing_level
            if profile:
                settings["agent_profile"] = profile
            if not settings.get("agent_enabled") and retry_stage != "title":
                return {"ok": False, "error": "请先在设置 - 整理与转译中启用 Agent 转译"}
            if settings.get("agent_billing_mode") == "hosted":
                if self._work_entry_error() is not None:
                    return {"ok": False, "code": "login_required", "error": "云端托管 AI 需要先登录 FoilPage 账号；也可在「设置 → 文本整理」改用自带密钥（BYOK）"}
                if not self.get_subscription_status().get("hosted_agent_ready"):
                    return {"ok": False, "error": "云端托管暂不可用或积分不足，请前往「订阅」页检查余额，或改用自带密钥（BYOK）"}
            elif not str(settings.get("agent_api_key") or "").strip():
                return {"ok": False, "error": "请先在设置 - 整理与转译中配置 API Key"}
            if not jobs:
                return {"ok": False, "error": "没有可整理的已完成任务"}
            self._batch_agent = self._postprocess.start("batch", "", {
                "running": True,
                "task_ids": [f"job:{job_id}" for job_id in jobs],
                "done": 0,
                "skipped": 0,
                "failed": 0,
                "errors": [],
                "failed_ids": [],
                "message": f"批量整理已开始，共 {len(jobs)} 项",
            })
            run_id = self._batch_agent["run_id"]
        thread = threading.Thread(
            target=self._batch_agent_worker, args=(jobs, settings), daemon=True
        )
        with self._lock:
            if self._postprocess_stop.is_set():
                self._postprocess.interrupt_running()
                return {"ok": False, "error": "应用正在退出，请重新打开后再整理"}
            thread.start()
            self._register_postprocess_thread(thread)
        return {"ok": True, "started": True, "count": len(jobs), "run_id": run_id}


    def get_batch_agent_status(self) -> dict:
        with self._lock:
            return dict(self._batch_agent)


    def _batch_agent_worker(self, job_ids: list[str], settings: dict | None = None) -> None:
        from app.agent_service import batch_apply_agent_translation

        settings = settings if settings is not None else dict(self.controller.settings)
        with self._lock:
            if not self._batch_agent.get("run_id") or not self._batch_agent.get("running"):
                self._batch_agent = self._postprocess.start("batch", "", {
                    "task_ids": [f"job:{job_id}" for job_id in job_ids],
                    "done": 0, "skipped": 0, "failed": 0, "errors": [], "failed_ids": [],
                })
            run_id = self._batch_agent["run_id"]
        def progress(result):
            with self._lock:
                self._batch_agent = self._postprocess.update(run_id, **result)
        if settings.get("agent_billing_mode") == "hosted":
            from engine.device import device_id
            settings["_agent_device_id"] = device_id(str(self.settings_store.base_dir))
        try:
            import inspect as _inspect
            batch_kwargs: dict[str, object] = {
                "delete_source": True,
                "cancel_check": self._postprocess_stop.is_set,
                "progress": progress,
                "publication_lock": _DualLock(self._lock, getattr(self.controller, "media_action_lock", None)),
            }
            try:
                bsig = _inspect.signature(batch_apply_agent_translation)
                if "settings_store" in bsig.parameters or any(
                    p.kind == _inspect.Parameter.VAR_KEYWORD for p in bsig.parameters.values()
                ):
                    batch_kwargs["settings_store"] = self.settings_store
            except (TypeError, ValueError):
                pass
            result = batch_apply_agent_translation(
                job_ids,
                self.controller.queue,
                settings,
                **batch_kwargs,
            )
        except Exception as exc:  # 整批失败兜底，保证状态可读
            with self._lock:
                partial = dict(self._batch_agent)
            processed = set(partial.get("processed_ids", []))
            pending = [job_id for job_id in job_ids if f"job:{job_id}" not in processed]
            result = {"done": partial.get("done", 0), "skipped": partial.get("skipped", 0),
                      "failed": int(partial.get("failed", 0)) + len(pending),
                      "errors": [*partial.get("errors", []), str(exc)],
                      "failed_ids": [value.removeprefix("job:") for value in partial.get("failed_ids", [])] + pending}
        with self._lock:
            self._batch_agent = self._postprocess.update(run_id,
                running=False,
                status="failed" if result.get("failed") else "done",
                code="interrupted" if self._postprocess_stop.is_set() else "",
                retryable=bool(result.get("failed")),
                done=int(result.get("done") or 0),
                skipped=int(result.get("skipped") or 0),
                failed=int(result.get("failed") or 0),
                errors=list(result.get("errors") or [])[:10],
                failed_ids=[f"job:{job_id}" for job_id in result.get("failed_ids", [])],
                message=(
                    f"批量整理完成：成功 {result.get('done', 0)}，"
                    f"跳过 {result.get('skipped', 0)}，失败 {result.get('failed', 0)}"
                ),
            )


    def _library_deletion_busy(self, job_ids: list[str]) -> dict | None:
        if self._batch_agent.get("running"):
            return {"ok": False, "error": "正在整理文本，请完成后再删除"}
        if self._translation.get("running") and self._translation.get("task_id") in job_ids:
            return {"ok": False, "error": "该文本正在翻译，请完成后再删除"}
        if self._distill.get("running") and self._distill.get("task_id") in job_ids:
            return {"ok": False, "error": "该文本正在提炼或改写，请完成后再删除"}
        if self._verify.get("running") and self._verify.get("task_id") in job_ids:
            return {"ok": False, "error": "该文本正在核验转写，请完成后再删除"}
        return None

    def is_document_busy_for_deletion(self, job_id: str) -> bool:
        """Check postprocess activity under the leaf ``_busy_docs_lock`` without ``self._lock``.

        Safe to call while holding ``controller.media_action_lock`` (e.g. from
        ``StorageRetentionScheduler``) without risking an AB-BA lock cycle
        against ``_DualLock(bridge._lock, controller.media_action_lock)``.
        """
        bare = str(job_id or "").removeprefix("job:")
        if not bare:
            return False
        with self._get_busy_docs_lock():
            batch = self.__dict__.get("_batch_agent_state")
            translation = self.__dict__.get("_translation_state")
            distill = self.__dict__.get("_distill_state")
            verify = self.__dict__.get("_verify_state")
        if isinstance(batch, dict) and batch.get("running"):
            return True
        for state in (translation, distill, verify):
            if isinstance(state, dict) and state.get("running") and state.get("task_id") == bare:
                return True
        return False

    def synthesize_documents(
        self,
        task_ids: list[str],
        mode: str = "compare",
        question: str = "",
    ) -> dict:
        """Start an asynchronous cross-document synthesis over 2..10 completed transcripts."""
        from app.synthesis_service import MAX_SYNTHESIS_DOCS, MIN_SYNTHESIS_DOCS, SYNTHESIS_MODES
        import uuid as _uuid

        chosen_mode = str(mode or "compare").strip().lower()
        if chosen_mode not in SYNTHESIS_MODES:
            return {"ok": False, "error": "不支持的联合提炼模式"}
        clean_question = " ".join(str(question or "").split()).strip()[:1000]
        if chosen_mode == "qa" and not clean_question:
            return {"ok": False, "error": "跨篇问答需要输入具体问题"}
        if not isinstance(task_ids, list) or not (MIN_SYNTHESIS_DOCS <= len(task_ids) <= MAX_SYNTHESIS_DOCS):
            return {"ok": False, "error": f"请选择 {MIN_SYNTHESIS_DOCS}–{MAX_SYNTHESIS_DOCS} 篇已完成文稿进行联合提炼"}

        with self._lock:
            if error := self._restore_entry_error():
                return error
            if self._postprocess_stop.is_set():
                return {"ok": False, "error": "应用正在退出，请重新打开后再操作"}
            if self._synthesis.get("running"):
                return {"ok": False, "error": "正在执行联合提炼，请稍候完成"}
            settings = dict(self.controller.settings)
            if settings.get("agent_billing_mode") != "hosted" and not str(settings.get("agent_api_key") or "").strip():
                return {"ok": False, "error": "请先在「设置 → 整理与转译」配置 AI API Key"}

            docs_payload: list[dict[str, object]] = []
            seen: set[str] = set()
            for raw_id in task_ids:
                if not isinstance(raw_id, str):
                    continue
                bare = raw_id[4:] if raw_id.startswith("job:") else ("" if raw_id.startswith("dl:") else raw_id.strip())
                if not bare or bare in seen:
                    continue
                seen.add(bare)
                job = self.controller.queue.get_job(bare)
                if not job or job.get("status") != "done":
                    continue
                manifest = self.controller.queue.get_manifest(bare) or {}
                body_text = ""
                for tab in ("final", "raw"):
                    try:
                        res = self.controller.read_document_text(bare, tab)
                        body_text = str(res.get("text") or "")
                        if body_text.strip():
                            break
                    except Exception:
                        continue
                if not body_text.strip():
                    continue
                title = str(
                    job.get("source_title")
                    or manifest.get("source_title")
                    or manifest.get("original_source_title")
                    or bare
                ).strip()
                docs_payload.append({
                    "task_id": f"job:{bare}",
                    "title": title,
                    "tags": list(job.get("tags") or manifest.get("agent_tags") or []),
                    "duration_sec": manifest.get("duration_sec") or 0,
                    "text": body_text,
                })
            if len(docs_payload) < MIN_SYNTHESIS_DOCS:
                return {"ok": False, "error": f"所选文稿中不足 {MIN_SYNTHESIS_DOCS} 篇有效已完成正文"}

            run_id = _uuid.uuid4().hex
            if settings.get("agent_billing_mode") == "hosted":
                from engine.device import device_id
                settings["_agent_device_id"] = device_id(str(self.settings_store.base_dir))
            settings["_synthesis_operation_id"] = f"synthesis:{run_id}"
            self._synthesis = {
                "running": True,
                "run_id": run_id,
                "status": "running",
                "mode": chosen_mode,
                "doc_count": len(docs_payload),
                "title": "",
                "markdown": "",
                "source_titles": [str(d["title"]) for d in docs_payload],
                "model": "",
                "error": "",
            }
            thread = threading.Thread(
                target=self._synthesis_worker,
                args=(run_id, docs_payload, settings, chosen_mode, clean_question),
                name=f"foilpage-synth-{run_id[:8]}",
                daemon=True,
            )
            self._register_postprocess_thread(thread)
            thread.start()
            return {"ok": True, "run_id": run_id, "count": len(docs_payload), "mode": chosen_mode}

    def get_synthesis_status(self) -> dict:
        with self._lock:
            return dict(self._synthesis)

    def _synthesis_worker(
        self,
        run_id: str,
        docs_payload: list[dict[str, object]],
        settings: dict[str, object],
        mode: str,
        question: str,
    ) -> None:
        from app.synthesis_service import synthesize_documents as run_synthesis
        from engine.agent_client import agent_failure_metadata

        try:
            result = run_synthesis(
                docs_payload,
                settings,
                mode=mode,
                question=question,
                cancel_check=self._postprocess_stop.is_set,
            )
            with self._lock:
                if self._synthesis.get("run_id") == run_id:
                    self._synthesis = {
                        "running": False,
                        "run_id": run_id,
                        "status": "done",
                        "mode": str(result.get("mode") or mode),
                        "doc_count": int(result.get("doc_count") or len(docs_payload)),
                        "title": str(result.get("title") or ""),
                        "markdown": str(result.get("markdown") or ""),
                        "source_titles": list(result.get("source_titles") or []),
                        "model": str(result.get("model") or ""),
                        "error": "",
                    }
        except Exception as exc:
            failure = agent_failure_metadata(exc, "synthesis")
            err_msg = (
                "操作已中断，请重新发起联合提炼"
                if self._postprocess_stop.is_set()
                else (failure.get("synthesis_error") or str(exc) or "联合提炼未完成，请稍后重试")
            )
            with self._lock:
                if self._synthesis.get("run_id") == run_id:
                    self._synthesis = {
                        **self._synthesis,
                        "running": False,
                        "status": "failed",
                        "error": err_msg,
                    }

