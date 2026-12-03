"""会话身份：`平台-群/人标记-号`（spec 079）。

## 用户的要求

> 身份按照 平台-群/人标记-群号/人号 的结构来命名
> 如 `qq-p-10000000001`、`qq-g-485490399`，用这样的方式，可以看到前文导入/说的语句

## 为什么必须这样

### 问题 1：`#wN` 泄漏进了会话身份

`harness/seed_qq.py` 原来写：

```python
# 切窗后每批是独立会话：cid 加 #wN，dedupe_key 才不会互相顶掉
bcid = cid if len(batches) == 1 else f"{cid}#w{bi}"
```

`#wN` 本来**只为 dedupe_key 唯一**（分批提交不被当成重复），
却被一起塞进了 `session_id`。结果同一个群被切成 13 个「会话」
（`qq-485490399#w1` … `#w13`）。

而这两个函数都按 session 取上下文：

```python
recent_for_session(namespace, session_id, before_ts=...)   # 切分时的上文
_recent_cards(namespace, session_id, ...)                  # merge_into 判断
```

→ **窗口边界处看不到上一批消息**。具体损失：
- 窗口开头那条消息拿不到前文 → 切分/摘要质量退化
- `merge_into`（判断「这是不是同一件事的续」）只能在窗口内匹配
  → 跨窗口的同一件事被拆成两张卡

**这不是命名难看，是已经在损失质量。**

### 问题 2：群/单聊辨识不出

`qq-485490399`（群）和 `qq-293472159`（单聊）在字符串上毫无区别。
后续做「按会话回溯」时无法区分聚合粒度。

## 格式

```
{platform}-{kind}-{id}
  platform: qq / wechat / dingtalk
  kind:     g（群聊）/ p（单聊）
  id:       群号 / 对方账号
```

例：`qq-g-485490399`、`qq-p-10000000001`、`dingtalk-g-cidXXXX`。

## 与 dedupe_key 的关系

**两者必须分开**：

| | 作用 | 是否需要唯一到批次 |
|---|---|---|
| `session_id` | 会话身份（上下文范围） | 否 —— 一个会话一个值 |
| `dedupe_key` | 摄入幂等键 | **是** —— 每批一个 |

批次信息（窗口序号、时间范围）只进 `dedupe_key`。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger("memory.session_identity")

#: 支持的平台
PLATFORMS: frozenset[str] = frozenset({"qq", "wechat", "dingtalk"})

#: 群聊标记
KIND_GROUP = "g"
#: 单聊标记
KIND_PRIVATE = "p"
KINDS: frozenset[str] = frozenset({KIND_GROUP, KIND_PRIVATE})

#: `{platform}-{kind}-{id}`
_IDENTITY_RE = re.compile(r"^(?P<plat>[a-z]+)-(?P<kind>[gp])-(?P<id>.+)$")


@dataclass(frozen=True)
class SessionIdentity:
    """解析后的会话身份。"""

    platform: str
    kind: str
    raw_id: str

    @property
    def is_group(self) -> bool:
        return self.kind == KIND_GROUP

    def __str__(self) -> str:
        return f"{self.platform}-{self.kind}-{self.raw_id}"


def session_identity(platform: str, kind: str, raw_id: str) -> str:
    """构造会话身份字符串。

    Args:
        platform: `qq` / `wechat` / `dingtalk`。
        kind: `g`（群聊）或 `p`（单聊）。
        raw_id: 群号或对方账号（不校验数字形态 —— 钉钉的 cid 不是纯数字）。

    Returns:
        `{platform}-{kind}-{raw_id}`。

    Raises:
        ValueError: 平台未知、kind 非法、raw_id 为空。

    Examples:
        >>> session_identity("qq", "g", "485490399")
        'qq-g-485490399'
        >>> session_identity("qq", "p", "10000000001")
        'qq-p-10000000001'
    """
    plat = str(platform or "").strip().lower()
    k = str(kind or "").strip().lower()
    rid = str(raw_id or "").strip()
    if plat not in PLATFORMS:
        raise ValueError(f"未知平台：{platform!r}（支持 {sorted(PLATFORMS)}）")
    if k not in KINDS:
        raise ValueError(f"kind 必须是 g 或 p：{kind!r}")
    if not rid:
        raise ValueError("raw_id 不能为空")
    # 防「双重前缀」：传进来已经是完整身份时别再加一层
    if parse_session_identity(rid) is not None:
        logger.warning("raw_id 已经是完整身份，原样返回：%s", rid)
        return rid
    return f"{plat}-{k}-{rid}"


def parse_session_identity(value: str) -> SessionIdentity | None:
    """解析 `{platform}-{kind}-{id}`；不匹配返回 `None`。

    **不抛异常**：存量数据里全是旧格式（`qq-485490399` / `qq-485490399#w1`），
    调用方需要用 `None` 判断「这是旧格式，要不要迁移」。
    """
    got = _IDENTITY_RE.match(str(value or "").strip())
    if not got:
        return None
    plat, kind, rid = got.group("plat"), got.group("kind"), got.group("id")
    if plat not in PLATFORMS or kind not in KINDS:
        return None
    return SessionIdentity(platform=plat, kind=kind, raw_id=rid)


def to_legacy(value: str) -> str:
    """把新身份降级成旧格式（`qq-g-485490399` → `qq-485490399`）。

    给「还没迁移完的消费方」用。
    """
    got = parse_session_identity(value)
    return f"{got.platform}-{got.raw_id}" if got else str(value)


def strip_window(value: str) -> str:
    """去掉 `#wN` 窗口后缀。

    `#wN` 是**批次**标记，不是会话身份的一部分。
    """
    return str(value or "").split("#", 1)[0]
