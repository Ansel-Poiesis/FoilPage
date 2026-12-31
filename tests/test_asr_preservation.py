# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Keep meaningful differences in ASR output without loading a speech model."""
import json
from pathlib import Path
from types import SimpleNamespace
import wave

import pytest

from app import run_engine
from engine.asr import _chinese_commas, transcribe_audio
from engine.contracts import EngineError


def _model(lines, scores):
    segments = [SimpleNamespace(text=line, start=i, end=i + 1, avg_logprob=score, no_speech_prob=0.01)
                for i, (line, score) in enumerate(zip(lines, scores, strict=True))]
    info = SimpleNamespace(language="zh", language_probability=0.99, duration=len(lines))
    return SimpleNamespace(transcribe=lambda *args, **kw: (iter(segments), info))


@pytest.mark.parametrize("lines", [
    ["单价1.25元。", "单价12.5元。", "单价125元。"],
    ["变化-12%。", "变化12%。", "变化12。"],
    ["成本−15元。", "成本＋15元。", "成本15元。"],
    ["版本A-12。", "版本A1.2。", "版本A12。"],
    ["功率10mW。", "功率10MW。", "功率10MW。"],
    ["编号123 456。", "编号123456。", "编号12 3456。"],
    ["示例C++。", "示例C#。", "示例C。"],
])
def test_local_repeat_filter_preserves_distinct_values_and_identifiers(lines):
    result = transcribe_audio("unused", _model(lines, [-0.1, -0.7, -0.1]))
    assert result["text"] == "".join(lines)
    assert [s["text"] for s in result["segments"]] == lines


def test_chinese_comma_matches_playback_across_cues_and_preserves_notation():
    lines = ["开始,测试,", "接着", ",", "再看1,234.50元,Code,ML。", "甲,乙的版本A-1,2.5。"]
    expected = ["开始，测试，", "接着", "，", "再看1,234.50元,Code,ML。", "甲，乙的版本A-1,2.5。"]
    result = transcribe_audio("unused", _model(lines, [-0.1] * len(lines)), language="auto")
    assert result["text"] == "".join(expected)
    assert result["segments"] == [{"start": i, "end": i + 1, "text": line} for i, line in enumerate(expected)]


def test_chinese_commas_across_empty_cues_and_unscored_whisper_segments():
    cues = [{"text": "报价1,200元,"}, {"text": ""}, {"text": "次日,再查。"}]
    text = _chinese_commas("报价1,200元,次日,再查。", cues)
    assert text == "报价1,200元，次日，再查。" == "".join(c["text"] for c in cues)
    lines = ["报价1,200元,", " ", "", "次日,再查。"]
    result = transcribe_audio("unused", _model(lines, [None] * len(lines)))
    assert result["text"] == text
    assert [cue["start"] for cue in result["segments"]] == [0, 3]
    assert "".join(cue["text"] for cue in result["segments"]) == text


def test_chinese_commas_do_not_modify_other_languages():
    model = _model(["東京,大阪。"], [-0.1])
    _, info = model.transcribe()
    info.language = "ja"
    result = transcribe_audio("unused", model, language="ja")
    assert result["text"] == result["segments"][0]["text"] == "東京,大阪。"


def test_chinese_comma_at_a_word_timestamp_split_keeps_numeric_groups_and_words():
    words = [
        SimpleNamespace(word="接下来核对价格,", start=0.0, end=3.2),
        SimpleNamespace(word="实付1,250.75元。", start=3.4, end=7.1),
    ]
    segment = SimpleNamespace(text="".join(w.word for w in words), words=words, start=0.0, end=7.1)
    info = SimpleNamespace(language="zh", language_probability=1.0, duration=7.1)
    model = SimpleNamespace(transcribe=lambda *_a, **_kw: ([segment], info))
    result = transcribe_audio("unused", model, word_timestamps=True)
    assert result["text"] == "接下来核对价格，实付1,250.75元。"
    assert result["segments"] == [
        {"start": 0.0, "end": 3.2, "text": "接下来核对价格，"},
        {"start": 3.4, "end": 7.1, "text": "实付1,250.75元。"},
    ]
    assert segment.text == "接下来核对价格,实付1,250.75元。"


def test_whole_recording_loop_gate_distinguishes_values_without_disabling_real_loop_checks():
    lines = [f"记录单价{v}元。" for v in ("1.25", "12.5", "125", "-125")] * 2
    result = transcribe_audio("unused", _model(lines, [-0.9] * 8))
    assert len(result["segments"]) == 8
    with pytest.raises(EngineError) as error:
        transcribe_audio("unused", _model(["请关注我们的频道。", "请关注我们的频道！"] * 4, [-0.9] * 8))
    assert error.value.code == "repetitive_hallucination"


def test_local_loop_keeps_high_confidence_repetitions_at_their_own_timestamps():
    result = transcribe_audio("unused", _model(["开机请复核。"] * 4, [-0.1, -0.8, -0.8, -0.1]))
    assert [seg["start"] for seg in result["segments"]] == [0, 3]


def test_only_standalone_attributions_are_removed_from_raw_and_timeline(tmp_path, monkeypatch):
    real = ["今天介绍字幕。", "Amara.org在2025年完成项目。", "这里的字幕由Amara.org社群提供，编号A-12。"]
    lines = real + ["字幕由 Amara.org 社群提供。", "Subtitles by the Amara.org community."]
    model = _model(lines, [-0.1] * len(lines))
    monkeypatch.setattr(run_engine, "_load_model_cached", lambda *_: (model, "cpu"))
    source = tmp_path / "example.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 16000 * len(lines))
    manifest = run_engine.run(str(source), str(tmp_path / "out"), "tiny", "cpu", "zh", "",
                              speaker_diarization_enabled=False, subtitle_anchor_enabled=False)
    assert Path(manifest["raw_path"]).read_text(encoding="utf-8") == "".join(real)
    timeline = json.loads(Path(manifest["segments_path"]).read_text(encoding="utf-8"))
    assert [segment["text"] for segment in timeline] == real
