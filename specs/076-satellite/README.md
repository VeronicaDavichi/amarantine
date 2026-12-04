---
status: complete
created: 2026-12-01
priority: high
tags:
- graph
- attention
created_at: 2026-12-01T13:34:24.271558600Z
updated_at: 2026-12-01T13:34:29.627788154Z
completed_at: 2026-12-01T13:34:29.627788154Z
transitions:
- status: planned
  at: 2026-12-01T13:34:29.286488867Z
- status: in-progress
  at: 2026-12-01T13:34:29.460417299Z
- status: complete
  at: 2026-12-01T13:34:29.627788154Z
---
# 高 attention 主体的延伸节点

## Overview

用户指出的细节：

> a 的 attention 很高，a 在某次对话中发生这种交流
> b：「a你发什么疯，你妈死了」
> a 说：「我妈早死了你这骂不到我」
> 这个理论上提取出来的应该是 ab 产生了骂战，a 和 b 都是主格接入骂战，
> 但是因为 a 的 attention 高，所以还可以记一个 a 延伸出去的人物节点，
> a 的母亲，状态：已死亡

## Design

### 延伸节点与普通实体的关键区别

| | 普通实体（Person / Entity） | 延伸节点（Satellite） |
|---|---|---|
| 参与事件 | 是，挂 `INVOLVES` / `MENTIONS` | **不参与** |
| 连到谁 | 多个事件 | **只连一个主体**（a） |
| 用途 | 检索入口 | **主体的长期属性补充** |
| 边界 | 出现在这段对话里 | 从对话**推断**的长期事实 |

「a 的母亲」在这场骂战里**没出场**，她只是被提到，而且「已死亡」
是关于 a 的**长期背景** —— 所以她是 a 的延伸，不是事件参与者。

### 落库形状

```cypher
(Person {name:'a'})-[:EXTENDS {relation:'母亲'}]->(
  :Satellite {namespace, key, name:'母亲', state:'已死亡', relation:'母亲'}
)
```

**为什么用独立标签 `Satellite` 而不是复用 `Entity`**：
复用会让它进入 `MENTIONS` / `RELATED` 的语义，被两跳扩展当成
「共同实体」拖进无关事件。独立标签天然被所有按节点类型的查询排除。

实测验证：`Satellite` 连到事件的 `INVOLVES/MENTIONS` = 0、`RELATED` = 0。

### 只对高 attention 做（用户说「适量」）

```
pick_subjects() → AttentionStore.max_attention + 逐个 get
                 只保留 attention >= SATELLITE_MIN_ATTENTION（默认 0.7）
```

理由：高 attention 才是用户真正在意的，多花一次 LLM 调用值得；
全部名字都做会让成本线性增长，且低关注度的延伸是噪声。

默认每条事件只做 **1 个主体**（`SATELLITE_MAX_SUBJECTS`）。

### LLM 提示词只问「长期事实」

```
任务：找出原文里透露的、关于主角或其身边物件/亲属的**长期事实**。
- 只提取长期成立的事实（亲属关系、生死、职业、拥有的东西、住址等）
- 不要提取「这件事本身」（谁骂了谁、谁说了什么）—— 那是事件，不是背景
```

这个区分很重要：不写清楚，模型会把「a 和 b 对骂」也当成 a 的背景事实。

### 源文本用原文而不是摘要

LLM 需要看到「你妈死了」「我妈早死了」这种措辞才能判断亲属生死。
摘要「ab 产生骂战」里没有这个信息。所以 `_satellite_source_text()`
优先取 `raw_quotes`，没有才退回摘要。

## Plan

- [x] T1 `core/satellite.py`：`SatelliteFact` / `parse_facts` / 提示词 / `pick_subjects`
- [x] T2 `services/satellite_graph.py`：`MERGE_SATELLITE_CYPHER` + `satellite_key`
- [x] T3 `remember_event` 接入（`SATELLITE_ENABLED` 开关）
- [x] T4 配置 5 项
- [x] T5 单测 18 条
- [x] T6 真库验证（用户场景）

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 解析用户例子（母亲/已死亡） | ✅ |
| D2 | `state` 各种空写法归一成 None | ✅ |
| D3 | 提示词要求「长期」且「不要提取事件本身」 | ✅ |
| D4 | key 含主体（a 的母亲 ≠ b 的母亲） | ✅ |
| D5 | 用 `:Satellite` 不用 `:Entity` | ✅ |
| D6 | 边是 `EXTENDS`，带 `relation`/`state` | ✅ |
| D7 | 只挑 attention 达标的主体 | ✅ a(0.9) 选中，b/c 不选 |
| D8 | **延伸节点不参与事件** | ✅ INVOLVES/MENTIONS=0, RELATED=0 |
| D9 | 重复写不膨胀 | ✅ EXTENDS 仍 1 条 |
| D10 | 状态更新覆盖 | ✅ 已死亡 → 已确认死亡 |
| D11 | 失败不阻断写卡 | ✅ 全函数吞异常 |
| D12 | 存量单测零回归 | 2247 passed |

## Notes

### 真库验证（用户场景）

```
(a)-[EXTENDS {母亲}]->(['Satellite'] name='母亲' state='已死亡')
Satellite 连到事件：INVOLVES/MENTIONS=0  RELATED=0
重写后 EXTENDS 边 1 条（幂等）
state='已确认死亡'  边数=1（SET 覆盖生效）
```

### 一个自己修的测试 bug

用 f-string 拼 JSON 时 `}}` 会吃掉外层闭合花括号：

```python
raw = ('{"facts": [{"subject": "a", ... '
       f'"name": "母亲", "state": "{x}"}}]')   # 少了一个 } ！
```

拼出来的 JSON 缺闭合括号，`json.loads` 静默失败（返回 `[]`），
测试报「assert []」看不出原因。

改用 `json.dumps({...})` 构造。教训：**测试里拼 JSON 一律用 json.dumps**。

### 不做什么

| 不做 | 理由 |
|---|---|
| 低 attention 也建延伸 | 成本线性增长，且是噪声（用户说「适量」） |
| 复用 `Entity` 标签 | 会被两跳/RELATED 当成共同实体 |
| 用摘要当 LLM 输入 | 摘要不含措辞细节（「你妈死了」） |
| 建一套新的 LLM 客户端 | 复用 `llm_labeler.chat()`，避免配置/超时/重试分叉 |

## 修正：不限制数量，按 f(attention) 指数阈值丢边

### 用户的纠正

> 不对，延伸的时候判定有多大可靠性这里建立一条边，不限制数量，
> 当边可靠性低于 f(attention) 后，该边自动丢弃，
> f(attention) 应该是一个关于 attention 的指数下降型函数

### 我第一版错在哪

| | 第一版（错） | 修正后（对） |
|---|---|---|
| 数量 | `MAX_PER_EVENT=3` 固定截断 | **不限制**（只留安全阀 50） |
| attention 的作用 | 0.7 **硬门**（开关） | 决定**阈值 f(attention)** |
| 筛选依据 | 按条数砍 | **每条边的可靠性 ≥ f(attention)** |
| 梯度 | 无（0.7 与 1.0 产出一样多） | **连续**（指数曲线） |

所以第一版**根本没有「attention 越高弱边越多」的倾向** ——
0.7 和 1.0 得到的边数完全相同。用户的纠正正好命中这点。

### f(attention) 的形式

```
f(t) = A · exp(-k·t),   k = ln(A / B)
```

默认 A = `SATELLITE_RELIABILITY_AT_ZERO` = 0.9，
B = `SATELLITE_RELIABILITY_AT_ONE` = 0.1 → k ≈ 2.197：

| attention | f(attention) |
|---|---|
| 0.0 | 0.900 |
| 0.3 | 0.466 |
| 0.5 | 0.300 |
| 0.7 | 0.193 |
| 1.0 | 0.100 |

**attention 越高 → 阈值越低 → 能活下来的弱边越多。**

### 可靠性从哪来

LLM 每条事实都要给 `reliability`（0~1）：

```
原文明说了       → 0.9+
能从措辞明确推出 → 0.7~0.9
暗示/靠常识补全  → 0.3~0.6
纯猜            → 0.1~0.3
```

缺失时按 0.5（中等把握）处理 —— 不因为模型漏字段就丢整条，
也不假装它很确定。

**可靠性落在边上**（`r.reliability`），不是节点上 —— 它是「这条关系
有多少把握」的属性，落库后可以审计。

### 实测倾向（同一批候选边，扫 attention）

```
attention   f        留下  丢  留下的
0.0        0.9000     1    6  母亲
0.2        0.5800     3    4  母亲 父亲 工作
0.5        0.3000     5    2  母亲 父亲 工作 宠物 住处
0.7        0.1933     6    1  + 爱好
1.0        0.1000     7    0  全部
```

**留下条数随 attention 单调不减：1 → 7。**

### 门槛也下调了

`SATELLITE_MIN_ATTENTION` 从 0.7 降到 0.3（= `TIER_LOW`）。
它现在只是「要不要去看这个人」的门槛，**不再是边能不能留的判据** ——
边能否留下由曲线决定。门槛留 0.7 的话，0.3~0.7 区间的人永远得不到
延伸节点，曲线就白设计了。

### 一个重复犯的错（第二次）

写 `test_075` 时硬编码了 `namespace="qq-10000000001-v2"` ——
**脱敏用的假名**。查询打到不存在的域 → 0 候选 → 断言拿到 `None`
→ 看起来像代码坏了，排查了一轮。

spec 073 里我刚记过同一件事（「脚本里的示例值不能当默认值」），
这次又犯。现在测试里改成 `_ns()` 从配置取，并在 docstring 里留了警示。

## 决策（2026-12-04）：Satellite 是**实体**，未来会升格

用户：

> satellite 是实体，一个可靠的自然更正的网络里，satellite 会在未来某天升格的

### 这条决策解决了什么

在此之前有个悬空问题：`EXTENDS` 边有 9 条数据，但 `recall.py` /
`provenance.py` / `graph_search.py` / `whoami.py` **一处都没有读它** ——
写进去了但用不上，所有代价（LLM 抽取、图写入、去重报告）付了、收益是 0。

当时的岔路是：

| 方向 | 做法 |
|---|---|
| 当属性 | 加一条独立的「属性通道」，只服务 `EXTENDS` |
| **当实体（已选）** | 长期并入实体网，与事件参与一起聚合 |

用户选了后者，并给了时间尺度：**不是现在升格，而是在网络足够可靠之后**。

### 所以现在不做什么

- **不加独立的属性通道** —— 那是为「属性」这个定位做的投资，
  而定位已经定为实体，做出来是要拆的
- **不删 `EXTENDS` 与 `Satellite`** —— 它们是升格的原材料，
  删了等于把已经攒下的 9 条事实扔掉
- **不动 `PREDICATES` 八分类** —— 升格时再重新设计谓词归属

### 升格时需要什么（记录，不实现）

1. `Satellite` 节点要有与 `Entity` 相容的标识（现在只有 `name` + `state`）
2. `EXTENDS` 边要能转成实体间关系（或保留为「属性边」混合形态）
3. 去重要能跨类型做 —— 已经是 `Entity` 的名字不能再当 `Satellite` 建一遍
4. 升格后 `satellite_key()` 的语义会变，需要一次迁移

### 现状快照

```
活动域 qq-10000000001-v2：
  EXTENDS 边 9 条（OWNS 3 / OWNER 2 / MEMBER_OF 2 / IDENTITY 1 / FAMILY 1）
  查询侧引用 0 处
```
