# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from urllib.request import Request, urlopen

from app.bridge import Bridge
from app.controller import AppController
from app.download_coordinator import DownloadCoordinator
from app.media_preview import MediaPreviewServer, deinterlace_video_file
from engine.audio import get_ffmpeg
from engine.media_store import MediaStore, mp4_duration_sec
from engine.settings import SettingsStore
from engine.video_combing import (
    _parse_idet_stderr,
    build_decomb_vf,
    decomb_cache_tag,
    detect_video_combing,
    rescaled_blur_radius,
)


def _http_get(url: str, **headers) -> tuple[int, dict, bytes]:
    req = Request(url, headers=headers)
    with urlopen(req, timeout=20) as resp:
        return resp.status, dict(resp.headers), resp.read()


def _make_clip(ffmpeg: str, target: Path, *, src: str, vf: str = "", extra: list[str] | None = None) -> Path:
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", src,
        *(["-vf", vf] if vf else []),
        *(extra or []),
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(target),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return target


def test_build_decomb_vf_and_cache_tags() -> None:
    assert build_decomb_vf(mode="auto", period_px=0.0).startswith("bwdif=mode=0:parity=-1:deint=0,pad=")
    assert build_decomb_vf(mode="bwdif", period_px=7.5).startswith("bwdif=mode=0:parity=-1:deint=0,pad=")
    assert rescaled_blur_radius(4.5) == 2
    assert rescaled_blur_radius(7.6) == 3
    vf_rescaled = build_decomb_vf(mode="auto", period_px=7.6, max_long_edge=1440)
    assert vf_rescaled.startswith(
        "format=yuv420p,avgblur=sizeX=1:sizeY=3:planes=1,avgblur=sizeX=1:sizeY=1:planes=6,"
        "unsharp=3:3:0.30:3:3:0.0,scale='min(1440,iw)'"
    )
    assert decomb_cache_tag("auto", 7.6) == "rescaled-r3"
    assert decomb_cache_tag("auto", 2.0) == "bwdif"


def test_parse_idet_stderr_handles_displaymatrix_rotation() -> None:
    stderr_with_wrapped = "\n".join([
        "  Duration: 00:00:12.50, start: 0.000000, bitrate: 800 kb/s",
        "  Stream #0:0[0x1]: Video: h264, yuv420p(progressive), 640x360 [SAR 1:1 DAR 16:9], 25 fps",
        "    displaymatrix: rotation of 90.00 degrees",
        "  Stream #0:0: Video: wrapped_avframe, yuv420p(progressive), 360x640 [SAR 1:1 DAR 9:16], 25 fps",
    ])
    parsed = _parse_idet_stderr(stderr_with_wrapped)
    assert (parsed["width"], parsed["height"]) == (360, 640)
    assert parsed["duration"] == 12.5

    stderr_matrix_only = "\n".join([
        "  Stream #0:0[0x1]: Video: h264, yuv420p(progressive), 1920x1080 [SAR 1:1 DAR 16:9], 30 fps",
        "    displaymatrix: rotation of -90.00 degrees",
    ])
    parsed2 = _parse_idet_stderr(stderr_matrix_only)
    assert (parsed2["width"], parsed2["height"]) == (1080, 1920)


def test_detect_and_repair_native_and_rescaled_combing_with_real_ffmpeg(tmp_path: Path) -> None:
    ffmpeg = get_ffmpeg()

    # 1) Clean progressive clip -> detected=False
    clean = _make_clip(
        ffmpeg, tmp_path / "clean.mp4",
        src="mandelbrot=size=320x240:rate=25",
        extra=["-t", "1.0"],
    )
    clean_rep = detect_video_combing(clean, ffmpeg_path=ffmpeg)
    assert clean_rep["detected"] is False
    assert clean_rep["kind"] == "none"

    # 2) Native baked 480p interlaced combing -> detected=True (interlaced, 2.0px)
    baked = _make_clip(
        ffmpeg, tmp_path / "baked_480p.mp4",
        src="testsrc2=size=640x480:rate=50:duration=1.2",
        vf="tinterlace=interleave_top,setfield=prog",
    )
    baked_rep = detect_video_combing(baked, ffmpeg_path=ffmpeg)
    assert baked_rep["detected"] is True
    assert baked_rep["kind"] == "interlaced"
    assert baked_rep["recommended_mode"] == "bwdif"

    # 3) Rescaled baked combing (480i -> 1080p progressive -> ~4.5px stripes)
    rescaled = _make_clip(
        ffmpeg, tmp_path / "rescaled_1080p.mp4",
        src="testsrc2=size=640x480:rate=50:duration=1.2",
        vf="tinterlace=interleave_top,setfield=prog,scale=960:1080:flags=bilinear",
    )
    rescaled_rep = detect_video_combing(rescaled, ffmpeg_path=ffmpeg)
    assert rescaled_rep["detected"] is True
    assert rescaled_rep["kind"] == "rescaled_combing"
    assert 3.8 <= rescaled_rep["period_px"] <= 5.5
    assert rescaled_rep["recommended_mode"] == "rescaled"

    # Repairing the rescaled clip removes the combing cleanly and leaves source untouched.
    before = rescaled.read_bytes()
    repaired = tmp_path / "rescaled_1080p-去横纹.mp4"
    assert deinterlace_video_file(
        rescaled,
        repaired,
        ffmpeg_path=ffmpeg,
        use_nvenc=False,
        mode="auto",
        period_px=rescaled_rep["period_px"],
    ) is True
    assert repaired.is_file() and repaired.stat().st_size > 0
    assert rescaled.read_bytes() == before
    after_rep = detect_video_combing(repaired, ffmpeg_path=ffmpeg)
    assert after_rep["detected"] is False


def test_media_preview_decomb_stream_caches_and_supports_range(tmp_path: Path) -> None:
    ffmpeg = get_ffmpeg()
    media = MediaStore(tmp_path / "library.db")
    src = _make_clip(
        ffmpeg, tmp_path / "clip.mp4",
        src="mandelbrot=size=320x240:rate=25",
        extra=["-t", "0.6"],
    )
    item = media.import_file(str(src)).item
    server = MediaPreviewServer(media, tmp_path / "cache" / "video-covers", ffmpeg_path=ffmpeg)
    server._nvenc_available = False  # deterministic CPU libx264 in unit tests
    try:
        urls = server.urls(item["id"])
        assert "decomb=1" in urls["decomb_url"]
        assert urls["combing"] is None

        report = server.detect_combing(item, src)
        assert report["detected"] is False
        assert server.combing_status(item["id"], src)["detected"] is False

        code, headers, body = _http_get(urls["decomb_url"] + "&mode=bwdif")
        assert code == 200
        assert headers["Content-Type"] == "video/mp4"
        assert len(body) > 100

        code2, headers2, part = _http_get(urls["decomb_url"] + "&mode=bwdif", Range="bytes=0-31")
        assert code2 == 206
        assert len(part) == 32
        assert headers2["Content-Range"].startswith("bytes 0-31/")

        server.evict(item["id"])
        assert server.combing_status(item["id"], src) is None
    finally:
        server.stop()
        media.close()


def test_bridge_auto_detect_and_manual_policy_and_video_revision(tmp_path: Path, monkeypatch) -> None:
    ffmpeg = get_ffmpeg()
    monkeypatch.setattr("engine.settings._protect_secret", lambda v: v)
    monkeypatch.setattr("engine.settings._unprotect_secret", lambda v: v)

    store = SettingsStore(base_dir=tmp_path)
    ctrl = AppController(store)
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir(exist_ok=True)
    ctrl.save_settings({
        "ffmpeg_path": ffmpeg,
        "download_dir": str(dl_dir),
        "video_combing_policy": "auto_repair",
    })
    bridge = Bridge(
        ctrl,
        worker=None,
        window_provider=lambda: None,
        on_quit=lambda: None,
        settings_store=store,
    )
    monkeypatch.setattr("app.media_preview._DEINT_NVENC_AVAILABLE", False)

    try:
        # 1) Create a real combed local import -> auto_repair detects & exports copy & bumps video_revision.
        combed_src = _make_clip(
            ffmpeg, tmp_path / "local_combed.mp4",
            src="testsrc2=size=640x480:rate=50:duration=0.8",
            vf="tinterlace=interleave_top,setfield=prog",
        )
        imp = ctrl.media.import_file(str(combed_src))
        rev_before = bridge._video_catalog_revision
        bridge.schedule_video_combing_check(imp.item["id"])

        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            vids = bridge.get_downloaded_videos()["items"]
            if len(vids) >= 2 and not bridge.active_deinterlace_media_ids():
                break
            time.sleep(0.1)

        vids = bridge.get_downloaded_videos()["items"]
        assert len(vids) == 2
        assert bridge._video_catalog_revision > rev_before
        by_id = {v["id"]: v for v in vids}
        assert by_id[imp.item["id"]]["combing_detected"] is True
        repaired = next(v for v in vids if v["id"] != imp.item["id"])
        assert "去横纹" in repaired["title"]
        assert repaired["combing_detected"] is False
        assert Path(combed_src).is_file()  # original preserved

        # Scheduling check on derived copy is a no-op (never loops).
        bridge.schedule_video_combing_check(repaired["id"])
        time.sleep(0.15)
        assert len(bridge.get_downloaded_videos()["items"]) == 2

        # 2) DownloadCoordinator fires on_video_imported callback for video files.
        notified: list[str] = []
        coord = DownloadCoordinator(ctrl, on_video_imported=notified.append)
        try:
            clean_src = _make_clip(
                ffmpeg, dl_dir / "browser-media-1797997943627.mp4",
                src="mandelbrot=size=320x240:rate=25",
                extra=["-t", "1.2"],
            )
            assert mp4_duration_sec(clean_src) is not None
            assert 0.8 <= float(mp4_duration_sec(clean_src) or 0.0) <= 2.0
            res = coord.submit_local_file(str(clean_src), title="真实抖音视频标题", transcribe=False)
            assert notified == [res["media_id"]]

            # Backfill duration_sec when legacy row stored NULL (frozen Desktop without PyAV).
            with ctrl.media._lock, ctrl.media._conn:
                ctrl.media._conn.execute("UPDATE media SET duration_sec=NULL WHERE id=?", (res["media_id"],))
            listed = {v["id"]: v for v in bridge.get_downloaded_videos()["items"]}
            assert listed[res["media_id"]]["duration_seconds"] is not None
            assert listed[res["media_id"]]["title"] == "真实抖音视频标题"

            # Player preview prefers download display title over browser-media-* timestamp filename.
            preview_meta = bridge.get_video_preview(res["media_id"])
            assert preview_meta["ok"] is True
            assert preview_meta["title"] == "真实抖音视频标题"
        finally:
            coord.stop()
    finally:
        bridge.close_postprocessing()
        bridge.close_media_preview()
        ctrl.close()


def test_preview_playback_activity_evict_and_timeout_retry(tmp_path: Path, monkeypatch) -> None:
    ffmpeg = get_ffmpeg()
    src = _make_clip(ffmpeg, tmp_path / "clip.mp4", src="testsrc=size=320x240:rate=25:duration=1.0")
    media = MediaStore(tmp_path / "library.db")
    item = media.import_file(str(src)).item
    activity_hits: list[float] = []
    server = MediaPreviewServer(
        media,
        tmp_path / "cache" / "video-covers",
        ffmpeg_path=ffmpeg,
        on_playback_activity=lambda: activity_hits.append(time.monotonic()),
    )
    try:
        urls = server.urls(item["id"])
        assert server.is_playback_active() is False
        code, _headers, body = _http_get(urls["preview_url"])
        assert code == 200 and len(body) > 0
        assert server.is_playback_active() is True
        assert len(activity_hits) >= 1

        # Transient timeout must NOT permanently blacklist fingerprint in _failed_compat.
        calls = 0

        def flaky_compat(_ff: str, _src: Path, target: Path, *, use_nvenc: bool, vf_override: str = "") -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                server._compat_thread_state.outcome = "timeout"
                return False
            server._compat_thread_state.outcome = "ok"
            target.write_bytes(b"DECOMB-OK")
            return True

        server._nvenc_available = False
        monkeypatch.setattr(server, "_run_compat_ffmpeg", flaky_compat)
        assert server.decomb_video(item, src, mode="bwdif") is None
        assert not server._failed_compat
        cached = server.decomb_video(item, src, mode="bwdif")
        assert cached is not None and cached.is_file()

        # Evicting media deletes its compat/decomb cache file & clears combing index.
        server.combing_cache.put("orphan_id", src, {"detected": True, "kind": "interlaced", "period_px": 2.0})
        assert server.combing_cache.prune_missing({item["id"]}) == 1
        server.evict(item["id"])
        assert not cached.exists()
    finally:
        server.stop()
        media.close()
