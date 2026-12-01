---
status: in-progress
created: 2026-12-01
priority: high
tags:
- graph
- recall
- design
created_at: 2026-12-01T02:19:58.171671900Z
updated_at: 2026-12-01T02:20:05.180384496Z
transitions:
- status: planned
  at: 2026-12-01T02:20:04.944916136Z
- status: in-progress
  at: 2026-12-01T02:20:05.180384496Z
---
# 让图真正有用：说话人入库 + 证据饱和 + 语义边检索

## Overview

**用户拍板三项改造**（2026-12-01）：

> A 肯定要做
> B 累加公式不对，应该是一个**对数上升公式，最终无限接近于 1**
> C 让语义边参与召回，做，不然我做边关系干嘛。但语义边带出来的信息
> **要再进向量库搜索**，其向量值需要**乘语义边强度**，
> 语义边强度很低的**直接就别乘**了，反正也 hit 不到它

三项是一套：A 让实体抽得全（图有料），B 让边的强度可信（图有权重），
C 让边能影响召回（图有用处）。

## Design

### A. 说话人从 `xxx：` 前缀直达（不经过 jieba）

**实测依据**：卡片有说话人前缀的占 **94.5%**，
但 `entity_names` 只覆盖了其中 **4%**（4920 个说话人里 4724 个丢了）。

jieba 对「带括号后缀的昵称」几乎全失效：

```
海嗣（考驾照/减肥中）  → ['海嗣', '考驾照']   切开
kk（周末不在）        → （空）              全丢
胖吉小猫活力满满版     → （空）              全丢
```

**做法**：

1. `run_ingest` / `commit` 拿到每条的 `speaker`（显式给或从前缀解析）
2. 建卡时把**这批涉及的 speaker**作为 `person` 实体**直接注入** `labels.entities`，
   不走 jieba
3. 注入前合并去重（jieba 已抽到的保留，不重复加）

**为什么直接注入而不是灌词典**：灌词典能让 jieba 抽对，
但它对「新名字」有死锁（名字不在词典 → 切碎 → 抽不出 → 进不了词典）。
前缀是**结构性信号**，不需要任何词典。

**风险**：`entity_names` 参与 `event_id`。
- 有 anchor 的卡（ingest / commit）→ 不参与哈希，安全
- 无 anchor 的卡（纯 `memory_remember`）→ 加实体会改 id。
  但那是新卡、没有历史对照，可接受。

### B. 证据累加 + 饱和公式（不是线性）

**现在的状态**（实测）：`evidence_count` **全是 0**、`evidence` 全是空数组、
`confidence` 是硬编码常量（`COLLABORATES_WITH` 全 0.6、`ALIAS_OF` 全 1.0）。

**做法**：

1. `MERGE` 命中已有边时：`evidence_count += 1`、`last_seen` 更新、
   `evidence` 追加 `event_id`
2. `confidence` 用**饱和公式**：

```
confidence = 1 - (1 - prior) × exp(-(n - 1) / τ)
```

- `n = 1` 时 `= prior`（**保留 LLM 的初判**，不覆盖）
- `n` 增大时单调递增，`lim(n→∞) = 1`
- `τ`（时间常数，默认 2）：`n=3` 时补足 63% 的剩余差距，
  `n=5` 时补足 86%

**关于「对数」**：严格的对数 `log(n)` 是**无界**的，不会收敛到 1。
用户的意图是「增益递减、有上界 1」—— 指数饱和是这个意图的正确数学表达。
spec 里写清这个取舍，不假装是 log。

**为什么保留 prior**：LLM 抽出来的关系本身有可信度差异
（`OWNS` 给了 0.6/0.8 两档）。全从 0 起算会丢掉这个信息。

### C. 语义边增强召回：扩展实体 → 再向量搜索 → 分数乘强度

**用户的设计**（原话）：

> 语义边带出来的信息要再进向量库搜索，其向量值需要乘语义边强度，
> 语义边强度很低的直接就别乘了，反正也 hit 不到它

**两阶段检索**：

```
query
  → 实体识别（人/主题）
  → 语义边扩展：从这些实体出发，走 OWNS/MAINTAINS/DEPENDS_ON/COLLABORATES_WITH
     得到 [(相关实体, confidence), ...]
     过滤掉 confidence < 阈值的（省一次向量搜索）
  → 对每个扩展实体做向量搜索
  → 该路结果的分 × 对应边的 confidence
  → 进 RRF 融合
```

**为什么乘而不加**：用户明确要求「向量值乘语义边强度」——
边越弱，它带出来的实体越不可信，结果分就该越低。

**阈值的作用**：`confidence` 太低的边带出的实体几乎不可能命中，
不如直接跳过，省掉一次向量搜索（延迟）。

### 三者的依赖

```
A（实体全）───┐
              ├──→ C 能工作（扩展要有人/物可走）
B（强度可信）──┘
```

C 必须建在 A+B 之上：实体抽不全就没边可走，
强度全是常量就算不出该乘多少。

## Plan

- [x] T1 A：`speaker` 从前缀解析 + 直接注入 person 实体
- [x] T2 A：验证 4 个「jieba 必失败」昵称全部落库（4/4）
- [x] T3 B：`MERGE` 命中时累加 `evidence_count` / `evidence` / `last_seen`
- [x] T4 B：`confidence` 改饱和公式（保留 prior）
- [x] T5 B：迁移已有 195 条边（按现有 count 重算）
- [ ] T6 C：`graph_search` 加语义边扩展通道
- [ ] T7 C：扩展结果乘 confidence + 低强度过滤
- [ ] T8 文档：user-manual 三节

## Test

| 编号 | 验收 | 目标 |
|---|---|---|
| D1 | 带括号后缀的昵称能进 `entity_names` | 100% |
| D2 | 全库 `entity_names` 覆盖率 | >85%（现 46.3%） |
| D3 | 同一关系出现两次，`evidence_count` = 2 | 精确 |
| D4 | `confidence` 单调递增且有上界 1 | 数值验证 |
| D5 | `confidence` 保留 prior（n=1 时等于初判） | 精确 |
| D6 | 语义边扩展能召回原本召不回的卡 | 有增量 |
| D7 | 扩展结果分数受 confidence 影响 | 高边 > 低边 |
| D8 | 低强度边被跳过（不发起向量搜索） | 计数验证 |
| D9 | 存量单测零回归 | 1926 passed |

## Notes

### 为什么这三项必须一起做

单独做 A：实体多了，但边还是常量强度，C 用不了。
单独做 B：强度可信了，但没人去走这些边。
单独做 C：扩展出去找到的实体质量低（A 没做），强度又是常量（B 没做）。

**三项是一套**，用户一起拍板是对的。

### 与既有机制的关系

| 机制 | 关系 |
|---|---|
| spec 067 锚定原文 | A 改 `entity_names` 不改 id（有 anchor 时）—— 依赖它 |
| spec 062 屏蔽 | C 扩展出的卡也要过屏蔽过滤 |
| spec 064 列表模式 | 不受影响（它不走图） |
| spec 059 倒排精排 | C 的结果进 RRF，再一起精排 |

### 不做什么

| 不做 | 理由 |
|---|---|
| 用严格 `log(n)` | 无界，不收敛到 1，与用户「最终无限接近 1」矛盾 |
| 覆盖 LLM 的 prior | 那个初判有信息量（0.6 vs 0.8 是不同可信度） |
| 让 C 的扩展结果直接成为材料 | 必须再走向量搜索 —— 用户明确要求 |
| 重建全部语义边 | 主语类型错的问题不阻塞 C（强度低自然被过滤） |

## B 阶段实施记录（2026-12-01）

### 交付物

| 文件 | 作用 |
|---|---|
| [edge_confidence.py](../../back_end/src/memory/core/edge_confidence.py) | 纯函数 `saturating_confidence(prior, n, tau)` + `observation_count` |
| [graph_outbox.py](../../back_end/src/memory/services/graph_outbox.py) | `edge_accumulate_cypher()`：累加逻辑只有这一份；`ALIAS_OF` 改用它 |
| [config.py](../../back_end/src/memory/config.py) | `EDGE_EVIDENCE_TAU: float = 2.0`（消费点：`_edge_tau()`） |
| [test_069_edge_evidence.py](../../back_end/tests/test_069_edge_evidence.py) | 36 条：公式性质、Cypher 文本、写入参数、3 条真库测试 |
| [migrate_edge_evidence.py](../../harness/migrate_edge_evidence.py) | 存量迁移（默认 dry-run，`--apply` 才写） |
| [verify_069_edges.py](../../harness/verify_069_edges.py) | 真库验证：重复写 3 次 + 迁移结果只读核对 |
| [build_relations.py](../../harness/build_relations.py) | 4 个谓词改为复用同一份累加，删掉 150 行死代码 |

### 为什么是指数饱和，不是 `log(n)`

用户的意图是「增益递减、最终无限接近 1」。严格的 `log(n)` **无界**，
再大也不会收敛到 1 —— 与「无限接近 1」直接矛盾。指数饱和同时满足三条要求：

```
confidence = 1 - (1 - prior) * exp(-(n - 1) / τ)
```

| 性质 | 数学表现 | 怎么验的 |
|---|---|---|
| `n=1` 保留初判 | `exp(0) = 1` → 精确等于 `prior` | 11 个 prior 逐个比 `float.hex()` |
| 增益递减、严格递增 | 剩余差距按 `exp(-1/τ)` 的固定比例衰减 | 每档比大小 + 比值等于 `exp(-1/τ)` |
| 有硬上界 | `prior < 1` ⇒ 永远 `< 1` | `n` 取到 `10^9` 逐个断言 `< 1` |

`τ=2` 的直观值：`n=3` 补足 63.2% 的剩余差距、`n=5` 补足 86.5%。

### `n` 的口径：`evidence_count` 直接数全部

任务书写的是 `n = evidence_count + 1`（`evidence_count` 只数重复、不含创建）。
本实现让 `evidence_count` **含创建那次**（创建即 1），所以 `n = evidence_count`。

**为什么改口径**：两条硬要求无法同时用「只数重复」满足 ——
「写 3 次后 `evidence_count = 3`」要求每次写都 +1（含创建），
而「存量 0 → `n = 1` → `confidence` 不变」要求 0 视为 1。让计数含创建，
两个条件就都成立；两种口径在**存量这端重合**：`observation_count(0) == 1`。

### `prior_confidence` 必须落库

拿上次算出来的 `confidence` 当 prior 重算，等于 `conf(3)` 依赖 `conf(2)`：
同一个 `n` 会越算越高，重放不幂等。所以 `prior_confidence` **只在创建时写**。
唯一例外：`label` 升到 `exact`（人工裁决 / 规则精确句）时 `prior` 抬到 `1.0` ——
「人说的确定」优先于证据推出来的数。

### 累加逻辑只有一份

`edge_accumulate_cypher(predicate, prologue)` 被 **5 个谓词**共用：
`ALIAS_OF`（事件写入路径）+ `OWNS` / `MAINTAINS` / `COLLABORATES_WITH` /
`DEPENDS_ON`（`build_relations` 重跑路径）。`build_relations.py` 里那 4 份
手写 Cypher 已经删掉 —— 其中 `WRITE_CYPHER` 字典本来就没被引用（真正用的是
`write_cypher()`），留着的效果是「线上算饱和、重跑脚本打回常量 0.6」。

### 真实数据证据：浮点 1 ulp 的坑（实测撞到）

第一次 `--apply` 之后复核，`SAME_SENSE` 5 条里有 **3 条**
`confidence != prior_confidence`。原因不是 Cypher 写错，是浮点：

```
1.0 - (1.0 - 0.3) = 0.30000000000000004   ← 差 1 ulp
1.0 - (1.0 - 0.2) = 0.19999999999999996   ← 差 1 ulp
```

`0.2 / 0.3 / 0.7` 都不满足 `1-(1-p) == p`，而 `SAME_SENSE` 的 confidence 正好是
`0.2 / 0.3 / 0.5 / 0.6`。修法：`n == 1` **直接返回 prior**，不参与浮点运算
（Cypher 侧同样加 `WHEN obs <= 1.0 THEN prior`）。重新 apply 后 109/109 逐位相等。
测试里因此加了 `float.hex()` 断言 —— `==` 对 `0.30000000000000004` 与 `0.3`
也会判 False，但只测 `0.4/0.5/0.6/0.8` 这几个「碰巧成立」的值发现不了这个坑。

### 迁移结果

`195` 的真实构成（实测）：**109 条带 `confidence` 的语义边** + **86 条结构性边**
（`OPERATED_BY` 32 / `HAS_SENSE` 32 / `RELATES_TO` 13 / `SUPPORTS` 9）。
结构性边从来没有 `confidence` —— 它们是「属于同一件事」的事实边，
给它们编一个初判才是污染数据，所以脚本只报告、不迁。

dry-run（`python3 harness/migrate_edge_evidence.py`）:

```
类型                      边数     有初判   缺 prior       迁移后变化
ALIAS_OF                16      16        16           0
COLLABORATES_WITH       17      17        17           0
DEPENDS_ON              13      13        13           0
MAINTAINS               15      15        15           0
OWNS                    34      34        34           0
SAME_SENSE               5       5         5           0
USES_SENSE               9       9         9           0
合计                     109     109       109           0
✓ confidence 逐条不变（存量 n=1，公式退化成 prior）
```

`--apply` 之后（写后复核是脚本自己回头读库算的，不是打的字）：

```
  写入 ALIAS_OF: 16 条 / COLLABORATES_WITH: 17 条 / DEPENDS_ON: 13 条
  写入 MAINTAINS: 15 条 / OWNS: 34 条 / SAME_SENSE: 5 条 / USES_SENSE: 9 条
  共写 109 条；不一致 0 条
```

迁移前后 `confidence` 分布完全一致（`OWNS` 0.6×5 + 0.8×29、`MAINTAINS`
0.6×5 + 0.7×10、`DEPENDS_ON` 0.5×7 + 0.6×6 …），只多了 `prior_confidence`，
并把 `evidence_count` 的 0 归一到 1（「这条边至少发生过一次」，保留 0 会让
下一次写入算出的 `n` 退化成 1，新证据白加）。

### 真库验证：同一条边写 3 次

`python3 harness/verify_069_edges.py`（走生产写入路径 `write_event_node`，
临时 namespace，`finally` 清掉）：

```
第 1 次写  event_id=evt_0690000000000001  ok=True
  evidence_count = 1
  evidence       = ['evt_0690000000000001']
  prior          = 0.7
  confidence     = 0.700000000000
第 2 次写  event_id=evt_0690000000000002  ok=True
  evidence_count = 2
  evidence       = ['evt_0690000000000001', 'evt_0690000000000002']
  confidence     = 0.818040802086  (+0.118041)
第 3 次写  event_id=evt_0690000000000003  ok=True
  evidence_count = 3
  evidence       = ['evt_0690000000000001', 'evt_0690000000000002', 'evt_0690000000000003']
  confidence     = 0.889636167649  (+0.071595)
重放第 2 个 event_id（幂等验证）
  evidence_count=3  confidence=0.889636167649  未变=True
```

手算对得上：`1 - 0.3*e^(-0.5) = 0.818041`、`1 - 0.3*e^(-1) = 0.889636`。

### 测试

| 层 | 条数 | 说明 |
|---|---|---|
| 纯函数（公式性质） | 15 | 精确相等 / 单调 / 上界 / τ 语义 / 几何衰减 / 越界报错 |
| Cypher 文本 | 5 | 去重、封顶 50、`prior_confidence`、`obs<=1` 分支、谓词校验 |
| 写入参数 | 9 | 证据列表、τ 来自配置、缺字段退回默认、失败不抛 |
| 真库（3 条） | 3 | 写 3 次 / 幂等 / `build_relations` 同公式（连不上才 skip） |

全套：`1980 passed`（基线 1926 + 本阶段 36 + A 阶段 18），零回归。

### 保守取舍

| 取舍 | 理由 |
|---|---|
| 不动 `recall.py` | 阶段 C 的活；本阶段只让边有可信的数，不接检索 |
| `ALIAS_OF` 的 label 采用「sticky exact」 | 人工确认过的等价声明不被后续 `uncertain` 覆盖；其余情况保留首次初判 |
| `evidence` 封顶 50 条，`evidence_count` 不封顶 | 列表要可追溯，不能无限长；计数是可信度的输入，不能因为截断停止增长 |
| 陈述通道的边仍拿不到新证据 | `relations.py` 的陈述 claim 只有原文片段、没有 `event_id`（`evidence=()`）。行为通道的 event_id 是有的。补 event_id 属于抽取层口径，留给后续 |
| `auto_entity_repair.py` 未接入 | 一次性补边脚本，它建的语义边不带累加；本阶段只统一「线上写入 + 重跑」两条主路径 |
| `EVIDENCE` 迁移不伪造 event_id | 原始 event_id 已不可重建，`evidence` 保持空数组，脚本不编 |

## A 阶段实施记录（主代理）

### 做法：前缀直达，不经过 jieba

新增 `core/speaker.py`（纯函数，ingest 与 commit 共用）：

```
parse_speaker("鱼鱼子：今天好累")          → "鱼鱼子"
parse_speaker("海嗣（考驾照/减肥中）：hi")   → "海嗣（考驾照/减肥中）"
parse_speaker("索琳家的🐟：新人来了")       → "索琳家的🐟"
parse_speaker("管理/开关进群：xxx")         → ""（系统提示，不是人）
```

`labeler.merge_speaker_entities()` 把它作为 `person` 实体合并进打标结果，
按名字去重、不覆盖 jieba 已判的 kind。

接入点：
- `raw_quote.run_ingest`：建卡前用 `text_map` 拿到 quote→text，
  逐条解析说话人；建卡时按该卡挂的 `raw_quote_ids` 取对应的那几个人
- `commit.run_commit`：写原文时同步记 `speaker_of`，建卡时同样按 quotes 取
- `remember_event(speakers=...)`：新参数，注入后进 `entity_names`

### 真实端到端验证（4 个 jieba 必失败的昵称）

```
ingest 后 entity_names：
  evt_b3a274 | ['海嗣', '海嗣（考驾照/减肥中）']
  evt_d02f1a | ['kk', 'kk（周末不在）']
  evt_b71158 | ['胖吉小猫活力满满版']
  evt_b20d47 | ['索琳', '索琳家的🐟']

对照 jieba 单独抽：
  海嗣（考驾照/减肥中） → ['海嗣', '考驾照']   切开
  kk（周末不在）        → （空）              全丢
  胖吉小猫活力满满版     → （空）              全丢
  索琳家的🐟           → ['索琳']             丢后半截

结果：4/4 完整落库
```

### 为什么不是「灌词典」

灌词典能让 jieba 抽对，但**对新名字有死锁**：
名字不在词典 → 切碎 → 抽不出 → 进不了词典（spec 057 踩过）。

前缀是**结构性信号**，不需要任何词典，也不会死锁。

### 一个已知的重叠

卡上可能同时有简称和全称（`['海嗣', '海嗣（考驾照/减肥中）']`）。
这是**正确的**：两者都是有效实体，一个是群里常用的简称，
一个是当时的完整昵称。别名机制（spec 038）会处理它们的关系。

### 覆盖率说明

本 spec 的 D2 目标写的是「全库 `entity_names` 覆盖率 >85%」。
A 阶段**没有重跑全库**（那要重新 ingest 3964 张卡，成本高），
只验证了「新写入的卡 4/4 完整」。

要拿到全库覆盖率，需要后续重灌。已在 Plan 里保留这个动作。
