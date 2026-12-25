# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for Xiaoyuzhou/RSS podcast resolution and non-WAV audio diarization."""
from __future__ import annotations

import subprocess
from unittest import mock

import numpy as np
import pytest

from engine.diarization import diarize_segments
from engine.downloader import DOMESTIC_PLATFORMS, YtDlpAdapter, detect_platform, validate_supported_url
from engine.podcast import (
    is_xiaoyuzhou_url,
    parse_rss_latest_episode,
    parse_xiaoyuzhou_html,
)


def test_xiaoyuzhou_url_detection_and_platform_routing():
    url = "https://www.xiaoyuzhoufm.com/episode/65a1b2c3d4e5f6a7b8c9d0e1"
    assert is_xiaoyuzhou_url(url) is True
    assert is_xiaoyuzhou_url("https://www.xiaoyuzhoufm.com/podcast/12345678") is False
    assert detect_platform(url) == "xiaoyuzhou"
    assert "xiaoyuzhou" in DOMESTIC_PLATFORMS
    assert validate_supported_url(url) == url


def test_parse_xiaoyuzhou_html_extracts_public_audio_and_rejects_private_ssrf():
    html_ok = """
    <html><head>
      <meta property="og:title" content="Vol.42 深度对谈 &amp; 工程实践" />
      <meta property="og:audio" content="https://media.xyzcdn.net/abc123/ep42.m4a" />
      <meta property="og:image" content="https://image.xyzcdn.net/abc123/cover.jpg" />
    </head><body></body></html>
    """
    parsed = parse_xiaoyuzhou_html(html_ok)
    assert parsed["audio_url"] == "https://media.xyzcdn.net/abc123/ep42.m4a"
    assert parsed["title"] == "Vol.42 深度对谈 & 工程实践"
    assert parsed["cover_url"] == "https://image.xyzcdn.net/abc123/cover.jpg"

    html_ssrf = """
    <html><head>
      <meta property="og:audio" content="https://127.0.0.1/secret.m4a" />
    </head></html>
    """
    with pytest.raises(ValueError, match="未在播客页面找到"):
        parse_xiaoyuzhou_html(html_ssrf)


def test_parse_rss_latest_episode():
    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
      <channel>
        <item>
          <title>最新一期播客</title>
          <enclosure url="https://cdn.example.com/episodes/ep01.mp3" type="audio/mpeg" length="12345" />
          <itunes:image href="https://cdn.example.com/covers/ep01.jpg" />
        </item>
      </channel>
    </rss>"""
    ep = parse_rss_latest_episode(rss)
    assert ep is not None
    assert ep["title"] == "最新一期播客"
    assert ep["audio_url"] == "https://cdn.example.com/episodes/ep01.mp3"
    assert ep["cover_url"] == "https://cdn.example.com/covers/ep01.jpg"


def test_ytdlp_adapter_downloads_xiaoyuzhou_via_podcast_resolver(tmp_path):
    dest = tmp_path / "downloads"
    fake_ep = {
        "audio_url": "https://media.xyzcdn.net/demo/ep99.m4a",
        "title": "对谈 AI 工程化",
        "cover_url": "",
    }
    expected = dest / "对谈 AI 工程化.m4a"

    def fake_dl(audio_url, destination, **kwargs):
        destination.mkdir(parents=True, exist_ok=True)
        expected.write_bytes(b"fake-m4a")
        return expected

    adapter = YtDlpAdapter()
    with (
        mock.patch("engine.downloader.install_dns_fallback"),
        mock.patch("engine.podcast.resolve_xiaoyuzhou_episode", return_value=fake_ep) as res_mock,
        mock.patch("engine.podcast.download_podcast_audio", side_effect=fake_dl) as dl_mock,
    ):
        out = adapter.download(
            "https://www.xiaoyuzhoufm.com/episode/65a1b2c3d4e5f6a7b8c9d0e1",
            dest,
            audio_only=True,
            rate_limit_bps=None,
            progress=lambda *_: None,
            cancel_check=lambda: False,
        )
    assert out == expected
    assert res_mock.called and dl_mock.called


def test_diarize_segments_decodes_non_wav_podcast_audio_via_ffmpeg(tmp_path):
    m4a = tmp_path / "podcast.m4a"
    m4a.write_bytes(b"compressed-m4a")
    sr = 16000
    t_seg = np.arange(int(3.0 * sr), dtype=np.float32) / float(sr)
    voice_a = 0.4 * np.sin(2.0 * np.pi * 140.0 * t_seg) + 0.2 * np.sin(2.0 * np.pi * 280.0 * t_seg)
    voice_b = 0.4 * np.sin(2.0 * np.pi * 1200.0 * t_seg) + 0.2 * np.sin(2.0 * np.pi * 2400.0 * t_seg)
    pattern = [0, 0, 1, 1, 0, 0, 1, 1]
    pcm = (np.clip(np.concatenate([voice_a if p == 0 else voice_b for p in pattern]), -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    segs = [{"start": i * 3.0, "end": i * 3.0 + 2.8, "text": f"播客第{i}句"} for i in range(len(pattern))]

    completed = subprocess.CompletedProcess(args=["ffmpeg"], returncode=0, stdout=pcm, stderr=b"")
    with (
        mock.patch("engine.audio.get_ffmpeg", return_value="ffmpeg"),
        mock.patch("engine.diarization.subprocess.run", return_value=completed),
    ):
        annotated, count = diarize_segments(m4a, segs)
    assert count == 2
    assert set(seg.get("speaker") for seg in annotated) == {"说话人 A", "说话人 B"}
