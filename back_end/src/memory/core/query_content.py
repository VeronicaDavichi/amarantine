"""query 的「实词」判定：判断一条 query 是不是空壳（spec 063 方向 A）。

## 用户的方向

> 方向 A：识别「空壳 query」→ 返回空 + 提示

```
输入：「我记得有件事想不起来了」
输出：materials=[]，trace.empty_reason="query_too_vague"
      + 一句「你想找哪方面的事？可以给我个关键词」
```

## 为什么需要「实词」这个概念

这类 query 的**有效信息量接近零**：

```
最近 / 什么 / 重要 / 上个月 / 之前 / 提过 / 那个 / 怎么样
值得 / 记住 / 有件事 / 想起来
```

它们在语料里到处都是，所以 BM25 和向量两路都「有理由」返回结果，
但返回的 25–53 条**条条不相关**（spec 063 实测）。这比空结果更糟 ——
用户会以为记忆系统在瞎猜。

## 判据

把 query 切成词，去掉：

1. **泛词**（`core/generic_terms.py` 的 69 个：有人/群友/东西/那个/图片…）
2. **虚词/代词/助词**（本模块的 `FUNCTION_WORDS`）
3. **时间词**（「最近」「上个月」本身信息量低，但**它们决定 B 的列表模式**，
   到这一步说明 B 没命中）

剩下的就是「实词」。实词为 0 → 空壳。

## 与 B（列表模式）的优先级

**B 先判，A 只兜底**：

```
1. detect_list_intent 命中 → 走 B（「最近有什么重要的事」是合法列表查询）
2. 不命中 B，且实词为 0 → 走 A（「我记得有件事想不起来了」）
3. 其余 → 正常查询
```

否则 A 会把 B 的正当场景杀掉。

## 误判的代价

方向 A 的原记录写着「可能误判（『上个月的 AI 那事』其实有实词『AI』）」——
本模块的处理正是如此：`AI` 不在泛词表、也不是虚词，会被算作实词，
所以那条 query **不会**被判成空壳。
"""

from __future__ import annotations

import logging

from memory.core.generic_terms import generic_terms

logger = logging.getLogger("memory.query_content")

#: 虚词 / 代词 / 助词 / 系动词 —— 出现在 query 里不构成「要找什么」。
#:
#: 注意：这里只放**语法词**，不放内容词。像 `AI`、`bug`、`token`
#: 这类必须能算作实词，否则「上个月的 AI 那事」会被误判成空壳。
FUNCTION_WORDS: frozenset[str] = frozenset({
    # 代词
    "我", "你", "他", "她", "它", "我们", "你们", "他们", "自己", "本人",
    "对方", "彼此", "这", "那", "这个", "那个", "这些", "那些", "那件",
    "那事", "某", "某个", "某些",
    # 助词 / 语气
    "的", "了", "着", "过", "地", "得", "吗", "呢", "吧", "啊", "呀",
    "哦", "嗯", "嘛", "呗", "么",
    # 系动词 / 常用动词（在 query 里没有指向性）
    "是", "有", "在", "说", "讲", "提", "提过", "聊", "聊过", "问",
    "想", "要", "会", "能", "可以", "应该", "记得", "想起来", "想不起",
    "不知道", "忘了", "忘记",
    # 疑问 / 泛指
    "什么", "怎么", "怎样", "怎么样", "哪些", "哪个", "多少", "为什么",
    "如何", "是否", "有没有",
    # 程度 / 范围
    "很", "太", "都", "也", "就", "还", "又", "再", "只", "仅",
    "全部", "所有", "一些", "一点",
    # 连词 / 介词
    "和", "与", "跟", "及", "或", "但是", "因为", "所以", "如果",
    "关于", "对于", "把", "被", "让", "给", "从", "到", "向",
    # **泛问词**（spec 063 记录的「空壳词」清单）：
    # 它们描述「我想知道点什么」，但不指向任何具体内容。
    "重要", "值得", "记住", "想起来", "想不起来", "有件事", "有件事想",
    "提过", "干了", "干嘛", "做什么", "都聊", "聊了", "聊过",
    "忙", "干的", "发生过",
    # 时间虚指（具体时间词由 B 处理；到这一步说明 B 没命中）
    "最近", "近期", "之前", "以前", "上次", "上回", "刚才", "现在",
    "上个月", "这个月", "上周", "这周", "昨天", "今天", "明天",
    "事", "事情", "情况", "东西", "内容", "方面",
})

#: 实词最短长度。单字（如「球」）在 query 里太容易是巧合。
MIN_CONTENT_LEN = 1


def _tokenize(query: str) -> list[str]:
    """切词。jieba 不可用时退回「按非中文边界切」。

    **不抛异常**：这是召回热路径上的快速判定，切词失败应当按「有实词」
    处理（保守 —— 宁可正常查，也不要把用户的查询判成空壳）。
    """
    try:
        import jieba  # type: ignore[import-untyped]

        return [w.strip() for w in jieba.cut(str(query or "")) if w.strip()]
    except Exception as exc:  # noqa: BLE001
        logger.debug("jieba 不可用，按字符边界切词: %s", exc)
        q = str(query or "")
        out: list[str] = []
        buf = ""
        for ch in q:
            if "\u4e00" <= ch <= "\u9fff":
                if buf:
                    out.append(buf)
                    buf = ""
                out.append(ch)
            elif ch.isalnum():
                buf += ch
            else:
                if buf:
                    out.append(buf)
                    buf = ""
        if buf:
            out.append(buf)
        return out


def content_words(query: str, settings: object | None = None) -> list[str]:
    """返回 query 里的**实词**（去重、保序）。

    Args:
        query: 用户查询。
        settings: 用于读 `generic_terms` 的配置（可为 None）。

    Returns:
        实词列表。空列表表示「空壳 query」。
    """
    gen = generic_terms(settings)
    seen: set[str] = set()
    out: list[str] = []
    for tok in _tokenize(query):
        if len(tok) < MIN_CONTENT_LEN:
            continue
        if tok in FUNCTION_WORDS:
            continue
        if tok in gen:
            continue
        # 纯标点/空白
        if not any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in tok):
            continue
        if tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def is_too_vague(query: str, settings: object | None = None) -> bool:
    """query 是不是空壳（实词为 0）。"""
    return not content_words(query, settings)


def vague_hint(query: str) -> str:
    """给调用方的反问提示 —— 让用户补一个关键词。"""
    return (
        "这条提问里没有能定位的关键词（只有『最近』『那个』『之前』这类词）。"
        "记忆库不知道「那个」指什么 —— 问我一句「你想找哪方面的事」，"
        "补一个人名、主题或时间范围再查会更准。"
    )
