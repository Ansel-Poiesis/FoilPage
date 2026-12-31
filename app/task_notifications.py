# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Task completion and progress delivery independent of WebView visibility."""
from __future__ import annotations

from collections.abc import Callable, Iterable


class TaskNotifications:
    """Notify once per terminal outcome; coalesce same-kind bursts to prevent spam."""

    APP_TITLE = "FoilPage"

    @staticmethod
    def terminal_label(task: dict) -> tuple[str, bool]:
        if task.get("kind") == "download":
            failed = task.get("status") == "failed"
            return ("下载失败" if failed else "下载成功"), failed
        if task.get("status") == "failed":
            return "转写失败", True
        # 积分用完（正文/标题整理被跳过但转写本身完成）：明确原因与去处，
        # 不再笼统显示"处理失败"（先生 2026-10-14：需要积分耗尽的弹窗提醒）。
        if task.get("body_quota_exceeded") or task.get("title_quota_exceeded"):
            return "转写完成，云端积分已用完，请到订阅页充值后重试整理", True
        body = task.get("body_enabled_snapshot") is True
        title = task.get("title_enabled_snapshot") is True
        if not body and not title:
            return "转写成功", False
        body_ok = not body or task.get("body_status") == "done"
        title_ok = not title or task.get("title_status") == "done"
        if body_ok and title_ok:
            return ("正文与标题转写成功" if body and title else "正文转写成功" if body else "标题转写成功"), False
        if body and not body_ok and title and not title_ok:
            return "转写完成，正文与标题处理失败", True
        if not title_ok:
            return ("正文转写成功，标题处理失败" if body and body_ok else "转写完成，标题处理失败"), True
        return ("标题转写成功，正文处理失败" if title and title_ok else "转写完成，正文处理失败"), True

    def __init__(self, notify: Callable[[str, str], bool], beep: Callable[[str], None] | None = None) -> None:
        self.notify = notify
        # beep("success"|"error")：终端态提示音，成功/失败区分（Windows 注入 winsound）。
        self.beep = beep
        self._states: dict[str, tuple[str, str]] = {}
        self._primed = False

    def _play_beep(self, failed: bool) -> None:
        if not self.beep:
            return
        try:
            self.beep("error" if failed else "success")
        except Exception:
            pass

    @staticmethod
    def _batch_summary(task_kind: str, items: list[dict]) -> tuple[str, str, bool]:
        ok_count = sum(1 for item in items if not item["failed"])
        fail_count = len(items) - ok_count
        noun = "下载" if task_kind == "download" else "转写"
        if fail_count == 0:
            title = f"已完成 {ok_count} 项{noun}任务"
        elif ok_count == 0:
            title = f"{fail_count} 项{noun}任务失败"
        else:
            title = f"{noun}批量完成：成功 {ok_count} 项，失败 {fail_count} 项"
        sample_titles = [item["raw_title"] for item in items[:2] if item["raw_title"]]
        suffix = f"等 {len(items)} 项" if len(items) > 2 else ""
        detail = "、".join(sample_titles) + suffix
        if fail_count > 0:
            detail = f"{detail}，请在任务页查看详情" if detail else "请在任务页查看详情"
        return title, detail[:200], fail_count > 0

    def update(
        self,
        tasks: Iterable[dict],
        *,
        enabled: bool = True,
        notify_download: bool = True,
        notify_transcribe: bool = True,
    ) -> list[dict]:
        candidates: list[dict] = []
        seen_keys: set[str] = set()
        for task in tasks:
            key = str(task.get("task_id") or "")
            if not key:
                continue
            seen_keys.add(key)
            status = str(task.get("status") or "")
            stamp = str(task.get("updated_at") or "")
            current = (status, stamp)
            previous = self._states.get(key)
            self._states[key] = current
            title = str(task.get("original_source_title") or task.get("display_title") or "未命名任务")[:200]

            if not self._primed or not enabled or previous == current:
                continue
            if status not in {"done", "failed"}:
                continue
            if previous and previous[0] == status:
                continue
            title_label, failed = self.terminal_label(task)
            task_kind = "download" if task.get("kind") == "download" else "transcription"
            message = f"{title}，请在任务页查看详情" if failed else title
            target_view = "workbench" if (task_kind == "download" or failed) else "library"
            candidates.append({
                "task_id": key,
                "target_id": task.get("linked_task_id") or key,
                "task_kind": task_kind,
                "title": title_label,
                "message": message,
                "raw_title": title,
                "failed": failed,
                "target_view": target_view,
                "target_tab": "final" if target_view == "library" else "",
            })
        if len(self._states) > len(seen_keys):
            for stale_key in self._states.keys() - seen_keys:
                del self._states[stale_key]
        self._primed = True
        if not candidates:
            return []

        # Group by kind while preserving first-seen order so 1 transcription + 1 download
        # remain distinct, while >=2 completions of the same kind coalesce into 1 alert.
        grouped: dict[str, list[dict]] = {}
        order: list[str] = []
        for item in candidates:
            kind = item["task_kind"]
            if kind not in grouped:
                grouped[kind] = []
                order.append(kind)
            grouped[kind].append(item)

        events: list[dict] = []
        for task_kind in order:
            group = grouped[task_kind]
            external_allowed = notify_download if task_kind == "download" else notify_transcribe
            if len(group) == 1:
                item = group[0]
                delivered = bool(self.notify(item["title"], item["message"])) if external_allowed else False
                if external_allowed:
                    self._play_beep(item["failed"])
                events.append({
                    "title": item["title"],
                    "message": item["message"],
                    "delivered": delivered,
                    "external_muted": not external_allowed,
                    "kind": "terminal",
                    "task_id": item["task_id"],
                    "task_ids": [item["target_id"]],
                    "task_kind": task_kind,
                    "failed": item["failed"],
                    "target_view": item["target_view"],
                    "target_tab": item["target_tab"],
                })
                continue

            batch_title, batch_message, any_failed = self._batch_summary(task_kind, group)
            delivered = bool(self.notify(batch_title, batch_message)) if external_allowed else False
            if external_allowed:
                self._play_beep(any_failed)
            target_view = "workbench" if (task_kind == "download" or any_failed) else "library"
            events.append({
                "title": batch_title,
                "message": batch_message,
                "delivered": delivered,
                "external_muted": not external_allowed,
                "kind": "terminal",
                "task_id": group[0]["task_id"],
                "task_ids": list(dict.fromkeys(item["target_id"] for item in group)),
                "count": len(group),
                "task_kind": task_kind,
                "failed": any_failed,
                "target_view": target_view,
                "target_tab": "final" if target_view == "library" else "",
            })
        return events
