# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for offline pure-NumPy speaker diarization and prompt wiring."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from engine.agent_client import _timestamped_source, _writer_prompt
from engine.diarization import diarize_segments


def _write_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _synth_voice(duration_sec: float, sr: int, freqs: tuple[float, ...], seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(duration_sec * sr), dtype=np.float32) / float(sr)
    sig = np.zeros_like(t)
    for idx, f in enumerate(freqs):
        amp = 0.5 / (idx + 1)
        sig += amp * np.sin(2.0 * np.pi * f * t)
    sig += 0.015 * rng.standard_normal(sig.shape).astype(np.float32)
    return sig


def test_diarize_segments_protects_monologue_as_single_speaker(tmp_path):
    sr = 16000
    wav_path = tmp_path / "monologue.wav"
    chunks = []
    segments = []
    for idx in range(8):
        start = idx * 3.0
        end = start + 2.8
        # Slight natural pitch drift of the same single speaker.
        chunks.append(_synth_voice(3.0, sr, (180.0 + idx * 2.0, 360.0 + idx * 4.0, 540.0), seed=idx))
        segments.append({"start": start, "end": end, "text": f"单人口播第{idx}段"})
    _write_wav(wav_path, np.concatenate(chunks), sr=sr)

    annotated, count = diarize_segments(wav_path, segments)
    assert count == 1
    assert all("speaker" not in seg for seg in annotated)


def test_diarize_segments_separates_two_distinct_speakers(tmp_path):
    sr = 16000
    wav_path = tmp_path / "interview.wav"
    chunks = []
    segments = []
    # Two clearly distinct spectral envelopes (deep voice vs bright high-formant voice).
    speaker_a = (130.0, 260.0, 390.0, 520.0)
    speaker_b = (1150.0, 2300.0, 3450.0, 4600.0)
    pattern = [0, 0, 1, 1, 0, 0, 1, 1]
    for idx, who in enumerate(pattern):
        start = idx * 3.0
        end = start + 2.8
        freqs = speaker_a if who == 0 else speaker_b
        chunks.append(_synth_voice(3.0, sr, freqs, seed=100 + idx))
        segments.append({"start": start, "end": end, "text": f"对话片段{idx}"})
    _write_wav(wav_path, np.concatenate(chunks), sr=sr)

    annotated, count = diarize_segments(wav_path, segments)
    assert count == 2
    labels = [seg.get("speaker") for seg in annotated]
    assert labels[0] == "说话人 A"
    assert set(labels) == {"说话人 A", "说话人 B"}
    assert labels[0] == labels[1] != labels[2] == labels[3]


def test_diarize_segments_fails_soft_on_short_or_missing_audio(tmp_path):
    sr = 16000
    short_wav = tmp_path / "short.wav"
    _write_wav(short_wav, _synth_voice(5.0, sr, (220.0, 440.0), seed=1), sr=sr)
    segs = [{"start": 0.0, "end": 2.0, "text": "第一句"}, {"start": 2.0, "end": 4.5, "text": "第二句"}]

    annotated, count = diarize_segments(short_wav, segs)
    assert count == 1
    assert all("speaker" not in s for s in annotated)

    annotated_missing, count_missing = diarize_segments(tmp_path / "missing.wav", segs)
    assert count_missing == 1
    assert len(annotated_missing) == 2


def test_timestamped_source_and_writer_prompt_include_speaker_turns():
    segments = [
        {"start": 0.0, "end": 3.0, "text": "欢迎来到本期节目", "speaker": "说话人 A"},
        {"start": 3.5, "end": 7.0, "text": "谢谢邀请", "speaker": "说话人 B"},
    ]
    raw = "欢迎来到本期节目谢谢邀请"
    ts = _timestamped_source(raw, segments)
    assert "[0:00-0:03] [说话人 A] 欢迎来到本期节目" in ts
    assert "[0:03-0:07] [说话人 B] 谢谢邀请" in ts

    prompt_multi = _writer_prompt(ts, "播客访谈")
    assert "对话轮次标注" in prompt_multi
    prompt_mono = _writer_prompt("[0:00-0:03] 单人发言", "单人口播")
    assert "对话轮次标注" not in prompt_mono
