"""spec 053 T2：/admin/entities/attention 三件。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

TOKEN = "test-token"


@pytest.fixture()
def client(tmp_path, monkeypatch) -> TestClient:
    from memory.config import Settings
    from memory.entrypoints.admin_http import create_app

    settings = Settings()
    settings.MEMORY_NAMESPACE = "att"
    settings.ADMIN_TOKEN = TOKEN

    db = tmp_path / "att.db"
    import memory.entrypoints.admin_http as mod
    import memory.services.raw_quote as rq

    monkeypatch.setattr(mod, "db_path_from_settings", lambda cfg: db, raising=False)
    monkeypatch.setattr(rq, "db_path_from_settings", lambda cfg: db)
    return TestClient(create_app(settings))


def _h() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_list_empty(client) -> None:
    r = client.get("/admin/entities/attention", headers=_h())
    assert r.status_code == 200
    d = r.json()
    assert d["items"] == []
    assert d["namespace"] == "att"


def test_set_then_list(client) -> None:
    r = client.put("/admin/entities/attention?name=小张",
                   json={"attention": 0.8, "note": "核心同事"}, headers=_h())
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["attention"] == 0.8
    assert d["detail_level"] == "rich"
    assert d["decided_by"] == "manual"

    listed = client.get("/admin/entities/attention", headers=_h()).json()
    assert len(listed["items"]) == 1
    assert listed["items"][0]["name"] == "小张"


def test_set_out_of_range(client) -> None:
    r = client.put("/admin/entities/attention?name=小张",
                   json={"attention": 1.5}, headers=_h())
    assert r.status_code == 400


def test_set_empty_name(client) -> None:
    r = client.put("/admin/entities/attention?name=%20",
                   json={"attention": 0.5}, headers=_h())
    assert r.status_code == 400


def test_detail_level_reflects_tier(client) -> None:
    for name, val, want in (("a", 0.1, "brief"), ("b", 0.5, "normal"),
                            ("c", 0.9, "rich")):
        got = client.put(f"/admin/entities/attention?name={name}",
                         json={"attention": val}, headers=_h()).json()
        assert got["detail_level"] == want, f"{val} 应该是 {want}"


def test_delete(client) -> None:
    client.put("/admin/entities/attention?name=小张",
               json={"attention": 0.9}, headers=_h())
    r = client.delete("/admin/entities/attention?name=小张", headers=_h())
    assert r.status_code == 200
    assert r.json()["removed"] is True
    assert client.get("/admin/entities/attention", headers=_h()).json()["items"] == []


def test_delete_missing_returns_false(client) -> None:
    r = client.delete("/admin/entities/attention?name=不存在", headers=_h())
    assert r.status_code == 200
    assert r.json()["removed"] is False


def test_decided_by_llm_recorded(client) -> None:
    """LLM 转达的关注度要能和人工区分的开。"""
    d = client.put("/admin/entities/attention?name=小李",
                   json={"attention": 0.7, "note": "用户说：小李的事多记点",
                         "decided_by": "llm"}, headers=_h()).json()
    assert d["decided_by"] == "llm"
    assert "用户说" in d["note"]


def test_requires_token(client) -> None:
    assert client.get("/admin/entities/attention").status_code in (401, 403)
