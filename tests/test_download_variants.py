# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Download variant selection, fallback and cross-channel replay. No network."""
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yt_dlp

from app.bridge import Bridge
from app.controller import AppController
from app.download_coordinator import DownloadCoordinator
from engine.audio import get_ffmpeg
from engine.downloader import DownloadAdapterError, YtDlpAdapter, prepare_download_output
from engine.settings import SettingsStore


@pytest.fixture
def coordinator(tmp_path):
    settings = SettingsStore(base_dir=tmp_path / "data")
    settings.update(download_min_free_gib=0.1)
    controller = AppController(settings)
    try:
        yield DownloadCoordinator(controller)
    finally:
        controller.close()


def test_desktop_download_keeps_bilibili_part_and_separates_variants(coordinator):
    api = SimpleNamespace(coordinator=coordinator, running=True)
    bridge = Bridge(coordinator.controller, Mock(), coordinator.controller.settings_store,
                    lambda: None, lambda: None, local_api_provider=lambda: api)
    try:
        link = "https://www.bilibili.com/list/watchlater?bvid=BV1wbnJ6mE5j&p=3"
        submit = bridge.download_from_url
        audio = submit("分享链接 " + link, transcribe=False, quality="audio-only")["job"]
        assert audio["url"] == "https://www.bilibili.com/video/BV1wbnJ6mE5j?p=3"
        video = submit(link, transcribe=True, quality="1080p")["job"]
        low = submit(link, transcribe=False, quality="480p")["job"]
        assert len({audio["id"], video["id"], low["id"]}) == 3
        assert submit(link, transcribe=True, quality="1080p")["job"]["id"] == video["id"]
        other = submit(link.replace("p=3", "p=4"), transcribe=True, quality="1080p")["job"]
        assert other["id"] != video["id"] and other["url"].endswith("?p=4")
    finally:
        bridge.close_postprocessing()


def test_completed_audio_cannot_replace_video_or_rebind_a_receipt(coordinator, tmp_path):
    link = "https://youtu.be/qualtest001"
    receipt = "download-variant-001"
    audio = coordinator.submit(link, options={"quality": "audio-only", "client_request_id": receipt})
    target = tmp_path / "clip.m4a"
    target.write_bytes(b"audio")
    coordinator.adapter = Mock()
    coordinator.adapter.download.return_value = target
    coordinator._run_one(coordinator.store.claim_next())
    assert coordinator.store.get(audio["id"])["status"] == "done"
    with pytest.raises(DownloadAdapterError) as error:
        coordinator.submit(link, options={"quality": "1080p", "client_request_id": receipt})
    assert error.value.code == "invalid_client_request_id"
    video = coordinator.submit(link, options={"quality": "1080p", "transcribe_after_download": True})
    assert video["id"] != audio["id"] and video["status"] == "received"
    assert coordinator.controller.queue.list_jobs() == []


@pytest.mark.parametrize("link", [
    "https://youtu.be/qualtest001", "https://www.bilibili.com/video/BV1wbnJ6mE5j",
    "https://x.com/example/status/12345678", "https://www.douyin.com/video/12345678",
])
def test_quality_cap_is_not_relaxed_when_only_hd_exists(link):
    selector = YtDlpAdapter._format_selector(link, audio_only=False, quality="480p")
    formats = [{"ext": "mp4", "vcodec": "h264", "acodec": "aac", "height": h,
                "format_id": str(h), "url": "https://example.invalid/test"} for h in (720, 1080)]
    with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as client:
        choice = client.build_format_selector(selector)
        assert not list(choice({"formats": formats, "has_merged_format": True, "incomplete_formats": False}))


def test_combined_retry_keeps_height_cap(tmp_path, monkeypatch):
    selectors = []
    class FakeClient:
        def __init__(self, options):
            selectors.append(options["format"])
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def extract_info(self, *_a, **_kw):
            raise RuntimeError("Requested format is not available")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeClient)
    with pytest.raises(DownloadAdapterError) as exc:
        YtDlpAdapter().download("https://youtu.be/qualtest001", tmp_path,
            quality="480p", audio_only=False, rate_limit_bps=None, progress=lambda *_: None, cancel_check=lambda: False)
    assert exc.value.code == "quality_unavailable"
    assert len(selectors) == 2
    assert selectors[-1] == "best[height<=480][ext=mp4]/best[width<=480][ext=mp4]/best[height<=480]/best[width<=480]"


def test_audio_only_removes_video_from_combined_stream(tmp_path, monkeypatch):
    sample = Path(__file__).resolve().parents[1] / "assets" / "sample.mp4"
    def download(client, *_a, **_kw):
        staged = Path(client.params["outtmpl"]["default"]).parent / "combined.mp4"
        shutil.copyfile(sample, staged)
        return {"filepath": str(staged), "vcodec": "h264", "acodec": "aac"}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", download)
    output = YtDlpAdapter().download("https://youtu.be/qualtest001", tmp_path,
        quality="audio-only", audio_only=True, rate_limit_bps=None, progress=lambda *_: None, cancel_check=lambda: False)
    assert output.name == "combined.m4a"
    assert list(tmp_path.iterdir()) == [output]
    probe = subprocess.run([get_ffmpeg(), "-hide_banner", "-i", str(output), "-map", "0:a:0",
                            "-t", "0", "-f", "null", "-"], capture_output=True, check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert b"Audio:" in probe.stderr and b"Video:" not in probe.stderr
    assert prepare_download_output(sample, tmp_path, "1080p", lambda: False) == sample


def test_portrait_quality_matching_hex_tag_safety_and_one_way_variant_reuse(coordinator, tmp_path, monkeypatch):
    from app.local_api import _safe_failure_page_url
    from engine.downloader import normalized_download_error

    # 1) Portrait 1080x1920 and 720x1280 match 1080p / 720p selectors via width<=cap.
    sel_1080 = YtDlpAdapter._format_selector("https://www.douyin.com/video/12345678", audio_only=False, quality="1080p")
    portrait_1080 = [{"ext": "mp4", "vcodec": "h264", "acodec": "aac", "width": 1080, "height": 1920,
                      "format_id": "p1080", "url": "https://example.invalid/p1080.mp4"}]
    with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as client:
        picked = list(client.build_format_selector(sel_1080)({
            "formats": portrait_1080, "has_merged_format": True, "incomplete_formats": False,
        }))
    assert picked and picked[0]["format_id"] == "p1080"

    # 2) prepare_download_output uses short-edge min(w, h) and ignores hex codec tag 0x0020.
    dummy = tmp_path / "portrait.mp4"
    dummy.write_bytes(b"mp4")
    fake_probe = SimpleNamespace(
        returncode=0,
        stderr=b"Stream #0:0: Video: h264 (avc1 / 0x0020), yuv420p, 1080x1920 [SAR 1:1], 30 fps\n",
    )
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: fake_probe)
    assert prepare_download_output(dummy, tmp_path, "1080p", lambda: False) == dummy

    # 3) One-way variant reuse: completed full video satisfies audio-only transcription submission.
    link = "https://youtu.be/reuseoneway1"
    full_dl = coordinator.submit(link, options={"quality": "1080p", "transcribe_after_download": False})
    video_file = tmp_path / "full.mp4"
    video_file.write_bytes(b"video-data")
    coordinator.adapter = Mock()
    coordinator.adapter.download.return_value = video_file
    coordinator._run_one(coordinator.store.claim_next())
    assert coordinator.store.get(full_dl["id"])["status"] == "done"

    reused = coordinator.submit(link, options={"quality": "audio-only", "transcribe_after_download": True})
    assert reused["id"] == full_dl["id"]
    assert len(coordinator.controller.queue.list_jobs()) == 1

    # 4) X 429 and login-required map to X-specific errors, not generic network_error.
    err_429 = normalized_download_error(RuntimeError("HTTP Error 429: Too Many Requests"), platform="x")
    assert err_429.code == "source_rate_limited" and "X 暂时限流" in err_429.message
    err_login = normalized_download_error(RuntimeError("Sign in to confirm your age / login required"), platform="x")
    assert err_login.code == "authorization_required" and "X 推文" in err_login.message

    # 5) _safe_failure_page_url preserves Bilibili ?p=N part number.
    assert _safe_failure_page_url("https://www.bilibili.com/video/BV1wbnJ6mE5j?spm_id_from=333&p=4#reply") == (
        "https://www.bilibili.com/video/BV1wbnJ6mE5j?p=4"
    )
