"""spec 053 T4：ingest 接线 —— 原文提实体 → 查 attention → 决定档位。

## 覆盖

- 没配 attention → brief（与改造前一致）
- 配了高档实体 → rich
- 多实体取 max
- 查表失败 → 退回 brief，不阻断
- 实体的识别用原文（不等摘要）
"""

from __future__ import annotations

import pytest

from memory.config import Settings
from memory.services import raw_quote as rq
from memory.services.entity_attention import AttentionStore


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    s = Settings()
    s.MEMORY_NAMESPACE = "att2"
    db = tmp_path / "att2.db"
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    return s, db


def test_no_attention_is_brief(settings) -> None:
    s, _db = settings
    assert rq._detail_level_for("att2", ["今天把接口冻版了"], s) == "brief"


def test_high_attention_gives_rich(settings) -> None:
    s, db = settings
    store = AttentionStore(db)
    store.set("att2", "小王", 0.9)
    got = rq._detail_level_for("att2", ["小王：今天把接口冻版了"], s)
    assert got == "rich", "原文里出现高关注实体 → 该走高档"


def test_mid_attention_gives_normal(settings) -> None:
    s, db = settings
    AttentionStore(db).set("att2", "小王", 0.5)
    assert rq._detail_level_for("att2", ["小王：接口冻版了"], s) == "normal"


def test_multiple_entities_takes_max(settings) -> None:
    s, db = settings
    store = AttentionStore(db)
    store.set("att2", "小王", 0.9)
    store.set("att2", "小李", 0.1)
    got = rq._detail_level_for("att2", ["小王和小李讨论接口"], s)
    assert got == "rich", "多实体取 max（有一个高关注就写细）"


def test_empty_texts_is_brief(settings) -> None:
    s, _db = settings
    assert rq._detail_level_for("att2", [], s) == "brief"
    assert rq._detail_level_for("att2", ["", "  "], s) == "brief"


def test_namespace_isolation(settings) -> None:
    """别的 namespace 的关注度不该影响这个域。"""
    s, db = settings
    AttentionStore(db).set("别的域", "小王", 0.9)
    assert rq._detail_level_for("att2", ["小王：接口冻版了"], s) == "brief"


def test_failure_falls_back_to_brief(monkeypatch) -> None:
    """查表失败绝不能抛 —— 退回 brief，写卡继续。"""
    s = Settings()

    def boom(*a, **kw):
        raise RuntimeError("模拟 SQLite 锁")

    monkeypatch.setattr(rq, "db_path_from_settings", boom)
    assert rq._detail_level_for("att2", ["小王：x"], s) == "brief"


def test_never_raises_on_bad_entities(monkeypatch) -> None:
    """提取器返回怪东西也不该炸。"""
    s = Settings()
    import memory.services.labeler as lab

    monkeypatch.setattr(lab, "extract_entities", lambda text: [None, object()])
    assert rq._detail_level_for("att2", ["随便什么"], s) in ("brief", "normal", "rich")
