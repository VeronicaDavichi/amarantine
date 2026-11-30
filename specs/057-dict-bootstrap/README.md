---
status: complete
created: 2026-11-30
priority: critical
tags:
- graph
- bugfix
- labeler
- entity
created_at: 2026-11-30T02:06:30.604935Z
updated_at: 2026-11-30T02:20:35.315808085Z
completed_at: 2026-11-30T02:20:35.315808085Z
transitions:
- status: planned
  at: 2026-11-30T02:06:55.410958338Z
- status: in-progress
  at: 2026-11-30T02:06:55.568695993Z
- status: complete
  at: 2026-11-30T02:20:35.315808085Z
---
# 图稀疏的真正原因：词典冷启动死锁 + 已知人名被误标成非人

## Overview

原计划「按卡补人物/实体抽取」（3964 张卡过 LLM，约 1–2 小时）。
**诊断后发现不需要 LLM** —— 是两个代码缺陷叠加。

诊断起点：v2 有 `entity_names` 的卡 1837（46.3%），但图上只有 698（17.6%）
有 `INVOLVES` 边。缺口的 1139 张卡，名字在图里**全是 `Entity` 标签而不是 `Person`**。

而 `APPEND_PERSON_CYPHER` 只对 `kind == "person"` 的实体执行，
图路 1 只认 `(:Person)` —— 所以这 1139 张卡对图通道完全不可见。

### 缺陷 1：词典冷启动死锁

`remember.warm_up_dictionary()` 从**图**里拉已知名字灌进 jieba：

```
v2 图空 → list_known_names 返回空 → 词典空
        → 「乌角鲨」被切成 乌/角鲨 → 抽不出来 → 图更空   ← 死锁
```

实测 jieba 分词：

| 名字 | jieba 切成 |
|---|---|
| 乌角鲨 | 乌 / 角鲨 |
| 凉橙 | 凉 / 橙 |
| 海嗣吐槽 | 海嗣吐槽（粘连 → 抽出「海嗣吐」） |

### 缺陷 2：已知人名被标成 `nz`

```python
load_entity_dictionary(names=names)   # 全走 nz（其他专名，不是人）
```

`nz` 标签告诉抽取器「这个词不是人名」。实测三组对照：

| 方案 | person | other | empty |
|---|---|---|---|
| A 词典空（v2 冷启动现状） | 4 | 0 | 2 |
| B **全标 nz（当前做法）** | **0** | 7 | 0 |
| **C 按分类标 nr/nz** | **6** | 1 | 0 |

**B 比 A 更差** —— 灌了名字反而把所有 `person` 都变成了 `topic`。
这是「修了一半比不修更糟」的典型：名字被识别了，但被贴上了错误的词性。

## Design

### 修法 1：warm-up 按分类标注

```python
# 现在：
load_entity_dictionary(names=known)

# 改成：
persons, others = [], []
for n in known:
    if classify_identity_name(n)[0] == KIND_PERSON:
        persons.append(n)          # → nr
    else:
        others.append(n)           # → nz
load_entity_dictionary(persons=persons, entities=others)
```

`classify_identity_name` 已有且已验证（spec 043 A6）：它把
`乌角鲨`/`Veronica`/`凉橙` 判成 `person`，`AI助理`/`钉钉小秘书` 判成 `service`。

### 修法 2：冷启动时从记忆中引导，不从空图

图空时 `list_known_names` 什么都给不出。要从**已有数据**取名字：

| 来源 | 内容 | 优先级 |
|---|---|---|
| 本 namespace 的 `entity_names` | Weaviate 卡上的名字（v2 已有 1837 张卡） | 高 |
| 其它 namespace 的图 | 老库 4383 卡的名字（同一批人） | 中 |
| 成员表 | QQ 群成员名单（如果有） | 低 |

新增 `bootstrap_dictionary(namespace, settings, extra_namespaces=())`：
从 Weaviate 拉 `entity_names` 聚合 → 按 `classify_identity_name` 分流 → 灌词典。

**为什么不从别的 namespace 的图直接拉**：同一个人在不同域可能有不同名字，
但 `entity_names` 是抽取产物、更贴近实际用词。

### 修法 3：重建图（不重新切分）

词典修好后，**不需要重新切分语料**，只需要：
1. 用新词典重新抽取每张卡的摘要 → 得到带 `kind` 的 entities
2. 用这些 entities 重建图（`write_event_node` 的 persons 部分）

这比重新 ingest 便宜得多：本地 jieba 抽取，3964 张卡约 1–2 分钟。

**注意**：只重建「人」相关的部分。`RELATED`（共现）会跟着变，
但那本来就是派生数据，可整张重建（ADR D2）。

### 一个已知边界：`kk` 仍会被判 placeholder

`classify_identity_name("kk")` 当前返回 `placeholder`
（规则：`len(set(letters.lower())) <= 2` 视为无信息量）。
但 `kk` 在 v2 里是出现频次第 1 的名字（193 张卡）。

**处理**：`bootstrap_dictionary` 里加一条 —— **高频出现的短英文名
（≥2 字符、出现 ≥10 次）跳过 placeholder 判定**。频次本身就是「这是个真名字」
的证据，比字符多样性更可靠。

## Plan

- [x] T1 `bootstrap_dictionary()`：从 Weaviate 聚合 `entity_names` + 按分类分流
- [x] T2 `warm_up_dictionary()` 按分类标注 nr/nz + 图空时 bootstrap 兜底
- [x] T3 高频短英文名（≥10 次）豁免 placeholder 判定
- [x] T4 `harness/rebuild_persons.py`：重抽 entities → 重建 INVOLVES 边（幂等）
- [x] T5 v2 实测：有人物的卡 **17.6% → 38.6%**（698 → 1530）
- [x] T6 spec 053 的 blocked 条件已更新（图密度提上来了）

## Test

| 编号 | 验收 | 手段 |
|---|---|---|
| D1 | 灌入 persons 后，`乌角鲨在群里发了图片` 抽出 `乌角鲨(person)` | 单测 |
| D2 | 全标 nz 的历史行为不再出现（人不会被标成 topic） | 单测 |
| D3 | 图空时 `bootstrap_dictionary` 仍能从 Weaviate 拿到名字 | 单测 |
| D4 | 高频短英文名（kk）不被 placeholder 挡掉 | 单测 |
| D5 | **v2 有人物的卡从 17.6% 提到 ≥40%** | 真库实测 |
| D6 | 存量单测零回归 | pytest |

**D5 的 40% 依据**：`entity_names` 覆盖 46.3% 是抽取后的上限，
修好词典后抽取率只会更高，但「卡里真有人名」的占比不会超过它太多。
取 40% 是保守目标（留出分类误判的余量）。

## Notes

### 这个诊断省下了 1–2 小时的 LLM 成本

原计划的「3964 张卡过 LLM 抽人物」是**基于错误假设**：
以为抽取器在努力但抽不出人。实际上抽取器根本没被喂对词 ——
jieba 把「乌角鲨」切成两半，它什么都做不了。

**教训**（与 spec 055 同一个教训）：多个指标同时不理想时，
先怀疑上游数据接错，而不是「加更强的模型」。
本例中「加 LLM」会掩盖真正的 bug：词典是空的、词性标错了。

### 不做什么

| 不做 | 理由 |
|---|---|
| 用 LLM 抽人物 | 词典修好后本地 jieba 就够；LLM 是几十倍成本 |
| 重新切分全部语料 | 摘要是好的，只是实体没抽对；重建图即可 |
| 改 `classify_identity_name` 的整体判定 | 它是对的（spec 043 A6 已验证）；只在 bootstrap 里为高频名开例外 |

### 2026-11-30 · 实现完成，但**召回指标无增益**（如实记录）

**改动**

| 文件 | 内容 |
|---|---|
| `services/labeler.py` | `_split_persons_entities` / `bootstrap_dictionary` / 补 logger |
| `services/remember.py` | `warm_up_dictionary` 按分类标 nr/nz + 图空时 bootstrap |
| `harness/rebuild_persons.py` | 重抽 entities → 重建 INVOLVES（先删后建，幂等，66 秒跑完 3964 张） |
| `tests/test_057_dict_bootstrap.py` | 10 条 |

**图密度（这是本次的目标）**

| 指标 | 修复前 | 修复后 |
|---|---|---|
| Person 节点 | 198 | **623** |
| `Entity` 标签的群友名 | 1139 张卡 | 已升为 Person |
| **有人物的卡** | **698（17.6%）** | **1530（38.6%）** |
| 平均每卡人物数 | 0.2 | **0.49** |
| 词典灌入 | 0 | **406 个名字（379 人 / 27 其它）** |

用老库（`qq-10000000001`）引导比只用 v2 自己好：32.1% → 38.6%（名字 207 → 406）。

**但召回指标完全没变**

| 指标 | 改动前 | 改动后 |
|---|---|---|
| hit@1 | 0.683 | 0.683 |
| hit@5 | 0.933 | **0.933** |
| hit@10 | 0.967 | 0.967 |
| MRR | 0.778 | 0.778 |
| P50 | 238ms | 238ms |

**原因：瓶颈在 query 侧，不在图密度**

| 通道 | 有候选的 query 数 |
|---|---|
| vector | **60 / 60 = 100%** |
| bm25 | **60 / 60 = 100%** |
| raw_text | **60 / 60 = 100%** |
| graph | **6 / 60 = 10%**（修复前 4/60 = 6.7%） |

前三路已经 100% 覆盖这 60 个 query。图通道要命中，**query 里必须出现可识别的
实体名** —— 而这批 query 是从原文清洗出来的句子，只有 6 个含人名。

所以：**图从 17.6% 提到 38.6%，图通道只从 6.7% 提到 10.0%**，
而那 6 个 query 早已被前三路命中。增量被完全掩盖。

### 这个改动的价值在哪

1. **spec 053 第③层的 blocked 解除了一半**：图不再是「几乎没人」，
   弱边扩展现在至少作用在 38.6% 的卡上而不是 17.6%
2. **人名中心的查询会受益**：「关于小张的事」「小张最近怎么样」这类
   query 不在当前基准集里（基准集是句子级原话），但那是真实用法
3. **修掉了两个真 bug**：冷启动死锁、已知人名被标 nz（后者比不修更差）

### 教训（与 055 同源，但更微妙）

055 的教训是「多个指标同时差 → 先查上游数据接错」。
这次的教训是「**修好了上游，不等于下游指标会动**」——

图密度的提升是真的（Person 198 → 623），但如果下游查询场景不依赖它，
指标就不会动。**不能因为「指标没涨」就否认修好了，也不能因为「修好了」
就声称有价值。** 两者都要如实说。

### D5 目标 40% 的达成情况

**38.6%，差 1.4 个百分点未达 40%**。差的这部分推测是：
摘要本身不含可识别人名的卡（「群友在聊天」这类），词典再好也抽不出来。
不再追 —— 继续压榨边际收益很低，而且真正的瓶颈已经证明在 query 侧。

### 现在的基准（供后续对比）

namespace `qq-10000000001-v2`，60 样本 seed=7：

```
hit@1 0.683  hit@5 0.933  hit@10 0.967  MRR 0.778
P50 238ms  P95 580ms
图通道覆盖 10%（6/60）
有人物的卡 38.6%
```
