"""泛词：保留为事件属性，但不作为关联的起点（spec 073）。

## 用户的定义（2026-12-01）

> 泛词不清理，它是事件的某个不确定属性，但是不从它出发构成任何关联关系

「不从它出发」= 建关联时**不拿它当依据**，但节点和边都留着。

## 为什么是**显式清单**而不是自动分类

我试了三种自动判据，全部不可靠，如实记录：

| 判据 | 失败原因 |
|---|---|
| **QQ 名册** | 旧名单过时：`胖吉小猫活力满满版`(75)、`北瑀`(61) 是真人都没在册 |
| **`_judge_name()`** | 它是抽词噪声过滤器，不是人名分类器：把 `图片`/`重`/`群友` 判为名字，把真人 `胖吉小猫活力满满版` 判为 `too_long` |
| **是否出现在说话人前缀** | 前缀里混着系统消息：`图片` 匹配到「群相册新增加了2张…[图片]」，`有人` 匹配到「[有人@我]我怀孕了」 |

所以用**显式清单**：透明、可审计、可随时增删。
这比一个「看起来智能但会静默判错」的分类器更诚实。

## 清单里的词怎么定的

逐个看过它们在图上的用法，都是**描述词/头衔/指代**，不是具体某个人：

- `图片` / `照片` / `视频` / `动画表情` / `表情` —— 媒体类型
- `聊天记录` / `群消息` —— 内容类型
- `群友` / `有人` —— 指代（谁都能是「有人」）
- `东西` —— 泛指

**没有放进去的**：`重`(189 条发言)、`运营`(183 条发言) —— 它们真的在说话，
是群友的昵称，不是描述词。
"""

from __future__ import annotations

import logging
from typing import Iterable

logger = logging.getLogger("memory.generic_terms")

#: 泛词默认清单。
#:
#: 判断依据不是「度数高」（活跃群友度数也高），而是「它能不能指代一个具体的人」。
#: 这些词可以属于任意事件，所以**共享它们不构成任何事实关联**。
DEFAULT_GENERIC_TERMS: frozenset[str] = frozenset({
    # ---- 代词（实测暴露：who=['她'] 造出假父子边）----
    "我", "你", "他", "她", "它", "您",
    "我们", "你们", "他们", "她们", "它们", "咱们",
    "自己", "本人", "对方", "彼此", "互相",
    "这", "那", "这个", "那个", "这些", "那些",

    # ---- 媒体类型 ----
    "图片", "照片", "视频", "动画表情", "表情", "语音", "文件",
    "链接", "截图", "直播", "音频",

    # ---- 内容类型 ----
    "聊天记录", "群消息", "消息", "公告", "通知", "信息", "内容",

    # ---- 指代人群 ----
    "群友", "有人", "大家", "别人", "所有人", "全体成员", "成员",
    "新人", "新来的成员", "新成员", "群主", "管理", "管理员",
    "进群欢迎语", "欢迎语", "群名片",

    # ---- 泛指 ----
    "东西", "事情", "问题", "部分", "地方", "时候", "时间",
    "方式", "方法", "样子", "感觉", "情况",
})

#: 太短的名词容易误伤（单字可能真的是昵称，如「重」）
MIN_GENERIC_LEN = 1


def generic_terms(settings: object | None = None) -> frozenset[str]:
    """当前生效的泛词集合。

    配置项 `GENERIC_TERMS` 是**追加**还是**替换**？—— 追加。
    默认清单是兜底，配置里写的是补充（比如新发现的描述词）。
    """
    base = set(DEFAULT_GENERIC_TERMS)
    extra = getattr(settings, "GENERIC_TERMS", None) if settings else None
    if extra:
        base.update(str(x).strip() for x in extra if str(x).strip())
    return frozenset(base)


def is_generic(name: str, settings: object | None = None) -> bool:
    """这个名字是不是泛词（不能作为关联依据）。"""
    n = str(name or "").strip()
    if not n:
        return True
    return n in generic_terms(settings)


def filter_specific(
    names: Iterable[str], settings: object | None = None
) -> list[str]:
    """从名字列表里去掉泛词，保留有辨识度的（可用于 who 集合）。"""
    seen: set[str] = set()
    out: list[str] = []
    for raw in (names or ()):
        n = str(raw or "").strip()
        if not n or n in seen or is_generic(n, settings):
            continue
        seen.add(n)
        out.append(n)
    return out
