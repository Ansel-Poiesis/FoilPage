# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
import logging
import re
from unittest.mock import patch

import pytest
from engine.agent_client import _editing_level_prompt, _readable_fallback, rewrite_transcript, _writer_system_prompt

def _full_prompt(level, profile="knowledge"):
    """合并提示 = 系统提示 + 力度段（2026-11-17 优化版排版规则在系统层）。"""
    return _writer_system_prompt(profile) + _editing_level_prompt(level)

from engine.settings import SettingsStore, SettingsValidationError


@pytest.mark.parametrize("level", ["light", "balanced", "structured", "rewrite"])
def test_every_level_requests_paragraphs_headings_and_emphasis(level):
    """2026-11-17 优化版：排版规则上移到系统提示层，力度段只含力度定义；
    合并后的完整提示（系统+力度）仍必须包含排版要求。"""
    from engine.agent_client import _writer_system_prompt
    combined = _writer_system_prompt("knowledge") + _editing_level_prompt(level)
    assert "分段" in combined and "小标题" in combined and "**加粗**" in combined
    assert "成稿" in _editing_level_prompt(level) or "论述点" in _editing_level_prompt(level)


def test_layout_rules_ask_for_short_paragraphs_and_bold_in_every_paragraph():
    """2026-11-25 先生反馈成稿分段少、加粗少：段落收紧到 1-3 句，加粗从"至多一处"
    改为每段 1-2 处且整句优先。"""
    system = _writer_system_prompt("knowledge")
    assert "每段 1-3 句" in system and "至多一处" not in system
    assert "每段 1-2 处" in system and "整句加粗" in system


def test_bold_rule_forbids_rewriting_the_bolded_sentence():
    """2026-11-25：长文保真降级的疑似诱因是加粗时顺手改写数字——规则明令一字不改。"""
    assert "被加粗的句子连同数字一字不改" in _writer_system_prompt("knowledge")


def test_fidelity_fallback_records_why_it_downgraded(tmp_path, caplog):
    """2026-11-25：长文降级时好时坏却无从定位——触发项写入结果与日志，供清单落盘。"""
    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="test-key", agent_profile="knowledge", agent_editing_level="balanced", agent_vision_enabled=False)
    source = "这一段没有任何数字的原话。" * 40
    caplog.set_level(logging.INFO, logger="shengjian.agent")
    with patch("engine.agent_client._chat", return_value="# 标题\n\n## 小节\n\n" + source + "另外还有 37 和 58。"):
        result = rewrite_transcript(source, settings)
    assert result.fidelity_fallback is True and result.fidelity_fallback_reason == "numbers"
    assert any("保真降级" in record.getMessage() and "reason=numbers" in record.getMessage() for record in caplog.records)
    with patch("engine.agent_client._chat", return_value="# 标题\n\n## 小节\n\n只有一句。"):
        assert rewrite_transcript(source, settings).fidelity_fallback_reason == "short"
    with patch("engine.agent_client._chat", return_value="# 标题\n\n## 小节\n\n只有一句，多了 37 和 58。"):
        assert rewrite_transcript(source, settings).fidelity_fallback_reason == "numbers+short"
    with patch("engine.agent_client._chat", return_value="# 标题\n\n## 小节\n\n" + source):
        result = rewrite_transcript(source, settings)
    assert result.fidelity_fallback is False and result.fidelity_fallback_reason == ""


def test_long_paragraphs_are_split_at_sentence_ends_without_touching_words():
    """2026-11-25 实测：提示词写明每段 1-3 句后，deepseek-flash 在 1.8 万字成稿上仍写出
    9.3 句/段。代码层按句数硬兜底：只加空行不改字，加粗范围内部不切，小数点不算句末。"""
    from engine.agent_client import _split_long_paragraphs

    line = "第一句。第二句。第三句。第四句。**第五句是重点。**第六句。"
    split = _split_long_paragraphs(line)
    assert split == "第一句。第二句。第三句。\n\n第四句。**第五句是重点。**第六句。"
    assert "".join(split.split()) == "".join(line.split())
    assert _split_long_paragraphs("一。二。三。**四。五。**六。") == "一。二。三。\n\n**四。五。**六。"
    assert _split_long_paragraphs("**重点句。**普通句。另一个重点**在这里**。再一句。最后一句？") == \
        "**重点句。**普通句。另一个重点**在这里**。\n\n再一句。最后一句？"
    assert _split_long_paragraphs("小数 3.5 和 3.14 不算句末。二。三。四。") == "小数 3.5 和 3.14 不算句末。二。三。\n\n四。"
    protected = "# 标题\n\n- 一。二。三。四。\n\n```一。二。三。四。\n```\n\n> 引用一。二。三。四。\n\n<!-- FoilPage 标签: 一 -->"
    assert _split_long_paragraphs(protected) == protected
    assert _split_long_paragraphs("一。二。") == "一。二。"


def test_rewrite_splits_model_paragraphs_that_exceed_three_sentences(tmp_path):
    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="test-key", agent_profile="knowledge", agent_editing_level="balanced", agent_vision_enabled=False)
    wall = "第一句。第二句。第三句。第四句。第五句。"
    with patch("engine.agent_client._chat", return_value="# 标题\n\n## 小节\n\n" + wall):
        result = rewrite_transcript(wall, settings)
    assert result.markdown.endswith("## 小节\n\n第一句。第二句。第三句。\n\n第四句。第五句。\n")


def test_fallback_formats_without_dropping_or_reordering_sentences():
    raw = "我们先记录原文，不必急着概括。每一个例子都值得留下，限定条件也不能删掉。" * 12
    output = _readable_fallback(raw, "记录原文")
    assert "\n\n## " in output and "**" in output
    body = re.sub(r"(?m)^#{1,2} .*\n?", "", output).replace("**", "")
    assert "".join(body.split()) == "".join(raw.split())


def test_editing_level_is_sent_to_model(tmp_path):
    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="test-key", agent_profile="knowledge", agent_editing_level="structured", agent_vision_enabled=False)
    with patch("engine.agent_client._chat", return_value="# 标题\n\n测试正文。") as chat:
        rewrite_transcript("测试正文。", settings)
    prompt = chat.call_args.args[2][0]["content"]
    assert "结构整理" in prompt and "全部事实、数字、例子与观点逐项保留" in prompt
    assert "简体中文" in prompt  # 2026-11-17: 繁体禁止语已由 OpenCC 代码层兜底


def test_invalid_editing_level_is_rejected(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    settings = store.defaults()
    settings["agent_editing_level"] = "summarize"
    with pytest.raises(SettingsValidationError):
        store.validate(settings)


@pytest.mark.parametrize("level", ["light", "balanced", "structured"])
def test_every_level_bans_traditional_output_and_quantifies_retention(level):
    prompt = _full_prompt(level)
    assert "简体中文" in prompt
    assert "成稿字数不少于原文的" in prompt
    assert "「？」原词 [mm:ss]" in prompt and "## 存疑" in prompt  # 2026-11-19 存疑文末化


def test_light_level_forbids_merging_and_structured_forbids_reordering():
    light = _full_prompt("light")
    structured = _full_prompt("structured")
    assert "禁止合并、删减或改写" in light
    assert "删除全部口播痕迹" in structured
    assert "分段" in light and "分段" in structured


def test_smart_level_resolves_via_classifier(tmp_path):
    """agent_editing_level=auto 时由分类请求一并给出力度，写进结果与提示词。"""
    from engine.agent_client import rewrite_transcript

    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="test-key", agent_profile="knowledge",
                    agent_editing_level="auto", agent_vision_enabled=False)
    classify = '{"profile":"knowledge","level":"structured"}'

    def fake_chat(_settings, _key, messages, **_kwargs):
        if messages[0]["content"].startswith("你是内容分类器"):
            return classify
        return "# 标题" + chr(10) + chr(10) + "测试正文。"

    with patch("engine.agent_client._chat", side_effect=fake_chat) as chat:
        result = rewrite_transcript("测试正文，内容较长。" * 30, settings)
    writer_prompt = [c for c in chat.call_args_list if c.args[2][0]["content"].startswith("你是 FoilPage")][0].args[2][0]["content"]
    assert "结构整理（成文档）" in writer_prompt
    assert result.editing_level == "structured"
    assert chat.call_count == 2


def test_fixed_level_overrides_classifier_suggestion(tmp_path):
    from engine.agent_client import rewrite_transcript

    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="test-key", agent_profile="knowledge",
                    agent_editing_level="light", agent_vision_enabled=False)

    def fake_chat(_settings, _key, messages, **_kwargs):
        if messages[0]["content"].startswith("你是内容分类器"):
            return '{"profile":"knowledge","level":"structured"}'
        return "# 标题" + chr(10) + chr(10) + "测试正文。"

    with patch("engine.agent_client._chat", side_effect=fake_chat) as chat:
        result = rewrite_transcript("测试正文，内容较长。" * 30, settings)
    writer_prompt = chat.call_args_list[-1].args[2][0]["content"]
    assert "轻整理（口播整理档）" in writer_prompt and "结构整理" not in writer_prompt.split("轻整理")[0]
    assert result.editing_level == "light"


def test_auto_level_is_a_valid_setting(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    settings = store.defaults()
    settings["agent_editing_level"] = "auto"
    store.validate(settings)  # 不抛即通过


def test_timestamped_source_attaches_locators_and_falls_back():
    from engine.agent_client import _timestamped_source

    raw = "第一句话。第二句话。"
    segments = [{"start": 0.0, "end": 3.5, "text": "第一句话。"},
                {"start": 3.5, "end": 8.0, "text": "第二句话。"}]
    stamped = _timestamped_source(raw, segments)
    assert stamped.startswith("[0:00-0:03] 第一句话。")
    assert "[0:03-0:08] 第二句话。" in stamped
    # segments 与原文不一致（旧/部分 sidecar）时必须回退纯文本，绝不改词
    mismatched = [{"start": 0.0, "end": 3.5, "text": "完全不同的内容。"}]
    assert _timestamped_source(raw, mismatched) == raw
    assert _timestamped_source(raw, None) == raw


def test_timestamped_source_merges_very_long_transcripts():
    from engine.agent_client import _timestamped_source

    parts = [f"第{i}句。" for i in range(1200)]
    segments = [{"start": float(i), "end": float(i + 1), "text": text} for i, text in enumerate(parts)]
    stamped = _timestamped_source("".join(parts), segments)
    assert stamped.count(chr(10)) < 700  # 超过 600 段时按相邻合并约束行数


def test_traditional_output_is_converted_to_simplified_in_code(tmp_path):
    """qwen 系快照会无视简体指令（2026-11-02 实测）：opencc 是最终保证。"""
    from engine.agent_client import rewrite_transcript

    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="test-key", agent_profile="knowledge",
                    agent_editing_level="balanced", agent_vision_enabled=False)
    traditional = "# 標題" + chr(10) + chr(10) + "這是一段繁體正文，測試兌底轉換。"
    with patch("engine.agent_client._chat", return_value=traditional):
        result = rewrite_transcript("这是一段正文测试。", settings)
    assert "繁体正文" in result.markdown and "這" not in result.markdown


def test_heading_completeness_is_constrained():
    prompt = _full_prompt("structured")
    assert "不超过 20 字" in prompt, "小标题长度约束仍在完整提示中"


def test_particle_zhu_is_converted_but_word_zhu_is_kept():
    """opencc 盲区：助词"著"须转"着"，显著/著作等词的"著"保留。"""
    from engine.agent_client import _simplified_chinese

    out = _simplified_chinese("他看著石頭，顯著的成效，著名著作，急著出門")
    assert "看着" in out and "急着" in out
    assert "显著" in out and "著名" in out and "著作" in out
    assert "著" not in out.replace("显著", "").replace("著名", "").replace("著作", "")


def test_number_form_and_silent_rewrite_rules_are_in_prompt():
    prompt = _full_prompt("balanced")
    assert "数字写法照抄原文" in prompt


def test_dialogue_prompt_distinguishes_spoken_times_corrections_and_locators():
    turns = [
        {"start": 3, "end": 6, "speaker": "说话人 A", "text": "是下午五点发车吗？"},
        {"start": 6, "end": 11, "speaker": "说话人 B", "text": "五点，不对，五点半。票价可能是 15 元。"},
    ]
    raw = "".join(turn["text"] for turn in turns)
    settings = {"agent_profile": "knowledge", "agent_editing_level": "balanced", "agent_api_key": "fixture"}
    with patch("engine.agent_client._chat", return_value="# 车次\n\n" + raw) as chat:
        rewrite_transcript(raw, settings, title="车次", segments=turns)
    chat.assert_called_once()
    system, user = [msg["content"] for msg in chat.call_args.args[2]]
    assert "保留口述的日期、时刻和时长" in system and "正文中不得出现时间" not in system
    assert "保留更正关系" in system and "单位、范围、约数" in system
    assert "保留否定" in system and "缺少定位或可靠候选时省去相应字段" in system
    assert "每次换人另起一段" in user
    assert user.endswith("[0:03-0:06] [说话人 A] 是下午五点发车吗？\n[0:06-0:11] [说话人 B] 五点，不对，五点半。票价可能是 15 元。")


def test_chunk_prompts_keep_reference_material_separate_and_body_incomplete():
    from engine.agent_client import _writer_chunk_prompt

    text = "下周要把这一批货分给"
    kwargs = {"glossary_block": "\n\n常见易错词参考：甲→乙", "subtitle_anchor": "仓库名称"}
    first, following = [
        _writer_chunk_prompt(text, "访谈", i, 2, [{"visible_text": "仓库甲"}], **kwargs)
        for i in range(2)
    ]
    assert "按首部分格式输出标签行、一级标题" in first
    assert "不要重复标签行和一级标题" in following
    for prompt in (first, following):
        assert "不猜前后文" in prompt and "保留首尾被切开的半句话" in prompt
        assert prompt.count(text) == 1 and prompt.index(text) < prompt.index("仓库甲")
        assert prompt.count("甲→乙") == prompt.count("仓库名称") == 1


def test_doubt_markers_get_deterministic_timestamp_backfill():
    """DS 无视时间标记指令：由代码按 segments 行首定位回填。"""
    from engine.agent_client import _backfill_doubt_timestamps

    timestamped = "[0:12-0:15] 第一句话有存疑词阿尔法。" + chr(10) + "[1:03-1:08] 第二句话没存疑。"
    markdown = "第一段〔待确认：阿尔法〕。结尾〔待确认：找不到的词〕。"
    out = _backfill_doubt_timestamps(markdown, timestamped)
    assert "〔待确认：阿尔法 [0:12-0:15]〕" in out
    assert "〔待确认：找不到的词〕" in out, "定位不到的词保持原样"
    # 已带时间的标注不重复处理
    assert _backfill_doubt_timestamps("〔待确认：x [2:21]〕", timestamped) == "〔待确认：x [2:21]〕"
    # 模型整段照抄区间时同样视为已带标记
    assert _backfill_doubt_timestamps("〔待确认：x [0:10-0:30]〕", timestamped) == "〔待确认：x [0:10-0:30]〕"
    # 无时间戳源时不处理
    assert _backfill_doubt_timestamps("〔待确认：阿尔法〕", "没有定位标记的原文") == "〔待确认：阿尔法〕"


def test_inline_doubt_markers_are_moved_to_end_section():
    """2026-11-19 存疑文末化：正文无行内标记，清单集中文末并回填定位。"""
    from engine.agent_client import _normalize_doubt_section

    timestamped = "[0:12-0:15] 第一句话有存疑词阿尔法。" + chr(10) + "[1:03-1:08] 第二段提到直直木奶茶。"
    markdown = ("# 标题" + chr(10) + chr(10) + "第一段〔待确认：阿尔法〕继续。"
                + chr(10) + chr(10) + "第二段提到直直木〔待确认：直直木〕。")
    out = _normalize_doubt_section(markdown, timestamped)
    body = out.split("## 存疑", 1)[0]
    assert "〔待确认" not in body and "「？」" not in body, "正文必须干净"
    tail = out.split("## 存疑", 1)[1]
    assert "- 「？」阿尔法 [0:12-0:15]" in tail
    assert "- 「？」直直木 [1:03-1:08]" in tail
    assert tail.count("- 「？」") == 2


def test_end_doubt_section_is_normalized_and_capped():
    """模型已按文末格式输出：保留并补定位，超 5 条截断。"""
    from engine.agent_client import _normalize_doubt_section

    timestamped = "[0:10-0:12] 词一的内容。" + chr(10) + "[0:20-0:22] 词二的内容。"
    names = "一二三四五六七"
    items = "".join(f"{chr(10)}- 「？」词{name}（推测：词{name}正）" for name in names)
    markdown = "# 标题" + chr(10) + chr(10) + "正文。" + chr(10) + chr(10) + "## 存疑" + items
    out = _normalize_doubt_section(markdown, timestamped)
    body, tail = out.split("## 存疑", 1)
    assert "「？」" not in body
    assert "- 「？」词一 [0:10-0:12]（推测：词一正）" in tail, "漏定位的清单行按原文回填"
    assert tail.count("- 「？」") == 5, "清单上限 5 条"


def test_no_doubt_items_leave_no_section():
    """无存疑词时不输出文末小节。"""
    from engine.agent_client import _normalize_doubt_section

    markdown = "# 标题" + chr(10) + chr(10) + "干净的正文。"
    assert _normalize_doubt_section(markdown, "[0:10-0:12] 干净的正文。") == markdown


def test_fabricated_numbers_ignore_end_doubt_section():
    """存疑清单的 [mm:ss] 定位数字不是成文数字，不触发保真回退。"""
    from engine.agent_client import _fabricated_numbers

    raw = "有人提到直直木奶茶和电子肠这些词。" * 20
    markdown = ("# 标题" + chr(10) + chr(10) + "正文提到直直木奶茶。" + chr(10) + chr(10)
                + "## 存疑" + chr(10) + chr(10) + "- 「？」直直木 [12:03-12:08]（推测：植脂末）")
    assert _fabricated_numbers(raw, markdown) == []


def test_hosted_vision_gate_by_effective_model():
    """2026-11-19 托管视觉：deepseek-flash 开、qwen 默认档与 byok deepseek 预设关。"""
    from engine.agent_client import _vision_capable

    hosted = {"agent_billing_mode": "hosted"}
    assert _vision_capable({**hosted, "agent_model": "deepseek-flash"}) is True
    assert _vision_capable({**hosted, "agent_model": "DeepSeek-Flash"}) is True
    assert _vision_capable({**hosted, "agent_model": "qwen-plus"}) is False
    assert _vision_capable({**hosted, "agent_model": "", "agent_hosted_model": "deepseek-flash"}) is True
    assert _vision_capable({"agent_billing_mode": "byok", "agent_provider": "deepseek",
                            "agent_model": "deepseek-chat"}) is False


def test_rewrite_moves_inline_doubts_to_tail(tmp_path):
    """端到端：模型输出行内标记时，成稿正文干净、清单在文末且不触发保真回退。"""
    from unittest.mock import patch
    from engine.agent_client import rewrite_transcript

    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="k", agent_profile="knowledge",
                    agent_editing_level="balanced", agent_vision_enabled=False)
    raw = "大家讲到直直木这个词，还有别的细节。本地识别可以在家用电脑运行，成本很低，隐私不出本机。" * 3
    article = ("<!-- FoilPage 标签: 测试 -->" + chr(10) + "# 标题" + chr(10) + chr(10)
               + "正文讲直直木〔待确认：直直木〕与本地识别，细节保持原样，顺序与限定条件都不动，也不改写说话人的立场。"
               + chr(10) + chr(10)
               + "成稿继续展开原有的例子与限定条件，不写原文没有的数字，也不改变任何立场，成稿字数不少于原文的百分之八十五。")
    with patch("engine.agent_client._chat", return_value=article):
        result = rewrite_transcript(raw, settings)
    assert result.fidelity_fallback is False
    body = result.markdown.split("## 存疑")[0]
    assert "〔待确认" not in body and "「？」" not in body
    assert "- 「？」直直木" in result.markdown


def test_fidelity_floor_is_tier_aware():
    """高填充口播的合法成文不因固定 55% 线被误判回退。"""
    from engine.agent_client import _FIDELITY_FLOORS, _needs_fidelity_fallback

    filler = "呃 这个 就是说 对吧 " * 40
    core = "本地识别可以在家用电脑运行，成本每次几分钱，隐私不出本机。"
    raw = filler + core + filler
    compact = "# T" + chr(10) + chr(10) + core
    # 现状旧行为（无档位）：误判
    assert _needs_fidelity_fallback(raw, compact) is True
    # 档位感知：structured 允许到 60%，此例成文约 9% 仍拦（真摘要）；
    # 验证方向：balanced(0.70) 线 < 旧 0.55？否——线更高更严，正确性在于随档放宽
    assert _FIDELITY_FLOORS == {"light": 0.85, "balanced": 0.70, "structured": 0.60, "rewrite": 0.35}
    # 混合文（约 65% 为实质内容）：合法成文比例 ~0.62，structured(0.60) 不误伤，light(0.85) 拦截
    mixed = "呃 这个 对吧 " * 10 + core * 5
    article = "# T" + chr(10) + chr(10) + core * 5
    assert _needs_fidelity_fallback(mixed, article, _FIDELITY_FLOORS["structured"]) is False
    assert _needs_fidelity_fallback(mixed, article, _FIDELITY_FLOORS["light"]) is True


def test_fabricated_numbers_trigger_verbatim_fallback(tmp_path):
    """对抗输入让模型编造规格与价格：≥2 个新数字直接降级逐字排版。"""
    from unittest.mock import patch
    from engine.agent_client import rewrite_transcript

    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="k", agent_profile="knowledge",
                    agent_editing_level="structured", agent_vision_enabled=False)
    raw = "大家好讲三件事。本地识别用显卡就能跑。成本每次几分钱。" * 5
    fabricated = ("# 标题" + chr(10) + chr(10)
                  + "消费级 GPU（如 RTX 3060）即可，约 0.03 至 0.08 元/次。" * 8)
    with patch("engine.agent_client._chat", return_value=fabricated):
        result = rewrite_transcript(raw, settings)
    assert result.fidelity_fallback is True
    assert "3060" not in result.markdown and "0.03" not in result.markdown
    # 逐字回退保留全部原文
    assert "本地识别用显卡就能跑" in result.markdown


def test_single_number_correction_survives_fabrication_floor(tmp_path):
    """单个合理纠错（如 40节气→24节气）不触发回退。"""
    from unittest.mock import patch
    from engine.agent_client import rewrite_transcript

    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(agent_api_key="k", agent_profile="knowledge",
                    agent_editing_level="balanced", agent_vision_enabled=False)
    raw = "讲农事知识。当40节气土壤错误被时代化与抛弃。滋养万物。" * 8
    corrected = ("# 标题" + chr(10) + chr(10)
                 + "讲农事知识。当 24节气 土壤错误被时代化与抛弃。滋养万物。" * 8)
    with patch("engine.agent_client._chat", return_value=corrected):
        result = rewrite_transcript(raw, settings)
    assert result.fidelity_fallback is False
    assert "24节气" in result.markdown


def test_doubt_marker_bar_and_cap_are_in_prompt():
    """2026-11-04 病例：5182 字成稿带 14 处待确认（含"鸡蛋""千万"这类常用词）。
    2026-11-19 起存疑移到文末清单：上限 5 条、正文禁行内标记；错字规则覆盖生活专名。"""
    prompt = _full_prompt("balanced")
    assert "全文不超过 5 处" in prompt
    assert "正文中不得出现〔待确认〕" in prompt
    system = _writer_system_prompt_for_test()
    assert "搭配明显生硬的常用词按语境直接修正" in system  # 2026-11-17 优化版措辞
    assert "淀粉肠" in system and "植脂末" in system  # 2026-11-19 生活专名领域词表
    assert "不得照抄该段首句" in system  # 小标题不得与段首句重复
    assert "有一句话说说" in _full_prompt("light")  # light 档口误叠字微修


def _writer_system_prompt_for_test() -> str:
    from engine.agent_client import _writer_system_prompt
    return _writer_system_prompt("knowledge")


def test_fallback_rebuilds_paragraphs_from_segments():
    """whisper 中文转写常整篇无标点（2026-11-03 病例：2094 字单块）。
    有字幕分段时按分段重建段落，绝不再产出整屏大段。"""
    seg_text = "今天讲三个重点第一个重点是费率第二个重点是合规第三个重点是到账" * 8
    unit = len(seg_text) // 4
    segments = [
        {"start": i * 5.0, "end": (i + 1) * 5.0, "text": seg_text[i * unit:(i + 1) * unit]}
        for i in range(4)
    ]
    raw = seg_text
    output = _readable_fallback(raw, "费率与合规", segments)
    body = [p for p in output.split("\n") if p.strip() and not p.startswith("#")]
    assert len(body) >= 2, "分段信息必须用于切分段落"
    joined = "".join(re.sub(r"\*+", "", "".join(body)).split())
    assert joined == "".join(raw.split()), "回退不得丢字或改字"


def test_fallback_hard_splits_unpunctuated_wall():
    raw = "这是一整段没有任何标点的长转写内容" * 30  # 480 字无任何标点
    output = _readable_fallback(raw, "无标点")
    body = [p for p in output.split("\n") if p.strip() and not p.startswith("#")]
    assert len(body) >= 2, "无标点长文必须硬切段落"
    assert all(len(p) <= 220 for p in body)
    joined = "".join(re.sub(r"\*+", "", "".join(body)).split())
    assert joined == "".join(raw.split())


def test_chinese_numeral_conversion_is_not_fabrication():
    """费率视频口播"百分之三十八"成文写 38%/0.38 是格式换算，不是编造；
    真编造（源里无可换算数字）仍然拦截。"""
    from engine.agent_client import _fabricated_numbers

    raw = "这个通道的费率是百分之三十八结算是千分之五到账要扣零点三八"
    markdown = "费率是 38%（0.38），结算 0.5%，到账扣 0.38。"
    assert _fabricated_numbers(raw, markdown) == []

    raw2 = "今天聊聊火锅底料怎么做才香"
    fabricated = _fabricated_numbers(raw2, "每单成本约 0.03 至 0.08 元。")
    assert "0.03" in fabricated and "0.08" in fabricated


def test_digit_by_digit_chinese_numbers_are_valid_format_changes():
    from engine.agent_client import _fabricated_numbers
    raw = "二零二六年，编号一二三四五，邮编六一零零零零，金额二点三五元。"
    assert _fabricated_numbers(raw, "2026年，编号12345，邮编610000，金额2.35元。") == []
    assert _fabricated_numbers(raw, "额外成本98.76元、54.32元。") == ["54.32", "98.76"]


@pytest.mark.parametrize("delimiter", ["，", "、", ","])
def test_fallback_preserves_punctuation_at_long_paragraph_cut(delimiter):
    raw = "这是需要保留的原文" * 19 + delimiter + "后面的论述也必须完整保留" * 22
    output = _readable_fallback(raw, "长文")
    body = re.sub(r"(?m)^#{1,2} .*\n?", "", output).replace("**", "")
    assert "".join(body.split()) == "".join(raw.split())


def test_chinese_approx_pairs_fractions_and_list_prefixes_are_not_fabrications():
    from engine.agent_client import _fabricated_numbers

    raw = "一个月挣五六千块，成本两三百，黄金每年磨去一千四百分之一，规模达到三亿。"
    article = (
        "# 账本\n\n"
        "10. 一个月挣 5000-6000 块，成本 200-300 [01:25]。\n"
        "11. 黄金每年磨去 1/1400，规模达到 300000000。\n\n"
        "## 存疑清单\n\n- 「？」某词 [12:34]\n"
    )
    assert _fabricated_numbers(raw, article) == []


def test_fabricated_numbers_self_heals_before_falling_back(tmp_path):
    """正文内容完整但偶发多出两位阿拉伯数字时，先定向修复，避免整篇长文退回原稿。"""
    settings = SettingsStore(base_dir=tmp_path).defaults()
    settings.update(
        agent_api_key="test-key", agent_profile="knowledge",
        agent_editing_level="balanced", agent_vision_enabled=False,
    )
    source = "这一段讨论核心思想与工作价值，没有具体参数与价格。" * 15
    drifted = (
        "<!-- FoilPage 标签: 思考 -->\n# 标题\n\n## 核心观点\n\n"
        + source + "这里误写成第 37 条与第 58 条。"
    )
    repair_reply = '{"fixes":[{"find":"这里误写成第 37 条与第 58 条。","replace":"这里延续原话表述。"}]}'
    replies = iter([drifted, repair_reply])

    with patch("engine.agent_client._chat", side_effect=lambda *_a, **_kw: next(replies)) as chat:
        result = rewrite_transcript(source, settings)
    assert chat.call_count == 2
    assert result.fidelity_fallback is False
    assert "37" not in result.markdown and "58" not in result.markdown
    assert "## 核心观点" in result.markdown
