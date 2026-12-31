# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""ASR 转写（冻结项 S4 / §3.1 / §3.2）。

关键改动（相对旧 video_to_article.transcribe_audio）：
1. `transcribe_audio` 返回 `TranscriptionResult`（类型化契约），不再只返 str。
2. `load_whisper_model` 增加 `model_dir` 参数（下载/缓存根，回应 P0-GPU）。
3. CUDA 加载失败由调用方决定回退；本模块只抛 `EngineError`。
4. 重依赖（faster_whisper）惰性 import，便于无 GPU/无模型环境也能 import 本包做 Spike。
"""
from __future__ import annotations

import re
from collections import Counter
from itertools import zip_longest
from typing import Callable, Iterator, List, Optional, Sequence, Tuple

from .contracts import Device, EngineError, TranscriptionResult

# ---------------------------------------------------------------------------
# 无效转写检测（1.3.12）：拦截"非空但无效"的转写，避免幻听文本白白进入
# LLM 整理浪费积分。阈值全部保守设定——宁可放行可疑结果，也不误杀真实
# 语音；误放行的代价只是一次低质量整理，误杀的代价是用户任务直接失败。
# ---------------------------------------------------------------------------
# ≥10s 的音频有效字符（字母/数字/汉字）不足 4 个：视为没有可整理的对白。
_SHORT_CLIP_MIN_DURATION = 10.0
_SHORT_CLIP_MIN_CHARS = 4
# ≥60s 的长音频按密度复核：低于 max(30, 0.05 字/秒) 判无语音。
# 正常语速 3-5 字/秒，1 字/20 秒意味着几乎全程无声。
_DENSITY_MIN_DURATION = 60.0
_DENSITY_CHARS_PER_SEC = 0.05
_DENSITY_MIN_ABS_CHARS = 30
# 幻听循环（纯音乐/无人声常触发 whisper 重复同一句）：≥8 条有效段中同一行
# 占 ≥60%，且置信度差（均值 logprob < -0.8 或段均 no_speech > 0.6）才判。
# 置信度联防是为了放过真实的高重复语音（口号/跟读/咒语式内容）。
_LOOP_MIN_LINES = 8
_LOOP_MIN_LINE_CHARS = 5
_LOOP_TOP_LINE_RATIO = 0.6
_LOOP_BAD_LOGPROB = -0.8
_LOOP_BAD_NO_SPEECH = 0.6
# 置信度极差：均值 logprob < -1.2 或段均 no_speech > 0.85，判疑似非语音。
_NOISE_LOGPROB = -1.2
_NOISE_NO_SPEECH = 0.85
# 非阻断警告线：到达此线但未过硬门的结果，落 manifest 低置信度标记。
_LOW_CONFIDENCE_LOGPROB = -0.9
_LOW_CONFIDENCE_NO_SPEECH = 0.6

# Whisper 训练语料常见"幽灵字幕"与局部低置信复读裁剪阈值（仅在整段门放行后运行）。
_GHOST_CAPTION = re.compile(
    r"请不吝点赞订阅转发打赏支持明镜与点点栏目"
    r"|(?:字幕)?由amara(?:org)?(?:社[群区])?提供"
    r"|字幕由amara(?:org)?"
    r"|subtitlesby(?:the)?amara(?:org)?(?:community)?"
)
_LOW_CONF_GHOST_LINES = frozenset({
    "谢谢观看",
    "感谢观看",
    "谢谢收看",
    "感谢收看",
    "字幕制作",
    "字幕提供",
    "字幕校对",
    "字幕志愿者",
    "thankyouforwatching",
    "thanksforwatching",
    "subtitlesby",
})


def _seg_poor_confidence(seg: object, *, logprob_cut: float, no_speech_cut: float) -> bool:
    no_speech = getattr(seg, "no_speech_prob", None)
    avg_logprob = getattr(seg, "avg_logprob", None)
    return (
        (no_speech is not None and float(no_speech) >= no_speech_cut)
        or (avg_logprob is not None and float(avg_logprob) < logprob_cut)
    )


def _prune_hallucination_segments(seg_list: list) -> list:
    """Remove indisputable Whisper ghost captions and localized low-confidence stutter loops.

    Runs AFTER ``_detect_invalid_transcription`` so whole-file music/noise gates
    keep their exact error classification. Never empties a non-empty transcript.
    """
    if not seg_list:
        return seg_list

    # Pass 1: Drop unmistakable dataset ghost captions (or low-confidence outro credits).
    filtered: list = []
    for seg in seg_list:
        raw_text = str(getattr(seg, "text", "") or "").strip()
        # Formatting can vary in credits. A mere mention in speech is not a credit.
        norm = re.sub(r"\W+", "", raw_text.lower())
        if _GHOST_CAPTION.fullmatch(norm):
            continue
        if (
            norm in _LOW_CONF_GHOST_LINES
            and _seg_poor_confidence(seg, logprob_cut=-1.0, no_speech_cut=0.72)
        ):
            continue
        filtered.append(seg)

    # Pass 2: Collapse localized consecutive stutter runs (>=3 identical lines)
    # when trailing repeats show poor acoustic confidence. Good-confidence real
    # repetition (chants, drills, emphasis) is preserved intact.
    collapsed: list = []
    idx = 0
    total = len(filtered)
    while idx < total:
        seg = filtered[idx]
        norm = _normalize_line(str(getattr(seg, "text", "") or ""))
        if _effective_char_count(norm) < 3:
            collapsed.append(seg)
            idx += 1
            continue
        end = idx + 1
        while end < total and _normalize_line(str(getattr(filtered[end], "text", "") or "")) == norm:
            end += 1
        run = filtered[idx:end]
        if len(run) >= 3:
            trailing = run[1:]
            reliable = [item for item in trailing
                        if not _seg_poor_confidence(item, logprob_cut=-0.60, no_speech_cut=0.50)]
            if len(reliable) * 2 <= len(trailing):
                all_silent = all(
                    getattr(item, "no_speech_prob", None) is not None
                    and float(getattr(item, "no_speech_prob")) >= 0.75
                    for item in run
                )
                if not all_silent:
                    collapsed.append(run[0])
                    collapsed.extend(reliable)
                idx = end
                continue
        collapsed.extend(run)
        idx = end

    if not any(str(getattr(s, "text", "") or "").strip() for s in collapsed):
        return seg_list
    return collapsed


def _effective_char_count(text: str) -> int:
    """字母/数字/汉字计数（剔除标点与空白），用于过短与密度判定。"""
    return sum(1 for ch in text if ch.isalnum())


def _normalize_line(text: str) -> str:
    """忽略句末标点，但保留数值、单位、型号的大小写、符号与分隔。"""
    return " ".join(text.split()).rstrip("。！？!?，,；;….")


def low_confidence_warning(
    avg_logprob: Optional[float], no_speech_prob: Optional[float]
) -> bool:
    """转写是否值得低置信度警示（非阻断，仅落 manifest 标记）。"""
    if avg_logprob is not None and avg_logprob < _LOW_CONFIDENCE_LOGPROB:
        return True
    return no_speech_prob is not None and no_speech_prob > _LOW_CONFIDENCE_NO_SPEECH


def _detect_invalid_transcription(
    text: str,
    segment_texts: List[str],
    duration_sec: float,
    avg_logprob: Optional[float],
    no_speech_mean: Optional[float],
) -> Optional[Tuple[str, str]]:
    """检测"非空但无效"的转写；返回 (EngineError code, message) 或 None。

    只做保守硬判：过短/密度过低（no_speech）、幻听循环
    （repetitive_hallucination）、疑似非语音乱码（suspected_noise）。
    """
    effective = _effective_char_count(text)
    if duration_sec >= _SHORT_CLIP_MIN_DURATION and effective < _SHORT_CLIP_MIN_CHARS:
        return (
            "no_speech",
            f"音频约 {int(duration_sec)} 秒但仅识别到 {effective} 个有效字符，"
            "可能没有可整理的对白；可尝试更换更大的转写模型或指定源语言后重试",
        )
    if duration_sec >= _DENSITY_MIN_DURATION:
        threshold = max(
            _DENSITY_MIN_ABS_CHARS, duration_sec * _DENSITY_CHARS_PER_SEC
        )
        if effective < threshold:
            return (
                "no_speech",
                f"音频约 {int(duration_sec // 60)} 分钟但仅识别到 {effective} 个字符，"
                "可能为纯音乐或无对白内容；可尝试更换更大的转写模型或指定源语言后重试",
            )
    poor_confidence = (
        (avg_logprob is not None and avg_logprob < _LOOP_BAD_LOGPROB)
        or (no_speech_mean is not None and no_speech_mean > _LOOP_BAD_NO_SPEECH)
    )
    lines = [
        normalized
        for normalized in (
            _normalize_line(seg_text) for seg_text in segment_texts if seg_text.strip()
        )
        if _effective_char_count(normalized) >= _LOOP_MIN_LINE_CHARS
    ]
    if poor_confidence and len(lines) >= _LOOP_MIN_LINES:
        top_count = Counter(lines).most_common(1)[0][1]
        if top_count / len(lines) >= _LOOP_TOP_LINE_RATIO:
            return (
                "repetitive_hallucination",
                "识别结果高度重复且置信度低，疑似幻听循环（常见于纯音乐或"
                "无人声片段）；可尝试指定源语言或更换转写模型后重试",
            )
    if (avg_logprob is not None and avg_logprob < _NOISE_LOGPROB) or (
        no_speech_mean is not None and no_speech_mean > _NOISE_NO_SPEECH
    ):
        return (
            "suspected_noise",
            "识别置信度极低，疑似非语音内容（如纯音乐/环境噪声）；"
            "可尝试更换更大的转写模型或检查视频音轨",
        )
    return None



def load_whisper_model(
    model_name: str,
    device: Device,
    model_dir: Optional[str] = None,
) -> Tuple[object, Device]:
    """加载 faster-whisper 模型；失败抛 EngineError。

    模型只使用本地缓存（local_files_only），未下载时不静默联网拉取，
    由用户在「设置 → 模型」主动选择下载。
    """
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise EngineError("model_load_failed", f"faster-whisper 未安装: {e}")

    # Use the same local snapshot as the model inventory. This also preserves
    # legacy HF_HOME/hub caches after configuring an explicit download root.
    from .model_manager import ModelManager, MODELS
    local_model = model_name
    if model_name in {spec.name for spec in MODELS}:
        try:
            state = ModelManager(model_dir).state(model_name)
        except Exception as exc:
            raise EngineError("model_load_failed", "无法读取本地模型缓存，请重新检查") from exc
        if not state.verified:
            raise EngineError("model_missing", "模型尚未就绪：请到「设置 → 模型」下载或修复（" + (state.verification_error or "缓存不完整") + "）")
        local_model = state.path

    failures: list[str] = []
    for compute_type in _compute_type_candidates(device):
        try:
            model = WhisperModel(
                local_model,
                device=device,
                compute_type=compute_type,
                download_root=model_dir,
                local_files_only=True,
            )
            return model, device
        except Exception as exc:
            failures.append(f"{compute_type}: {exc}")
    detail = "; ".join(failures)
    if _is_missing_model_error(detail):
        raise EngineError(
            "model_missing",
            "模型尚未下载：请到「设置 → 模型」页下载后再转写",
        )
    if device == "cuda":
        raise EngineError("cuda_unavailable", f"CUDA 模型加载失败: {detail}")
    raise EngineError("model_load_failed", f"模型加载失败: {detail}")


def _is_missing_model_error(detail: str) -> bool:
    """识别 local_files_only 下模型未下载的常见报错，转成可操作提示。"""
    markers = (
        "not found",
        "could not find",
        "no such file",
        "local_files_only",
        "missing",
        "无法找到",
        "未找到",
    )
    lowered = detail.lower()
    return any(marker in lowered for marker in markers)


def _compute_type_candidates(device: Device) -> tuple[str, ...]:
    """Prefer full FP16 on CUDA, then reduce VRAM before falling back to CPU."""
    if device == "cpu":
        return ("int8",)
    preferred = ("float16", "int8_float16")
    try:
        import ctranslate2

        supported = ctranslate2.get_supported_compute_types("cuda")
    except Exception:
        return preferred
    selected = tuple(value for value in preferred if value in supported)
    return selected or preferred


def probe_cuda(cuda_dll_dir: Optional[str] = None) -> dict[str, object]:
    """Return a serializable CUDA capability report without loading a model."""
    from . import dll

    added_dirs = dll.add_runtime_dll_dirs(cuda_dll_dir)
    try:
        import ctranslate2

        device_count = int(ctranslate2.get_cuda_device_count())
        compute_types = sorted(ctranslate2.get_supported_compute_types("cuda"))
        return {
            "available": device_count > 0 and "float16" in compute_types,
            "device_count": device_count,
            "compute_types": compute_types,
            "dll_dirs": added_dirs,
            "error": "" if device_count > 0 else "未检测到 NVIDIA CUDA 设备",
        }
    except Exception as exc:
        return {
            "available": False,
            "device_count": 0,
            "compute_types": [],
            "dll_dirs": added_dirs,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _clean_segment_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).strip()


_PLACEHOLDER_TITLE_RE = re.compile(
    r"^(?:browser-media|video|audio|media|clip|img|vid|rec|screen|recording)[-_]?\d+"
    r"|^\d+$|^https?://",
    re.IGNORECASE,
)
_HOTWORD_ASCII_RE = re.compile(
    r"C#|(?<![A-Za-z0-9])\.NET\b|[A-Za-z][A-Za-z0-9._+-]{1,24}|\d+(?:\.\d+)?[A-Za-z]{1,4}\b",
    re.IGNORECASE | re.ASCII,
)
_HOTWORD_NOISE = frozenset({
    "mp4", "mkv", "webm", "mov", "avi", "flv", "wav", "mp3", "m4a", "flac", "aac",
    "http", "https", "www", "com", "net", "org", "cn", "io",
    "browser", "media", "video", "audio", "clip", "img", "vid", "rec",
    "screen", "recording", "default", "untitled", "download",
})
_HOTWORD_SPLIT_RE = re.compile(r"[\s,，、。！？!?；;：:|/\\\[\]()（）【】「」『』《》“”\"'·—–]+")


def ascii_hotwords(text: str) -> Iterator[str]:
    """Keep significant spelling in software and model names such as C++ and .NET."""
    for match in _HOTWORD_ASCII_RE.finditer(text):
        token = match.group().rstrip(".,_-")
        if len(token) >= 2:
            yield token


def _title_terms(source_title: str) -> Iterator[str]:
    title = " ".join(str(source_title or "").split()).strip()
    if not title or _PLACEHOLDER_TITLE_RE.match(title):
        return
    for token in ascii_hotwords(title):
        if token.casefold() not in _HOTWORD_NOISE:
            yield token
    for part in _HOTWORD_SPLIT_RE.split(title):
        if 2 <= len(part) <= 12 and re.search(r"[\u4e00-\u9fff]", part):
            yield part


def merge_title_hotwords(
    source_title: str,
    user_hotwords: str = "",
    *,
    subtitle_terms: Sequence[str] = (),
    glossary_hotwords: str = "",
    max_chars: int = 160,
) -> str:
    """Give explicit terms first choice, then share remaining space across sources."""
    limit = max(0, int(max_chars))
    items: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        if not token or not any(c.isalnum() for c in token):
            return
        key = token.casefold()
        if key in seen:
            return
        candidate = " ".join((*items, token))
        if len(candidate) > limit or len(items) >= 12:
            return
        seen.add(key)
        items.append(token)

    for part in re.split(r"[\s,，、;；|]+", (user_hotwords or "").strip()):
        _add(part)
        if len(items) == 12:
            return " ".join(items)
    # A full historical glossary must not displace this recording's title and subtitles.
    history = [t for t in (glossary_hotwords or "").split() if len(t) >= 2]
    for group in zip_longest(_title_terms(source_title), subtitle_terms, history, fillvalue=""):
        for term in group:
            _add(term)
        if len(items) == 12:
            break

    return " ".join(items)


_SPLIT_PUNCT = frozenset("。！？!?；;，,")


def _split_segments_by_words(
    seg_list: list,
    *,
    is_cjk: bool,
    max_seg_seconds: float = 6.0,
    max_seg_chars: int = 42,
) -> list[dict[str, object]]:
    """Split overlong Whisper segments into tight 2–6s clauses using word timestamps."""
    segments: list[dict[str, object]] = []
    for seg in seg_list:
        clean_full = _clean_segment_text(getattr(seg, "text", ""))
        if not clean_full:
            continue
        seg_start = max(0.0, float(getattr(seg, "start", 0.0) or 0.0))
        seg_end = max(seg_start, float(getattr(seg, "end", seg_start) or seg_start))
        words = getattr(seg, "words", None)
        if (
            not words
            or not isinstance(words, (list, tuple))
            or ((seg_end - seg_start) <= max_seg_seconds and len(clean_full) <= max_seg_chars)
        ):
            segments.append({"start": seg_start, "end": seg_end, "text": clean_full})
            continue

        sub_segs: list[dict[str, object]] = []
        buf: list[str] = []
        buf_start: float | None = None
        buf_end: float = seg_start
        prev_end: float | None = None

        def _flush() -> None:
            nonlocal buf, buf_start, buf_end
            if not buf:
                return
            joined = "".join(buf) if is_cjk else " ".join(w.strip() for w in buf if w.strip())
            cleaned = _clean_segment_text(joined)
            if cleaned:
                st = max(0.0, seg_start if buf_start is None else buf_start)
                ed = max(st, buf_end)
                sub_segs.append({"start": round(st, 3), "end": round(ed, 3), "text": cleaned})
            buf = []
            buf_start = None

        for w in words:
            tok = str(getattr(w, "word", "") or "")
            if not tok.strip():
                continue
            try:
                w_start = max(0.0, float(getattr(w, "start", buf_end) or 0.0))
                w_end = max(w_start, float(getattr(w, "end", w_start) or w_start))
            except (TypeError, ValueError):
                w_start = buf_end
                w_end = buf_end
            if buf and prev_end is not None and (w_start - prev_end) >= 0.35:
                cur_len = sum(len(x.strip()) for x in buf)
                if cur_len >= 6 or (buf_end - (buf_start or seg_start)) >= 2.0:
                    _flush()
            if buf_start is None:
                buf_start = w_start
            buf.append(tok)
            buf_end = max(buf_end, w_end)
            prev_end = w_end
            cur_text = "".join(buf) if is_cjk else " ".join(x.strip() for x in buf)
            cur_dur = buf_end - buf_start
            stripped_tok = tok.strip()
            hit_punct = bool(stripped_tok) and stripped_tok[-1] in _SPLIT_PUNCT
            if (
                (hit_punct and (len(cur_text) >= 12 or cur_dur >= 2.5))
                or len(cur_text) >= max_seg_chars
                or cur_dur >= max_seg_seconds
            ):
                _flush()
        _flush()

        # A single zero-length or out-of-order child can invalidate playback for
        # the entire document. Keep the model's parent interval in that case.
        if (
            len(sub_segs) > 1
            and all(seg_start <= s["start"] < s["end"] <= seg_end for s in sub_segs)
            and all(a["end"] <= b["start"] for a, b in zip(sub_segs, sub_segs[1:]))
            and "".join(str(s["text"]) for s in sub_segs).split() == clean_full.split()
        ):
            segments.extend(sub_segs)
        else:
            segments.append({"start": seg_start, "end": seg_end, "text": clean_full})
    return segments


def _join_transcript(segments: list, language: str) -> str:
    if language not in ("zh", "ja", "ko"):
        return " ".join(" ".join(seg.text for seg in segments).split())

    # Respect existing spaces between Latin words and number groups even when
    # Whisper puts the space at a segment boundary. Never invent a separator.
    parts: list[str] = []
    spaced = False
    for seg in segments:
        raw = seg.text
        text = raw.strip()
        if not text:
            spaced = spaced or bool(raw)
            continue
        if parts and (spaced or raw[0].isspace()):
            left, right = parts[-1][-1], text[0]
            if left.isascii() and left.isalnum() and right.isascii() and right.isalnum():
                parts.append(" ")
        parts.append(text)
        spaced = raw[-1].isspace()
    return "".join(parts)


_HAN_COMMA = re.compile(r"(?<=[\u3400-\u9fff]),(?=[\u3400-\u9fff])")


def _chinese_commas(text: str, segments: list[dict[str, object]]) -> str:
    """Mirror a Chinese comma in the transcript and its playback cue.

    The splitter preserves punctuation order, but a comma and its neighbours
    may belong to separate cues. Decide once from the complete transcript.
    """
    normalized = _HAN_COMMA.sub("，", text)
    if normalized == text:
        return text
    commas = (normalized[m.start()] for m in re.finditer(",", text))
    for segment in segments:
        part = str(segment["text"])
        if "," in part:
            segment["text"] = re.sub(",", lambda _: next(commas), part)
    return normalized


def transcribe_audio(
    audio_path: str,
    model,
    model_name: str = "unknown",
    language: str = "zh",
    cancel_check: Callable[[], bool] | None = None,
    progress: Callable[[float], None] | None = None,
    initial_prompt: Optional[str] = None,
    hotwords: str = "",
    use_batched: bool = False,
    batch_size: int = 8,
    word_timestamps: bool = False,
    on_first_segment: Callable[[], None] | None = None,
) -> TranscriptionResult:
    """用更快 whisper 转写音频，返回 `TranscriptionResult`。

    `model_name` 由调用方显式传入：faster-whisper 的 `WhisperModel` 实例
    并不暴露 `model_size_or_path`，若从模型对象反查会恒为 "unknown"。

    `initial_prompt` 为 None 时使用内置中文默认提示（仅标点引导，不含
    话题偏向）；传空字符串表示完全不用提示。`hotwords` 用于提升专有名词
    （人名、产品名）识别率。`use_batched` 启用 faster-whisper 的批量推理
    （GPU 上常见 2-4 倍提速）；批量在任何分段产出前失败时自动退回逐段
    推理，已产出分段后的失败不重跑，避免进度回退和重复计费时长。
    """
    if initial_prompt is None and language == "zh":
        initial_prompt = "以下是简体中文的语音转写，按说话的停顿自然断句，使用完整的标点符号。"
    language_arg = None if language == "auto" else language

    transcribe_kwargs = {
        "language": language_arg,
        "beam_size": 5,
        "vad_filter": True,
        "vad_parameters": dict(min_silence_duration_ms=500),
        "initial_prompt": initial_prompt or None,
    }
    if hotwords.strip():
        transcribe_kwargs["hotwords"] = hotwords.strip()
    if word_timestamps:
        transcribe_kwargs["word_timestamps"] = True

    runner = model
    if use_batched:
        try:
            from faster_whisper import BatchedInferencePipeline
            runner = BatchedInferencePipeline(model=model)
        except Exception:
            runner = model
        else:
            transcribe_kwargs["batch_size"] = max(1, int(batch_size))

    consumed = 0

    def _consume(consumer) -> tuple[list, object]:
        nonlocal consumed
        segs, meta = consumer.transcribe(audio_path, **transcribe_kwargs)
        duration = float(getattr(meta, "duration", 0.0) or 0.0)
        out = []
        for segment in segs:
            if cancel_check is not None and cancel_check():
                raise EngineError("cancelled", "作业已取消")
            out.append(segment)
            consumed += 1
            if consumed == 1 and on_first_segment is not None:
                on_first_segment()
            if progress is not None and duration > 0:
                segment_end = float(getattr(segment, "end", 0.0) or 0.0)
                progress(min(1.0, max(0.0, segment_end / duration)))
        return out, meta

    if cancel_check is not None and cancel_check():
        raise EngineError("cancelled", "作业已取消")
    try:
        seg_list, info = _consume(runner)
    except EngineError:
        raise
    except TypeError:
        if cancel_check is not None and cancel_check():
            raise EngineError("cancelled", "作业已取消") from None
        if consumed > 0 or not transcribe_kwargs.pop("word_timestamps", False):
            raise
        consumed = 0
        seg_list, info = _consume(runner)
    except Exception as exc:
        if cancel_check is not None and cancel_check():
            raise EngineError("cancelled", "作业已取消") from exc
        if runner is model or consumed > 0:
            raise
        print(
            f"[ASR] 批量推理不可用，退回逐段推理: {type(exc).__name__}: {exc}",
            flush=True,
        )
        transcribe_kwargs.pop("batch_size", None)
        consumed = 0
        seg_list, info = _consume(model)
    if cancel_check is not None and cancel_check():
        raise EngineError("cancelled", "作业已取消")
    if progress is not None:
        progress(1.0)

    lang = info.language or ""
    texts: List[str] = [seg.text.strip() for seg in seg_list]
    joined_text = _join_transcript(seg_list, lang)

    if not joined_text.strip():
        raise EngineError(
            "no_speech",
            "未识别到有效语音文本；可尝试更换更大的转写模型或指定源语言后重试",
        )

    # 聚合逐段置信度（faster-whisper Segment 携带 avg_logprob / no_speech_prob）。
    logprobs = [s.avg_logprob for s in seg_list if getattr(s, "avg_logprob", None) is not None]
    no_speech = [s.no_speech_prob for s in seg_list if getattr(s, "no_speech_prob", None) is not None]
    avg_logprob = sum(logprobs) / len(logprobs) if logprobs else None
    no_speech_prob = max(no_speech) if no_speech else None
    no_speech_prob_mean = sum(no_speech) / len(no_speech) if no_speech else None
    duration = float(getattr(info, "duration", 0.0) or 0.0)
    invalid = _detect_invalid_transcription(
        joined_text,
        texts,
        duration,
        avg_logprob,
        no_speech_prob_mean,
    )
    if invalid is not None:
        raise EngineError(invalid[0], invalid[1])

    # 在整段质检通过后，裁剪局部静音/BGM 段的幽灵字幕与低置信复读循环。
    pruned_segs = _prune_hallucination_segments(seg_list)
    if len(pruned_segs) != len(seg_list):
        joined_text = _join_transcript(pruned_segs, lang)

    # 保留带时间轴的分段（词级时间戳开启时自动按停顿/标点切细至 2-6 秒），
    # 供视觉抽帧定位、字幕导出（SRT/VTT）与说话人区分使用。
    segments = _split_segments_by_words(
        pruned_segs, is_cjk=(lang in ("zh", "ja", "ko")),
    )
    if lang == "zh":
        joined_text = _chinese_commas(joined_text, segments)

    return TranscriptionResult(
        text=joined_text,
        language=lang,
        language_probability=info.language_probability,
        duration_sec=duration,
        avg_logprob=avg_logprob,
        no_speech_prob=no_speech_prob,
        no_speech_prob_mean=no_speech_prob_mean,
        backend="local",
        model=str(model_name),
        segments=segments,
    )
