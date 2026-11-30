---
status: in-progress
created: 2026-11-30
priority: high
tags:
- audit
- labeling
- importance
created_at: 2026-11-30T07:05:30.684650600Z
updated_at: 2026-11-30T07:05:36.172342882Z
transitions:
- status: planned
  at: 2026-11-30T07:05:35.967296985Z
- status: in-progress
  at: 2026-11-30T07:05:36.172342882Z
---
# importance 是死值 0.5：打分功能从未接通

## Overview

**用户要求查「importance 全是 0.5」。结论：不是打标不准，是根本没打。**

### 证据链（全库，namespace `qq-10000000001-v2`）

```
Aggregate: importance { count: 3964, minimum: 0.5, maximum: 0.5, mean: 0.5 }
```

**零方差。** 抽样 500 张：

| 字段 | 分布 |
|---|---|
| `importance` | `{0.5: 500}` |
| `emotion_intensity` | `{0.0: 500}` |
| `importance_reason` | 全 `None`（0/500） |
| `user_directive` | 全 `None` |

### 代码链上的三个断点

| 环节 | 现状 |
|---|---|
| `services/labeler.py` 的 `LabelResult` | **没有 `emotion` / `importance` 字段** —— 打标器不产出 |
| `IngestRequest` / `IngestTurn` | **没有 `important` / `emotion_intensity`** —— 批量导入不支持 |
| `run_ingest` → `remember_event(...)` | **不传这两个参数** |

而 `remember_event` 里：

```python
BASE_IMPORTANCE = 0.5
importance = merge_importance(
    base=BASE_IMPORTANCE,           # ← 常量
    floor=decision.importance_floor,  # ← 只有 explicit_important 才有
    boost=decision.importance_boost,  # ← EMOTION_BOOST × emotion_intensity
)
```

`floor` 来自「用户说这很重要」，`boost` 来自 `emotion_intensity`。
**两个来源在 ingest 路径上都是空的** → 结果只能是 `0.5 + 0 = 0.5`。

### 所以 v2 的 3964 张卡全是 0.5 是必然的

v2 是用 `/admin/ingest` 批量重灌的，而 ingest 不支持这两个字段。
这不是数据问题，是**通路问题**。

## 影响面

| 依赖 importance 的地方 | 后果 |
|---|---|
| `forget` 的 `PROTECT_IMPORTANCE_REVIEW=0.7` | 永远不触发（0.5 < 0.7）—— 保护形同虚设 |
| `scoring.py` 的 `W_IMP_BASE=0.8` 加权 | 所有卡同样加成，等于没加 |
| spec 064 列表模式的「重要的事」 | 「重要」二字落不了地（已记录） |
| `importance_reason` 字段 | 全空，无法解释 |
| `priority` 类查询 | 无法按重要性排 |

**唯一还有效的重要性信号是 `attention`（spec 053）和 `pinned`。**

## Design

> 三个方向**本 spec 不实现**，只做诊断与备选记录。需用户拍板。

### 方向 A：补齐 ingest 通路（最小改动）

给 `IngestRequest` / `IngestTurn` 加 `important` / `emotion_intensity`，
`run_ingest` 传给 `remember_event`。

**但解决不了根本问题**：灌历史时没人知道哪条重要。
只能等调用方（LLM）逐条判断 —— 3964 张卡逐条判断是几十万 token。

### 方向 B：让打标器输出 emotion

打标时 LLM 已经读了一遍摘要，顺手让它判情绪强度（多输出一个字段，几乎零成本）。

**但 ADR 明确怀疑 LLM 打分**（第 413 行）：

> importance 是写入时 LLM 的自我打分，**缺乏全局参照、两次打分不一致、
> 且会被「说得多」污染**。用一个不自洽的信号做一票否决，
> 等于把误删风险藏起来。

ADR 对此的处置是「降级使用」（只进 NEED_REVIEW，不一票否决），
而不是「不做」。所以做 emotion 打标与 ADR 不冲突 —— 只是不能拿它一票否决。

### 方向 C：用行为信号代替自我打分

项目里已有更可靠的信号：

| 信号 | 含义 | 现状 |
|---|---|---|
| `recall_count` | 被召回次数 | ✅ 有（SQLite） |
| `confirmed_by_use` | 被有效引用次数 | ✅ 有（A10 第 5 类硬信号） |
| `pinned` | 用户钉住 | ✅ 有 |
| `attention` | 情感卷入 | ✅ 有（spec 053） |

**这些是「结果」不是「猜测」** —— 但它们对新卡无效（还没被召回过）。

**可行的组合**：`importance` 存「写入时的先验」（来自 explicit + emotion），
查询时再叠加行为信号的动态加成。两者分开，不混成一个数。

## Plan

- [x] T1 查全库 importance 分布（零方差，确证）
- [x] T2 定位三个断点（labeler / IngestRequest / run_ingest）
- [x] T3 确认 ADR 对 LLM 打分的立场（怀疑，但不禁止）
- [ ] T4 方向选择（A / B / C / 组合）—— **需用户拍板**

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 全库 importance 真的零方差 | ✅ min=max=mean=0.5 |
| D2 | 三个断点都有代码证据 | ✅ grep 确认 |
| D3 | 影响面盘点完整 | ✅ 5 处依赖 |

## Notes

### 这是一个「实现了但没接通」的典型

`merge_importance` 本身是对的（base + floor + boost 封顶 1.0），
`EMOTION_BOOST` / `EXPLICIT_IMPORTANT_FLOOR` 也都是合理设计。
但**两个输入源在 ingest 路径上都是空的**，于是公式退化成 `0.5 + 0 + 0 = 0.5`。

与 spec 057（每卡挂整批原文）、spec 062（entity_suppress 无写入入口）
是同一类问题：**组件都在，接线没接**。

**排查方法**（三次都靠它）：
1. 看到「某字段全是同一个值」→ 先怀疑「这个值从哪来」
2. 顺着赋值链往回走，找**第一个断点**（不是第一个错的）
3. 别急着改公式 —— 公式可能是对的，是输入没接上

### 为什么我没有直接实现

ADR 对 LLM 自我打分有明确保留意见。直接上「让 LLM 给 importance」
会绕过那个判断，而那判断是有实测依据的（两次打分不一致、
被「说得多」污染）。

所以这里必须让用户拍板，不能替他决定。

### 对「最近有什么重要的事」的现实影响

在 importance 接通之前，那个 query 只能做到「最近有什么」。
要让它真正答「重要」，得先有一个可靠的重要性信号 ——
而**最可靠的现有信号是 `attention`**（人明确表达的）和 `pinned`。

可以考虑：列表模式的排序里，把 `attention` 也纳入加权
（涉及高 attention 实体的卡排前面）。那不需要修 importance，
是另一条路。
