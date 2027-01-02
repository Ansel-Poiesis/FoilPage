# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Post-ASR Agent orchestration and durable article output."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Sequence

from engine.agent_client import (
    AgentError,
    AgentStage,
    VERIFY_PROMPT_VERSION,
    WRITER_PROMPT_VERSION,
    _bounded_verify_excerpt,
    _timestamped_source,
    _vision_capable,
    agent_failure_metadata,
    apply_safe_verify_fixes,
    rewrite_transcript,
    settle_agent_stages,
    verify_issues_with_vision,
    verify_transcript,
)
from engine.contracts import Manifest, EngineError

_logger = logging.getLogger("shengjian.agent")


def record_learned_glossary(
    settings_store: object,
    pairs: Sequence[tuple[str, str]],
    *,
    source: str = "auto",
) -> int:
    """Persist clean correction pairs into settings.json fail-soft."""
    if settings_store is None or not pairs:
        return 0
    try:
        from engine.glossary import record_glossary_corrections
        with settings_store.write_transaction():
            current = settings_store.load()
            if source == "auto" and not current.get("asr_glossary_enabled", True):
                return 0
            merged, changed = record_glossary_corrections(
                current.get("asr_glossary"), pairs, source=source,
            )
            if changed > 0:
                settings_store.save({**current, "asr_glossary": merged})
            return changed
    except Exception:
        return 0


def _load_subtitle_anchor(manifest: Manifest, settings: Mapping[str, object]) -> str:
    if not settings.get("subtitle_anchor_enabled", True):
        return ""
    anchor_path = str(manifest.get("subtitle_anchor_path") or "").strip()
    if not anchor_path:
        return ""
    try:
        path = Path(anchor_path).expanduser()
        if path.is_file():
            return path.read_text(encoding="utf-8-sig", errors="replace").strip()[:4000]
    except OSError:
        return ""
    return ""


def _fidelity_fallback_reason(result: object) -> str:
    """保真降级原因只接受固定分类；缺失或陌生的值一律记为空。"""
    value = str(getattr(result, "fidelity_fallback_reason", "") or "")
    return value if value in {"numbers", "short", "numbers+short"} else ""


def _load_segments(manifest: Manifest) -> list | None:
    """字幕分段是可选的视觉/定位侧车；缺失或损坏时绝不拖垮可用的原始转写。"""
    segments_path = str(manifest.get("segments_path") or "").strip()
    if not segments_path:
        return None
    try:
        value = json.loads(Path(segments_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, list) else None


def _raw_transcript_text(manifest: Manifest, segments: list | None) -> str:
    """读取原始转写；过程文件已按设置清理时，用字幕分段逐字重建。

    拼接规则与 engine.asr 一致（中日韩直接相连，其余语言按空格相连并折叠空白），
    两者都没有时仅允许使用引擎以原始转写模式生成的同名副本。
    """
    raw_path = Path(str(manifest.get("raw_path") or ""))
    if raw_path.is_file():
        raw_text = raw_path.read_text(encoding="utf-8-sig")
        if raw_text.strip():
            return raw_text
    texts = [item["text"].strip() for item in segments or [] if isinstance(item, dict)
             and isinstance(item.get("text"), str) and item["text"].strip()]
    if not texts:
        final_path = Path(str(manifest.get("final_path") or ""))
        if (manifest.get("content_mode") == "raw" and raw_path.name.endswith("_raw.md")
                and final_path == raw_path.with_name(raw_path.name.removesuffix("_raw.md") + ".md")
                and not final_path.is_symlink() and final_path.is_file()):
            raw_text = final_path.read_text(encoding="utf-8-sig")
            if raw_text.strip():
                return raw_text
        raise FileNotFoundError(str(raw_path))
    if str(manifest.get("language") or "") in ("zh", "ja", "ko"):
        return "".join(texts)
    return re.sub(r"\s+", " ", " ".join(texts)).strip()


def apply_agent_translation(
    manifest: Manifest,
    settings: Mapping[str, object],
    *,
    source_title: str = "",
    cancel_check: Callable[[], bool] | None = None,
    output_run_id: str = "",
    write_manifest_file: bool = True,
    learned_out: list[tuple[str, str]] | None = None,
) -> Manifest:
    """Create an article beside raw text and return an updated manifest."""
    raw_path = Path(manifest["raw_path"])
    segments = _load_segments(manifest)
    raw_text = _raw_transcript_text(manifest, segments)
    subtitle_anchor_text = _load_subtitle_anchor(manifest, settings)
    original_title = str(manifest.get("original_source_title") or source_title or manifest.get("source_title") or "").strip()
    current_title = str(source_title or manifest.get("source_title") or original_title).strip()
    stage = AgentStage(settings, "body", raw_text,
                       str(settings.get("_agent_operation_id") or uuid.uuid4().hex), cancel_check,
                       include_title=bool(settings.get("title_optimization_enabled")))
    article_path = _run_output_path(raw_path.with_name(_article_filename(raw_path, current_title)), output_run_id)
    completed = False
    try:
        with stage:
            rewrite_kwargs: dict[str, object] = {
                "title": current_title,
                "source_path": str(manifest.get("source_path") or ""),
                "segments": segments,
                "duration_sec": float(manifest.get("duration_sec") or 0.0),
                "cancel_check": cancel_check,
            }
            if subtitle_anchor_text:
                rewrite_kwargs["subtitle_anchor"] = subtitle_anchor_text
            result = rewrite_transcript(raw_text, stage.settings, **rewrite_kwargs)
            if stage.charge == "pack" and getattr(result, "fidelity_fallback", False) is True:
                # The model's draft was discarded. Leave any previous article intact,
                # release this reservation and skip automatic follow-up requests.
                error = AgentError("整理稿未通过保真检查，原文已保留")
                error.code = "fidelity_fallback"
                raise error
            if learned_out is not None:
                raw_learned = getattr(result, "learned_corrections", ())
                if isinstance(raw_learned, (list, tuple)):
                    for pair in raw_learned:
                        if isinstance(pair, (list, tuple)) and len(pair) == 2:
                            learned_out.append((str(pair[0]), str(pair[1])))
            # Naming is a separate opt-in operation. Body AI cannot rename the H1.
            content = _with_title(result.markdown, current_title) if current_title else result.markdown
            _atomic_write(article_path, content)
            updated: Manifest = dict(manifest)
            updated.update({"final_path": str(article_path), "source_title": current_title,
                            "original_source_title": original_title, "body_status": "done",
                            "body_enabled_snapshot": True, "body_quota_exceeded": False, **stage.metadata()})
            raw_tags = getattr(result, "tags", ())
            tags = list(raw_tags) if isinstance(raw_tags, (list, tuple)) else []
            vision_frames_value = getattr(result, "vision_frames", 0)
            if not isinstance(vision_frames_value, int) or isinstance(vision_frames_value, bool) or vision_frames_value < 0:
                vision_frames_value = 0
            vision_notes_count_value = getattr(result, "vision_notes_count", 0)
            if not isinstance(vision_notes_count_value, int) or isinstance(vision_notes_count_value, bool) or vision_notes_count_value < 0:
                vision_notes_count_value = 0
            doubts_resolved_value = getattr(result, "doubts_resolved", 0)
            if not isinstance(doubts_resolved_value, int) or isinstance(doubts_resolved_value, bool) or doubts_resolved_value < 0:
                doubts_resolved_value = 0
            updated.update({
                "content_mode": "article",
                "prompt_version": WRITER_PROMPT_VERSION,
                "agent_prompt_version": WRITER_PROMPT_VERSION,
                "agent_editing_level": str(getattr(result, "editing_level", "") or settings.get("agent_editing_level") or "balanced"),
                "agent_profile": result.profile,
                "agent_model": stage.model if stage.mode == "hosted" else result.model,
                "agent_status": "done", "agent_tags": tags, "body_error_code": "", "body_error": "",
                "agent_vision_used": getattr(result, "vision_used", False) is True,
                "agent_vision_frames": vision_frames_value,
                "agent_vision_notes_count": vision_notes_count_value,
                "agent_calibration_used": getattr(result, "calibration_used", False) is True,
                "agent_doubts_resolved": doubts_resolved_value,
                "agent_fidelity_fallback": getattr(result, "fidelity_fallback", False) is True,
                "agent_fidelity_fallback_reason": _fidelity_fallback_reason(result),
            })
            if not stage.request_count:
                count = getattr(result, "request_count", 0)
                updated["body_request_count"] = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0
            if write_manifest_file:
                _write_manifest_file(updated)
        completed = True
        return updated
    finally:
        if output_run_id and not completed:
            article_path.unlink(missing_ok=True)



def apply_title_optimization(manifest: Manifest, settings: Mapping[str, object], *, cancel_check: Callable[[], bool] | None = None,
                             output_run_id: str = "", write_manifest_file: bool = True) -> Manifest:
    """An optional, isolated request. Failure preserves usable ASR/article output."""
    from engine.title_optimizer import TITLE_SKILL_VERSION, optimize_title
    updated: Manifest = dict(manifest)
    if not settings.get("title_optimization_enabled"):
        return updated
    original_title = str(manifest.get("original_source_title") or manifest.get("source_title") or "")
    stage = None
    old_content = None
    changed_path = None
    try:
        raw_path = Path(manifest["raw_path"])
        text = _raw_transcript_text(manifest, _load_segments(manifest))
        final_path = Path(manifest["final_path"])
        content = final_path.read_text(encoding="utf-8-sig")
        if not content.strip():
            raise ValueError("无法读取待拟标题的正文")
        stage = AgentStage(settings, "title", text,
                           str(settings.get("_agent_operation_id") or uuid.uuid4().hex), cancel_check)
        with stage:
            title = optimize_title(text, stage.settings, original_title=original_title, cancel_check=cancel_check)
            if cancel_check and cancel_check():
                raise EngineError("cancelled", "作业已取消")
            if final_path.read_text(encoding="utf-8-sig") != content:
                raise ValueError("正文已改变，请重新拟标题")
            if final_path.resolve() == raw_path.resolve():
                final_path = raw_path.with_name(raw_path.stem + "_标题.md")
            final_path = _run_output_path(final_path, output_run_id)
            old_content = final_path.read_text(encoding="utf-8") if final_path.exists() else None
            changed_path = final_path
            _atomic_write(final_path, _with_title(content, title))
            updated.update({"source_title": title, "original_source_title": original_title,
                            "optimized_source_title": title, "title_enabled_snapshot": True,
                            "final_path": str(final_path), "title_status": "done", "title_skill_version": TITLE_SKILL_VERSION,
                            "title_model": stage.model if stage.mode == "hosted" else str(settings.get("title_model") or settings.get("agent_model") or ""),
                            "title_error": "", "title_quota_exceeded": False, **stage.metadata()})
            updated["title_error_code"] = ""
            if write_manifest_file:
                _write_manifest_file(updated)
    except Exception as exc:
        if changed_path:
            if old_content is not None:
                _atomic_write(changed_path, old_content)
            else:
                changed_path.unlink(missing_ok=True)
        updated = dict(manifest)
        if cancel_check and cancel_check():
            raise EngineError("cancelled", "作业已取消") from None
        # Provider errors and generated payloads may contain source text or secrets.
        updated.update({"title_status": "skipped", "title_skill_version": TITLE_SKILL_VERSION,
                        "title_enabled_snapshot": True, "title_usage_units": 0,
                        "title_request_count": stage.request_count if stage else 0,
                        "title_billing_mode": str(settings.get("agent_billing_mode") or "byok"),
                        "title_quota_exceeded": getattr(exc, "code", "") == "quota_exceeded",
                        **agent_failure_metadata(exc, "title")})
    if write_manifest_file:
        _write_manifest_file(updated)
    return updated


def apply_agent_verification(
    manifest: Manifest,
    settings: Mapping[str, object],
    *,
    cancel_check: Callable[[], bool] | None = None,
    write_manifest_file: bool = True,
    auto_apply_fixes: bool = False,
    learned_out: list[tuple[str, str]] | None = None,
) -> Manifest:
    """Run secondary verification; when ``auto_apply_fixes`` is True, apply high-confidence fixes atomically."""
    updated: Manifest = dict(manifest)
    segments = _load_segments(manifest)
    raw_text = ""
    try:
        raw_text = _raw_transcript_text(manifest, segments)
    except OSError:
        raw_text = ""
    final_path_str = str(manifest.get("final_path") or "").strip()
    final_file = Path(final_path_str).expanduser() if final_path_str else None
    final_text = ""
    if final_file is not None and final_file.is_file():
        try:
            final_text = final_file.read_text(encoding="utf-8")
        except OSError:
            final_text = ""
    source_for_billing = raw_text or final_text
    if not source_for_billing.strip():
        updated.update({
            "verify_status": "skipped",
            "verify_error": "未找到可供核验的转写文本",
            "verify_prompt_version": VERIFY_PROMPT_VERSION,
            "verify_auto_fixed_count": 0,
        })
        if write_manifest_file:
            _write_manifest_file(updated)
        return updated

    title = str(manifest.get("source_title") or manifest.get("original_source_title") or "").strip()
    operation_id = str(settings.get("_verify_operation_id") or f"verify:{uuid.uuid4().hex}")
    verify_run_id = str(settings.get("_verify_run_id") or "")
    is_hosted = str(settings.get("agent_billing_mode") or "byok") == "hosted"
    # Bill strictly against the bounded excerpt actually submitted to the LLM.
    billing_text = _bounded_verify_excerpt(source_for_billing, 7500 if (raw_text and final_text) else 9000)
    try:
        stage = AgentStage(
            settings, "body", billing_text, operation_id, cancel_check, metadata_prefix="verify",
        )
        with stage:
            result = verify_transcript(
                raw_text,
                final_text,
                stage.settings,
                title=title,
                segments=segments,
                asr_metrics={
                    "asr_avg_logprob": manifest.get("asr_avg_logprob"),
                    "asr_no_speech_prob": manifest.get("asr_no_speech_prob"),
                    "asr_low_confidence": manifest.get("asr_low_confidence"),
                },
                cancel_check=cancel_check,
                full_coverage=(not is_hosted),
            )
            verdict = result.verdict
            score = result.score
            summary = result.summary
            issues = [dict(item) for item in result.issues]
            auto_fixed = 0
            verify_vision_used = False
            verify_vision_frames = 0
            applied_pairs: list[tuple[str, str]] = []
            current_text = final_text
            if (
                auto_apply_fixes
                and final_file is not None
                and final_file.is_file()
                and current_text
                and issues
                and not (cancel_check and cancel_check())
            ):
                patched_text, remaining_issues, first_fixed = apply_safe_verify_fixes(
                    raw_text, current_text, issues, applied_pairs=applied_pairs,
                )
                current_text = patched_text
                issues = remaining_issues
                auto_fixed += first_fixed

                has_unresolved_vision_candidate = any(
                    str(it.get("category") or "").strip().lower() in ("homophone", "garbled", "language")
                    and not str(it.get("replacement") or "").strip()
                    and len(str(it.get("quote") or "").strip()) >= 2
                    for it in issues
                )
                source_video = str(manifest.get("source_path") or "").strip()
                if (
                    has_unresolved_vision_candidate
                    and not is_hosted
                    and source_video
                    and settings.get("agent_vision_enabled", True)
                    and _vision_capable(stage.settings)
                    and not (cancel_check and cancel_check())
                ):
                    enriched_issues, v_frames, v_evidence = verify_issues_with_vision(
                        issues,
                        stage.settings,
                        source_path=source_video,
                        segments=segments,
                        timestamped=_timestamped_source(raw_text, segments) if raw_text else "",
                        body_text=current_text,
                        duration_sec=float(manifest.get("duration_sec") or 0.0),
                        title=title,
                        cancel_check=cancel_check,
                    )
                    if v_frames > 0:
                        verify_vision_used = True
                        verify_vision_frames = v_frames
                    if enriched_issues != issues or v_evidence:
                        patched_text2, remaining_issues2, second_fixed = apply_safe_verify_fixes(
                            raw_text,
                            current_text,
                            enriched_issues,
                            extra_source_text=v_evidence,
                            applied_pairs=applied_pairs,
                        )
                        current_text = patched_text2
                        issues = remaining_issues2
                        auto_fixed += second_fixed

                if current_text != final_text:
                    _atomic_write(final_file, current_text)
                if auto_fixed > 0 or (verify_vision_used and len(issues) < len(result.issues)):
                    vision_tag = "（含画面视觉复核）" if verify_vision_used else ""
                    if not issues and verdict in ("warning", "fail") and not manifest.get("asr_low_confidence"):
                        verdict = "pass"
                        score = max(score, 92)
                        if auto_fixed > 0:
                            summary = f"复核已自动修正 {auto_fixed} 处同音错词/幻听{vision_tag}，当前文稿校验通过。"
                        else:
                            summary = f"复核经画面视觉核对确认原文准确{vision_tag}，当前文稿校验通过。"
                    else:
                        if verdict == "fail" and not any(it.get("severity") == "high" for it in issues):
                            verdict = "warning"
                            score = max(score, 78)
                        if issues:
                            summary = f"复核已自动修正 {auto_fixed} 处问题{vision_tag}，余 {len(issues)} 处待确认。"
                        else:
                            summary = f"复核已自动修正 {auto_fixed} 处问题{vision_tag}，当前文稿已更新。"
            if learned_out is not None and applied_pairs:
                learned_out.extend(applied_pairs)
            checked_at = datetime.now().isoformat(timespec="seconds")
            updated.update({
                "verify_status": "done",
                "verify_verdict": verdict,
                "verify_score": score,
                "verify_auto_fixed_count": auto_fixed,
                "verify_vision_used": verify_vision_used,
                "verify_vision_frames": verify_vision_frames,
                "verify_summary": summary,
                "verify_issues": issues,
                "verify_model": stage.model if stage.mode == "hosted" else result.model,
                "verify_checked_at": checked_at,
                "verify_prompt_version": result.prompt_version,
                "verify_run_id": verify_run_id,
                "verify_error": "",
            })
            _logger.info(
                "[verify] 完成 job=%s verdict=%s score=%d auto_fixed=%d vision_frames=%d remaining=%d",
                manifest.get("job_id", ""), verdict, score, auto_fixed, verify_vision_frames, len(issues),
            )
            if write_manifest_file:
                _write_manifest_file(updated)
    except Exception as exc:
        if cancel_check and cancel_check():
            raise EngineError("cancelled", "作业已取消") from None
        failure = agent_failure_metadata(exc, "verify")
        updated = dict(manifest)
        updated.update({
            "verify_status": "skipped",
            "verify_prompt_version": VERIFY_PROMPT_VERSION,
            "verify_auto_fixed_count": 0,
            "verify_error_code": failure.get("verify_error_code", ""),
            "verify_error": failure.get("verify_error") or "转写核验未完成",
        })
        if write_manifest_file:
            _write_manifest_file(updated)
    return updated


def batch_apply_agent_translation(
    job_ids: list[str],
    queue: object,
    settings: Mapping[str, object],
    *,
    update_title: bool = True,
    delete_source: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    progress: Callable[[dict], None] | None = None,
    publication_lock=None,
    max_workers: int = 0,
    settings_store: object = None,
) -> dict[str, object]:
    """批量对已完成任务并发执行 Agent 整理与自动复核，按原序回写 manifest 与标题。

    返回统计而不是抛出整体异常：单条失败只计入 failed，不影响其余任务。
    """
    done = skipped = failed = 0
    errors: list[str] = []
    failed_ids: list[str] = []
    processed_ids: list[str] = []
    guard = publication_lock if publication_lock is not None else nullcontext()

    def check_cancelled():
        if cancel_check is not None and cancel_check():
            raise EngineError("cancelled", "处理已中断，可重新执行未完成项")

    def record_progress(job_id):
        processed_ids.append(f"job:{job_id}")
        if progress is not None:
            progress({"done": done, "skipped": skipped, "failed": failed,
                      "errors": errors[:10], "failed_ids": [f"job:{value}" for value in failed_ids],
                      "processed_ids": list(processed_ids)})

    def _file_sha256(path_value: object) -> str | None:
        if not isinstance(path_value, str) or not path_value:
            return None
        try:
            path_obj = Path(path_value).expanduser()
            if not path_obj.is_file():
                return None
            return hashlib.sha256(path_obj.read_bytes()).hexdigest()
        except OSError:
            return None

    def _compute_item(job_id: str, job: dict | None, manifest: dict | None) -> dict[str, object]:
        settlements: list = []
        outputs: set[Path] = set()
        if cancel_check is not None and cancel_check():
            return {"kind": "cancelled", "job_id": job_id, "settlements": settlements, "outputs": outputs}
        if not job or job.get("status") != "done" or not manifest:
            return {"kind": "skip", "job_id": job_id, "settlements": settlements, "outputs": outputs}
        initial_manifest = dict(manifest)
        initial_final_path = str(manifest.get("final_path") or "")
        initial_final_digest = _file_sha256(initial_final_path)
        effective = dict(settings)
        retry_stage = effective.pop("_retry_refinement_stage", "")
        if retry_stage and (retry_stage not in ("body", "title") or len(job_ids) != 1
                            or manifest.get(f"{retry_stage}_status") not in ("failed", "skipped")
                            or not manifest.get(f"{retry_stage}_enabled_snapshot")):
            return {"kind": "skip_unlocked", "job_id": job_id, "settlements": settlements, "outputs": outputs}
        run_body = retry_stage != "title"
        run_title = bool(settings.get("title_optimization_enabled")) and retry_stage != "body"
        run_id = uuid.uuid4().hex
        effective["title_optimization_enabled"] = run_title
        effective["_agent_operation_id"] = run_id
        effective["_agent_stage_settlements"] = settlements
        stage_manifest = dict(manifest)
        for stage, enabled in (("body", run_body), ("title", run_title)):
            if retry_stage and stage != retry_stage:
                continue
            stage_manifest.update({
                f"{stage}_enabled_snapshot": enabled, f"{stage}_status": "pending" if enabled else "disabled",
                f"{stage}_quota_exceeded": False, f"{stage}_error_code": "", f"{stage}_error": "",
                f"{stage}_usage_units": 0, f"{stage}_request_count": 0,
                f"{stage}_billing_mode": str(settings.get("agent_billing_mode") or "byok") if enabled else "none",
            })
        body_failed = None
        updated = stage_manifest
        learned_pairs: list[tuple[str, str]] = []
        try:
            if run_body:
                try:
                    body_kwargs: dict[str, object] = {
                        "source_title": job.get("source_title", ""),
                        "cancel_check": cancel_check,
                        "output_run_id": run_id,
                        "write_manifest_file": False,
                    }
                    if settings_store is not None:
                        body_kwargs["learned_out"] = learned_pairs
                    updated = apply_agent_translation(
                        stage_manifest, effective, **body_kwargs,
                    )
                    if Path(updated["final_path"]).stem.endswith(".foilpage-" + run_id):
                        outputs.add(Path(updated["final_path"]))
                    updated["body_status"] = "done"
                except Exception as exc:
                    body_failed = type(exc).__name__
                    effective["_agent_body_failed"] = True
                    updated = {**stage_manifest, "body_status": "skipped",
                        "body_quota_exceeded": getattr(exc, "code", "") == "quota_exceeded",
                        **getattr(exc, "stage_metadata", {}), **agent_failure_metadata(exc, "body")}
            if run_title:
                updated = apply_title_optimization(updated, effective, cancel_check=cancel_check,
                                                   output_run_id=run_id, write_manifest_file=False)
                if Path(updated["final_path"]).stem.endswith(".foilpage-" + run_id):
                    outputs.add(Path(updated["final_path"]))
            if not retry_stage and settings.get("agent_verify_enabled") and not body_failed and not updated.get("body_quota_exceeded"):
                ver_kwargs: dict[str, object] = {
                    "cancel_check": cancel_check,
                    "write_manifest_file": False,
                    "auto_apply_fixes": True,
                }
                if settings_store is not None:
                    ver_kwargs["learned_out"] = learned_pairs
                updated = apply_agent_verification(
                    updated, effective, **ver_kwargs,
                )
            return {
                "kind": "ready", "job_id": job_id, "job": job, "updated": updated,
                "initial_manifest": initial_manifest,
                "initial_final_path": initial_final_path,
                "initial_final_digest": initial_final_digest,
                "run_body": run_body, "run_title": run_title, "body_failed": body_failed,
                "settlements": settlements, "outputs": outputs, "learned_pairs": learned_pairs,
            }
        except Exception as exc:
            return {
                "kind": "error", "job_id": job_id, "error_name": type(exc).__name__,
                "settlements": settlements, "outputs": outputs,
            }

    def _publish_outcome(outcome: dict[str, object]) -> None:
        nonlocal done, skipped, failed
        job_id = str(outcome["job_id"])
        settlements: list = outcome["settlements"]  # type: ignore[assignment]
        outputs: set[Path] = outcome["outputs"]  # type: ignore[assignment]
        kind = outcome["kind"]
        published = counted = False
        try:
            if kind == "skip":
                with guard:
                    check_cancelled()
                    skipped += 1
                    counted = True
                    record_progress(job_id)
                return
            if kind == "skip_unlocked":
                skipped += 1
                counted = True
                record_progress(job_id)
                return
            if kind == "cancelled":
                raise EngineError("cancelled", "处理已中断，可重新执行未完成项")
            if kind == "error":
                failed += 1
                failed_ids.append(job_id)
                if len(errors) < 10:
                    errors.append(f"{job_id}: {outcome['error_name']}")
                counted = True
                with guard:
                    if cancel_check is None or not cancel_check():
                        record_progress(job_id)
                return

            updated: dict = outcome["updated"]  # type: ignore[assignment]
            initial_manifest: dict = outcome.get("initial_manifest") or {}  # type: ignore[assignment]
            initial_final_path = str(outcome.get("initial_final_path") or "")
            initial_final_digest = outcome.get("initial_final_digest")
            job: dict = outcome["job"]  # type: ignore[assignment]
            run_body = bool(outcome["run_body"])
            run_title = bool(outcome["run_title"])
            body_failed = outcome["body_failed"]
            to_publish = updated
            with guard:
                check_cancelled()
                latest_manifest = queue.get_manifest(job_id)
                if isinstance(latest_manifest, dict):
                    latest_final_path = str(latest_manifest.get("final_path") or "")
                    if latest_final_path != initial_final_path:
                        raise RuntimeError("整理期间文稿已更新，已保留最新修改")
                    if (
                        isinstance(initial_final_digest, str)
                        and str(updated.get("final_path") or "") != initial_final_path
                        and _file_sha256(initial_final_path) != initial_final_digest
                    ):
                        raise RuntimeError("整理期间文稿已手动修改，已保留当前草稿")
                    merged_manifest = dict(latest_manifest)
                    for key, val in updated.items():
                        if key not in initial_manifest or initial_manifest.get(key) != val:
                            merged_manifest[key] = val
                    to_publish = merged_manifest
                queue.replace_manifest(to_publish)
                published = True
                agent_tags = list(to_publish.get("agent_tags") or [])
                if run_body and agent_tags and not body_failed:
                    queue.set_tags(job_id, agent_tags)
                title = str(to_publish.get("source_title") or "").strip()
                if (run_title and title and to_publish.get("title_status") == "done" and update_title
                        and settings.get("update_title_after_transcribe", True)):
                    queue.set_source_title(job_id, title)
                if delete_source and settings.get("delete_source_after_translation") and run_body and not body_failed:
                    from app.worker import Worker
                    Worker._delete_downloaded_source(job.get("source_path", ""), settings)
                if body_failed or (run_title and to_publish.get("title_status") in ("skipped", "failed")):
                    failed += 1
                    failed_ids.append(job_id)
                    if len(errors) < 10:
                        errors.append(f"{job_id}: {body_failed or 'TitleIncomplete'}")
                else:
                    done += 1
                counted = True
                record_progress(job_id)
            if settings_store is not None and outcome.get("learned_pairs"):
                record_learned_glossary(settings_store, outcome["learned_pairs"])  # type: ignore[arg-type]
            # Provider settlement can wait on the network; never hold the
            # desktop publication lock while waiting for it.
            billing_metadata = settle_agent_stages(settlements, success=True)
            if billing_metadata:
                with guard:
                    if cancel_check is None or not cancel_check():
                        queue.merge_settlement(to_publish, billing_metadata)
        except Exception as exc:  # 单条失败不回滚整批
            if not counted:
                failed += 1
                failed_ids.append(job_id)
                if len(errors) < 10:
                    errors.append(f"{job_id}: {type(exc).__name__}")
                with guard:
                    if cancel_check is None or not cancel_check():
                        record_progress(job_id)
        finally:
            if settlements:
                settle_agent_stages(settlements, success=False)
            if not published:
                for output in outputs:
                    output.unlink(missing_ok=True)

    is_hosted = str(settings.get("agent_billing_mode") or "byok") == "hosted"
    if len(job_ids) <= 1 or settings.get("_retry_refinement_stage"):
        workers = 1
    elif max_workers > 0:
        workers = min(len(job_ids), int(max_workers))
    elif is_hosted:
        workers = min(len(job_ids), 2)
    else:
        try:
            configured = int(settings.get("worker_concurrency") or 0)
        except (TypeError, ValueError):
            configured = 0
        workers = min(len(job_ids), min(8, configured) if configured >= 1 else 6)

    if workers <= 1:
        for index, job_id in enumerate(job_ids):
            if cancel_check is not None and cancel_check():
                failed_ids.extend(job_ids[index:])
                failed += len(job_ids) - index
                errors.append("处理已中断，可重新执行未完成项")
                break
            outcome = _compute_item(job_id, queue.get_job(job_id), queue.get_manifest(job_id))
            _publish_outcome(outcome)
        return {"done": done, "skipped": skipped, "failed": failed, "errors": errors, "failed_ids": failed_ids}

    # Snapshot queue rows on the coordinator thread so non-thread-safe test fakes remain safe,
    # run all LLM/verification I/O concurrently, then publish deterministically in original order.
    snapshots = [(job_id, queue.get_job(job_id), queue.get_manifest(job_id)) for job_id in job_ids]
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="foilpage-batch") as pool:
        submitted = [(job_id, pool.submit(_compute_item, job_id, job, manifest)) for job_id, job, manifest in snapshots]
        for index, (job_id, future) in enumerate(submitted):
            if cancel_check is not None and cancel_check():
                for _jid, pending in submitted[index:]:
                    pending.cancel()
                # Wait for already-started futures so their unpublished outputs/settlements clean up cleanly.
                for _jid, pending in submitted[index:]:
                    if not pending.cancelled():
                        try:
                            out = pending.result()
                        except Exception:
                            continue
                        if out.get("settlements"):
                            settle_agent_stages(out["settlements"], success=False)
                        for output in out.get("outputs") or ():
                            output.unlink(missing_ok=True)
                failed_ids.extend(job_ids[index:])
                failed += len(job_ids) - index
                errors.append("处理已中断，可重新执行未完成项")
                break
            outcome = future.result()
            _publish_outcome(outcome)
    return {"done": done, "skipped": skipped, "failed": failed, "errors": errors, "failed_ids": failed_ids}


def _run_output_path(path: Path, run_id: str) -> Path:
    if not run_id:
        return path
    if not re.fullmatch(r"[a-f0-9]{24}|[a-f0-9]{32}", run_id):
        raise ValueError("文章运行标识无效")
    if path.stem.endswith(".foilpage-" + run_id):
        return path
    stem = re.sub(r"\.foilpage-(?:[a-f0-9]{24}|[a-f0-9]{32})$", "", path.stem)
    return path.with_name(f"{stem}.foilpage-{run_id}.md")


def _write_manifest_file(manifest: Manifest) -> None:
    raw_path = Path(manifest["raw_path"])
    stem = raw_path.stem.removesuffix("_raw")
    _atomic_write(raw_path.parent / f"{stem}_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _article_filename(raw_path: Path, title: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(title or ""))
    value = " ".join(value.split()).strip(" .")[:100].rstrip(" .")
    if not value:
        fallback = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", raw_path.stem.removesuffix("_raw"))
        value = " ".join(fallback.split()).strip(" .")[:100].rstrip(" .") or "article"
    if Path(value).is_reserved():
        value = f"_{value}"
    return f"{value}_文章.md"


def _with_title(content: str, title: str) -> str:
    clean = " ".join(str(title).split()).strip()
    if re.match(r"\A\s*# [^\n]*", content):
        return re.sub(r"\A\s*# [^\n]*", lambda _: "# " + clean, content, count=1)
    return "# " + clean + "\n\n" + content
