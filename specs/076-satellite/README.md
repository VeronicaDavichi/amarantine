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
