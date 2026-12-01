# 实施记录（A / B / C 三阶段）

> 从 README 拆出（README 有 400 行上限）。
> 所有数据都是真实跑出来的，脚本可重放。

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

## C 阶段实施记录（主代理）· 含一个负向结论

### 做了什么

1. **`core/semantic_expand.py`**：从 query 实体出发走
   `OWNS` / `MAINTAINS` / `DEPENDS_ON` / `COLLABORATES_WITH`，
   得到 `[(相关实体名, confidence)]`；低于阈值的**直接丢弃**（不发起搜索）
2. **`recall.py` 加第五路通道**：扩展实体 → 批量 embedding → 各自向量搜索
   → 分数 **乘** confidence → 进 RRF
3. 17 条单测（谓词范围、乘不加法、只压相关卡、不改原对象、失败不抛）

### 前置数据问题：v2 原本没有语义边

实测发现 **v2 域的语义边是 0 条**（旧域才有 79 条）——
重灌时没重建语义边，所以 C 一开始「无米下锅」。

用 `build_relations.py` 给 v2 重建，dry-run 发现**31 条里大量自环**：

```
乌角鲨 -[COLLABORATES_WITH]-> 乌角鲨
Veronica -[COLLABORATES_WITH]-> Veronica
```

根因：`BEHAVIOR_CYPHER` 没有排除自环 —— 一张卡同时 `INVOLVES` 和
`MENTIONS` 同一个人时就会配对成自己。修掉 `WHERE p.name <> m.name`
后：**31 条 → 13 条**，全是真实关系（Veronica/Davichi/乌角鲨/大肥 之间）。
已写入 v2，confidence 有区分度（0.82 vs 0.98）。

### ❌ 但实测结果是净负向的

7 个 query 的开关对比（真实数据）：

| 配置 | 材料 | 新增 | 挤掉 | 净值 |
|---|---|---|---|---|
| hits=30 max=3（原默认） | 373 | 3 | 20 | **-17** |
| hits=10 max=3 | 370 | 1 | 21 | **-20** |
| hits=10 max=2 | 370 | 0 | 20 | **-20** |
| hits=5 max=2 | 371 | 0 | 19 | **-19** |
| hits=5 max=2 conf≥0.8 | 371 | 0 | 19 | **-19** |
| hits=3 max=1 conf≥0.8 | 369 | 0 | 21 | **-21** |

**所有参数组合都是负净值。** 这不是调参能救的。

### 根因：思路错了，不是参数错了

语义扩展找出的是「关系人的**所有**卡」。但 query
「Veronica最近怎么样」里 Veronica 已经在原文中，其它四路通道早已
找到她的卡。再补「Davichi / 乌角鲨 的所有卡」——对这个问题是**噪声**，
而它占了 RRF 第 5 路的权，把原本正确的排名**稀释**了。

**正确的做法应该是交集**：

```
「Veronica 和大肥一起做过什么」
  → 卡要**同时**涉及 Veronica 和 大肥
  → 而不是「大肥的所有事」
```

那是另一个设计（需要同时约束两个实体），本轮没做。

### 处置：默认关闭

`SEMANTIC_EXPAND_ENABLED` 默认 **`False`**。

- 代码保留（`core/semantic_expand.py` + 17 条单测都在）
- 想尝试可以显式开启，但**要知道开着会变差**
- 诚实优先于「功能齐全」

### 这一轮的另一份数据：B 阶段的独立复核

主代理独立重算了公式（手算核对）：

```
prior=0.6: n=1:0.6000  n=2:0.7574  n=3:0.8528  n=5:0.9459  n=10:0.9956
① n=1 精确等于 prior: True
② 严格单调递增: True
③ 上界 <1 且趋近: n=20 → 0.999970
```

真实库迁移结果（B 阶段子代理跑的，主代理独立读回核对）：

```
类型                    边数   缺prior   conf==prior
OWNS                    34      0          34
COLLABORATES_WITH       17      0          17
ALIAS_OF                16      0          16
MAINTAINS               15      0          15
DEPENDS_ON              13      0          13
USES_SENSE               9      0           9
SAME_SENSE               5      0           5
合计                   109      0         109
```

**B 阶段是成功的**（公式正确、迁移零偏差、以后重复出现的边会真涨）。
C 阶段是**失败但诚实记录**的。

## 已知缺口（本 spec 未做）

| 缺口 | 说明 |
|---|---|
| T8 用户文档 | 三节没写。B 阶段行为已由 config 注释覆盖，A 阶段由 spike 记录覆盖 |
| 全库 `entity_names` 重灌 | A 只验证「新写入的卡 4/4」，没重跑 3964 张 |
| C 的交集版 | 真正的「关系人共同的事」需要同时约束两个实体 |
| 语义边主语类型错 | 不影响 B/C（强度低自然被过滤），但重跑才修 |
