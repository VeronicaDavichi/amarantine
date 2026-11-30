"""spec 053 T6：MCP 工具 memory_attention 的护栏。

重点是**防止 LLM 滥用**：它会自己猜「用户大概很关注小张」，
而 attention 会长期影响之后所有摘要的详略。所以：
- note 必填
- 值必须在 0–1
- 记 decided_by=llm 便于人推翻
"""

from __future__ import annotations

import pytest

from memory.config import Settings
from memory.entrypoints.mcp_stdio import _tool_attention
from memory.services.entity_attention import AttentionStore


@pytest.fixture()
def env(tmp_path, monkeypatch):
    s = Settings()
    s.MEMORY_NAMESPACE = "ns_tool"
    db = tmp_path / "t.db"
    import memory.services.raw_quote as rq

    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    return s, db


def _text(result: dict) -> str:
    return "".join(c.get("text", "") for c in result.get("content") or [])


def test_requires_name(env) -> None:
    s, _db = env
    out = _tool_attention(s, {"attention": 0.8, "note": "用户说很在意"})
    assert "实体名" in _text(out)


def test_requires_note(env) -> None:
    """note 必填 —— 这是防 LLM 凭感觉设值的关键护栏。"""
    s, db = env
    out = _tool_attention(s, {"name": "小张", "attention": 0.8})
    assert "note 必填" in _text(out)
    # 且没有真的写进去
    assert AttentionStore(db).get("ns_tool", "小张") is None


def test_empty_note_rejected(env) -> None:
    s, _db = env
    out = _tool_attention(s, {"name": "小张", "attention": 0.8, "note": "   "})
    assert "note 必填" in _text(out)


def test_rejects_out_of_range(env) -> None:
    s, db = env
    out = _tool_attention(s, {"name": "小张", "attention": 1.5, "note": "x"})
    assert "0–1" in _text(out)
    assert AttentionStore(db).get("ns_tool", "小张") is None


def test_rejects_non_numeric(env) -> None:
    s, _db = env
    out = _tool_attention(s, {"name": "小张", "attention": "很高", "note": "x"})
    assert "必须是 0–1 的数字" in _text(out)


def test_success_writes_llm_decided_by(env) -> None:
    s, db = env
    out = _tool_attention(s, {"name": "小张", "attention": 0.85,
                              "note": "用户说：小张的事多记一点"})
    assert "已把「小张」的关注度设为 0.85" in _text(out)
    got = AttentionStore(db).get("ns_tool", "小张")
    assert got is not None
    assert got.attention == 0.85
    assert got.decided_by == "llm", "必须标成 llm，人才能一眼分辨并推翻"
    assert "小张的事多记一点" in got.note


def test_success_message_explains_retroactivity(env) -> None:
    """工具回复要说清「只影响之后」，避免 LLM 以为能改历史。"""
    s, _db = env
    out = _tool_attention(s, {"name": "小李", "attention": 0.5, "note": "用户说在意"})
    assert "只影响" in _text(out)
    assert "之后" in _text(out)


def test_three_tiers_labelled(env) -> None:
    s, _db = env
    for val, want in ((0.1, "日常"), (0.5, "比较在意"), (0.9, "很在意")):
        out = _tool_attention(s, {"name": f"e{val}", "attention": val, "note": "x"})
        assert want in _text(out), f"{val} 应该显示 {want}"


def test_db_failure_returns_error_not_crash(env, monkeypatch) -> None:
    s, _db = env
    import memory.services.raw_quote as rq

    def boom(cfg):
        raise RuntimeError("库锁了")

    monkeypatch.setattr(rq, "db_path_from_settings", boom)
    out = _tool_attention(s, {"name": "小张", "attention": 0.8, "note": "x"})
    assert "设置失败" in _text(out)
