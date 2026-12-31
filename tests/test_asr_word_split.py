# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for word-timestamp sub-segment splitting and spoken Chinese numeral fidelity."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.agent_client import _fabricated_numbers
from engine.asr import _split_segments_by_words, transcribe_audio


def test_split_segments_by_words_tightens_long_segments_losslessly():
    words = [
        SimpleNamespace(word="今天", start=0.0, end=0.5),
        SimpleNamespace(word="我们", start=0.5, end=1.0),
        SimpleNamespace(word="评测", start=1.0, end=1.6),
        SimpleNamespace(word="一个", start=1.6, end=2.1),
        SimpleNamespace(word="新模型，", start=2.1, end=3.2),
        SimpleNamespace(word="它的", start=3.8, end=4.3),
        SimpleNamespace(word="推理", start=4.3, end=4.9),
        SimpleNamespace(word="速度", start=4.9, end=5.5),
        SimpleNamespace(word="非常快，", start=5.5, end=6.8),
        SimpleNamespace(word="而且", start=7.4, end=8.0),
        SimpleNamespace(word="显存", start=8.0, end=8.7),
        SimpleNamespace(word="占用", start=8.7, end=9.3),
        SimpleNamespace(word="很低。", start=9.3, end=10.5),
    ]
    full_text = "".join(w.word for w in words)
    seg = SimpleNamespace(start=0.0, end=10.5, text=full_text, words=words)

    out = _split_segments_by_words([seg], is_cjk=True)
    assert len(out) >= 2
    assert "".join(str(s["text"]) for s in out) == full_text
    assert all((float(s["end"]) - float(s["start"])) <= 6.5 for s in out)

    # Segments without word timestamps stay untouched.
    plain_seg = SimpleNamespace(start=0.0, end=12.0, text="这是一段没有词级时间戳的长文本内容。")
    plain_out = _split_segments_by_words([plain_seg], is_cjk=True)
    assert len(plain_out) == 1
    assert plain_out[0]["text"] == "这是一段没有词级时间戳的长文本内容。"


@pytest.mark.parametrize("second", [(8, 8), (6.5, 7.5), (7, 8.5), (-1, 4)])
def test_invalid_child_times_keep_the_playable_parent(second):
    words = [
        SimpleNamespace(word="单价为1.25元。", start=0.0, end=7.0),
        SimpleNamespace(word="运费另计。", start=second[0], end=second[1]),
    ]
    text = "".join(w.word for w in words)
    seg = SimpleNamespace(start=0.0, end=8.0, text=text, words=words)
    assert _split_segments_by_words([seg], is_cjk=True) == [{"start": 0.0, "end": 8.0, "text": text}]


def test_transcribe_audio_retries_gracefully_if_stub_rejects_word_timestamps():
    seen_kwargs: list[dict] = []

    class StubModel:
        def transcribe(self, audio_path, **kwargs):
            seen_kwargs.append(dict(kwargs))
            if "word_timestamps" in kwargs:
                raise TypeError("unexpected keyword argument 'word_timestamps'")
            seg = SimpleNamespace(start=0.0, end=3.0, text="这是一段用于验证词级时间戳降级的语音测试文本。", avg_logprob=-0.2, no_speech_prob=0.05)
            info = SimpleNamespace(language="zh", language_probability=0.99, duration=3.0)
            return [seg], info

    res = transcribe_audio("fake.wav", StubModel(), model_name="tiny", language="zh", word_timestamps=True)
    assert "词级时间戳降级" in res["text"]
    assert len(seen_kwargs) == 2
    assert seen_kwargs[0].get("word_timestamps") is True
    assert "word_timestamps" not in seen_kwargs[1]


def test_spoken_chinese_and_scaled_numerals_are_exempt_while_real_fabrications_caught():
    raw = (
        "这套设备当年卖一万五，后来涨到两千三百多，配件三百五，"
        "团队一共融资一点五万或者1.5万，社区有50k成员，单次测试需要半小时或一刻钟。"
    )
    article = (
        "# 评测\n\n这套设备当年卖 15000 元，配件 350 元，"
        "融资 15000 美元，社区有 50000 人，测试约 30 分钟（0.5 小时）或 15 分钟。"
    )
    assert _fabricated_numbers(raw, article) == []

    # Genuinely invented specs/prices must still be caught!
    bad_article = "# 评测\n\n建议配 RTX 3060 显卡，每次仅需 0.03 元到 0.08 元。"
    fab = _fabricated_numbers("今天聊一聊普通笔记本如何做文字整理。", bad_article)
    assert "3060" in fab and "0.03" in fab and "0.08" in fab
