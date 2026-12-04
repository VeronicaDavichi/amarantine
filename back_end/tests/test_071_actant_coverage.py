"""spec 071：每卡至少一条主宾格边（用户约束）+ 用项目机制抽取。

## 用户的约束

> 事情必须要有至少一条主宾格边，不可能一件事情既不关系一个人
> 也不关系一个物也没有造成任何对外物的影响

## 用户的批评（记住）

> 应该用代码抽，别你自己抽，应该使用 amarantine 自己的代码机制抽

所以兜底必须走项目的：
- `RawQuoteStore.texts_for` / `text_map`（存储层）
- `parse_speaker`（前缀解析）
- `label_by_rules` + `merge_speaker_entities`（抽取器）
- `write_known_subjects`（图写入层）

**不许**在 harness 里裸 sqlite3、不许伪造 `Action`。
"""

from __future__ import annotations

import inspect

import pytest


# ---------------------------------------------------------------- 主格边写入


def _harness_file(name: str) -> str:
    """harness 脚本的路径 —— **从 `__file__` 推 repo 根，不写绝对路径**。

    踩过：写死 `/mnt/e/PycharmProjects/...`，本地能过（目录存在），
    CI 在 `/home/runner/work/...` 下直接 FileNotFoundError。
    """
    import pathlib as _p

    return str(_p.Path(__file__).resolve().parents[2] / "harness" / name)


def test_write_known_subjects_exists() -> None:
    from memory.services.actant_edges import write_known_subjects

    assert callable(write_known_subjects)


def test_write_event_node_accepts_extra_subjects() -> None:
    from memory.services.graph_outbox import write_event_node

    sig = inspect.signature(write_event_node)
    assert "extra_subjects" in sig.parameters, (
        "write_event_node 不接受 extra_subjects —— 重建时无法把"
        "「已确认的主体」建成主格边"
    )


def test_extra_subjects_does_not_forge_actions() -> None:
    """**不伪造 Action** —— 那会污染动作层。

    只检查**代码行**，跳过注释 —— 因为注释里恰恰写着
    「为什么不伪造 `Action(verb="参与")`」，那是解释而不是代码。
    """
    from memory.services import graph_outbox

    for line in inspect.getsource(graph_outbox).splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        assert 'verb="参与"' not in line, f"有伪造动作：{line}"
        assert "verb='参与'" not in line, f"有伪造动作：{line}"


def test_actant_edges_has_no_fake_verb() -> None:
    """actant_edges 里不该有**假动词**（如 `verb="参与"`）。

    只检查代码行，跳过注释 —— docstring 里正常会出现「参与者」这种词
    （讲均分时说「n 个参与者」），那不是假动词。
    """
    from memory.services import actant_edges

    for line in inspect.getsource(actant_edges).splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith('"""'):
            continue
        assert 'verb="参与"' not in line, f"有假动词：{line}"
        assert "verb='参与'" not in line, f"有假动词：{line}"


# ---------------------------------------------------------------- 兜底在主线


def test_remember_event_has_speaker_fallback() -> None:
    """兜底要在 `remember_event`（主路径），不是 harness。

    这样 ingest / commit / memory_remember 全部自动满足。
    """
    from memory.services import remember

    src = inspect.getsource(remember.remember_event)
    assert "parse_speaker" in src, "主路径没有前缀解析兜底"
    assert "texts_for" in src, "没从原文取文本"


def test_fallback_only_when_speakers_is_none() -> None:
    """显式传空列表 = 调用方确认「没有说话人」，不该被兜底覆盖。"""
    from memory.services import remember

    src = inspect.getsource(remember.remember_event)
    assert "speakers is None" in src


def test_fallback_uses_project_store_not_raw_sqlite() -> None:
    """兜底要用 `RawQuoteStore`，不是裸 sqlite3。"""
    from memory.services import remember

    src = inspect.getsource(remember.remember_event)
    assert "sqlite3" not in src, "主路径不该出现裸 sqlite3"
    assert "RawQuoteStore" in src


# ---------------------------------------------------------------- 重建脚本


def test_rebuild_uses_project_extractors() -> None:
    """重建脚本必须用项目抽取器，不是自己拼。"""
    p = _harness_file("rebuild_graph_from_cards.py")
    with open(p, encoding="utf-8") as f:
        src = f.read()
    assert "label_by_rules" in src, "没用项目抽取器"
    assert "merge_speaker_entities" in src, "没用说话人注入机制"
    assert "RawQuoteStore" in src, "没用项目存储层"
    assert "import sqlite3" not in src, "不该裸 sqlite3"


def test_rebuild_passes_extra_subjects() -> None:
    p = _harness_file("rebuild_graph_from_cards.py")
    with open(p, encoding="utf-8") as f:
        src = f.read()
    assert "extra_subjects=" in src, "重建没把已知主体传给图写入"


# ---------------------------------------------------------------- 语义


def test_known_subject_uses_default_value() -> None:
    """已知主体用 `DEFAULT_SUBJECT_SUBORDINATION`（0.8），与 actions 推的一致。"""
    from memory.services.actant_edges import DEFAULT_SUBJECT_SUBORDINATION

    assert DEFAULT_SUBJECT_SUBORDINATION == pytest.approx(0.8)


def test_known_subjects_dedup() -> None:
    """重复名字只建一条边（`dict.fromkeys`）。"""
    from memory.services import actant_edges

    src = inspect.getsource(actant_edges.write_known_subjects)
    assert "dict.fromkeys" in src
