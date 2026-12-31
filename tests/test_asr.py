# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""ASR segment aggregation and cooperative cancellation tests."""
from __future__ import annotations

import threading
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from engine.asr import load_whisper_model, probe_cuda, transcribe_audio
from engine.contracts import EngineError
from model_cache_fixture import create_model_cache


def _segment(text: str, end: float = 0.0, start: float = 0.0):
    return SimpleNamespace(
        text=text, start=start, end=end, avg_logprob=-0.2, no_speech_prob=0.01,
    )


def _info(language: str = "en"):
    return SimpleNamespace(language=language, language_probability=0.98, duration=4.0)


def test_transcribe_aggregates_segments_without_batch_wrapper() -> None:
    model = SimpleNamespace(
        transcribe=lambda *_args, **_kwargs: (iter([_segment("hello"), _segment("world")]), _info())
    )
    result = transcribe_audio("sample.wav", model, model_name="tiny", language="en")
    assert result["text"] == "hello world"
    assert result["model"] == "tiny"
    assert result["avg_logprob"] == pytest.approx(-0.2)
    assert result["segments"] == [
        {"start": 0.0, "end": 0.0, "text": "hello"},
        {"start": 0.0, "end": 0.0, "text": "world"},
    ]


def test_transcribe_preserves_segment_timestamps_for_subtitles() -> None:
    model = SimpleNamespace(
        transcribe=lambda *_args, **_kwargs: (
            iter([
                _segment(" 你好 ", end=1.5, start=0.2),
                _segment("世界", end=3.2, start=2.0),
                _segment("   ", end=4.0, start=3.5),
            ]),
            _info(language="zh"),
        )
    )
    result = transcribe_audio("sample.wav", model, model_name="tiny", language="zh")
    assert result["segments"] == [
        {"start": 0.2, "end": 1.5, "text": "你好"},
        {"start": 2.0, "end": 3.2, "text": "世界"},
    ]


def test_transcribe_reports_segment_time_progress() -> None:
    model = SimpleNamespace(
        transcribe=lambda *_args, **_kwargs: (
            iter([_segment("hello", 1.0), _segment("world", 3.0)]), _info()
        )
    )
    values: list[float] = []
    transcribe_audio(
        "sample.wav", model, model_name="tiny", language="en",
        progress=values.append,
    )
    assert values == [0.25, 0.75, 1.0]


def test_transcribe_cancels_while_consuming_segments() -> None:
    cancelled = threading.Event()

    def segments():
        yield _segment("first")
        cancelled.set()
        yield _segment("second")

    model = SimpleNamespace(transcribe=lambda *_args, **_kwargs: (segments(), _info()))
    with pytest.raises(EngineError) as raised:
        transcribe_audio(
            "sample.wav", model, model_name="tiny", language="en",
            cancel_check=cancelled.is_set,
        )
    assert raised.value.code == "cancelled"


def test_cuda_model_retries_with_lower_vram_compute_type(tmp_path) -> None:
    create_model_cache(tmp_path)
    calls: list[str] = []

    class FakeWhisperModel:
        def __init__(self, *_args, compute_type: str, **_kwargs):
            calls.append(compute_type)
            if compute_type == "float16":
                raise RuntimeError("out of memory")

    modules = {
        "faster_whisper": SimpleNamespace(WhisperModel=FakeWhisperModel),
        "ctranslate2": SimpleNamespace(
            get_supported_compute_types=lambda _device: {"float16", "int8_float16"}
        ),
    }
    with mock.patch.dict(sys.modules, modules):
        loaded, device = load_whisper_model("tiny", "cuda", str(tmp_path))
    assert isinstance(loaded, FakeWhisperModel)
    assert device == "cuda"
    assert calls == ["float16", "int8_float16"]


def test_load_whisper_model_uses_local_files_only(tmp_path) -> None:
    """模型只读本地缓存：未下载时不静默联网拉取。"""
    captured: dict = {}
    snapshot = create_model_cache(tmp_path)

    class FakeWhisperModel:
        def __init__(self, *_args, **_kwargs):
            captured.update(_kwargs)
            captured["path"] = _args[0]

    modules = {
        "faster_whisper": SimpleNamespace(WhisperModel=FakeWhisperModel),
    }
    with mock.patch.dict(sys.modules, modules):
        load_whisper_model("tiny", "cpu", str(tmp_path))
    assert captured["local_files_only"] is True
    assert captured["path"] == str(snapshot)


def test_load_whisper_model_missing_cache_gives_download_guidance(tmp_path) -> None:
    class FakeWhisperModel:
        def __init__(self, *_args, **_kwargs):
            raise FileNotFoundError("Model not found in cache (local_files_only)")

    modules = {
        "faster_whisper": SimpleNamespace(WhisperModel=FakeWhisperModel),
    }
    with (
        mock.patch.dict(sys.modules, modules),
        pytest.raises(EngineError) as raised,
    ):
        load_whisper_model("tiny", "cpu", str(tmp_path))
    assert raised.value.code == "model_missing"
    assert "设置" in raised.value.message


def test_cuda_probe_is_serializable_when_backend_fails() -> None:
    broken = SimpleNamespace(get_cuda_device_count=mock.Mock(side_effect=OSError("driver")))
    with (
        mock.patch.dict(sys.modules, {"ctranslate2": broken}),
        mock.patch("engine.dll.add_runtime_dll_dirs", return_value=["C:/cuda"]),
    ):
        report = probe_cuda()
    assert report["available"] is False
    assert report["dll_dirs"] == ["C:/cuda"]
    assert "driver" in report["error"]


# ------------------------------------------------------------- 升级维护改造

def _capturing_model(**transcribe_result):
    """Fake faster-whisper model that records the kwargs it was called with."""
    calls: list[dict] = []

    def transcribe(_audio, **kwargs):
        calls.append(kwargs)
        return transcribe_result.get(
            "segments", iter([_segment("内容", 1.0)])
        ), transcribe_result.get("info", _info(language="zh"))

    model = SimpleNamespace(transcribe=transcribe)
    model.calls = calls
    return model


def test_default_zh_prompt_is_neutral_and_hotwords_forwarded() -> None:
    model = _capturing_model()
    transcribe_audio("sample.wav", model, model_name="tiny", language="zh")
    prompt = model.calls[0]["initial_prompt"]
    # 内置默认提示只做标点引导，不得夹带话题偏向（任何领域的视频都可能出现）。
    assert "标点符号" in prompt and "停顿" in prompt
    assert "产品评测" not in prompt and "生活分享" not in prompt

    model = _capturing_model()
    transcribe_audio(
        "sample.wav", model, model_name="tiny", language="zh",
        initial_prompt="自定义领域提示", hotwords="GLM Deno CTranslate2",
    )
    assert model.calls[0]["initial_prompt"] == "自定义领域提示"
    assert model.calls[0]["hotwords"] == "GLM Deno CTranslate2"


def test_empty_prompt_disables_prompt_and_non_zl_default_has_no_prompt() -> None:
    model = _capturing_model()
    transcribe_audio("sample.wav", model, model_name="tiny", language="zh", initial_prompt="")
    assert model.calls[0]["initial_prompt"] is None


def test_merge_title_hotwords_prioritizes_user_and_ignores_placeholders() -> None:
    from engine.asr import merge_title_hotwords

    merged = merge_title_hotwords(
        "实测 DeepSeek V4.1 与 Colab 运行 Qwen3.5 35B 无审查模型",
        user_hotwords="FoilPage, deepseek",
    )
    tokens = merged.split()
    assert tokens[0] == "FoilPage"
    assert tokens[1] == "deepseek"  # 保留用户大小写并按大小写不敏感去重
    assert "V4.1" in tokens or "Colab" in tokens
    assert "35B" in tokens
    assert len(merged) <= 160

    # Synthetic placeholder titles must not pollute hotwords.
    assert merge_title_hotwords("browser-media-1797334534000", "") == ""
    assert merge_title_hotwords("browser-media-1797334534000", "Whisper") == "Whisper"
    assert merge_title_hotwords("video_12345.mp4", "") == ""


def test_run_engine_forwards_none_prompt_and_merged_title_hotwords(tmp_path) -> None:
    from app import run_engine

    audio_file = tmp_path / "demo.wav"
    audio_file.write_bytes(b"fake-wav")
    captured: dict = {}

    def fake_transcribe(_wav, _model, _device, _lang, _model_dir, _cancel, _progress, **kwargs):
        captured.update(kwargs)
        return {
            "text": "这是一段测试语音内容。",
            "language": "zh",
            "language_probability": 0.99,
            "duration_sec": 3.0,
            "avg_logprob": -0.1,
            "no_speech_prob": 0.01,
            "backend": "local",
            "model": "tiny",
            "segments": [{"start": 0.0, "end": 3.0, "text": "这是一段测试语音内容。"}],
        }, "cpu"

    with (
        mock.patch("app.run_engine._transcribe_with_device_fallback", side_effect=fake_transcribe),
        mock.patch("app.run_engine.dll.add_runtime_dll_dirs"),
        mock.patch("engine.subtitles.extract_subtitle_anchor", return_value=("示例", ["罗卡角", "新模型"])),
    ):
        run_engine.run(
            str(audio_file),
            str(tmp_path / "out"),
            "tiny",
            "cpu",
            "zh",
            "",
            job_id="asrprompt01",
            source_title="DeepSeek Flash 实测",
            initial_prompt=None,
            hotwords="FoilPage，沈从文",
            glossary_hotwords=" ".join(f"词典{i}" for i in range(24)),
        )

    assert captured["initial_prompt"] is None
    terms = captured["hotwords"].split()
    assert terms[:2] == ["FoilPage", "沈从文"]
    assert {"DeepSeek", "罗卡角", "词典0"} <= set(terms)
    assert len(terms) == 12


def test_hotword_spelling_and_priority_across_sources():
    from engine.asr import merge_title_hotwords
    from engine.subtitles import extract_subtitle_anchor_terms

    typed = "C++，FoilPage,  1.25 -8% 沈从文 让·雷诺"
    captions = extract_subtitle_anchor_terms("C# 和 C++、.NET 与 GPT-4o 以及 OpenAI")
    assert {"C++", "C#", ".NET", "GPT-4o", "OpenAI"} <= set(captions)
    hints = merge_title_hotwords(
        "foilpage C++ 与 .NET", typed, subtitle_terms=captions,
        glossary_hotwords="FOILPAGE 沈从文 测试条目",
    ).split()
    assert hints[:6] == ["C++", "FoilPage", "1.25", "-8%", "沈从文", "让·雷诺"]
    assert {"C#", ".NET", "GPT-4o", "OpenAI", "测试条目"} <= set(hints)
    assert len(hints) == len(set(t.casefold() for t in hints))
    assert merge_title_hotwords("video123", "1.25 甲乙丙丁 甲", max_chars=6) == "1.25 甲"
    assert merge_title_hotwords("browser-media-123", "", glossary_hotwords="历史词") == "历史词"
    full = [f"自定{i}" for i in range(12)]
    assert merge_title_hotwords("其他", ",".join(full), glossary_hotwords="词典").split() == full


@pytest.mark.parametrize("with_credit", [True, False])
def test_mixed_text_respects_number_and_latin_boundaries_without_inventing_spaces(with_credit):
    lines = ["编号 123", " 456，Open ", "AI 的", " 模型 GPT-", "4o。"]
    if with_credit:
        lines.insert(1, "字幕由 Amara.org 社群提供")
    model = SimpleNamespace(transcribe=lambda *_args, **_kw: (
        iter(_segment(line) for line in lines), _info("zh")))
    assert transcribe_audio("fake.wav", model)["text"] == "编号 123 456，Open AI 的模型 GPT-4o。"

    model = _capturing_model()
    transcribe_audio("sample.wav", model, model_name="tiny", language="en")
    assert model.calls[0]["initial_prompt"] is None


def test_batched_inference_is_used_and_falls_back_before_first_segment() -> None:
    import types as _types

    model = _capturing_model()

    received: list[dict] = []

    class FakeBatched:
        def __init__(self, model):
            self.inner = model

        def transcribe(self, audio, **kwargs):
            received.append(dict(kwargs))
            if "batch_size" in kwargs:
                # 模拟批量分块在产出任何分段前失败（显存不足/分块不兼容）。
                raise RuntimeError("CUDA out of memory during chunking")
            return self.inner.transcribe(audio, **kwargs)

    fake_module = _types.ModuleType("faster_whisper")
    fake_module.BatchedInferencePipeline = FakeBatched
    with mock.patch.dict(sys.modules, {"faster_whisper": fake_module}):
        result = transcribe_audio("sample.wav", model, model_name="tiny", language="zh", use_batched=True)

    assert result["text"] == "内容"
    # 批量轨调用带 batch_size；回退的逐段轨调用不带，且不再二次回退。
    assert "batch_size" in received[0]
    assert len(model.calls) == 1
    assert "batch_size" not in model.calls[0]


def test_batched_failure_after_segments_produced_does_not_replay() -> None:
    import types as _types

    class FakeBatched:
        def __init__(self, model):
            self.inner = model

        def transcribe(self, audio, **kwargs):
            def _gen():
                yield _segment("前半", 1.0)
                raise RuntimeError("device lost mid-batch")
            return _gen(), _info(language="zh")

    fake_module = _types.ModuleType("faster_whisper")
    fake_module.BatchedInferencePipeline = FakeBatched
    model = SimpleNamespace(
        transcribe=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not replay"))
    )
    with mock.patch.dict(sys.modules, {"faster_whisper": fake_module}):
        with pytest.raises(RuntimeError, match="device lost"):
            transcribe_audio("sample.wav", model, model_name="tiny", language="zh", use_batched=True)


@pytest.mark.parametrize("scenario", ["before_first", "after_first", "cancel"])
def test_worker_device_fallback_observes_segments_and_gpu_lifetime(monkeypatch, scenario):
    import weakref
    from app import run_engine

    devices, runs = [], []
    gpu = None
    cancelled = False

    class Model:
        def __init__(self, device):
            self.device = device

        def transcribe(self, *args, **kwargs):
            def segments():
                nonlocal cancelled
                runs.append(self.device)
                if self.device == "cpu":
                    yield _segment("finished", 4.0)
                    return
                if scenario == "after_first":
                    yield _segment("partial", 2.0)
                cancelled = scenario == "cancel"
                raise RuntimeError("device lost")
            return segments(), _info()

    def load(name, device, directory):
        nonlocal gpu
        model = Model(device)
        devices.append(device)
        if device == "cuda":
            gpu = weakref.ref(model)
        else:
            assert gpu() is None
        return model, device

    run_engine.clear_model_cache()
    monkeypatch.setattr(run_engine.asr, "load_whisper_model", load)
    args = ("sample.wav", "tiny", "cuda", "en", "", lambda: cancelled)
    try:
        if scenario == "before_first":
            result, device = run_engine._transcribe_with_device_fallback(*args)
            assert device == "cpu" and result["text"] == "finished"
            assert devices == runs == ["cuda", "cpu"]
        else:
            with pytest.raises(EngineError) as failure:
                run_engine._transcribe_with_device_fallback(*args)
            assert failure.value.code == ("cancelled" if scenario == "cancel" else "transcription_failed")
            assert devices == runs == ["cuda"]
    finally:
        run_engine.clear_model_cache()
