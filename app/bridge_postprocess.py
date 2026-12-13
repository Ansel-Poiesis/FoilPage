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
            self._postprocess_threads.append(thread)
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
            args=(bare, mode, resolved_chars, clean_profile, clean_instruction, run_id),
            daemon=True,
            name=f"distill-{bare}",
        )
        with self._lock:
            if self._postprocess_stop.is_set():
                self._postprocess.interrupt_running()
                return {"ok": False, "error": "应用正在退出，请重新打开后再执行"}
            thread.start()
            self._postprocess_threads.append(thread)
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
            self._postprocess_threads.append(thread)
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
            if editing_level:
                settings["agent_editing_level"] = editing_level
            if profile:
                settings["agent_profile"] = profile
            if not settings.get("agent_enabled"):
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
            self._postprocess_threads.append(thread)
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
            result = batch_apply_agent_translation(
                job_ids,
                self.controller.queue,
                settings,
                delete_source=True,
                cancel_check=self._postprocess_stop.is_set,
                progress=progress,
                publication_lock=_DualLock(self._lock, getattr(self.controller, "media_action_lock", None)),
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
        bare = str(job_id or "").removeprefix("job:")
        if not bare:
            return False
        with self._lock:
            return self._library_deletion_busy([bare]) is not None

