"""spec 075：recall 默认只查图，`need_detail` 是入参 bool。

## 用户的话

> recall 的时候默认状态就是只查图，只有意图判定
> （这个意图判定我希望成为 recall 的入参 bool）是细节再拉向量

## 两种模式

| `need_detail` | 通道 | 附原文 |
|---|---|---|
| `False`（生产默认） | graph / provenance / hierarchy + 交集/并集/两跳 | 否 |
| `True` | 上面全部 + vector / bm25 / raw_text（+ rerank + 阈值） | 是 |

**意图判定交给调用方**，不再由 `needs_detail(query)` 猜关键词。
"""

from __future__ import annotations

import inspect

import pytest

from memory.services import recall as recall_mod
from memory.services.recall import recall


def _settings():
    from memory.services.local_paths import load_settings_from_project

    return load_settings_from_project()


# ---------------------------------------------------------------- 入参


def test_need_detail_in_signature() -> None:
    sig = inspect.signature(recall)
    assert "need_detail" in sig.parameters
    # 默认 None = 读配置（生产只查图，测试 conftest 关掉）
    assert sig.parameters["need_detail"].default is None


def test_module_switch_exists() -> None:
    assert hasattr(recall_mod, "_NEED_DETAIL_DEFAULT")


def test_config_default_graph_only() -> None:
    from memory.config import Settings

    assert Settings.model_fields["RECALL_GRAPH_ONLY_DEFAULT"].default is True


# ---------------------------------------------------------------- 行为


def test_default_skips_content_channels(monkeypatch) -> None:
    """默认（只查图）不跑 vector/bm25/raw_text。"""
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    s = s.model_copy(update={"RECALL_GRAPH_ONLY_DEFAULT": True})
    r = recall("关于乌角鲨的事", namespace="qq-505456846-v2", settings=s)
    ch = (r.trace or {}).get("channels") or {}
    for name in ("vector", "bm25", "raw_text"):
        assert name not in ch, f"默认模式不该跑 {name}"


def test_need_detail_runs_content_channels(monkeypatch) -> None:
    """`need_detail=True` 才拉向量。"""
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    r = recall("关于乌角鲨的事", namespace="qq-505456846-v2", settings=s,
               need_detail=True)
    ch = (r.trace or {}).get("channels") or {}
    assert any(n in ch for n in ("vector", "bm25", "raw_text")), (
        "need_detail=True 应该跑内容通道"
    )


def test_default_no_raw_quotes(monkeypatch) -> None:
    """默认不附原文 —— 用户：「原文数据量相对较大」。"""
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    s = s.model_copy(update={"RECALL_GRAPH_ONLY_DEFAULT": True})
    r = recall("关于乌角鲨的事", namespace="qq-505456846-v2", settings=s)
    tr = r.trace or {}
    assert tr.get("detail_carried") is False
    assert tr.get("raw_text_used_chars", 0) == 0


def test_need_detail_attaches_raw(monkeypatch) -> None:
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    r = recall("关于乌角鲨的事", namespace="qq-505456846-v2", settings=s,
               need_detail=True)
    tr = r.trace or {}
    assert tr.get("detail_carried") is True


def test_trace_records_effective_value(monkeypatch) -> None:
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    r = recall("关于乌角鲨的事", namespace="qq-505456846-v2", settings=s,
               need_detail=True)
    assert (r.trace or {}).get("need_detail") is True
    assert (r.trace or {}).get("graph_only") is False


# ---------------------------------------------------------------- graph 通道不能被绑掉


def test_graph_channel_runs_in_graph_only_mode() -> None:
    """**关键回归**：默认只查图时 graph 通道必须跑。

    踩过的坑：把「跳过 graph 通道」和 `_graph_only` 绑在一起，
    于是默认模式下「关于乌角鲨的事」返回 0 条材料。
    """
    src = inspect.getsource(recall_mod.recall)
    assert "_skip_graph_channel" in src, "没有独立的 graph 通道开关"
    # graph 注册用 _skip_graph_channel，不是 _graph_only
    idx = src.find('futures["graph"]')
    assert idx > 0
    prior = src[max(0, idx - 300):idx]
    assert "_skip_graph_channel" in prior
    assert "if not _graph_only" not in prior


# ---------------------------------------------------------------- 入口


def test_http_request_has_need_detail() -> None:
    from memory.entrypoints.admin_http import AdminRecallRequest

    assert "need_detail" in AdminRecallRequest.model_fields
    assert AdminRecallRequest.model_fields["need_detail"].default is False


def test_mcp_tool_schema_has_need_detail() -> None:
    from memory.core.tools import TOOLS

    props = TOOLS["memory_recall"]["inputSchema"]["properties"]
    assert "need_detail" in props
    assert props["need_detail"]["type"] == "boolean"
    assert props["need_detail"]["default"] is False
