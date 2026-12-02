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
import math
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.satellite")

#: 一个延伸节点的最大字段长度（防止 LLM 写出长句子塞进属性）
MAX_NAME_LEN = 40
MAX_STATE_LEN = 60
#: **安全上限**（不是策略）。用户明确要求「不限制数量」——
#: 留下的条数由 `f(attention)` 曲线决定，不由这里截断。
#: 这个值只用于防「提示词被绕过、模型一次吐出几百条」把图写爆。
DEFAULT_MAX_PER_EVENT = 50


#: 延伸关系的**有限谓词集**（spec 078）。
#:
#: 从实测抽出的自由文本归纳而来（见模块 docstring）。加新谓词前先问：
#: 「会不会有另一种说法也落到它上面？」—— 否则就是在造同义词。
PREDICATES: frozenset[str] = frozenset({
    "OWNER",      # 归属于谁（被拥有）：主人 / 归属
    "FAMILY",     # 亲属：母亲 / 家人
    "MEMBER_OF",  # 属于哪个群/组织：群身份 / 群内身份
    "OWNS",       # 拥有什么：物件 / 画作 / 宠物
    "IDENTITY",   # 本质身份：AI / 野生 / 职业
    "ROLE",       # 群内角色：群主 / 管理 / 普通成员
    "LOCATION",   # 所在位置
    "ATTRIBUTE",  # 其它稳定属性（兜底，**不可省**）
})

#: 兜底谓词。归不进任何一类时用它，不丢事实。
FALLBACK_PREDICATE = "ATTRIBUTE"

#: 关键词 → 谓词的映射（**保序**：先匹配到的赢）。
#:
#: 为什么用关键词而不是让 LLM 自由发挥：谓词必须**确定**，
#: 同一句话两次抽取要落到同一个谓词，否则聚合查询仍然不可用。
_PREDICATE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    # 亲属要排在 OWNER 前面：「家人/监护人」里有「家人」也有「监护」，
    # 但语义是亲属，不是归属。
    (("家人", "亲属", "父亲", "母亲", "爸", "妈", "兄弟", "姐妹",
      "儿子", "女儿", "监护人", "配偶", "夫妻"), "FAMILY"),
    (("群身份", "群内身份", "所属群", "属于群", "群成员", "成员",
      "组织", "团队", "社团"), "MEMBER_OF"),
    (("群主", "管理员", "管理权限", "普通成员", "角色", "职位"), "ROLE"),
    (("主人", "归属", "领养", "认领", "监护人"), "OWNER"),
    (("拥有", "所有物", "物件", "物品", "画作", "宠物", "账号",
      "道具", "装备", "扇子", "盆"), "OWNS"),
    (("身份", "本质", "种族", "物种", "是 ai", "ai", "野生", "职业"), "IDENTITY"),
    (("位置", "所在地", "住", "城市", "地址", "地区"), "LOCATION"),
)


def normalize_predicate(relation: str) -> str:
    """把自由文本关系名归一成 `PREDICATES` 里的一个。

    Args:
        relation: LLM 给的原始关系名（如「归属（家庭或主人）」）。

    Returns:
        `PREDICATES` 中的成员；归不进则 `FALLBACK_PREDICATE`。

    Note:
        **匹配顺序有意义**（`_PREDICATE_RULES` 是保序的）：
        「家人/监护人」同时命中「家人」和「监护」，先命中 FAMILY 才对
        —— 它的语义是亲属，不是归属。
    """
    raw = str(relation or "").strip()
    if not raw:
        return FALLBACK_PREDICATE
    low = raw.lower()
    for keywords, pred in _PREDICATE_RULES:
        for kw in keywords:
            if kw in low:
                return pred
    return FALLBACK_PREDICATE


#: f(attention) 在 attention=0 处的取值（**最严**的阈值）
DEFAULT_RELIABILITY_AT_ZERO = 0.9
#: f(attention) 在 attention=1 处的取值（**最松**的阈值）
DEFAULT_RELIABILITY_AT_ONE = 0.1


def reliability_threshold(
    attention: float,
    *,
    at_zero: float | None = None,
    at_one: float | None = None,
) -> float:
    """f(attention)：**指数下降**的可靠性阈值。

    ## 用户的定义

    > f(attention) 应该是一个关于 attention 的指数下降型函数

    Args:
        attention: 0~1（越界会被夹到区间内）。
        at_zero: f(0)，默认 0.9（attention 低时只留几乎确定的边）。
        at_one: f(1)，默认 0.1（attention 高时连弱边也留）。

    Returns:
        阈值。调用方保留 `reliability >= 阈值` 的边。

    Note:
        形式为 `f(t) = at_zero · exp(-k·t)`，且 `f(1) = at_one`：

            k = ln(at_zero / at_one)

        attention 越高 → 阈值越低 → **能活下来的弱边越多**。
        这就是用户预期的「attention 越高弱边越多」倾向。
    """
    a0 = float(DEFAULT_RELIABILITY_AT_ZERO if at_zero is None else at_zero)
    a1 = float(DEFAULT_RELIABILITY_AT_ONE if at_one is None else at_one)
    a0 = min(1.0, max(0.0, a0))
    a1 = min(1.0, max(0.0, a1))

    try:
        t = float(attention)
    except (TypeError, ValueError):
        t = 0.0
    t = min(1.0, max(0.0, t))

    # f(0) <= f(1) 或存在 0 → 不是下降曲线，退化成常数。
    # **不报错**：配置写错时该保行为可预测，而不是让写卡路径抛异常。
    if a0 <= a1 or a0 <= 0.0 or a1 <= 0.0:
        return min(a0, a1)

    k = math.log(a0 / a1)
    return a0 * math.exp(-k * t)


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
    #: 归一后的谓词（`PREDICATES` 里的一个）。查询用它，别用 `relation`。
    #:
    #: 为空时由图写入层按 `relation` 归一（`normalize_predicate`），
    #: 保证老数据也能补上。
    predicate: str = ""
    #: **这条边的可靠性**（0~1）。
    #:
    #: 用户：「延伸的时候判定有多大可靠性这里建立一条边……当边可靠性
    #: 低于 f(attention) 后，该边自动丢弃」。
    #:
    #: 所以它是**边的属性**，不是节点属性；筛选在写入前做。
    reliability: float = 0.5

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
- 每条给：`subject`（原文里的主体名，通常是主角）、
  `predicate`（**必须从下面 8 个里选一个**）、
  `relation`（原文措辞的关系名）、
  `name`（这个延伸物叫什么）、`state`（状态，可为 null）、
  `reliability`（**这条事实从原文能推断出的把握**，0~1 的小数）
- `predicate` 只能取：`OWNER`（归属于谁）/ `FAMILY`（亲属）/
  `MEMBER_OF`（属于哪个群或组织）/ `OWNS`（拥有什么）/
  `IDENTITY`（本质身份）/ `ROLE`（群内角色）/ `LOCATION`（位置）/
  `ATTRIBUTE`（其它稳定属性）
- `reliability` 怎么给：原文**明说**了给 0.9+；能从措辞**明确推出**给 0.7~0.9；
  只是**暗示/靠常识补全**给 0.3~0.6；**纯猜**给 0.1~0.3
- 没有长期事实就返回空数组
- **不限制条数**，有几条写几条（把握小的也要写出来，reliability 标低即可）

例：
原文：
b：a你发什么疯，你妈死了
a：我妈早死了你这骂不到我
主角：a
输出：
{"facts": [{"subject": "a", "predicate": "FAMILY", "relation": "母亲",
            "name": "母亲", "state": "已死亡", "reliability": 0.95}]}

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

        # 可靠性：**边的属性**（用户要求）。缺失时按「中等把握」处理 ——
        # 不因为模型漏字段就把整条丢掉，也不假装它很确定。
        try:
            reli = float(item.get("reliability"))
        except (TypeError, ValueError):
            reli = 0.5
        reli = min(1.0, max(0.0, reli))

        # 谓词：LLM 给的若在集合内就用它，否则**按 relation 归一**。
        # 归一兜底保证不出现集合外的值 —— 查询侧只认 `PREDICATES`。
        pred_raw = str(item.get("predicate") or "").strip().upper()
        pred = pred_raw if pred_raw in PREDICATES else normalize_predicate(rel)

        out.append(SatelliteFact(subject=sub, predicate=pred, relation=rel,
                                 name=name, state=state, reliability=reli))
        # 安全上限（不是策略）：真出现几百条说明提示词被绕过，
        # 截断比写爆图好。默认值远大于正常情形。
        if len(out) >= int(max_facts):
            break
    return out


def subjects_with_attention(
    names: Iterable[str],
    namespace: str,
    *,
    settings: Any,
    min_attention: float | None = None,
) -> list[tuple[str, float]]:
    """返回 `[(名字, attention)]`，只保留 attention ≥ 门槛的。

    **比 `pick_subjects` 多带 attention 值** —— 筛选阈值 f(attention)
    需要它，所以下游必须拿到数值而不只是名字。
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
        else getattr(settings, "SATELLITE_MIN_ATTENTION", 0.0)
    )
    # **别名感知**（spec 077）：同一实体有多个称呼时，组里任一名字的
    # attention 都算它的。
    #
    # 实测：attention 表里是 `鱼鱼子`(0.9)，而卡片的 entity_names 是
    # `🐟`（28 张）—— 精确匹配查不到，延伸节点永远建不出来。
    # 这不是「bot 不是实体」（独立运行的 bot 就是实体），是名字没对上。
    try:
        from memory.core.attention_alias import build_groups

        extra = parse_alias_pairs(
            getattr(settings, "ATTENTION_ALIAS_PAIRS", ()) or ())
        groups = build_groups(namespace, settings=settings,
                              extra_pairs=extra)
    except Exception as exc:  # noqa: BLE001 - 别名失败不影响主流程
        logger.debug("读别名组失败（按精确名匹配）: %s", exc)
        groups = {}

    out: list[tuple[str, float]] = []
    try:
        store = AttentionStore(db_path_for(settings))
        for name in pool:
            # 该名字所属的等价组（没组就只查自己）
            members = groups.get(name) or [name]
            best: float | None = None
            for candidate in members:
                got = store.get(namespace, candidate)
                if got is None:
                    continue
                att = float(got.attention)
                if best is None or att > best:
                    best = att
            if best is None:
                continue
            if best >= threshold:
                # 用**卡片里的名字**返回（下游要拿它去连主体），
                # 但 attention 值取组内最大值。
                out.append((name, best))
    except Exception as exc:  # noqa: BLE001 - 表不可用是增强项缺失
        logger.debug("读 attention 失败（忽略延伸节点）: %s", exc)
        return []
    return out


#: 把配置里的 `"a=b,c"` 解析成 `[("a","b"), ("a","c")]`
def parse_alias_pairs(raw: Any) -> list[tuple[str, str]]:
    """解析显式等价组配置。

    格式（列表元素是字符串）：

        ["🐟=鱼鱼子,鱼鱼子sleepy", "小明=小明同学,小明明"]

    `=` 左边是规范名，右边是它的其它称呼（逗号分隔）。
    也可用中文逗号。左右顺序无所谓（等价关系是无向的）。
    """
    pairs: list[tuple[str, str]] = []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    for item in items:
        text = str(item or "").strip()
        if not text or "=" not in text:
            continue
        head, _, tail = text.partition("=")
        head = head.strip()
        if not head:
            continue
        for part in tail.replace("，", ",").split(","):
            other = part.strip()
            if other and other != head:
                pairs.append((head, other))
    return pairs


def filter_by_reliability(
    facts: list[SatelliteFact],
    attention: float,
    *,
    settings: Any = None,
) -> list[SatelliteFact]:
    """按 `f(attention)` 丢弃不可靠的边（用户的核心要求）。

    > 当边可靠性低于 f(attention) 后，该边自动丢弃

    **不限制条数** —— 留下的条数由曲线决定：attention 高时阈值低，
    弱边也能活下来；attention 低时只有很确定的才留。

    Returns:
        保留下来的 facts（顺序不变）。
    """
    at_zero = getattr(settings, "SATELLITE_RELIABILITY_AT_ZERO", None) \
        if settings is not None else None
    at_one = getattr(settings, "SATELLITE_RELIABILITY_AT_ONE", None) \
        if settings is not None else None
    cut = reliability_threshold(attention, at_zero=at_zero, at_one=at_one)
    return [f for f in facts if float(f.reliability) >= cut]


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
