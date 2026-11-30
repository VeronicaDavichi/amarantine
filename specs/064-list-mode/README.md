---
status: complete
created: 2026-11-30
priority: high
tags:
- recall
- feature
- quality
created_at: 2026-11-30T06:08:13.768300700Z
updated_at: 2026-11-30T06:08:50.882111969Z
completed_at: 2026-11-30T06:08:50.882111969Z
transitions:
- status: planned
  at: 2026-11-30T06:08:42.737298766Z
- status: in-progress
  at: 2026-11-30T06:08:42.896035237Z
- status: complete
  at: 2026-11-30T06:08:50.882111969Z
---
# 列表模式：「最近有什么重要的事」不是相似度查询

## Overview

**spec 063 的直接后续**：实测「最近有什么重要的事」返回 35 条噪声
（「玖念嗷询问画图有什么插件」），根因是**用错了工具**。

这类 query 里没有任何可匹配的内容：

```
最近 / 什么 / 重要 / 事
```

这些词在语料里到处都是，BM25 和向量都「有理由」返回结果，
但返回的东西跟用户想问的毫无关系。

**用户的真实意图是「给我看看最近有什么」，优化目标是「时间 + 重要性」，
不是「与这句话多像」。**

## Design

### 判据：三条同时满足

1. 含**时间词**（最近 / 上个月 / 这两天 / 昨天 / 之前 / 上次 …）
2. 含**泛问词**（什么 / 聊 / 忙 / 那个 / 怎么样 …）
3. **不含可识别实体**

第 3 条是关键 —— 它把两种情况分开：

| query | 判据 | 模式 |
|---|---|---|
| 最近有什么重要的事 | 时间词 + 泛问词 + 无实体 | **列表** |
| 最近 AI 怎么样 | 有实体 `AI` | 精确 |
| 之前那个 bug 怎么修的 | 有实体 `bug` | 精确 |
| 上厕所不冲厕所 | 无时间词 | 精确 |

### 位置：在 embedding **之前**

```
【列表模式】 ← 这里分流（不需要 query 向量）
  ↓
embedding → 四路并发 → 屏蔽过滤 → RRF → 倒排精排 → 动态K
```

两个好处：
1. 省一次 embedding 调用（实测 48ms vs 1365ms）
2. **embedding 挂掉时列表模式仍能用** —— 「最近有什么」不该因向量服务故障而失明

### 排序：没有 relevance

```
score = freshness × (0.5 + 0.5 × importance) × pinned × unresolved
```

**这里没有 `relevance`** —— 列表模式下用户没说想找什么，相关性无意义。
这是它与相似度查询的根本区别。

## 实测

| query | 改造前 | 改造后 |
|---|---|---|
| 最近有什么重要的事 | 35 条噪声，1913ms | **20 条按时间倒序**，1749ms |
| 上个月都聊了什么 | 39 条噪声，248ms | **20 条**，**58ms** |
| 我之前提过什么问题 | 53 条噪声，340ms | **20 条**，**53ms** |
| 上次说的那个怎么样了 | 29 条噪声，246ms | **20 条** |
| 有什么值得记住的 | 7 条噪声 | **20 条** |

**噪声消失，延迟大幅下降**（列表模式不跑 embedding + 四路检索）。

### 但「重要」二字落不了地 ⚠️

实测最近 60 天的 500 张卡：**`importance` 全是 0.5**（零区分度）。

```
importance: {0.5: 500}
日期分布: {'2026-11-17': 292, '2026-11-16': 81, ...}
```

加上 `date_start` 只精确到天 → 同一天的卡 `freshness` 也相同 →
`score_row` 结果一模一样 → 归一化后全 **1.00**，排序退化成「按 event_id」。

**所以「最近有什么重要的事」现在实际是「最近有什么」**，
「重要」这一半没实现。

根因是**打标质量问题**（`merge_importance` 基础值 0.5，只有高情绪才加成），
不是列表模式的锅。要单独查。

## Plan

- [x] T1 `services/list_recall.py`：判据 + 排序 + 时间范围拉卡
- [x] T2 `recall()` 在 embedding 前分流 + trace 补齐标准字段
- [x] T3 配置 `LIST_MODE_ENABLED` / `DEFAULT_DAYS` / `LIMIT`（都有消费者）
- [x] T4 守卫测试：`recall()` 里不许有遮蔽模块级符号的 import（通用，用 AST）
- [x] T5 文档：user-manual「列表模式」一节

**T6 「importance 无区分度」不在本 spec 范围** —— 根因已记录在 Overview，需另起 spec 查打标质量。

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 模糊 query 不再返回字面噪声 | ✅ 5 条全部转列表模式 |
| D2 | 含实体的 query 不被误判 | ✅ 「最近 AI 怎么样」走精确 |
| D3 | 延迟下降 | ✅ 1365→48ms（省 embedding + 四路） |
| D4 | trace 结构一致（不缺键） | ✅ 补齐 4 个字段 |
| D5 | 禁用开关后回到老行为 | ✅ |
| D6 | 存量单测零回归 | 1877 passed |

## Notes

### 我第三次踩了同一个坑（函数内 import 遮蔽）

`recall()` 里写 `from memory.services.labeler import extract_entities`
→ `extract_entities` 变局部变量 → 第 367 行 `UnboundLocalError` → **召回全挂**。

这是 spec 062（`WeaviateStore`）之后的**第二次**，而且我上一轮刚在 spec 里
写过这个教训。

**这次加了通用守卫**（`test_064_no_shadowing.py`）：用 `ast` 解析
`recall()` 内部所有 `Import`/`ImportFrom`，只要导入的名字在模块级已存在
就报错。不再针对某一个名字，而是机械地覆盖全部。

### 另一个反复出现的模式：新返回路径漏 trace 字段

列表模式的 `trace` 第一版只写了 `list_mode` / `list_days` 等新字段，
漏了 `time_unresolved` / `time_confidence` / `date_range` / `errors` ——
`test_time_confidence` 三条 KeyError。

**trace 是结构化契约**：任何 return 点缺键，调用方（管理台、评测脚本、
trace 存储）就会在特定 query 上崩。与 `_finish` 里「4 个 return 点都必须
填 elapsed_ms」是同一个道理。

### 一个诚实的边界

列表模式解决的是「别给噪声」，**没有解决「重要的事」**。
把它说成「实现了相关性提问」是不诚实的 —— 它只是把这句问话
当作「给我看最近的」，而不是「猜我想找什么」。

真正的「猜意图」需要 LLM 参与，不在召回层。
