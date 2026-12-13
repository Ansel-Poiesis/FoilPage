# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
from __future__ import annotations

import base64
import http.client
import struct
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.media_preview import MediaPreviewServer, byte_range, inspect_video_playback
from engine.media_store import MediaStore


@pytest.mark.parametrize("header,size,expected", [("bytes=2-5",10,(2,5)), ("bytes=5-",10,(5,9)),
    ("bytes=-3",10,(7,9)), ("bytes=0-1000",10,(0,9)), ("bytes=-100",10,(0,9))])
def test_seek_ranges(header, size, expected):
    assert byte_range(header, size) == expected


@pytest.mark.parametrize("header", ["bytes=10-", "bytes=5-2", "bytes=-0", "bytes=-", "bytes=0-1,5-6", "items=0-1"])
def test_unsatisfiable_or_multiple_ranges(header):
    with pytest.raises(ValueError):
        byte_range(header, 10)


def request(url, method="GET", **headers):
    parsed = urlsplit(url)
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        connection.request(method, parsed.path + "?" + parsed.query, headers=headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_only_registered_video_capability_can_stream_seek_and_thumbnail(tmp_path, monkeypatch):
    media = MediaStore(tmp_path / "library.db")
    source = tmp_path / "video.mp4"
    source.write_bytes(b"0123456789")
    item = media.import_file(str(source)).item
    server = MediaPreviewServer(media, tmp_path / "cache")
    calls = []
    monkeypatch.setattr("app.media_preview.extract_frame_data_urls", lambda *a, **k: calls.append(a) or [
        {"data_url": "data:image/jpeg;base64," + base64.b64encode(b"fixture-jpeg").decode()}])
    try:
        thumbnail = server.thumbnail_url(item["id"])
        assert not server._probe_cache
        urls = server.urls(item["id"])
        assert thumbnail == urls["thumbnail_url"]
        assert str(tmp_path) not in str(urls)
        assert request(urls["preview_url"])[2] == b"0123456789"
        code, headers, body = request(urls["preview_url"], Range="bytes=2-5")
        assert code == 206 and body == b"2345" and headers["Content-Range"] == "bytes 2-5/10"
        assert request(urls["preview_url"], "HEAD", Range="bytes=-3")[2] == b""
        assert request(urls["preview_url"], Range="bytes=100-")[0] == 416
        assert request(urls["preview_url"].split("?")[0])[0] == 403
        assert request(urls["preview_url"], Host="attacker.test")[0] == 403
        assert request(urls["preview_url"].replace(item["id"], "f" * 32))[0] == 404
        for _ in range(2):
            assert request(urls["thumbnail_url"])[2] == b"fixture-jpeg"
        assert len(calls) == 1
        source.unlink()
        assert request(urls["preview_url"])[0] == 404
    finally:
        server.stop()
        media.close()


def test_audio_and_arbitrary_path_never_get_a_video_capability(tmp_path):
    media = MediaStore(tmp_path / "library.db")
    source = tmp_path / "sample.wav"
    source.write_bytes(b"audio")
    item = media.import_file(str(source)).item
    server = MediaPreviewServer(media, tmp_path / "cache")
    try:
        for candidate in (item["id"], "../../secret", str(source)):
            with pytest.raises(FileNotFoundError):
                server.thumbnail_url(candidate)
            with pytest.raises(FileNotFoundError):
                server.urls(candidate)
        assert server._server is None
    finally:
        server.stop()
        media.close()


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, box_type) + payload


def _synthetic_mp4(
    fourcc: bytes,
    width: int,
    height: int,
    *,
    avcc_profile: int | None = None,
    rotated: bool = False,
) -> bytes:
    matrix = (0, 65536, 0, -65536, 0, 0, 0, 0, 1073741824) if rotated else (65536, 0, 0, 0, 65536, 0, 0, 0, 1073741824)
    tkhd_payload = (
        b"\x00\x00\x00\x03"
        + b"\x00" * 36
        + struct.pack(">9i", *matrix)
        + struct.pack(">II", width << 16, height << 16)
    )
    hdlr_payload = b"\x00" * 8 + b"vide" + b"\x00" * 12
    extra = _mp4_box(b"avcC", bytes([1, avcc_profile, 0, 31])) if avcc_profile is not None else b""
    visual_entry_body = b"\x00" * 24 + struct.pack(">HH", width, height) + b"\x00" * 50 + extra
    stsd_payload = struct.pack(">II", 0, 1) + _mp4_box(fourcc, visual_entry_body)
    stbl = _mp4_box(b"stbl", _mp4_box(b"stsd", stsd_payload))
    minf = _mp4_box(b"minf", stbl)
    mdia = _mp4_box(b"mdia", _mp4_box(b"hdlr", hdlr_payload) + minf)
    trak = _mp4_box(b"trak", _mp4_box(b"tkhd", tkhd_payload) + mdia)
    return _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isom") + _mp4_box(b"mdat", b"\x00" * 32) + _mp4_box(b"moov", trak)


def test_inspect_video_playback_detects_hevc_rotation_10bit_and_containers(tmp_path):
    h264 = tmp_path / "direct.mp4"
    h264.write_bytes(_synthetic_mp4(b"avc1", 1920, 1080, avcc_profile=100))
    assert inspect_video_playback(h264) == {
        "needs_compat": False, "codec": "avc1", "reason": "", "width": 1920, "height": 1080,
    }

    hevc = tmp_path / "hevc.mp4"
    hevc.write_bytes(_synthetic_mp4(b"hvc1", 2160, 3840))
    assert inspect_video_playback(hevc) == {
        "needs_compat": True, "codec": "hvc1", "reason": "codec:hvc1", "width": 2160, "height": 3840,
    }

    rotated = tmp_path / "rotated_hev1.mp4"
    rotated.write_bytes(_synthetic_mp4(b"hev1", 1920, 1080, rotated=True))
    assert inspect_video_playback(rotated) == {
        "needs_compat": True, "codec": "hev1", "reason": "codec:hev1", "width": 1080, "height": 1920,
    }

    ten_bit = tmp_path / "avc_10bit.mp4"
    ten_bit.write_bytes(_synthetic_mp4(b"avc1", 1280, 720, avcc_profile=110))
    assert inspect_video_playback(ten_bit)["needs_compat"] is True
    assert inspect_video_playback(ten_bit)["reason"] == "avc_profile:110"

    mkv = tmp_path / "clip.mkv"
    mkv.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 32)
    assert inspect_video_playback(mkv)["needs_compat"] is True
    assert inspect_video_playback(mkv)["reason"] == "container:mkv"


def test_compat_video_transcodes_caches_ranges_and_falls_back_to_libx264(tmp_path, monkeypatch):
    media = MediaStore(tmp_path / "library.db")
    source = tmp_path / "hevc_clip.mp4"
    source.write_bytes(_synthetic_mp4(b"hvc1", 1080, 1920))
    item = media.import_file(str(source)).item
    server = MediaPreviewServer(media, tmp_path / "cache" / "video-covers")
    calls: list[bool] = []
    monkeypatch.setattr("app.media_preview.get_ffmpeg", lambda _path="": "fake-ffmpeg")

    def fake_run(ffmpeg: str, src: Path, target: Path, *, use_nvenc: bool) -> bool:
        calls.append(use_nvenc)
        if use_nvenc:
            return False  # Simulate host without NVIDIA NVENC
        target.write_bytes(b"COMPAT-H264-STREAM")
        return True

    monkeypatch.setattr(server, "_run_compat_ffmpeg", fake_run)
    try:
        urls = server.urls(item["id"])
        assert urls["needs_compat"] is True
        assert urls["video_codec"] == "hvc1"
        assert urls["width"] == 1080 and urls["height"] == 1920
        assert "compat=1" in urls["compat_url"]

        code, headers, body = request(urls["compat_url"])
        assert code == 200
        assert body == b"COMPAT-H264-STREAM"
        assert headers["Content-Type"] == "video/mp4"
        assert calls == [True, False]
        assert server._nvenc_available is False

        # Second request hits cache without re-running ffmpeg and supports Range 206.
        code2, headers2, body2 = request(urls["compat_url"], Range="bytes=7-10")
        assert code2 == 206
        assert body2 == b"H264"
        assert headers2["Content-Range"] == "bytes 7-10/18"
        assert calls == [True, False]

        # LRU cache pruning keeps the newest file and deletes oldest opaque cache entries.
        compat_dir = server.compat_cache_dir
        for i in range(25):
            old = compat_dir / f"{i:064x}.mp4"
            old.write_bytes(b"x" * 16)
            ts = time.time() - 1000 + i
            old_stat = (ts, ts)
            import os
            os.utime(old, old_stat)
        server._prune_compat_cache()
        assert len(list(compat_dir.glob("*.mp4"))) <= 20
    finally:
        server.stop()
        media.close()


def test_compat_video_returns_404_when_transcode_fails(tmp_path, monkeypatch):
    media = MediaStore(tmp_path / "library.db")
    source = tmp_path / "broken_hevc.mp4"
    source.write_bytes(_synthetic_mp4(b"hvc1", 1080, 1920))
    item = media.import_file(str(source)).item
    server = MediaPreviewServer(media, tmp_path / "cache" / "video-covers")
    monkeypatch.setattr("app.media_preview.get_ffmpeg", lambda _path="": "fake-ffmpeg")
    monkeypatch.setattr(server, "_run_compat_ffmpeg", lambda *a, **k: False)
    try:
        urls = server.urls(item["id"])
        assert request(urls["compat_url"])[0] == 404
    finally:
        server.stop()
        media.close()


def test_compat_ffmpeg_includes_deinterlace_and_deinterlace_copy_runs(tmp_path, monkeypatch):
    import subprocess
    from app.media_preview import deinterlace_video_file
    from engine.audio import get_ffmpeg

    # 1) Compat preview filter prepends yadif (flagged interlaced frames only) before scale.
    media = MediaStore(tmp_path / "library.db")
    source = tmp_path / "sample.mp4"
    source.write_bytes(_synthetic_mp4(b"hvc1", 1080, 1920))
    server = MediaPreviewServer(media, tmp_path / "cache" / "video-covers")
    seen_cmds = []

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"ok")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("app.media_preview.subprocess.run", fake_run)
    try:
        assert server._run_compat_ffmpeg("ffmpeg", source, tmp_path / "out.mp4", use_nvenc=False) is True
        vf_index = seen_cmds[0].index("-vf")
        vf_arg = seen_cmds[0][vf_index + 1]
        assert vf_arg.startswith("yadif=mode=0:parity=-1:deint=1,scale=")
    finally:
        server.stop()
        media.close()

    # 2) Real bundled FFmpeg deinterlace_video_file creates a valid copy without mutating source.
    monkeypatch.undo()
    ffmpeg = get_ffmpeg()
    real_src = tmp_path / "interlaced_src.mp4"
    gen = subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=0.4",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(real_src),
        ],
        capture_output=True, text=True, check=False,
    )
    assert gen.returncode == 0
    src_bytes_before = real_src.read_bytes()
    repaired = tmp_path / "interlaced_src-去拉丝.mp4"
    assert deinterlace_video_file(real_src, repaired, ffmpeg_path=ffmpeg, use_nvenc=False) is True
    assert repaired.is_file() and repaired.stat().st_size > 0
    assert real_src.read_bytes() == src_bytes_before
