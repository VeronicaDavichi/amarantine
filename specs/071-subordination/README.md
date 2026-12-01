---
status: in-progress
created: 2026-12-01
priority: high
tags:
- graph
- schema
- recall
created_at: 2026-12-01T04:12:49.121436200Z
updated_at: 2026-12-01T04:12:55.222124517Z
transitions:
- status: planned
  at: 2026-12-01T04:12:54.998809714Z
- status: in-progress
  at: 2026-12-01T04:12:55.222124517Z
---
# 从属矢量：给边加一个与强度正交的维度

## Overview

**用户定义**（2026-12-01）：

> 给边增加从属关系数值，从属关系是一个矢量，数字只可以为 0-1。
>
> 起始方是结束方的：上级或长辈（人人）、所有者（物人）、附属物（物物）、
> 子项（事事）、主格即谁干了什么（事人，物事）
>
> 结束方是起始方的：下级或晚辈（人人）、组成人员（物人）、包括物（物物）、
> 父项（事事）、宾格即影响了谁（事人，物事）

**关键澄清**（回答「现有谓词怎么映射」）：

> 现在的四种谓词只表示现在这种关系的**强度**，即强度深浅

所以 `subordination` 与 `confidence` **正交**：

| 属性 | 含义 | 例子 |
|---|---|---|
| `confidence` | 这个关系有多强（证据够不够） | OWNS 0.8 = 拥有关系比较可信 |
| `subordination` | 从属有多深、朝哪个方向 | 1.0 = 完全的下级/子项；0 = 平级 |

一条 `OWNS` 边可以是 `confidence=0.8, subordination=0.9` ——
「拥有关系可信度 0.8，且起始方确实是完全的所有者」。

## Design

### 语义表：由两端节点类型决定

| 起始方 → 结束方 | 起始方角色 | 结束方角色 |
|---|---|---|
| Person → Person | 上级/长辈 | 下级/晚辈 |
| Entity → Person | 所有者 | 组成人员 |
| Entity → Entity | 附属物 | 包括物 |
| Event → Event | 子项 | 父项 |
| Event/Person → Person/Entity | 主格（谁干的） | 宾格（影响了谁） |

最后一行覆盖用户说的「事人关系，物事关系」以及现有 `OWNS`
（Person → Entity，起始方是主格）。

### 取值规则

| 类型组合 | 允许 0（平级） | 反向可有不同值 |
|---|---|---|
| 人人 / 物物 / 事事 | ✅ | ❌（单向表达即可） |
| 事人 / 物事 | ✅ | ✅（`A -0.8→ B` 且 `B -0.2→ A`） |

用户的原话：

> 人人关系、物物关系、事事关系允许无方向/双方向为 0 的关系，
> 即是平辈/协作者/平级/并列的概念
>
> 事人关系，物事关系下允许双方向数值不一样，
> 即 A人主责做了B事小害了自己，A -0.8-> B -0.2-> A 这样

**技术含义**：Neo4j 的边本身有方向，所以「双向不同值」= **两条边**
（`A→B` 与 `B→A`），各自带 `subordination`。

### 数值来源：LLM 抽取时给

与 `emotion_intensity`（spec 066）同一个模式：打标时顺手判，
不额外调一次模型。

### 用途：直接接检索，做层级查询通道

新增一路召回：识别「层级意图」的 query（谁的下级 / 某项目的子项 /
某人属于哪个组），走 `subordination` 高的边找相关事件。

## Plan

- [x] T1 `core/subordination.py`：语义表 + `semantics_for()` + `check_edge()`
- [x] T2 `graph_outbox.py`：边写入时带 `subordination`（含校验）
- [x] T3 `llm_labeler`：抽取关系时同时给 `subordination`
- [x] T4 `build_relations.py`：陈述通道透传
- [x] T5 `core/hierarchy.py`：`find_hierarchy()`（按 subordination 走边）
- [x] T6 `recall.py`：层级查询通道（意图守卫 + 走边）
- [x] T7 单测 29 条（语义表/0 值/双向/越界/意图误判）
- [x] T8 验证（v2 现状 + 可控数据验逻辑）

## Test

| 编号 | 验收 |
|---|---|
| D1 | 6 类关系组合都有语义映射，无遗漏 |
| D2 | `subordination` 只接受 0–1，越界拒绝 |
| D3 | 人人/物物/事事 允许 0（平级） |
| D4 | 事人/物事 允许双向不同值（`A-0.8→B` + `B-0.2→A`） |
| D5 | 现有 `confidence` 语义不变（正交，不是替换） |
| D6 | 层级查询能召回「某人的下级」类事件 |
| D7 | 存量单测零回归 |

## Notes

### 为什么是「矢量」而不是「权重」

`confidence` 是标量 —— 它只说「这个关系有多真」。
`subordination` 是**有方向的**：`A 是 B 的上级` 与 `B 是 A 的上级`
是两件事，不能用一个数表示。

技术上是「有向边 + 一个数值」，但语义上是矢量。

### 与现有 4 谓词的关系

**不是替换，是叠加**。现有谓词回答「是什么关系」
（拥有/维护/协作/依赖），`subordination` 回答「这层关系里谁在上」。

例子：

```
(Person)A -[OWNS, confidence=0.8, subordination=1.0]-> (Entity)B
  → A 完全拥有 B

(Person)A -[COLLABORATES_WITH, confidence=0.7, subordination=0.0]-> (Person)C
  → A 与 C 是协作（平级），不只是「有关系」
```

### 一个必须注意的坑

`COLLABORATES_WITH` 现在两端都是 Person，且**允许双向**
（之前实测有 108 对双向冗余）。加 `subordination` 后：
- 协作 = 双向都 `subordination=0`
- 如果真出现 `A -0.8→ B` 且 `B→A` 也是 0.8，那就是**矛盾数据**
  （不可能互为上级）—— 写入时应该拒掉或告警

这条要写进校验。

## 写入与抽取实施记录

T2/T3/T4（2026-12-01）。T1 地基（`core/subordination.py`）未改一个字符。

| 位置 | 改动 |
|---|---|
| `services/graph_outbox.py` | `edge_accumulate_cypher()` 写 `subordination` / `prior_subordination`，`MERGE` 命中取 max；新增 `split_by_subordination()` 作为**唯一**校验点 |
| `services/llm_labeler.py` | 新增 `label_subordination_batch()`：批量、独立旁路、失败给 0.5 |
| `harness/build_relations.py` | 两条通道各自定值 + 写前校验；默认值集中在 `DEFAULT_SUBORDINATION_BY_PREDICATE` |
| `harness/verify_071_subordination.py` | 真库验证（临时 namespace，`finally` 清理） |

### 五个决策（每条都对应一个会踩的坑）

1. **取 max，不累加**。`confidence` 是「证据够不够」，同一件事说十遍该涨；
   `subordination` 是「客观上谁在上」，说十遍不会更深。所以
   `subordination = max(旧值, 本次值)`，与 `confidence` 的饱和公式**完全分开**。
2. **`prior_subordination` 只在创建时写**。理由同 `prior_confidence`：
   拿上一次的结果当 prior 重算就是自我强化，重放不幂等。
3. **非法值 → 整条边不写**，不是只丢数值。只丢数值照样建边，读侧就分不清
   「平级（0）」和「未知（没有该属性）」；而写一个越界值更糟 —— 那是假断言。
4. **抽取失败给 0.5，不给 0**。`0` 对人人/物物/事事是「平级」这个**断言**，
   LLM 挂了却写 0，等于替用户断言了一个它没判过的层级。
5. **同批「互为上级」拒掉**。人人双向都是正值（`A-0.8->B` + `B-0.7->A`）
   是矛盾数据，两条都不写并告警。事人/物事不受影响 —— 那正是用户要的
   `A -0.8-> B -0.2-> A`。

### 校验只有一道门

`check_edge()` 只在 `graph_outbox.split_by_subordination()` 里调用。
`build_relations` 只负责把值放进 payload，错值留给那道门 ——
两处各校验一次的下场是「一处改了另一处没改」，spec 069 B 的教训。

### 默认值是先验，不是抽取

| 谓词 | 两端 | 默认 | 依据 |
|---|---|---|---|
| `OWNS` / `MAINTAINS` | Person → Entity | 0.7 | 起始方是主格（谁干的） |
| `DEPENDS_ON` | Entity → Entity | 0.6 | 起始方是附属物 |
| `COLLABORATES_WITH` | Person → Person | **0.0** | 协作 = 平级，必须 0 |

行为通道不知道层级，所以给保守先验；`merge_value` 取 max，
真实抽取只会把它**抬上去**、不会被压回来。陈述通道开着 LLM 时用
`label_subordination_batch()` 的真实值。

### 证据

- `pytest -q`：**2081 passed**（基线 2018，本轮新增 37 条；其余为主代理并行新增）
- `harness/check_spec.py`：71 个 spec 全 PASS
- 真库 `harness/verify_071_subordination.py`（生产写入路径，临时 namespace）：

      第 1 次 0.8  → sub 0.800  prior 0.800  conf 0.800  n=1
      第 2 次 0.6  → sub 0.800  prior 0.800  conf 0.879  n=2
      第 3 次 0.9  → sub 0.900  prior 0.800  conf 0.926  n=3
      反向 0.2     → sub 0.200  （另一条有向边，各自独立）
      越界 1.5     → 被 split_by_subordination 剔除，不抛

第 2 步同时证明正交：`confidence` 0.800 → 0.879（证据累加），
`subordination` 不动。

### 已知缺口

- **跨批次的反向矛盾查不到**：第二次写入时第一条已经进了图，
  写侧只保证「同一批数据不自相矛盾」。要发现它得靠读侧或离线核对。
- 端到端入口是 `build_relations.py`（补历史 / 一次性脚本）。事件卡写入链路
  （`write_event_node`）目前**不建**语义边，所以那边没有需要透传的点；
  等语义边进主链路时要补上，`split_by_subordination()` 可直接复用。
- `SUBORDINATION_LABEL_ENABLED` 用 `getattr(settings, ..., True)` 读，没写进
  `config.py`（避免与并行改动冲突，同 `EMOTION_LABEL_ENABLED` 的读法）。

## 查询侧实施记录（主代理）

### 语义表 + 校验（T1）

`core/subordination.py` 把用户给的 6 类关系落成 `(起,止) 类型 → (起始角色, 结束角色)`：

```
Person→Person    上级/长辈  ↔ 下级/晚辈      0=平级 ✓  允许双向不同 ✗
Entity→Person    所有者     ↔ 组成人员        0=平级 ✓  允许双向不同 ✗
Entity→Entity    附属物     ↔ 包括物          0=平级 ✓  允许双向不同 ✗
Event→Event      子项       ↔ 父项            0=平级 ✓  允许双向不同 ✗
Event→Person     主格       ↔ 宾格            允许双向不同 ✓
Entity→Event     主格       ↔ 宾格            允许双向不同 ✓
Person→Entity    主格       ↔ 宾格            允许双向不同 ✓（现有 OWNS）
Person→Event     主格       ↔ 宾格            允许双向不同 ✓
```

最后两行是用户表里没列但**现有谓词必需**的组合（`OWNS`/`MAINTAINS` 是
Person→Entity）。

`check_edge()` 是唯一校验点，负责：
- 值必须 0–1（NaN / 字符串 / 越界都拒）
- 人人/物物/事事**不允许双向都有正值**（否则是「互为上级」矛盾）
- 事人/物事允许双向不同值（用户例子 `A -0.8→ B` + `B -0.2→ A`）

### 层级查询（T5/T6）

```
query → detect_direction() 识别 down/up
     → find_hierarchy() 顺 subordination 走一层
     → 返回「只涉及锚点、不涉及另一端」的卡
```

**为什么要求「只涉及锚点」**：如果一张卡同时涉及两端，普通 graph 通道
早已找到它，层级查询再返回就是**重复投票**（spec 069 C 的教训）。

**为什么要有意图守卫**：只有 query 出现层级触发词
（下级/上级/子项/包含/属于…）才注册这一路。
无条件扩展 = 噪声放大器。

### 可控数据验证（v2 没有真实层级数据）

v2 的 13 条边里只有 1 条正从属值（`张图 -MAINTAINS-> kk` 0.70），
其余 12 条 `COLLABORATES_WITH` 都是 0（平级，正确）。
所以造了临时 namespace 验证逻辑：

```
数据：上级甲 -0.9-> 下级乙；上级甲 -0.0-> 平级丙
      e1 只涉及甲 / e2 同时涉及甲乙 / e3 只涉及丙 / e4 只涉及乙

down（甲 → 下级）: hits=1  只返回 e1
  ✓ 找到「只涉及甲」的卡
  ✓ 排除 e2（同时涉及甲乙 —— 别的通道能找）
  ✓ 排除 e3（平级丙，sub=0 不走）

up（乙 → 上级）:   hits=1  只返回 e4
  ✓ 找到「只涉及乙」的卡（乙的上级是甲）

阈值 min_sub=0.95: hits=0  ✓ 0.9 的边被挡
```

### 修掉一个真 bug：实体名里的层级词会被误判

「**上级**甲的下级是谁」—— 原实现先匹配到「上级」→ 判成 `up`，
但用户问的是「甲的下级」，应该是 `down`。

修法：`detect_direction(query, known_names=...)` **先把已知实体名
从 query 里挖掉**再找触发词。recall 里传 `persons + entities`。

已补 3 条测试锁住。

### 一个诚实的说明：v2 现在没有层级数据

`COLLABORATES_WITH` 是人人关系 → 默认从属 0（平级），这是**正确**的。
真实的上下级关系需要语料里出现「X 是 Y 的领导」「A 带 B」这类表述，
由 LLM 抽取时才产生。

所以层级通道现在「逻辑正确、无数据可查」。这不是 bug，
是数据还没积累到。

### 与其它通道的关系

| 通道 | 靠什么找 | 进 RRF？ |
|---|---|---|
| vector / bm25 / raw_text | 内容相似 | ✅ |
| graph | 实体直连 | ✅ |
| intersection（070） | 两实体间有关系 | ❌ 候选补充 |
| union（070） | 顺藤摸瓜 | ❌ 分数修正 |
| **hierarchy（本 spec）** | **从属方向** | ✅ 可进 |

层级通道能进 RRF，因为它返回的卡**别的通道找不到**
（要求「只涉及锚点」），不构成重复投票。

### 已知缺口

- 跨批次的反向矛盾查不到（写侧只保证「同一批不自相矛盾」）
- 多跳（A 的下级的下级）没做 —— 会衰减且延迟高
- 真实层级数据还没产生，`SUBORDINATION_LABEL_ENABLED` 已落字段但沿未跑出数据

## 清空重灌图时的重大发现：ACTION 层从来没落过卡

### 事实

清空 v2 图、从 3964 张卡重建后，对比备份：

| 边类型 | 清空前 | 重建后 | 差 |
|---|---|---|---|
| `RELATED` | 18791 | 18611 | -180 |
| `AT` | 4068 | 4014 | -54 |
| `INVOLVES` | 1960 | 1696 | -264 |
| `MENTIONS` | 1651 | 740 | -911 |
| **`ACTION`** | **1160** | **0** | **全丢** |
| `COLLABORATES_WITH` | 12 | 0 | 全丢 |
| `ALIAS_OF` | 8 | 0 | 全丢 |
| `MAINTAINS` | 1 | 0 | 全丢 |

### 根因

Weaviate 的 schema **从来没有 `actions` 字段** —— 只有 `entity_names`。
`write_event_node()` 的 Action 层来自 `EventCard.actions`，那张卡只在
ingest 那一刻存在于内存里，动作信息写进图后就再也没落过库。

所以「只清图从卡重建」**信息不完备**：卡上本来就没有动作。

连带后果：`build_relations.py` 的行为通道依赖 `ACTION` 边，
现在实测「行为行 0 条」—— 语义关系边也重建不出来。

### ACTION 层的效用分析（它值不值得恢复）

**设计**：`MERGE (a:Action {namespace, verb})` + `CREATE (e)-[:ACTION {primary, patient}]->(a)`
—— Action 节点**按动词全库共享**（旧图只有 24 个节点却挂 1160 条边）。

**问题**：泛动词失去区分度。实测动词分布：

| 动词 | 连的事件数 | 判断 |
|---|---|---|
| 发布 | **574** | ⚠ 太泛 |
| 讨论 | **329** | ⚠ 太泛 |
| 去 | 99 | 偏泛 |
| 考试 | 30 | 偏泛 |
| 学习 / 确认 / 决定 / 新增 / 修改 / 开始 / 同意 / 部署 | 5–18 | 合适 |
| 汇报 / 完成 等 12 个 | <5 | 太窄 |

**81% 的事件落在「太泛」的两个动词上**（发布 + 讨论 = 903 条）。

`graph_search` 的「同动作扩展」路径（第 147 行）靠 verb 相同连边 ——
查「关于发布的事」会扩展出 574 个事件，而「发布什么都能叫发布」，
**扩出来的是噪声**。

**这还解释了另一件事**：旧图的语义关系边只有 21 条。行为通道要求
`(人, 谓词, 目标)` 出现 ≥2 次，而 ACTION 数据里泛动词占绝大多数，
具体动作太少，门檻根本达不到。

### 结论

| 判断 | 依据 |
|---|---|
| ACTION 层**实际召回价值低** | 81% 的边在泛动词上，同动作扩展=噪声 |
| 但它是**「动作」语义的唯一载体** | 删了就没有「谁对谁做了什么」的结构 |
| 恢复收益有限、成本很低 | 备份里有完整数据，按属性 MERGE 回图即可，不用重跑 LLM |

### 已做的修复（用户选「加字段」）

给 Weaviate schema 加 `actions`（`text[]`），每个元素存一个 JSON 字符串
（`{verb, patient, primary}`）。

**为什么不拆成三个数组**（`verbs[]` / `patients[]` / `primaries[]`）：
拆开要靠下标对齐，少写一个就**静默错位**，而错位不报错。单元素自包含更安全。

已生效：live collection 38 个属性，`actions` 在列。
存量 3964 张卡没有值（`None`）—— 将来重跑抽取才会有。

**这次损失不是操作失误，是「重建所需的信息没全部落在卡上」。**
加字段之后，下次重建就不会再丢 ACTION。

### 未做

- **ACTION 层没有从备份恢复**（用户先要分析，恢复待定）
- 恢复方式已确认可行：备份里有完整 1160 条边 + 24 个节点，
  按 `(verb)` + `(event_id)` MERGE 回图，几分钟，不用 LLM
