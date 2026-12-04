---
status: archived
created: 2026-12-01
priority: high
tags:
- graph
- schema
- recall
created_at: 2026-12-01T04:12:49.121436200Z
updated_at: 2026-12-04T01:34:27.049029593Z
completed_at: 2026-12-02T09:54:30.320144329Z
transitions:
- status: planned
  at: 2026-12-01T04:12:54.998809714Z
- status: in-progress
  at: 2026-12-01T04:12:55.222124517Z
- status: complete
  at: 2026-12-02T09:54:30.320144329Z
- status: archived
  at: 2026-12-04T01:34:27.049029593Z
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

## 实施记录

分三个阶段落地，完整记录见 [implementation.md](implementation.md)：

| 阶段 | 结论 |
|---|---|
| **语义表 + 校验** | 8 种节点类型组合都有映射；0=平级；事人/物事允许双向不同；互为上级被拒 |
| **写入** | 取 max 不累加（从属是客观层级不是证据）；非法值整条边不写 |
| **查询** | 层级通道按 `subordination` 走，**只返回「只涉及锚点」的卡**（避免重复投票） |
| **主格/宾格** | `Person -[INVOLVES {0.8}]-> Event` 主责 / `Event -[INVOLVES {0.2}]-> Person` 被作用 |
| **ACTION 从属** | `subordination` 由 `primary` 推出（主干 0.8 / 嵌套 0.3） |

### 三个必须知道的坑

1. **清空图重建会丢 ACTION 层** —— `actions` 原先从不落 Weaviate。
   已给 schema 加字段（`text[]`，每元素一个 JSON），下次重建不会再丢。
2. **实体名里的层级词会误判意图** ——「上级甲的下级是谁」原判 `up`，
   修法：`detect_direction(query, known_names=...)` 先把实体名挖掉。
3. **`APPEND_PERSON_CYPHER` 用 `CREATE`** —— 每次重写图宾格方向会累积边
   （既有行为，未改，靠召回时 `DISTINCT` 去重）。

## ⛔ 已废弃（2026-12-04）

本 spec 描述的**预定义语义谓词分支**已整体删除。原因：

- 活动域 `qq-10000000001-v2` 实测：`OWNS` / `MAINTAINS` / `DEPENDS_ON` /
  `COLLABORATES_WITH` 四条边 **全部是 0 条**（全库仅旧域 `qq-10000000001`
  有 79 条，未被使用）
- 因此本 spec 的 4 个消费方（交集 / 并集扩展 / 层级 / 语义扩展）全部**空转**：
  代码在、查询在，但永远返回空，且不报错

替代方向（用户决策）：**用事做桥接**，不预计算实体间关系。

```
(A)-[INVOLVES]->(Event)-[INVOLVES]->(B)
```

「A 和 B 有什么关系」= 他们共同参与了多少件事、哪几件。
好处：每件事天然带主宾，不受固定谓词表限制，每次都有原文依据。

删除清单见 `specs/080-alias-from-reply` 与本次提交说明。
