# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Local stills paired with the exact ASR lines of a registered video."""
from __future__ import annotations

from html import escape
from pathlib import Path

from engine.video_frames import MAX_FRAME_COUNT


def _time(seconds: float) -> str:
    hours, rest = divmod(round(seconds * 1000), 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    stamp = f"{hours:02}:" if hours else ""
    return (stamp + f"{minutes:02}:{rest / 1000:06.3f}").rstrip("0").rstrip(".")


def _html(title: str, entries: list[dict]) -> str:
    heading = escape(title)
    parts = [f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{heading} | FoilPage</title>
<style>
body{{max-width:46rem;margin:3rem auto;padding:0 5%;font:18px/1.7 system-ui,sans-serif;
color:#20362c;background:#fcfbf6;overflow-wrap:anywhere}}
h1{{font:600 1.8em/1.3 Georgia,serif}}
figure{{margin:2.4rem 0;break-inside:avoid}}img{{display:block;margin:auto;max-width:100%;max-height:70vh}}
figcaption{{margin-top:1rem}}time,footer{{font-size:1rem;color:#3e6c57;font-variant-numeric:tabular-nums}}
p{{margin:.35em 0}}footer{{border-top:1px solid #bdd0c5;padding-top:1em}}
</style><body><h1>{heading}</h1>"""]
    for item in entries:
        parts.append(f'<figure><img src="{item["image"]}" alt="原片画面">'
                     f'<figcaption><time>{item["range"]}</time><p>{escape(item["text"])}</p></figcaption></figure>')
    parts.append('<footer>FoilPage　原声图文摘录</footer></body></html>')
    return "\n".join(parts)


def transcript_excerpt(bridge, task_id: str, revision: str, indices: list[int], save: bool) -> dict:
    if (not isinstance(task_id, str) or not task_id.startswith("job:") or not isinstance(revision, str)
            or not revision or type(save) is not bool or not isinstance(indices, list)
            or not 1 <= len(indices) <= MAX_FRAME_COUNT or any(type(i) is not int or i < 0 for i in indices)
            or (not save and len(indices) != 1) or len(set(indices)) != len(indices)):
        return {"ok": False, "code": "invalid_selection"}
    with bridge._lock, bridge.controller.media_action_lock:
        timeline = bridge.get_transcript_timeline(task_id)
        if not timeline.get("ok"):
            return timeline
        info = timeline["replay"]
        if info["code"] == "missing_source":
            return {"ok": False, "code": "missing_source"}
        if info.get("frame_revision") != revision:
            return {"ok": False, "code": "timeline_changed"}
        cues = info["cues"]
        if max(indices) >= len(cues):
            return {"ok": False, "code": "invalid_selection"}
        job = bridge.controller.queue.get_job(task_id[4:])
        manifest = bridge._get_manifest_safe(job["id"])
        source = job["source_path"]
        media = bridge._find_media_by_source(source)
        if not media and (manifest.get("job_id") != job["id"] or Path(manifest.get("source_path") or "") != Path(source)):
            return {"ok": False, "code": "missing_source"}
        preview = bridge._preview_server()
    if save:
        picked = bridge.pick_save_file("FoilPage-图文摘录.html")
        if not picked.get("ok"):
            return picked
    # No renderer-supplied quote, path, timestamp or image is ever written.
    ordered = sorted(indices)
    positions = [(cues[i][0] + cues[i][1]) / 2 for i in ordered]
    try:
        result = preview.transcript_frames(media["id"] if media else "", manifest.get("source_sha256", ""),
                                            Path(source), positions)
    except FileNotFoundError:
        return {"ok": False, "code": "missing_source"}
    except OSError:
        return {"ok": False, "code": "no_frame"}
    if not result["ok"]:
        return result
    lines = timeline["text"].split("\n")
    entries = [{"index": i, "text": lines[i], "image": image,
                "range": f"{_time(cues[i][0])}–{_time(cues[i][1])}"}
               for i, image in zip(ordered, result["frames"], strict=True)]
    title = timeline["title"]
    if not save:
        return {"ok": True, "title": title, "entries": entries}
    # The native dialog and decoding run outside the library lock.
    current = bridge.get_transcript_timeline(task_id)
    if not current.get("ok"):
        return current
    if current["replay"].get("frame_revision") != revision:
        return {"ok": False, "code": "timeline_changed"}
    try:
        target = bridge._validate_export_destination(picked["path"], required_suffixes=(".html",), append_suffix=".html")
        if target.exists():
            return {"ok": False, "code": "file_exists"}
        bridge.controller._atomic_write_text(target, _html(title, entries))
    except (OSError, ValueError):
        return {"ok": False, "code": "export_failed"}
    return {"ok": True, "count": len(entries), "path": str(target)}
