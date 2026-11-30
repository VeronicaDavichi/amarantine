"""spec 053 T3：detail_level 三档作用到两条切分路径的提示词。

## 关键约束

**brief 档必须与改造前逐字节一致** —— 它是绝大多数实体的默认档，
任何措辞漂移都是全局行为变化。
"""

from __future__ import annotations

import pytest

from memory.services import llm_split


class _S:
    LLM_MODEL = "x"
    LLM_PROVIDER = "anthropic"
    LLM_BASE_URL = "http://127.0.0.1:1"
    LLM_API_KEY = "k"
    LLM_TIMEOUT_MS = 1000


# ---------------------------------------------------------------- 档位 → 文本


def test_brief_line_is_unchanged() -> None:
    """brief 的措辞必须和改造前完全一样。"""
    want = ("一句话事件描述（**概括，不要照抄原话**；"
            "纯图片/表情写成「某人在群里发了图片」）")
    assert llm_split.detail_line("brief") == want


def test_three_levels_differ() -> None:
    brief = llm_split.detail_line("brief")
    normal = llm_split.detail_line("normal")
    rich = llm_split.detail_line("rich")
    assert len({brief, normal, rich}) == 3
    assert "两三句" in normal
    assert "背景" in rich


def test_unknown_level_falls_back_to_brief() -> None:
    """脏输入一律退回默认档，不抛。"""
    assert llm_split.detail_line("nonsense") == llm_split.detail_line("brief")
    assert llm_split.detail_line(None) == llm_split.detail_line("brief")
    assert llm_split.detail_line("") == llm_split.detail_line("brief")


# ---------------------------------------------------------------- 上下文路径


def _capture_sourced(monkeypatch, level: str) -> str:
    """跑 split_with_sources，截获 system 提示词。"""
    captured = {}

    def fake_chat(messages, settings, *, system=None, **kw):
        captured["system"] = system
        return '[]'

    monkeypatch.setattr(llm_split, "chat", fake_chat)
    llm_split.split_with_sources(
        context=[],
        window=[{"text": "今天把接口冻版了"}, {"text": "下周一上线"}],
        settings=_S(),
        detail_level=level,
    )
    return captured.get("system") or ""


def test_sourced_brief_uses_brief_wording(monkeypatch) -> None:
    sys_prompt = _capture_sourced(monkeypatch, "brief")
    assert "一句话事件描述" in sys_prompt


def test_sourced_normal_asks_for_more(monkeypatch) -> None:
    sys_prompt = _capture_sourced(monkeypatch, "normal")
    assert "两三句" in sys_prompt
    assert "一句话事件描述" not in sys_prompt


def test_sourced_rich_asks_for_paragraph(monkeypatch) -> None:
    sys_prompt = _capture_sourced(monkeypatch, "rich")
    assert "完整一段" in sys_prompt
    assert "背景" in sys_prompt


def test_sourced_default_is_brief(monkeypatch) -> None:
    """不传 detail_level 时行为与改造前一致。"""
    sys_prompt = _capture_sourced(monkeypatch, llm_split.DEFAULT_DETAIL_LEVEL)
    assert "一句话事件描述" in sys_prompt


# ---------------------------------------------------------------- 简单路径


def _capture_simple(monkeypatch, level: str) -> str:
    captured = {}

    def fake_chat(messages, settings, *, system=None, **kw):
        captured["system"] = system
        return '["一件事"]'

    monkeypatch.setattr(llm_split, "chat", fake_chat)
    # `_split_once` 对「≤40 字且无换行」的文本短路（不值得付一次 LLM 调用），
    # 所以这里必须给一段够长、且带换行的文本，否则截获不到 system。
    text = (
        "小王：今天把接口冻版了，下周一上线，记得加个回滚开关\n"
        "小李：好，我这边测试用例补完，先小流量验证两周再说\n"
        "小王：上次直接切流量出过事故，这次一定要谨慎"
    )
    llm_split.split_all(text, _S(), detail_level=level)
    return captured.get("system") or ""


def test_simple_brief_has_no_suffix(monkeypatch) -> None:
    """brief 不追加任何东西 —— 与改造前逐字节一致。"""
    sys_prompt = _capture_simple(monkeypatch, "brief")
    assert sys_prompt == llm_split._SYSTEM
    assert "补充要求" not in sys_prompt


def test_simple_normal_appends(monkeypatch) -> None:
    sys_prompt = _capture_simple(monkeypatch, "normal")
    assert sys_prompt.startswith(llm_split._SYSTEM)
    assert "两三句" in sys_prompt


def test_simple_rich_appends(monkeypatch) -> None:
    sys_prompt = _capture_simple(monkeypatch, "rich")
    assert "完整一段" in sys_prompt
    assert "后续影响" in sys_prompt


def test_simple_unknown_level_is_brief(monkeypatch) -> None:
    assert _capture_simple(monkeypatch, "乱七八糟") == llm_split._SYSTEM


# ---------------------------------------------------------------- 两条路径一致


def test_both_paths_accept_detail_level() -> None:
    """签名检查：两条路径都要能收 detail_level（spec 053 明确要求）。"""
    import inspect

    for fn in (llm_split.split_with_sources, llm_split.split_all):
        params = inspect.signature(fn).parameters
        assert "detail_level" in params, f"{fn.__name__} 缺 detail_level"
        assert params["detail_level"].default == llm_split.DEFAULT_DETAIL_LEVEL
