# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
from __future__ import annotations

from pathlib import Path
from unittest import mock

from engine.video_frames import extract_frame_data_urls, sample_timestamps


def test_sample_timestamps_spreads_across_segment_midpoints() -> None:
    rows = [
        {"start": 0.0, "end": 1.0, "text": "第一句"},
        {"start": 4.0, "end": 5.0, "text": "第二句"},
        {"start": 9.0, "end": 10.0, "text": "第三句"},
    ]
    values = sample_timestamps(12.0, rows, count=2)
    assert len(values) == 2
    assert values[0] == 0.5
    assert values[1] == 4.5


def test_extract_frame_data_urls_is_bounded_and_fail_soft(tmp_path: Path) -> None:
    source = tmp_path / "sample.mp4"
    source.write_bytes(b"placeholder")
    completed = mock.Mock(returncode=0, stdout=b"jpeg-bytes", stderr=b"")
    with mock.patch("engine.video_frames.get_ffmpeg", return_value="ffmpeg"), mock.patch(
        "engine.video_frames.subprocess.run", return_value=completed
    ) as run:
        frames = extract_frame_data_urls(source, [0, 1, 2], timeout_sec=1)
    assert len(frames) == 3
    assert frames[0]["timestamp"] == 0.0
    assert str(frames[0]["data_url"]).startswith("data:image/jpeg;base64,")
    assert run.call_count == 3


def test_extract_frame_data_urls_supports_thumbnail_bounds(tmp_path: Path) -> None:
    source = tmp_path / "portrait.mp4"
    source.write_bytes(b"placeholder")
    completed = mock.Mock(returncode=0, stdout=b"jpeg-bytes", stderr=b"")
    with mock.patch("engine.video_frames.get_ffmpeg", return_value="ffmpeg"), mock.patch(
        "engine.video_frames.subprocess.run", return_value=completed
    ) as run:
        frames = extract_frame_data_urls(
            source, [1.0], timeout_sec=1, max_width=480, max_height=720, quality=6
        )
    assert len(frames) == 1
    cmd = run.call_args.args[0]
    vf = cmd[cmd.index("-vf") + 1]
    assert "min(480,iw)" in vf and "min(720,ih)" in vf
    assert cmd[cmd.index("-q:v") + 1] == "6"


def test_parse_locator_seconds_handles_points_ranges_and_invalid() -> None:
    from engine.video_frames import parse_locator_seconds

    assert parse_locator_seconds("2:21") == (141.0, 141.0)
    assert parse_locator_seconds("[0:00-0:25]") == (0.0, 25.0)
    assert parse_locator_seconds("1:02:05") == (3725.0, 3725.0)
    assert parse_locator_seconds("0:30-0:10") == (10.0, 30.0)
    assert parse_locator_seconds("not-a-time") is None
    assert parse_locator_seconds("1:99") is None
    assert parse_locator_seconds("") is None


def test_build_targeted_timestamps_allocates_within_budget_and_clamps() -> None:
    from engine.video_frames import build_targeted_timestamps

    # Single tight point gets 3 frames centered around target timestamp.
    single = build_targeted_timestamps([(10.0, 11.0)], duration_sec=60.0, max_frames=10)
    assert len(single) == 3
    assert [idx for idx, _ in single] == [0, 0, 0]
    assert single[0][1] < single[1][1] < single[2][1]

    # 5 targets get 2 frames each (10 total, bounded by max_frames=10).
    five = build_targeted_timestamps(
        [(10.0, 11.0), (20.0, 21.0), (30.0, 31.0), (40.0, 41.0), (50.0, 51.0)],
        duration_sec=60.0,
        max_frames=10,
    )
    assert len(five) == 10
    assert [sum(1 for idx, _ in five if idx == i) for i in range(5)] == [2, 2, 2, 2, 2]

    # Wide interval samples interior points and clamps to video duration.
    wide = build_targeted_timestamps([(50.0, 62.0)], duration_sec=59.0, max_frames=10)
    assert all(0.0 <= ts <= 58.95 for _, ts in wide)
    assert len(wide) >= 2
