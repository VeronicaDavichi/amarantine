# 实施记录（查询侧 / ACTION 层复盘 / 主格宾格）

> 从 README 拆出（README 有 400 行上限）。
> 所有数据都是真实跑出来的，脚本可重跑。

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

## 补齐：主格/宾格边 + ACTION 的从属值

用户指出两处必须做：

> 这俩都要做

### 一、`Person→Event` 边的落点

用户定义的「事人关系」：

> A人主责做了B事小害了自己，`A -0.8-> B`，`B -0.2-> A`

但查下来发现**它无处落地**：

| 缺什么 | 后果 |
|---|---|
| `Action` 没有 `subject` 字段 | 「谁主责」无从记录 |
| 图上没有 `Person→Event` 边 | `A -0.8-> B` 没地方存 |

**修法**：

1. `Action` 加 `subject`（主格，可选）
2. 复用 `INVOLVES` 类型，两个方向各自带 `subordination`：

```
(p:Person)-[:INVOLVES {subordination: 0.8}]->(e:Event)   主格：人主导
(e:Event)-[:INVOLVES {subordination: 0.2}]->(p:Person)   宾格：事作用于人
```

**为什么复用 `INVOLVES` 不新造类型**：Neo4j 边本身有向，两方向是两条边。
复用后现有查询 `(e)-[:INVOLVES]->(p)` 仍只匹配宾格方向，不会被主格污染。

3. LLM 抽取提示词加 `subject`（否则字段永远空着 —— 又一个「加了没接线」）

### 二、`ACTION` 边的从属值

原先 `ACTION` 边只有 `patient` / `primary` / `created_at` ——
**连 `confidence` 都没有**，与语义边（有 confidence + evidence + subordination）
严重不对称。

修法：`ACTION` 边加 `subordination`，值由 `primary` 推出：

```
primary=true  → 0.8（主干动作）
primary=false → 0.3（嵌套动作）
```

这是 `primary` 布尔值的**连续版** —— 动作层终于有了强度维度。

### 真实数据验证

```
(Person)'甲'  -INVOLVES-> (Event)            sub=0.80   ← 主格
(Event)       -INVOLVES-> (Person)'乙'       sub=0.20   ← 宾格
(Event)       -[ACTION]-> '做' sub=0.80 primary=True patient='乙'
```

主格边重写后仍 1 条（我的 `MERGE` 幂等）。

### 发现一个既有行为（不是我引入的）

`APPEND_PERSON_CYPHER` 用的是 **`CREATE`** 不是 `MERGE`：

```cypher
CREATE (e)-[:INVOLVES {created_at: $created_at}]->(p)
```

所以每次重写图，宾格方向（`Event→Person`）会**累积新边**（实测重写两次后 4 条）。
那是「把边当日志记每次提及」的设计，召回时靠 `DISTINCT` 去重所以不致命，
但会膨胀。

**本 spec 没改它**（改 `CREATE`→`MERGE` 会改变既有语义，风险大于收益），
只记录在这里。

### 一处设计取舍：自己对自己的动作

`甲反思甲`（subject == patient）—— 我最初写了互斥（跳过一方），后来改掉了：

他**既是主责者（主格 0.8）也是受影响者（宾格 0.2）**，两边都该有边，
方向不同、值不同。互斥才是错的，那会丢一半信息。

已用测试锁住（`test_subject_equals_patient_both_sides`）。

### 仍然没做的

| 缺口 | 说明 |
|---|---|
| `subject` / `patient` 的**真实值** | 现在是 `0.8` / `0.2` 固定起始值，不是 LLM 判的 |
| `Person→Event` 的细粒度 | 同一张卡里多个人都是主格时，值全一样（没有「谁更主导」） |
| 存量卡 | 3964 张卡没有 `actions`，重建也建不出主格/宾格边 |

## 每卡至少一条主宾格边（用户约束）

### 用户的约束

> 事情必须要有至少一条主宾格边，不可能一件事情既不关系一个人
> 也不关系一个物也没有造成任何对外物的影响

### 现状（重建后）

| 指标 | 重建前 | 修后 |
|---|---|---|
| 有任意边 | 1837（46.3%） | **3789（95.6%）** |
| **有主格**（Person→Event） | 0（0%） | **1951（49.2%）** |
| 完全没有边 | 2127（53.7%） | **175（4.4%）** |

剩下 175 张全是匿名/系统消息：

```
evt_998f3d33 | 有新成员被邀请加入群聊
evt_3c2d3c83 | 群主为多名群友授予…头衔
evt_e130167e | 某人在头像上放了一只猪
```

主语是「有新成员」「某人」——**没有可归属的具体人**，4.4% 是合理边界。

### 根因：实体抽取覆盖率只有 46.3%

2127 张空边卡里，**1951 张（91.7%）的原文有 `xxx：` 前缀** ——
说话人是明确的，只是 jieba 抽不出来。

被抽不出的都是真实群友昵称：

```
胖吉小猫活力满满版    75 张
往汐（北瑀家的鱼）    65 张
谁给人取名叫猛虎嘉年华啊  61 张
```

带括号/emoji/口音的昵称，jieba 必然失败（spec 057 的老问题）。
前缀是**结构性信号**，不依赖抽取。

### 一个必须纠正的方法错误

用户指出：

> 应该用代码抽，别你自己抽，应该使用 amarantine 自己的代码机制抽

我第一版在 `harness/rebuild_graph_from_cards.py` 里做了三件错事：

| 错的做法 | 后果 |
|---|---|
| 裸 `sqlite3` 查原文 | 绕过 `RawQuoteStore`，主代码改了不跟着变 |
| **伪造 `Action(verb="参与")`** | 污染动作层，让「同动作扩展」多一类假动词 |
| 把抽取逻辑塞进 harness | 主代码修了它不会同步 |

### 正确做法

**兜底放进主路径**（`remember_event`），而不是 harness：

```python
if speakers is None and raw_quote_ids:
    # speakers 是 spec 069 A 的参数，但调用方不传就没人补
    store = RawQuoteStore(db_path_from_settings(settings))
    texts = store.texts_for(namespace, list(raw_quote_ids))
    speakers = [parse_speaker(t) for t in texts if parse_speaker(t)]
```

这样 **ingest / commit / memory_remember 全部自动满足**，
不用每个调用方记得传。`speakers is None`（没表态）才兜底 ——
显式传空列表表示「确认没有说话人」，尊重调用方。

**失败不阻断写卡**（`except` 只告警）—— 兜底是增强项。

### 主格边：显式传主体，不伪造动作

存量卡没有 `actions`（schema 加字段之前），所以 `write_actant_edges`
建不出主格边。修法是给 `write_event_node` 加 `extra_subjects` 参数：

```
write_event_node(card, extra_subjects=[说话人]) 
  → Person -[INVOLVES {0.8}]-> Event
```

**为什么不伪造 `Action`**：伪造会让动作层多一类假动词
（`verb="参与"`），污染「同动作扩展」。显式传 subject 是诚实的 ——
我们只知道「这个人是这件事的主体」，不知道他做了什么。

### 用时

重建 3964 张卡从 221s 涨到 647s（每卡多跑一次 `label_by_rules`）。
值得：覆盖率 46.3% → 95.6%。

### 仍然缺的

- **宾格方向**（`Event -[INVOLVES {sub}]-> Person`）对存量卡为 0 ——
  它需要 `actions.patient`，而存量卡没有 actions。
- 主格值统一 0.8（没有「谁更主导」的区分）。
