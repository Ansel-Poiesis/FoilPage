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
from app.media_preview import MediaPreviewServer, deinterlace_video_file, repair_video_file
from engine.audio import get_ffmpeg
from engine.media_store import MediaStore, mp4_duration_sec
from engine.settings import SettingsStore
from engine.video_combing import (
    _parse_idet_stderr,
    auto_repair_options_from_health,
    build_decomb_vf,
    build_repair_plan,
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
        assert repaired["is_repaired_copy"] is True
        assert repaired["repair_source_id"] == imp.item["id"]
        assert repaired["repair_label"] == "已去横纹"
        assert by_id[imp.item["id"]]["is_repaired_copy"] is False
        assert by_id[imp.item["id"]]["repair_source_id"] == ""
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


def test_unified_health_detects_hdr_black_bars_and_audio_faults_with_real_ffmpeg(tmp_path: Path) -> None:
    ffmpeg = get_ffmpeg()

    # 1) PQ HDR10 clip -> hdr detected & included in auto_repair_issues
    hdr_clip = tmp_path / "hdr_pq.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=0.8",
            "-vf", "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv",
            "-c:v", "libx264", "-pix_fmt", "yuv420p10le", str(hdr_clip),
        ],
        check=True,
    )
    rep_hdr = detect_video_combing(hdr_clip, ffmpeg_path=ffmpeg)
    assert rep_hdr["hdr"]["detected"] is True
    assert rep_hdr["hdr"]["transfer"] == "smpte2084"
    assert "hdr" in rep_hdr["issues"]
    assert "hdr" in rep_hdr["auto_repair_issues"]
    auto_hdr = auto_repair_options_from_health(rep_hdr)
    assert auto_hdr["hdr_to_sdr"] is True

    # 2) 4:3 pillarbox inside 16:9 -> black_bars detected in issues, NEVER in auto_repair_issues
    pillar_clip = _make_clip(
        ffmpeg, tmp_path / "pillar.mp4",
        src="testsrc2=size=480x360:rate=25:duration=1.2",
        vf="pad=640:360:80:0:black",
    )
    rep_bars = detect_video_combing(pillar_clip, ffmpeg_path=ffmpeg)
    assert rep_bars["black_bars"]["detected"] is True
    assert rep_bars["black_bars"]["crop"] == "480:360:80:0"
    assert "black_bars" in rep_bars["issues"]
    assert "black_bars" not in rep_bars["auto_repair_issues"]

    # 3) Left-only stereo audio -> audio_one_sided detected
    left_clip = tmp_path / "left_only.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=1.5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5,volume=-14dB,pan=stereo|c0=c0|c1=0*c0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(left_clip),
        ],
        check=True,
    )
    rep_left = detect_video_combing(left_clip, ffmpeg_path=ffmpeg)
    assert rep_left["audio"]["one_sided"] is True
    assert rep_left["audio"]["active_channel"] == "left"
    assert "audio_one_sided" in rep_left["auto_repair_issues"]

    # 4) Quiet audio (-32 dB) -> audio_low_volume detected; pure silence -> NOT flagged
    quiet_clip = tmp_path / "quiet.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=1.5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5,volume=-32dB,aformat=channel_layouts=stereo",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(quiet_clip),
        ],
        check=True,
    )
    rep_quiet = detect_video_combing(quiet_clip, ffmpeg_path=ffmpeg)
    assert rep_quiet["audio"]["low_volume"] is True
    assert "audio_low_volume" in rep_quiet["auto_repair_issues"]

    silent_clip = tmp_path / "silent.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=1.5",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(silent_clip),
        ],
        check=True,
    )
    rep_silent = detect_video_combing(silent_clip, ffmpeg_path=ffmpeg)
    assert rep_silent["audio"]["low_volume"] is False
    assert rep_silent["audio"]["one_sided"] is False


def test_repair_video_file_lossless_copy_combined_and_preview_endpoint(tmp_path: Path, monkeypatch) -> None:
    ffmpeg = get_ffmpeg()
    monkeypatch.setattr("app.media_preview._DEINT_NVENC_AVAILABLE", False)

    # 1) Pure audio repair uses lossless video_copy=True and fixes one-sided stereo.
    left_clip = tmp_path / "left_src.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=1.2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2,volume=-14dB,pan=stereo|c0=c0|c1=0*c0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(left_clip),
        ],
        check=True,
    )
    aud_opts = {"audio_mono_fix": True, "audio_channel": "left", "audio_loudnorm": True}
    plan_aud = build_repair_plan(aud_opts, source_suffix=".mp4")
    assert plan_aud["mode"] == "audio_only" and plan_aud["video_copy"] is True
    aud_out = tmp_path / "left_src-已修复.mp4"
    assert repair_video_file(left_clip, aud_out, options=aud_opts, ffmpeg_path=ffmpeg, use_nvenc=False) is True
    rep_fixed_aud = detect_video_combing(aud_out, ffmpeg_path=ffmpeg)
    assert rep_fixed_aud["audio"]["one_sided"] is False
    assert rep_fixed_aud["audio"]["low_volume"] is False

    # 2) Pure rotate + aspect uses lossless metadata_copy (display_rotation=270 for 90 deg CW).
    rot_opts = {"rotate": 90, "aspect": "4:3"}
    plan_rot = build_repair_plan(rot_opts, source_suffix=".mp4", existing_rotation=0)
    assert plan_rot["mode"] == "metadata_copy" and plan_rot["display_rotation"] == 270
    rot_out = tmp_path / "rot_copy.mp4"
    assert repair_video_file(left_clip, rot_out, options=rot_opts, ffmpeg_path=ffmpeg, use_nvenc=False) is True
    assert rot_out.is_file() and rot_out.stat().st_size > 0

    # 3) Single-pass combined HDR->SDR + crop + flip_h + live ?repair=1 preview endpoint.
    hdr_pillar = tmp_path / "hdr_pillar.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=480x360:rate=25:duration=0.8",
            "-vf", "pad=640:360:80:0:black,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv",
            "-c:v", "libx264", "-pix_fmt", "yuv420p10le", str(hdr_pillar),
        ],
        check=True,
    )
    combo_opts = {
        "hdr_to_sdr": True,
        "hdr_transfer": "smpte2084",
        "crop_bars": True,
        "crop_rect": "480:360:80:0",
        "flip_h": True,
    }
    combo_out = tmp_path / "hdr_pillar-已修复.mp4"
    assert repair_video_file(hdr_pillar, combo_out, options=combo_opts, ffmpeg_path=ffmpeg, use_nvenc=False) is True
    rep_combo = detect_video_combing(combo_out, ffmpeg_path=ffmpeg)
    assert rep_combo["hdr"]["detected"] is False
    assert (rep_combo["width"], rep_combo["height"]) == (480, 360)

    media = MediaStore(tmp_path / "library.db")
    item = media.import_file(str(hdr_pillar)).item
    server = MediaPreviewServer(media, tmp_path / "cache" / "video-covers", ffmpeg_path=ffmpeg)
    server._nvenc_available = False
    try:
        urls = server.urls(item["id"])
        assert "repair=1" in urls["repair_url"]
        code, headers, body = _http_get(urls["repair_url"] + "&hdr=1&hdr_trc=smpte2084&crop=480:360:80:0")
        assert code == 200 and headers["Content-Type"] == "video/mp4" and len(body) > 512
    finally:
        server.stop()
        media.close()


def test_bridge_repair_lineage_inherits_source_url_and_pairs_legacy_copies(tmp_path: Path, monkeypatch) -> None:
    ffmpeg = get_ffmpeg()
    monkeypatch.setattr("engine.settings._protect_secret", lambda v: v)
    monkeypatch.setattr("engine.settings._unprotect_secret", lambda v: v)
    monkeypatch.setattr("app.media_preview._DEINT_NVENC_AVAILABLE", False)

    store = SettingsStore(base_dir=tmp_path)
    ctrl = AppController(store)
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir(exist_ok=True)
    ctrl.save_settings({
        "ffmpeg_path": ffmpeg,
        "download_dir": str(dl_dir),
        "video_combing_policy": "manual",
    })
    bridge = Bridge(
        ctrl,
        worker=None,
        window_provider=lambda: None,
        on_quit=lambda: None,
        settings_store=store,
    )
    try:
        # 1) Managed download + audio repair -> preserves original https URL, sets repair_source_id & label.
        src_clip = dl_dir / "managed_left.mp4"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=0.8",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=0.8,volume=-14dB,pan=stereo|c0=c0|c1=0*c0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src_clip),
            ],
            check=True,
        )
        imp = ctrl.media.import_file(str(src_clip), display_name="单边音频样片")
        orig_url = "https://www.douyin.com/video/7690956845413862702"
        dl = ctrl.downloads.create(
            orig_url,
            "单边音频样片",
            "douyin",
            {
                "managed_download_root": str(dl_dir),
                "download_content_sha256": imp.item["content_sha256"],
            },
        )
        ctrl.downloads.transition(dl["id"], "resolving")
        ctrl.downloads.transition(dl["id"], "downloading")
        ctrl.downloads.transition(dl["id"], "imported", downloaded_path=str(src_clip), media_id=imp.item["id"])
        ctrl.downloads.transition(dl["id"], "done", downloaded_path=str(src_clip), media_id=imp.item["id"])

        res = bridge.repair_video(imp.item["id"], {"audio_mono_fix": True, "audio_channel": "left"})
        assert res["ok"] is True
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            vids = bridge.get_downloaded_videos()["items"]
            if len(vids) >= 2 and not bridge.active_deinterlace_media_ids():
                break
            time.sleep(0.1)

        vids = bridge.get_downloaded_videos()["items"]
        repaired = next(v for v in vids if v["id"] != imp.item["id"])
        assert repaired["is_repaired_copy"] is True
        assert repaired["repair_source_id"] == imp.item["id"]
        assert repaired["repair_label"] == "已修音频"
        assert repaired["source_url"] == orig_url

        # 2) Legacy / externally-placed repaired copy without explicit options pairs via dir+stem fallback.
        legacy_orig = _make_clip(
            ffmpeg, tmp_path / "legacy_clip.mp4",
            src="testsrc=size=160x120:rate=25:duration=0.5",
        )
        legacy_rep = _make_clip(
            ffmpeg, tmp_path / "legacy_clip-已修复.mp4",
            src="mandelbrot=size=160x120:rate=25",
            extra=["-t", "0.5"],
        )
        orig_item = ctrl.media.import_file(str(legacy_orig)).item
        rep_item = ctrl.media.import_file(str(legacy_rep)).item
        by_id = {v["id"]: v for v in bridge.get_downloaded_videos()["items"]}
        assert by_id[rep_item["id"]]["is_repaired_copy"] is True
        assert by_id[rep_item["id"]]["repair_source_id"] == orig_item["id"]
        assert by_id[rep_item["id"]]["repair_label"] == "已修复"
        assert by_id[orig_item["id"]]["is_repaired_copy"] is False
    finally:
        bridge.close_postprocessing()
        bridge.close_media_preview()
        ctrl.close()
