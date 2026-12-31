# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Exercise the actual ASR audio decoder and local replay without a speech model."""
import base64
from contextlib import closing
import io
import subprocess
import wave

import pytest

from app.media_preview import MediaPreviewServer
from engine import audio
from engine.media_store import MediaStore


def _make_recording(source):
    cmd = [audio.get_ffmpeg(), "-nostdin", "-v", "error",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=1"]
    if source.suffix != ".wav":
        cmd += ["-f", "lavfi", "-i", "sine=frequency=880:duration=1"]
        if source.suffix == ".mkv":
            cmd += ["-f", "lavfi", "-i", "color=s=32x32:d=1", "-map", "2:v", "-c:v", "mpeg4"]
        cmd += ["-map", "0:a", "-map", "1:a", "-ac:a:1", "2",
                "-disposition:a:0", "0", "-disposition:a:1", "default", "-c:a", "aac"]
    subprocess.run([*cmd, str(source)], check=True, timeout=10)


@pytest.mark.parametrize("suffix,expected_hz", [(".mkv", 880), (".m4a", 440), (".wav", 440)])
def test_replay_matches_track_fed_to_asr(tmp_path, suffix, expected_hz):
    import numpy as np
    from faster_whisper.audio import decode_audio

    source = tmp_path / ("recording" + suffix)
    _make_recording(source)
    # Mirror run_engine.run: videos are first converted to WAV, audio goes
    # straight to faster-whisper's PyAV decoder, which selects audio stream 0.
    path = str(source)
    if not audio.is_audio_file(path):
        path = audio.extract_audio(path, str(tmp_path / "for-asr.wav"))
    samples = decode_audio(path, sampling_rate=16000)[4000:12000]
    assert np.abs(np.fft.rfft(samples)).argmax() * 2 == expected_hz

    with closing(MediaStore(tmp_path / "library.db")) as media:
        item = media.import_file(str(source)).item
        server = MediaPreviewServer(media, tmp_path / "cache")
        clip = server.transcript_clip(item["id"], item["content_sha256"], 0.25, 0.75,
                                      registered_source=source)
        assert clip["ok"], clip.get("code")
        with wave.open(io.BytesIO(base64.b64decode(clip["audio"]))) as wav:
            assert wav.getnframes() * 2 == wav.getframerate()
            replay = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        assert np.abs(np.fft.rfft(replay)).argmax() * 2 == expected_hz
        assert not server.running
