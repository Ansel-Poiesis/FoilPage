# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for soft-subtitle discovery, anchor parsing, and yt-dlp subtitle fallback."""
from __future__ import annotations

import subprocess
from unittest import mock

from engine.downloader import YtDlpAdapter
from engine.subtitles import (
    extract_embedded_subtitles,
    extract_subtitle_anchor,
    extract_subtitle_anchor_terms,
    find_sidecar_subtitle,
    parse_subtitle_text,
)


def test_find_sidecar_subtitle_prefers_simplified_chinese(tmp_path):
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"video")
    (tmp_path / "talk.en.vtt").write_text("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello\n", encoding="utf-8")
    (tmp_path / "talk.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n默认字幕\n", encoding="utf-8")
    zh = tmp_path / "talk.zh-Hans.srt"
    zh.write_text("1\n00:00:00,000 --> 00:00:02,000\n简体字幕\n", encoding="utf-8")
    (tmp_path / "other.zh-Hans.srt").write_text("unrelated", encoding="utf-8")

    found = find_sidecar_subtitle(video)
    assert found == zh


def test_parse_subtitle_text_handles_srt_vtt_ass_and_deduplicates():
    vtt = (
        "WEBVTT\nKind: captions\nLanguage: zh-Hans\n\n"
        "00:00:01.000 --> 00:00:03.000\n<b>DeepSeek</b> 与 Qwen2.5 对比\n\n"
        "00:00:03.000 --> 00:00:05.000\n<b>DeepSeek</b> 与 Qwen2.5 对比\n\n"
        "00:00:05.000 --> 00:00:08.000\n使用 TensorRT 加速推理\n"
    )
    cleaned = parse_subtitle_text(vtt)
    assert "WEBVTT" not in cleaned
    assert "<b>" not in cleaned
    assert cleaned.splitlines() == ["DeepSeek 与 Qwen2.5 对比", "使用 TensorRT 加速推理"]

    ass = (
        "[Script Info]\nTitle: Demo\n\n[Events]\n"
        "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\an8}欢迎了解 PyTorch\\N框架\n"
    )
    assert parse_subtitle_text(ass) == "欢迎了解 PyTorch 框架"

    terms = extract_subtitle_anchor_terms(cleaned)
    assert "DeepSeek" in terms
    assert "Qwen2.5" in terms
    assert "TensorRT" in terms


def test_extract_subtitle_anchor_falls_back_to_embedded_and_fails_soft(tmp_path):
    video = tmp_path / "lecture.mkv"
    video.write_bytes(b"fake-mkv")
    fake_srt = b"1\n00:00:00,000 --> 00:00:02,000\nFoilPage uses CTranslate2\n"
    completed = subprocess.CompletedProcess(args=["ffmpeg"], returncode=0, stdout=fake_srt, stderr=b"")
    with (
        mock.patch("engine.subtitles.get_ffmpeg", return_value="ffmpeg"),
        mock.patch("engine.subtitles.subprocess.run", return_value=completed),
    ):
        text, terms = extract_subtitle_anchor(video)
    assert "FoilPage uses CTranslate2" in text
    assert "CTranslate2" in terms

    # Audio-only files skip FFmpeg probing cleanly.
    audio = tmp_path / "clip.mp3"
    audio.write_bytes(b"mp3")
    assert extract_embedded_subtitles(audio) == ""
    assert extract_subtitle_anchor(audio) == ("", [])


def test_ytdlp_download_with_subtitles_falls_back_on_subtitle_error(tmp_path):
    calls: list[dict] = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = dict(opts)
            calls.append(dict(opts))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            if self.opts.get("writesubtitles"):
                raise RuntimeError("HTTP Error 429: Too Many Requests while downloading subtitles")
            tmpl_dir = tmp_path / "out"
            out_dir = self.opts["outtmpl"].rsplit("\\", 1)[0]
            media = tmpl_dir.parent / out_dir / "demo-123.mp4" if not out_dir.startswith(str(tmp_path)) else (
                (tmp_path / out_dir) / "demo-123.mp4"
            )
            media.parent.mkdir(parents=True, exist_ok=True)
            media.write_bytes(b"mp4data")
            return {"id": "123", "title": "demo", "ext": "mp4"}

    fake_mod = mock.MagicMock(YoutubeDL=FakeYDL)
    adapter = YtDlpAdapter()
    dest = tmp_path / "downloads"
    with (
        mock.patch.dict("sys.modules", {"yt_dlp": fake_mod}),
        mock.patch("engine.downloader.install_dns_fallback"),
    ):
        result = adapter.download(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            dest,
            audio_only=False,
            rate_limit_bps=None,
            progress=lambda *_: None,
            cancel_check=lambda: False,
            with_subtitles=True,
        )
    assert result.is_file()
    assert len(calls) == 2
    assert calls[0].get("writesubtitles") is True
    assert "writesubtitles" not in calls[1]
