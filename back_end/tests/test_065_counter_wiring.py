"""spec 065 附录：接上召回计数器（第 8 个「组件在、接线没接」）。

## 问题

`recall.py` 里：

```python
if counter is not None:
    counter.record_many(namespace, [...], min_score=...)
```

但**全项目没有一处传 `counter=`**。实测：

```
recall_count      3016 张卡全部 = 0
confirmed_by_use  3016 张卡全部 = 0
```

`RecallCounter` 写好了、`admin_http` 与 `forget_scan` 都在**读**它，
召回侧从没**写**过。于是所有依赖 `recall_count` 的功能（遗忘保护的
`min_recalls`、A13/A19 的「被用过」判定）全是死代码。

## 为什么必须用单例

`RecallCounter` 带缓冲（`FLUSH_EVERY=20` / `FLUSH_INTERVAL_S=60`）。
每次请求新建实例 → 缓冲区里永远只有 1 条 → 永远不落盘 →
计数「看起来接好了」但一条也没写。这次不能再犯同样的错。
"""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path

import pytest

from memory.services.recall_count import (
    RecallCounter,
    _reset_counter_cache,
    flush_counter,
    get_counter,
)


@pytest.fixture(autouse=True)
def _clear() -> None:
    _reset_counter_cache()
    yield
    _reset_counter_cache()


# ---------------------------------------------------------------- 单例


def test_get_counter_is_singleton(tmp_path: Path) -> None:
    """**核心**：同一 db 必须拿到同一个实例，否则缓冲区永远填不满。"""
    db = tmp_path / "m.db"
    a = get_counter(object(), db_path=db)
    b = get_counter(object(), db_path=db)
    assert a is b


def test_different_db_gets_different_counter(tmp_path: Path) -> None:
    a = get_counter(object(), db_path=tmp_path / "a.db")
    b = get_counter(object(), db_path=tmp_path / "b.db")
    assert a is not b


# ---------------------------------------------------------------- 落盘


def test_record_then_flush_writes_rows(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    c = get_counter(object(), db_path=db)
    c.record("ns", "evt_1", score=0.9, min_score=0.5)
    assert flush_counter(object(), db_path=db) == 1

    con = sqlite3.connect(str(db))
    row = con.execute("SELECT event_id, recall_count FROM recall_stats").fetchone()
    con.close()
    assert row == ("evt_1", 1)


def test_low_score_is_not_counted(tmp_path: Path) -> None:
    """A19：低分命中不算「被用过」。"""
    db = tmp_path / "m.db"
    c = get_counter(object(), db_path=db)
    assert c.record("ns", "evt_low", score=0.1, min_score=0.5) is False
    assert flush_counter(object(), db_path=db) == 0


def test_flush_counter_is_safe_without_instance(tmp_path: Path) -> None:
    assert flush_counter(object(), db_path=tmp_path / "none.db") == 0


def test_repeat_flush_only_writes_once(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    c = get_counter(object(), db_path=db)
    c.record("ns", "evt_1", score=0.9, min_score=0.5)
    assert flush_counter(object(), db_path=db) == 1
    assert flush_counter(object(), db_path=db) == 0


# ---------------------------------------------------------------- 接线


def test_admin_recall_passes_counter() -> None:
    from memory.entrypoints import admin_http

    src = inspect.getsource(admin_http)
    assert "get_counter" in src
    assert "counter=_counter" in src


def test_mcp_recall_passes_counter() -> None:
    from memory.entrypoints import mcp_stdio

    src = inspect.getsource(mcp_stdio)
    assert "get_counter" in src
    assert "counter=_counter" in src


def test_maintenance_flushes_counter() -> None:
    """缓冲要靠维护 tick 落盘 —— 否则之后没召回时计数停在内存里。"""
    from memory.services import maintenance

    src = inspect.getsource(maintenance)
    assert "flush_counter" in src
    assert "recall_count_flushed" in src


def test_tick_report_has_flush_field() -> None:
    from memory.services.maintenance import TickReport

    assert hasattr(TickReport(), "recall_count_flushed")
    assert TickReport().recall_count_flushed == 0


# ---------------------------------------------------------------- 回填


def test_backfill_puts_counts_onto_cards() -> None:
    """SQLite 里的计数要能回写到卡片的 `recall_count`。"""
    from memory.entrypoints import admin_http

    src = inspect.getsource(admin_http)
    # 已有的回写逻辑仍在（从 RecallCounter 补到 Weaviate）
    assert "recall_count=int(r.get" in src or "recall_count=count" in src


def test_counter_class_unchanged_semantics(tmp_path: Path) -> None:
    """单例包装不能改掉原有语义：同一事件多次记 → 计数累加。"""
    db = tmp_path / "m.db"
    c: RecallCounter = get_counter(object(), db_path=db)
    for _ in range(3):
        c.record("ns", "evt_1", score=0.9, min_score=0.0)
    flush_counter(object(), db_path=db)
    con = sqlite3.connect(str(db))
    n = con.execute("SELECT recall_count FROM recall_stats").fetchone()[0]
    con.close()
    assert n == 3
