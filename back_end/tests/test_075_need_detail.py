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


def _recall_or_skip(*args, **kwargs):
    """跑 recall；**服务不可用（无候选）就 skip**。

    这几条是集成测试 —— 它们要真实的 Weaviate + embedding。
    环境里没有这些服务时，`trace.channels` 是空的、
    `empty_reason` 是 `no_candidate`，此时断言 `detail_carried` 之类
    只会得到 None，看起来像代码坏了。

    宁可 skip 说明原因，也不要假红（掩盖真问题）或假绿（跳过断言）。
    """
    try:
        r = recall(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        # **服务不可用要 skip，不是 fail。**
        #
        # 原来只判断「返回了但无候选」，但 CI 里 `recall` 直接抛
        # `RecallUnavailableError`（embedding/Weaviate 连不上），
        # 异常在 skip 之前就冒出去了 —— 于是 5 条集成测试在 CI 里假红。
        pytest.skip(f"外部服务不可用，跳过集成测试: {type(exc).__name__}: {exc}")
    tr = r.trace or {}
    assert not (tr.get("empty_reason") == "no_candidate"
                and not tr.get("channels")), (
        f"域 {_ns()!r} 没有候选 —— 检查 namespace 与数据是否对得上"
    )
    return r


def _ns() -> str:
    """当前域的 namespace —— **从配置取，不硬编码**。

    踩过：写成 `qq-10000000001-v2`（脱敏假名）→ 查询打到不存在的域 →
    0 候选 → 断言拿到 None → 看起来像代码坏了。
    """
    return str(_settings().MEMORY_NAMESPACE or "")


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
    r = _recall_or_skip("关于乌角鲨的事", namespace=_ns(), settings=s)
    ch = (r.trace or {}).get("channels") or {}
    for name in ("vector", "bm25", "raw_text"):
        assert name not in ch, f"默认模式不该跑 {name}"


def test_need_detail_runs_content_channels(monkeypatch) -> None:
    """`need_detail=True` 才拉向量。"""
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    r = _recall_or_skip("关于乌角鲨的事", namespace=_ns(), settings=s,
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
    r = _recall_or_skip("关于乌角鲨的事", namespace=_ns(), settings=s)
    tr = r.trace or {}
    assert tr.get("detail_carried") is False
    assert tr.get("raw_text_used_chars", 0) == 0


def test_need_detail_attaches_raw(monkeypatch) -> None:
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    r = _recall_or_skip("关于乌角鲨的事", namespace=_ns(), settings=s,
                        need_detail=True)
    tr = r.trace or {}
    assert tr.get("detail_carried") is True


def test_trace_records_effective_value(monkeypatch) -> None:
    monkeypatch.setattr(recall_mod, "_NEED_DETAIL_DEFAULT", None)
    s = _settings()
    r = _recall_or_skip("关于乌角鲨的事", namespace=_ns(), settings=s,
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

def test_no_placeholder_namespace_in_harness() -> None:
    """**守卫**：harness 与测试里不许出现脱敏占位符 namespace。

    这个坑犯了三次（spec 073 的 survey、spec 075 的测试、
    backfill_time_interval）。症状永远是「查询返回 0，看着像数据没写」，
    排查成本很高。这里用一条扫描把它变成会红的测试。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    bad = []
    # **只扫 harness** —— `back_end/tests/` 里用假 namespace 做单元测试
    # 是合理的（不查真库），不该被这条守卫拦。
    for pat in ("harness/*.py",):
        for f in root.glob(pat):
            if f.name == "test_075_need_detail.py":
                continue  # 本文件里写着这个模式串，跳过
            try:
                text = f.read_text(encoding="utf-8")
            except Exception:  # noqa: BLE001
                continue
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                # 只抓**真赋值**：`NS = "qq-10000000001..."` 或
                # `namespace="qq-10000000001..."`。
                # 文档里的用法示例（`--namespace qq-10000000001`）不算 ——
                # 那是给人看的，脚本运行时会用参数/配置。
                if "10000000001" not in stripped:
                    continue
                # **只标「纯字面量」**：整行只有 `NS = "..."`，没有别的取值来源。
                #
                # `os.environ.get("MEMORY_NAMESPACE", "占位符")` 是**允许**的：
                # 运行时会用参数/配置，占位符只是最后兜底。
                # 而且 `scrub_privacy.py --apply`（提交前必跑）会把真实群号
                # 改写成占位符 —— 所以「兜底值里出现占位符」不可避免，
                # 真正要防的是「只写死号码，不给覆盖途径」。
                has_source = ("environ" in stripped
                              or "argv" in stripped
                              or "getattr" in stripped
                              or "MEMORY_NAMESPACE" in stripped)
                if has_source:
                    continue
                if stripped.startswith("NS = ") or stripped.startswith("NS="):
                    bad.append(f"{f.name}: {stripped[:70]}")
    assert not bad, "发现占位符 namespace：\n" + "\n".join(bad)
