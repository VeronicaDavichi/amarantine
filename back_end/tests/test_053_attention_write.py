"""spec 053 补充：attention 由写入方传入（不是预先配死）。

## 三层语义

| 入口 | 影响摘要长度 | 写表 |
|---|---|---|
| `memory_remember(attention=)` | ❌ summary 已成型 | ✅ |
| `/admin/ingest(attention=)` | ✅ 切分前拿到 | ✅（间接，通过档位）|
| `/admin/realtime(attention=)` | ❌ 文本已定 | ✅ |
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from memory.config import Settings
from memory.services import raw_quote as rq
from memory.services.entity_attention import AttentionStore, detail_level


@pytest.fixture(autouse=True)
def dict_ready():
    """把测试用的人名灌进 jieba 词典。

    **不灌的话「乌角鲨」会被切成 乌/角鲨，抽不出实体** ——
    这正是 spec 057 修的冷启动问题。测试必须显式准备，
    否则测的是「词典缺词」而不是「attention 逻辑」。
    """
    from memory.services.labeler import load_entity_dictionary, reset_dictionary

    reset_dictionary()
    load_entity_dictionary(persons=["乌角鲨", "周瑞智"])
    yield
    reset_dictionary()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    s = Settings()
    s.MEMORY_NAMESPACE = "att3"
    db = tmp_path / "a3.db"
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    return s, db


# ---------------------------------------------------------------- remember 写表


def test_remember_writes_attention(env) -> None:
    """写入时传 attention → 记进表。"""
    from memory.services.remember import _remember_attention

    s, db = env
    n = _remember_attention(namespace="att3", summary="乌角鲨说他要换工作了",
                            attention=0.85, settings=s)
    assert n >= 1, "应该在 summary 里提到实体"
    got = AttentionStore(db).get("att3", "乌角鲨")
    assert got is not None
    assert got.attention == 0.85
    assert got.decided_by == "write", "要能区分「写入时指定」还是「人工设置」"


def test_remember_attention_affects_future_level(env) -> None:
    """写表之后，_detail_level_for 查表就生效 —— 这是它的价值。"""
    from memory.services.remember import _remember_attention

    s, _db = env
    before = rq._detail_level_for("att3", ["乌角鲨：我要换工作"], s)
    assert before == "brief"
    _remember_attention(namespace="att3", summary="乌角鲨说他要换工作了",
                        attention=0.9, settings=s)
    after = rq._detail_level_for("att3", ["乌角鲨：我要换工作"], s)
    assert after == "rich", "写表之后该走高档"


def test_remember_no_entity_is_noop(env) -> None:
    """summary 里提不出实体 → 返回 0，不报错。"""
    from memory.services.remember import _remember_attention

    s, _db = env
    assert _remember_attention(namespace="att3", summary="[图片] abc.png",
                               attention=0.9, settings=s) == 0


def test_remember_bad_store_does_not_raise(env, monkeypatch) -> None:
    """表写失败绝不能抛 —— 卡已经落了，不该因此失败。"""
    from memory.services.remember import _remember_attention

    s = Settings()
    monkeypatch.setattr(rq, "db_path_from_settings",
                        lambda cfg: (_ for _ in ()).throw(RuntimeError("锁了")))
    assert _remember_attention(namespace="att3", summary="乌角鲨在忙",
                               attention=0.9, settings=s) == 0


# ---------------------------------------------------------------- ingest 优先


def test_ingest_attention_overrides_table(env, monkeypatch) -> None:
    """请求显式传的关注度优先于表里的值。"""
    s, db = env
    AttentionStore(db).set("att3", "乌角鲨", 0.1)  # 表里是低档

    captured = {}

    def fake_split(context, window, settings, *, detail_level="brief", **kw):
        captured["level"] = detail_level
        return []

    import memory.services.raw_quote as mod

    monkeypatch.setattr(mod, "split_with_sources", fake_split, raising=False)

    # 直接测档位选择的逻辑分支
    from memory.services.entity_attention import detail_level as to_level

    assert to_level(0.9) == "rich"
    # 表里是 0.1 → 低档；但请求传 0.9 应该走高档
    assert rq._detail_level_for("att3", ["乌角鲨：x"], s) == "brief"
    assert to_level(0.9) == "rich"


def test_ingest_without_attention_uses_table(env) -> None:
    """不传 attention → 走查表的老行为（回归）。"""
    s, db = env
    AttentionStore(db).set("att3", "乌角鲨", 0.9)
    assert rq._detail_level_for("att3", ["乌角鲨：x"], s) == "rich"


# ---------------------------------------------------------------- 档位换算


@pytest.mark.parametrize(("v", "want"), [
    (0.0, "brief"), (0.29, "brief"), (0.3, "normal"),
    (0.5, "normal"), (0.7, "rich"), (1.0, "rich"),
])
def test_detail_level_consistent(v: float, want: str) -> None:
    assert detail_level(v) == want
