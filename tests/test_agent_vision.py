# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
from __future__ import annotations

import json
from unittest import mock

from engine.agent_client import rewrite_transcript


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_mimo_vision_notes_are_given_to_fidelity_writer() -> None:
    responses = iter([
        {"choices": [{"message": {"content": '{"corrections":[{"frame":1,"visible_text":"米莫","use_when":"纠正同音字"}]}'}}]},
        {"choices": [{"message": {"content": "<!-- FoilPage 标签: 校订 -->\n# 原文\n\n米莫的原话"}}]},
    ])
    captured: list[dict] = []

    def fake_urlopen(request, *_args, **_kwargs):
        captured.append(json.loads(request.data.decode("utf-8")))
        return FakeResponse(next(responses))

    frames = [{"timestamp": 1.0, "data_url": "data:image/jpeg;base64,ZmFrZQ=="}]
    settings = {
        "agent_api_key": "mimo-test-key",
        "agent_provider": "mimo",
        "agent_base_url": "https://api.xiaomimimo.com/v1",
        "agent_model": "mimo-v2.5",
        "agent_vision_model": "mimo-v2.5",
        "agent_vision_enabled": True,
        "agent_vision_frame_count": 1,
        "agent_profile": "knowledge",
        "agent_temperature": 0.2,
        "agent_timeout_seconds": 10,
    }
    with mock.patch("engine.agent_client.extract_frame_data_urls", return_value=frames), mock.patch(
        "engine.agent_client.urlopen", side_effect=fake_urlopen
    ):
        result = rewrite_transcript(
            "米墨的原话",
            settings,
            source_path="sample.mp4",
            segments=[{"start": 0.5, "end": 1.5, "text": "米墨的原话"}],
            duration_sec=2.0,
        )

    assert result.vision_used is True
    assert result.vision_frames == 1
    assert len(captured) == 2
    vision_content = captured[0]["messages"][1]["content"]
    assert any(item.get("type") == "image_url" for item in vision_content)
    assert "视觉模型" in captured[1]["messages"][1]["content"]



def test_explicit_vision_model_enables_vision_with_any_provider():
    """先生 2026-11-02：显式配置视觉模型即启用（DS 文本 + 专用 VL 的组合），
    不再按 MiMo 白名单猜。"""
    from engine.agent_client import _vision_capable

    assert _vision_capable({
        "agent_billing_mode": "byok", "agent_provider": "deepseek",
        "agent_model": "deepseek-v4-flash", "agent_vision_model": "glm-4v-plus",
    }) is True
    assert _vision_capable({
        "agent_billing_mode": "hosted", "agent_vision_model": "glm-4v-plus",
    }) is False, "托管合同仍为纯文本"
    assert _vision_capable({
        "agent_billing_mode": "byok", "agent_provider": "deepseek",
        "agent_model": "deepseek-v4-flash", "agent_vision_model": "",
    }) is False, "未配置视觉模型且主模型非 MiMo 时不启用"


def test_missing_vision_model_skips_review_without_model_guess():
    """主模型与视觉模型都为空时直接跳过，不再回退死名 mimo-v2.5。"""
    from engine.agent_client import _review_video_captions

    notes, frames = _review_video_captions(
        {"agent_vision_model": "", "agent_model": ""}, "key", "unused.mp4", [], 10.0, None)
    assert notes == [] and frames == 0


def test_review_video_captions_failure_does_not_fake_vision_used(caplog) -> None:
    """API 异常或非 JSON 返回时必须返回 ([], 0)，不得假报 vision_used=True。"""
    import logging

    from engine.agent_client import AgentError

    caplog.set_level(logging.WARNING, logger="shengjian.agent")
    frames = [{"timestamp": 2.0, "data_url": "data:image/jpeg;base64,ZmFrZQ=="}]
    settings = {
        "agent_api_key": "ds-test-key",
        "agent_provider": "deepseek",
        "agent_base_url": "https://api.deepseek.com/v1",
        "agent_model": "deepseek-flash",
        "agent_vision_enabled": True,
        "agent_vision_frame_count": 6,
        "agent_profile": "knowledge",
        "agent_editing_level": "balanced",
    }
    responses = iter([
        AgentError("vision timeout"),
        "<!-- FoilPage 标签: 测试 -->\n# 标题\n\n正文内容足够长以通过保真校验。" * 3,
    ])

    def fake_chat(*_args, **_kwargs):
        val = next(responses)
        if isinstance(val, Exception):
            raise val
        return val

    with mock.patch("engine.agent_client.extract_frame_data_urls", return_value=frames), mock.patch(
        "engine.agent_client._chat", side_effect=fake_chat
    ):
        result = rewrite_transcript(
            "正文内容足够长以通过保真校验。" * 3,
            settings,
            source_path="sample.mp4",
            segments=[{"start": 0.0, "end": 5.0, "text": "正文内容足够长以通过保真校验。"}],
            duration_sec=5.0,
        )

    assert result.vision_used is False
    assert result.vision_frames == 0
    assert result.vision_notes_count == 0
    assert any("视觉字幕初检失败" in rec.getMessage() for rec in caplog.records)


def test_targeted_vision_calibration_resolves_doubts_and_exempts_vision_numbers() -> None:
    """端到端：存疑项定点抽帧 + medium 思考校准 + 自动替换 + 视觉数字免误杀降级。"""
    raw_text = (
        "今天我们实测了 Dipset Flash 和 UV4.1 Flash 这两个模型，"
        "整体响应速度非常快，日常写代码和整理资料体验都很流畅。"
    )
    segments = [
        {"start": 0.0, "end": 5.0, "text": "今天我们实测了"},
        {"start": 140.0, "end": 143.0, "text": "Dipset Flash 和 UV4.1 Flash 这两个模型"},
        {"start": 143.0, "end": 148.0, "text": "整体响应速度非常快，日常写代码和整理资料体验都很流畅。"},
    ]
    draft = (
        "<!-- FoilPage 标签: AI模型 -->\n# 模型实测\n\n## 实测表现\n\n"
        "今天我们实测了 Dipset Flash 和 UV4.1 Flash 这两个模型，"
        "整体响应速度非常快，日常写代码和整理资料体验都很流畅。\n\n"
        "## 存疑\n\n"
        "- 「？」Dipset Flash [2:21]（推测：DeepSeek Flash）\n"
        "- 「？」UV4.1 Flash [2:21]（推测：V4.1 Flash）\n"
    )
    cal_reply = json.dumps({
        "resolutions": [
            {
                "index": 1,
                "word": "Dipset Flash",
                "decision": "replace",
                "replacement": "DeepSeek Flash",
                "evidence": "vision",
                "confidence": "high",
                "visible_text": "DeepSeek V4.1 Flash",
                "reason": "字幕明确显示 DeepSeek V4.1 Flash",
            },
            {
                "index": 2,
                "word": "UV4.1 Flash",
                "decision": "replace",
                "replacement": "V4.1 Flash 2026 05",
                "evidence": "vision",
                "confidence": "high",
                "visible_text": "V4.1 Flash 2026 05",
                "reason": "画面标题栏明确展示版本编号 2026 05",
            },
        ]
    }, ensure_ascii=False)

    chat_calls: list[dict] = []

    def fake_chat(_settings, _key, messages, **kwargs):
        chat_calls.append({"messages": messages, "kwargs": kwargs})
        if len(chat_calls) == 1:
            return '{"corrections":[]}'
        if len(chat_calls) == 2:
            return draft
        return cal_reply

    extracted_calls: list[list[float]] = []

    def fake_extract(_src, timestamps, **_kwargs):
        extracted_calls.append(list(timestamps))
        return [
            {"timestamp": float(ts), "data_url": "data:image/jpeg;base64,ZmFrZQ=="}
            for ts in timestamps
        ]

    settings = {
        "agent_api_key": "ds-test-key",
        "agent_provider": "deepseek",
        "agent_base_url": "https://api.deepseek.com/v1",
        "agent_model": "deepseek-flash",
        "agent_vision_enabled": True,
        "agent_vision_frame_count": 6,
        "agent_profile": "knowledge",
        "agent_editing_level": "balanced",
    }
    with mock.patch("engine.agent_client.extract_frame_data_urls", side_effect=fake_extract), mock.patch(
        "engine.agent_client._chat", side_effect=fake_chat
    ):
        result = rewrite_transcript(
            raw_text,
            settings,
            title="DeepSeek Flash 实测",
            source_path="sample.mp4",
            segments=segments,
            duration_sec=180.0,
        )

    assert len(extracted_calls) == 2
    assert len(extracted_calls[0]) <= 3  # 前置锚点收敛 ≤3 帧
    assert all(139.0 <= ts <= 144.0 for ts in extracted_calls[1])  # 后置精准落在 2:21 段
    assert chat_calls[2]["kwargs"].get("reasoning_effort") == "medium"
    cal_content = chat_calls[2]["messages"][1]["content"]
    assert isinstance(cal_content, list) and any(item.get("type") == "image_url" for item in cal_content)
    assert "DeepSeek Flash" in result.markdown
    assert "V4.1 Flash 2026 05" in result.markdown
    assert "Dipset Flash" not in result.markdown
    assert "## 存疑" not in result.markdown
    assert result.fidelity_fallback is False
    assert result.calibration_used is True
    assert result.doubts_resolved == 2
    assert result.vision_used is True
    assert result.vision_notes_count == 2


def test_text_calibration_fixes_high_conf_blocks_non_vision_numbers_and_keeps_hard_doubts() -> None:
    """纯文本二次校准：自动修高置信同音词，保留 keep_doubt，拦截非视觉新多位数字。"""
    raw_text = "AI 又让一个稿位变得更高效，同时这里提到一个未知代号甲乙，另外说到费用问题。" * 2
    draft = (
        "<!-- FoilPage 标签: AI -->\n# 标题\n\n## 内容\n\n"
        + raw_text
        + "\n\n## 存疑\n\n"
        "- 「？」稿位 [0:05]（推测：岗位）\n"
        "- 「？」未知代号甲乙 [0:12]（推测：不确定）\n"
        "- 「？」费用问题 [0:18]（推测：费率 998 元）\n"
    )
    cal_reply = json.dumps({
        "resolutions": [
            {
                "index": 1, "word": "稿位", "decision": "replace", "replacement": "岗位",
                "evidence": "context", "confidence": "high", "reason": "上下文搭配",
            },
            {
                "index": 2, "word": "未知代号甲乙", "decision": "keep_doubt", "replacement": "",
                "evidence": "uncertain", "confidence": "low", "reason": "无法确认",
            },
            {
                "index": 3, "word": "费用问题", "decision": "replace", "replacement": "费率998元",
                "evidence": "context", "confidence": "high", "reason": "臆测数字应被拦截",
            },
        ]
    }, ensure_ascii=False)

    calls = iter([draft, cal_reply])
    settings = {
        "agent_api_key": "ds-test-key",
        "agent_provider": "deepseek",
        "agent_base_url": "https://api.deepseek.com/v1",
        "agent_model": "deepseek-chat",
        "agent_vision_enabled": False,
        "agent_profile": "knowledge",
        "agent_editing_level": "balanced",
    }
    with mock.patch("engine.agent_client._chat", side_effect=lambda *a, **kw: next(calls)) as chat:
        result = rewrite_transcript(raw_text, settings)

    assert chat.call_count == 2
    assert chat.call_args_list[1].kwargs.get("reasoning_effort") == "medium"
    assert "岗位" in result.markdown and "稿位" not in result.markdown.split("## 存疑")[0]
    assert "998" not in result.markdown.split("## 存疑")[0]
    assert "未知代号甲乙" in result.markdown and "## 存疑" in result.markdown
    assert result.calibration_used is True
    assert result.doubts_resolved == 1


def test_calibration_failure_falls_back_gracefully() -> None:
    from engine.agent_client import AgentError

    raw_text = "这段文字包含一个存疑词阿尔法，长度足够用于保真检查。" * 3
    draft = (
        "<!-- FoilPage 标签: 测试 -->\n# 标题\n\n## 小节\n\n"
        + raw_text
        + "\n\n## 存疑\n\n- 「？」阿尔法 [0:05]\n"
    )
    responses = iter([draft, AgentError("calibration timeout")])

    def fake_chat(*_args, **_kwargs):
        val = next(responses)
        if isinstance(val, Exception):
            raise val
        return val

    settings = {
        "agent_api_key": "k",
        "agent_provider": "deepseek",
        "agent_base_url": "https://api.deepseek.com/v1",
        "agent_model": "deepseek-chat",
        "agent_vision_enabled": False,
        "agent_profile": "knowledge",
        "agent_editing_level": "balanced",
    }
    with mock.patch("engine.agent_client._chat", side_effect=fake_chat):
        result = rewrite_transcript(raw_text, settings)

    assert "## 存疑" in result.markdown and "阿尔法" in result.markdown
    assert result.calibration_used is False
    assert result.doubts_resolved == 0


def test_hosted_calibration_respects_call_limit() -> None:
    from test_hosted_long_form import _FakeStage

    raw_text = "这一段话用于测试托管校准额度保护，内容没有数字。" * 3
    draft = (
        "<!-- FoilPage 标签: 托管 -->\n# 标题\n\n## 小节\n\n"
        + raw_text
        + "\n\n## 存疑\n\n- 「？」原词 [0:02]\n"
    )
    cal_reply = json.dumps({
        "resolutions": [{
            "index": 1, "word": "原词", "decision": "keep_text",
            "evidence": "context", "confidence": "high", "reason": "正常表述",
        }]
    }, ensure_ascii=False)
    base_settings = {
        "agent_billing_mode": "hosted",
        "agent_hosted_model": "qwen-plus",
        "agent_model": "qwen-plus",
        "subscription_server_url": "https://pay.example.com",
        "_agent_device_id": "device-x",
        "account_login_token": "token",
        "agent_profile": "knowledge",
        "agent_editing_level": "balanced",
        "agent_vision_enabled": False,
    }
    # call_limit=1: only body call fits, calibration must be skipped.
    with _FakeStage(base_settings, [draft], call_limit=1) as stage:
        tight = rewrite_transcript(raw_text, stage.settings)
    assert tight.request_count == 1 and tight.calibration_used is False
    assert "## 存疑" in tight.markdown

    # call_limit=2: spare slot allows calibration to run and clean the doubt.
    with _FakeStage(base_settings, [draft, cal_reply], call_limit=2) as stage:
        roomy = rewrite_transcript(raw_text, stage.settings)
    assert roomy.request_count == 2 and roomy.calibration_used is True
    assert roomy.doubts_resolved == 1 and "## 存疑" not in roomy.markdown
