"""spec 079：会话身份 `平台-群/人标记-号` + 批次与身份解耦。

## 用户的要求

> 身份按照 平台-群/人标记-群号/人号 的结构来命名
> 如 `qq-p-10000000001`、`qq-g-485490399`，用这样的方式，可以看到前文导入/说的语句

## 两个必须修的 bug

### ① `#wN` 泄漏进 session_id

```python
# 原来
bcid = cid if len(batches) == 1 else f"{cid}#w{bi}"
post_ingest(..., bcid, batch, ...)
```

`#wN` 本意只让 `dedupe_key` 唯一，却改了 `session_id`：
同一个群被切成 13 个「会话」，而这两个函数按 session 取上下文 ——
`recent_for_session` / `_recent_cards` ——
**窗口边界处看不到上一批消息**，直接影响切分质量与 `merge_into` 判断。

### ② 群/单聊辨识不出

`qq-485490399`（群）与 `qq-293472159`（单聊）在字符串上毫无区别。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.session_identity import (
    KIND_GROUP,
    KIND_PRIVATE,
    PLATFORMS,
    parse_session_identity,
    session_identity,
    strip_window,
    to_legacy,
)


# ---------------------------------------------------------------- 构造


def test_user_examples() -> None:
    """**用户给的两个例子**。"""
    assert session_identity("qq", "g", "485490399") == "qq-g-485490399"
    assert session_identity("qq", "p", "10000000001") == "qq-p-10000000001"


def test_other_platforms() -> None:
    assert session_identity("wechat", "g", "123@chatroom") == "wechat-g-123@chatroom"
    assert session_identity("dingtalk", "p", "cidABC") == "dingtalk-p-cidABC"


def test_rejects_unknown_platform() -> None:
    with pytest.raises(ValueError, match="未知平台"):
        session_identity("telegram", "g", "1")


def test_rejects_bad_kind() -> None:
    with pytest.raises(ValueError, match="kind"):
        session_identity("qq", "x", "1")


def test_rejects_empty_id() -> None:
    with pytest.raises(ValueError):
        session_identity("qq", "g", "")


def test_idempotent_on_full_identity() -> None:
    """传进来的已经是完整身份 → 原样返回，不叠两层前缀。"""
    got = session_identity("qq", "g", "qq-g-485490399")
    assert got == "qq-g-485490399"


def test_case_insensitive_platform() -> None:
    assert session_identity("QQ", "G", "1") == "qq-g-1"


# ---------------------------------------------------------------- 解析


def test_parse_roundtrip() -> None:
    ident = parse_session_identity("qq-g-485490399")
    assert ident is not None
    assert ident.platform == "qq"
    assert ident.kind == KIND_GROUP
    assert ident.raw_id == "485490399"
    assert ident.is_group
    assert str(ident) == "qq-g-485490399"


def test_parse_private() -> None:
    ident = parse_session_identity("qq-p-10000000001")
    assert ident is not None and not ident.is_group


def test_parse_legacy_returns_none() -> None:
    """**存量格式必须返回 None**（而不是抛异常）—— 调用方靠它判断要不要迁移。"""
    for legacy in ("qq-485490399", "qq-485490399#w3", "", "485490399",
                   "probe-test"):
        assert parse_session_identity(legacy) is None, legacy


def test_parse_unknown_platform_returns_none() -> None:
    assert parse_session_identity("telegram-g-1") is None


def test_parse_bad_kind_returns_none() -> None:
    assert parse_session_identity("qq-x-1") is None


def test_platform_set() -> None:
    assert PLATFORMS == {"qq", "wechat", "dingtalk"}


# ---------------------------------------------------------------- 工具


def test_strip_window() -> None:
    """`#wN` 是批次标记，不是身份的一部分。"""
    assert strip_window("qq-485490399#w3") == "qq-485490399"
    assert strip_window("qq-485490399") == "qq-485490399"
    assert strip_window("") == ""


def test_to_legacy() -> None:
    assert to_legacy("qq-g-485490399") == "qq-485490399"
    assert to_legacy("旧格式原样") == "旧格式原样"


# ---------------------------------------------------------------- 种子工具


def test_seed_no_window_in_session_id() -> None:
    """**核心回归**：`seed_qq` 不能把 `#wN` 放进 session_id。"""
    from pathlib import Path

    p = (Path(__file__).resolve().parents[2] / "harness" / "seed_qq.py")
    lines = p.read_text(encoding="utf-8").splitlines()
    # **只查代码行** —— 注释里恰恰写着「原来 bcid = f"{cid}#w{bi}"」，
    # 那是在解释历史，不是实现。
    for line in lines:
        code = line.split("#", 1)[0]
        assert 'f"{cid}#w{bi}"' not in code, (
            f"窗口后缀又回到 session_id 了：{line.strip()}"
        )
    src = "\n".join(lines)
    assert "batch_tag=" in src, "批次标记没有单独传"


def test_post_ingest_separates_session_and_batch() -> None:
    """`post_ingest` 必须有 `session_key` 与 `batch_tag` 两个参数。"""
    from pathlib import Path

    p = (Path(__file__).resolve().parents[2] / "harness" / "seed_dingtalk.py")
    src = p.read_text(encoding="utf-8")
    assert "session_key: str | None = None" in src
    assert "batch_tag: str | None = None" in src
    assert "_session = session_key or cid" in src
    assert "dedupe_key = f\"{key_prefix}:{cid}:{_tag}\"" in src


# ---------------------------------------------------------------- 上下文去重


def test_recent_for_session_dedupes() -> None:
    """`recent_for_session` 必须按 `(ts, text)` 去重。

    反复摄取会让同一条消息存多行（各带不同 quote_id，且都被卡片引用），
    不去重会让上下文 5 倍冗余。
    """
    from memory.services.raw_quote import RawQuoteStore

    src = inspect.getsource(RawQuoteStore.recent_for_session)
    assert "seen: set[tuple[Any, Any]]" in src
    assert 'key = (r.get("ts"), r.get("text"))' in src
    # 多取再截断，否则重复行占位导致拿不够
    assert "int(limit) * 4" in src


def test_dedupe_key_is_ts_not_text() -> None:
    """去重键是 `(ts, text)` —— 同一句话在不同时间是真实重复，不合并。"""
    from memory.services.raw_quote import RawQuoteStore

    src = inspect.getsource(RawQuoteStore.recent_for_session)
    assert '(r.get("ts"), r.get("text"))' in src
    assert 'key = r.get("text")' not in src
