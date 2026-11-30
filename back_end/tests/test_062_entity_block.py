"""spec 062：按人屏蔽 —— 检索时过滤，不删历史。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from memory.services.entity_block import BlockStore, blocked_names

TOKEN = "test-token"


@pytest.fixture()
def store(tmp_path) -> BlockStore:
    return BlockStore(tmp_path / "b.db")


# ---------------------------------------------------------------- 存储


def test_add_and_list(store) -> None:
    store.add("ns", "小明", reason="不想看到")
    rows = store.list_all("ns")
    assert len(rows) == 1
    assert rows[0].name == "小明"
    assert rows[0].reason == "不想看到"


def test_add_twice_updates_reason(store) -> None:
    store.add("ns", "小明", reason="旧原因")
    store.add("ns", "小明", reason="新原因")
    assert len(store.list_all("ns")) == 1
    assert store.list_all("ns")[0].reason == "新原因"


def test_remove(store) -> None:
    store.add("ns", "小明")
    assert store.remove("ns", "小明") is True
    assert store.list_all("ns") == []
    assert store.remove("ns", "小明") is False


def test_names(store) -> None:
    store.add("ns", "A")
    store.add("ns", "B")
    assert store.names("ns") == {"A", "B"}


def test_namespace_isolated(store) -> None:
    store.add("a", "小明")
    assert store.names("b") == set()
    assert store.names("a") == {"小明"}


def test_empty_name_rejected(store) -> None:
    with pytest.raises(ValueError):
        store.add("ns", "   ")


def test_names_failure_returns_empty(tmp_path, monkeypatch) -> None:
    """读表失败必须返回空集 —— 绝不能拖垮召回。"""
    import memory.services.entity_block as mod

    monkeypatch.setattr(mod, "db_path_from_settings",
                        lambda cfg: (_ for _ in ()).throw(RuntimeError("锁了")))
    assert blocked_names("ns", None) == set()


def test_not_reusing_entity_suppress_table() -> None:
    """屏蔽表与分词碎片表是两张表 —— 语义不同，混用会污染自动修复。"""
    import inspect

    from memory.services import entity_block

    src = inspect.getsource(entity_block)
    assert "entity_suppress" not in src or "不能复用" in src


# ---------------------------------------------------------------- API


@pytest.fixture()
def client(tmp_path, monkeypatch) -> TestClient:
    from memory.config import Settings
    from memory.entrypoints.admin_http import create_app
    import memory.services.entity_block as eb
    import memory.services.raw_quote as rq

    settings = Settings()
    settings.MEMORY_NAMESPACE = "blk"
    settings.ADMIN_TOKEN = TOKEN
    db = tmp_path / "blk.db"
    monkeypatch.setattr(eb, "db_path_from_settings", lambda cfg: db)
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    return TestClient(create_app(settings))


def _h() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_api_block_then_list(client) -> None:
    r = client.put("/admin/entities/block?name=小明",
                   json={"reason": "不想看到"}, headers=_h())
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "小明"
    listed = client.get("/admin/entities/block", headers=_h()).json()
    assert len(listed["items"]) == 1


def test_api_unblock(client) -> None:
    client.put("/admin/entities/block?name=小明", json={}, headers=_h())
    r = client.delete("/admin/entities/block?name=小明", headers=_h())
    assert r.status_code == 200
    assert r.json()["removed"] is True
    assert client.get("/admin/entities/block", headers=_h()).json()["items"] == []


def test_api_empty_name(client) -> None:
    r = client.put("/admin/entities/block?name=%20", json={}, headers=_h())
    assert r.status_code == 400


def test_api_requires_token(client) -> None:
    assert client.get("/admin/entities/block").status_code in (401, 403)


# ---------------------------------------------------------------- MCP 工具


def test_tool_block_and_unblock(tmp_path, monkeypatch) -> None:
    from memory.config import Settings
    from memory.entrypoints.mcp_stdio import _tool_block
    import memory.services.entity_block as eb
    import memory.services.raw_quote as rq

    settings = Settings()
    settings.MEMORY_NAMESPACE = "blk2"
    db = tmp_path / "b2.db"
    monkeypatch.setattr(eb, "db_path_from_settings", lambda cfg: db)
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)

    def txt(res: dict) -> str:
        return "".join(c.get("text", "") for c in res.get("content") or [])

    r1 = _tool_block(settings, {"action": "block", "name": "小明", "reason": "烦"})
    assert "已屏蔽" in txt(r1)
    r2 = _tool_block(settings, {"action": "list"})
    assert "小明" in txt(r2)
    r3 = _tool_block(settings, {"action": "unblock", "name": "小明"})
    assert "解除" in txt(r3)
    r4 = _tool_block(settings, {"action": "list"})
    assert "没有被屏蔽" in txt(r4)


def test_tool_block_requires_name(tmp_path, monkeypatch) -> None:
    from memory.config import Settings
    from memory.entrypoints.mcp_stdio import _tool_block
    import memory.services.entity_block as eb
    import memory.services.raw_quote as rq

    settings = Settings()
    settings.MEMORY_NAMESPACE = "blk3"
    db = tmp_path / "b3.db"
    monkeypatch.setattr(eb, "db_path_from_settings", lambda cfg: db)
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    got = _tool_block(settings, {"action": "block"})
    assert "必须给出 name" in "".join(
        c.get("text", "") for c in got.get("content") or [])


def test_tool_unknown_action(tmp_path, monkeypatch) -> None:
    from memory.config import Settings
    from memory.entrypoints.mcp_stdio import _tool_block
    import memory.services.entity_block as eb
    import memory.services.raw_quote as rq

    settings = Settings()
    settings.MEMORY_NAMESPACE = "blk4"
    db = tmp_path / "b4.db"
    monkeypatch.setattr(eb, "db_path_from_settings", lambda cfg: db)
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    got = _tool_block(settings, {"action": "乱写", "name": "x"})
    assert "不认识" in "".join(
        c.get("text", "") for c in got.get("content") or [])
