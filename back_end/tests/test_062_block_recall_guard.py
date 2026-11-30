"""spec 062 回归：有屏蔽时 recall 不能崩。

## 为什么单独加这条

我在 `recall()` 里加屏蔽过滤时写了：

```python
from memory.services.weaviate_store import WeaviateStore   # ← 函数内 import
```

这会把 `WeaviateStore` 变成**局部变量**，遮蔽模块级同名符号 →
第 212 行 `WeaviateStore(settings)` 报 `UnboundLocalError` →
**所有召回全挂**（不只是有屏蔽时）。

单测没抓到，因为测试都 monkeypatch 掉 store、不走那条路径。
是端到端验证（`harness/verify_062_block.py`）抓到的。
"""

from __future__ import annotations

import inspect


def test_recall_does_not_shadow_weaviate_store() -> None:
    """`recall()` 内部不许再 import WeaviateStore（会遮蔽模块级符号）。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "from memory.services.weaviate_store import" not in src, (
        "recall() 里不要 import WeaviateStore —— 会遮蔽模块级符号，"
        "导致 UnboundLocalError（所有召回全挂）。用模块级导入。"
    )


def test_recall_module_imports_weaviate_store_at_top() -> None:
    """模块级必须有 WeaviateStore（上面那条的替代路径）。"""
    from memory.services import recall as mod

    assert hasattr(mod, "WeaviateStore")
    src = inspect.getsource(mod)
    # 顶层 import 在文件前 60 行
    head = "\n".join(src.splitlines()[:60])
    assert "WeaviateStore" in head


def test_block_filter_is_before_fusion() -> None:
    """屏蔽过滤必须在 RRF 融合**之前**（否则被屏蔽的卡会占位次）。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    pos_block = src.find("blocked_names")
    pos_fusion = src.find("rrf_fuse")
    assert pos_block > 0 and pos_fusion > 0
    assert pos_block < pos_fusion, "屏蔽过滤必须在融合之前"


def test_block_trace_present_in_trace() -> None:
    """trace 里要有屏蔽的可解释字段。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "block_trace" in src
    assert "blocked_names" in src
