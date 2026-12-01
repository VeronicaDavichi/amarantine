"""关注度延伸节点：高 attention 的人事物可以带**只与它有关的孤立点**（spec 076）。

## 用户的例子

> a 的 attention 很高，a 在某次对话中发生这种交流
> b：「a你发什么疯，你妈死了」
> a 说：「我妈早死了你这骂不到我」
> 这个理论上提取出来的应该是 ab 产生了骂战，a 和 b 都是主格接入骂战，
> 但是因为 a 的 attention 高，所以还可以记一个 a 延伸出去的人物节点，
> a 的母亲，状态：已死亡

## 与普通实体的关键区别

| | 普通实体（Entity/Person） | 延伸节点（Satellite） |
|---|---|---|
| 参与事件 | 是，挂 `INVOLVES` / `MENTIONS` | **不参与** —— 它不是这件事的参与者 |
| 连到谁 | 多个事件 | **只连一个主体**（a） |
| 用途 | 检索入口 | **主体的属性补充**（a 的母亲已去世） |
| 边界 | 出现在这段对话里 | 从这段对话**推断**出来的长期事实 |

「a 的母亲」在这场骂战里**没有出场**，她只是被提到，而且信息
（已死亡）是关于 a 的长期背景 —— 所以她是 a 的延伸，不是事件参与者。

## 为什么只对高 attention 做

用户说「适量」：高 attention 的人事物才是用户真正在意的，
为它们多花一次 LLM 调用、多存几个节点是值的。
低 attention 的大量节点会变成噪声（而且成本线性增长）。

## 落库形状

```cypher
(Person {name:'a'})-[:EXTENDS {relation:'母亲'}]->(Satellite {name:'母亲', state:'已死亡'})
```

`Satellite` 节点：
- 带 `namespace` / `key`（同名同域唯一）
- 带 `name`（显示名）/ `state`（状态，如「已死亡」）/ `relation`（与主体的关系）
- **不挂 `RELATED`**，也**不参与两跳的中间节点**（它是属性，不是关系网的一员）
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.satellite")

#: 一个延伸节点的最大字段长度（防止 LLM 写出长句子塞进属性）
MAX_NAME_LEN = 40
MAX_STATE_LEN = 60
#: 每条事件最多建几个延伸节点（用户：「适量」）
DEFAULT_MAX_PER_EVENT = 3


@dataclass(frozen=True)
class SatelliteFact:
    """一条延伸事实：主体的某个物件/亲属/属性，以及它的状态。"""

    #: 连接的主体名（必须是这条事件里出现、且 attention 达标的那个）
    subject: str
    #: 与主体的关系（母亲 / 父亲 / 账号 / 电脑 / 公司 …）
    relation: str
    #: 延伸节点的名字（可以是关系本身，如「母亲」）
    name: str
    #: 状态（已死亡 / 在读大学 / 坏掉了 …），可空
    state: str | None = None

    def key_part(self) -> str:
        """并入节点 key 的稳定片段。"""
        return f"{self.relation}\x1f{self.name}"


#: LLM 提示词。**只要求它找「关于这个人的长期事实」**，不要求它复述对话。
_SATELLITE_SYSTEM = """你在补充一个人的**长期背景事实**。

输入：一段对话原文，以及一个「主角」名字（说话人很在意这个人）。
任务：找出原文里透露的、关于**主角或其身边物件/亲属**的**长期事实**。

要求：
- 只提取**长期成立**的事实（亲属关系、生死、职业、拥有的东西、住址等）
- 不要提取「这件事本身」（谁骂了谁、谁说了什么）—— 那是事件，不是背景
- 每条给：`subject`（原文里的主体名，通常是主角）、`relation`（与主体的关系）、
  `name`（这个延伸物叫什么）、`state`（状态，可为 null）
- 没有长期事实就返回空数组
- 最多 3 条

例：
原文：
b：a你发什么疯，你妈死了
a：我妈早死了你这骂不到我
主角：a
输出：
{"facts": [{"subject": "a", "relation": "母亲", "name": "母亲",
            "state": "已死亡"}]}

只输出 JSON，不要解释。"""


def build_prompt(subject: str, text: str) -> str:
    """拼出一次调用的用户消息。"""
    return f"原文：\n{text}\n\n主角：{subject}\n输出："


_JSON_RE = re.compile(r"\{.*\}", re.S)


def parse_facts(
    raw: Any,
    *,
    subject: str,
    max_facts: int = DEFAULT_MAX_PER_EVENT,
) -> list[SatelliteFact]:
    """解析 LLM 输出成 `SatelliteFact` 列表。容错：坏条目跳过。"""
    if not raw:
        return []
    text = str(raw)
    match = _JSON_RE.search(text)
    if not match:
        return []
    try:
        doc = json.loads(match.group(0))
    except (ValueError, TypeError):
        return []
    items = doc.get("facts") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        return []

    out: list[SatelliteFact] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("relation") or "").strip()[:MAX_NAME_LEN]
        name = str(item.get("name") or rel).strip()[:MAX_NAME_LEN]
        sub = str(item.get("subject") or subject).strip()[:MAX_NAME_LEN]
        state_raw = item.get("state")
        state = None
        if state_raw is not None:
            s = str(state_raw).strip()[:MAX_STATE_LEN]
            if s and s.lower() not in ("null", "none", ""):
                state = s
        if not rel or not name or not sub:
            continue
        out.append(SatelliteFact(subject=sub, relation=rel, name=name,
                                 state=state))
        if len(out) >= int(max_facts):
            break
    return out


def pick_subjects(
    names: Iterable[str],
    namespace: str,
    *,
    settings: Any,
    min_attention: float | None = None,
) -> list[str]:
    """从这条事件的名字里挑出**attention 达标**的主体。

    只有它们才值得多花一次 LLM 调用去挖长期事实（用户说「适量」）。

    Returns:
        达标的名字（保持原顺序）。attention 表不可用时返回空 ——
        那是增强项，不该影响写卡。
    """
    from memory.services.entity_attention import (
        AttentionStore,
        db_path_for,
    )

    pool = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if not pool:
        return []
    threshold = float(
        min_attention
        if min_attention is not None
        else getattr(settings, "SATELLITE_MIN_ATTENTION", 0.7)
    )
    try:
        store = AttentionStore(db_path_for(settings))
        top = store.max_attention(namespace, pool)
    except Exception as exc:  # noqa: BLE001 - 表不可用不算错误
        logger.debug("读 attention 失败（忽略延伸节点）: %s", exc)
        return []
    if top < threshold:
        return []

    # 逐个查，返回**达标**的那些（不是全部 —— 只给高的建延伸）
    out: list[str] = []
    try:
        for name in pool:
            got = store.get(namespace, name)
            if got is not None and float(got.attention) >= threshold:
                out.append(name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("逐名读 attention 失败: %s", exc)
        return []
    return out
