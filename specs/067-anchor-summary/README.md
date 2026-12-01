---
status: complete
created: 2026-12-01
priority: high
tags:
- event-id
- summary
- design
created_at: 2026-12-01T01:33:48.120596600Z
updated_at: 2026-12-01T01:33:53.631241574Z
completed_at: 2026-12-01T01:33:53.631241574Z
transitions:
- status: planned
  at: 2026-12-01T01:33:53.232779582Z
- status: in-progress
  at: 2026-12-01T01:33:53.410419882Z
- status: complete
  at: 2026-12-01T01:33:53.631241574Z
---
# event_id 锚定原文：让 summary 变成可更新字段

## Overview

**用户要求**：「summary 也可以改，必须可以改」。

而 summary 原本**参与 `event_id` 哈希**（ADR D1）：

    canonical = namespace + date_start + date_end
              + types + entity_names + normalize(summary)
    event_id  = "evt_" + sha256(canonical)[0:16]

于是改摘要 → id 变 → **一条记忆裂成两条**。摘要事实上不可改。

## Design

### 换锚点：从「摘要」换成「首个原文 quote_id」

| 候选锚点 | 可不可变 | 结论 |
|---|---|---|
| `summary` | ❌ 就是要改它 | 不行 |
| `entity_names` | ❌ 后文可能补人 | 不行 |
| `types` | ❌ 词表会升级 | 不行 |
| 时间 | ❌ 相对时间要靠上下文算 | 不行 |
| **`raw_quote_ids[0]`** | ✅ **原文是事实层，只增不删** | **用这个** |

**实测零碰撞**（全库 v2 的 3964 张卡）：

    有 raw_quote_ids        3964  (100%)
    不同首个 quote           3964
    被多张卡共用             0

### 两种规则并存

    # 有 anchor（有原文）—— 新规则，摘要不进哈希
    canonical = namespace + "\x1fa\x1f" + anchor

    # 无 anchor（纯 memory_remember）—— 退回 ADR D1，行为完全不变
    canonical = namespace + date_start + ... + normalize(summary)

前缀 `a|` 把两个空间分开，避免「anchor 恰好长得像某个 summary」时撞 id。

### 为什么是「首个原文」而不是「所有原文」

多对一：一张卡可能挂 30 条原文，锚点只能是一个稳定的东西。
用首条即可 —— 原文只增不删，追加不会影响它。

## 改摘要 = 显式操作，不能靠「重报」

`_backfill_content_fields` 有意**不覆盖已有值**：

> 覆盖会让「用户说过的原话」被悄悄改写 —— 那是事实层，
> 不能由一次重复上报推翻。

这个保护是对的。所以加**独立入口** `update_summary()`：

| 方法 | 语义 | 用在 |
|---|---|---|
| `backfill_event` | 补**缺失**字段，不覆盖 | 重复上报（防意外） |
| **`update_summary`** | **显式**改内容 | **后文补充/发现更准描述** |

两者不能合并 —— **一个防意外，一个表意图**。

改摘要时同步 `summary_tokens`（BM25 索引），否则新措辞搜不到、旧措辞还能搜到。
**不碰向量** —— spec 052 之后向量由原文生成，与摘要无关。

## Plan

- [x] T1 实测首 quote 锚点的碰撞率（3964 张，零碰撞）
- [x] T2 `make_event_id` 加 `anchor` 参数（两种规则并存）
- [x] T3 `remember_event` 传 `raw_quote_ids[0]` 作 anchor
- [x] T4 `update_summary()` 显式改摘要 + 同步 `summary_tokens`
- [x] T5 真库验证（id 稳定 / 摘要可改 / 索引同步）
- [x] T6 单测 10 条（含老规则兼容）

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 同 anchor + 不同摘要 → 同一个 id | ✅ 单测 + 真库 |
| D2 | 不同 anchor → 不同 id | ✅ |
| D3 | 有 anchor 时日期/类型/实体不参与哈希 | ✅ |
| D4 | 无 anchor 时老规则完全不变 | ✅ |
| D5 | 空 anchor 等价于 None | ✅ |
| D6 | 跨域仍隔离（防两个 agent 撞） | ✅ |
| D7 | 真库：改摘要后内容真的变了 | ✅ |
| D8 | 改摘要后 BM25 能搜到新词 | ✅ `summary_tokens` 含「薪资」 |
| D9 | 存量单测零回归 | 1894 passed |

真库验证（namespace `verify067`）：

    第一次 id=evt_b3d2b543e0ae7fd6  created=True
    第二次 id=evt_b3d2b543e0ae7fd6  created=False   ← 同 id，没裂
    库里卡数 1                                      ← 没重复
    update_summary → True
    摘要 "张三说他要换工作" → "…原因是薪资不满且想去杭州"   ← 改了
    summary_tokens 含「薪资」                        ← 索引同步

## Notes

### 这个改动解开了三个后续能力的锁

| 能力 | 之前为什么做不了 |
|---|---|
| 后文补摘要（更准的描述） | 改了 id 就变，裂成两条 |
| LLM 重新总结（`commit` 通道） | 每次总结措辞不同 → 每次新卡 |
| 摘要纠错（发现抽取错） | 同上 |

**锚定原文是这三件事的共同地基。**

### 一个仍然存在的取舍

锚点用「首个原文」意味着：**同一批原文只能产生一张卡**。

如果一段对话里其实有 3 件事（需要 3 张卡），但都从同一条原文开始 ——
那它们的 anchor 会相同，撞 id。

**现在不会发生**，因为 `source_indices` 保证了每张卡的首条原文不同
（spec 055 修的）。但如果将来允许多卡共享同一条原文，就要在 anchor 里
加区分度（比如「首条 quote + 卡内第几条」）。

已记在这里，等真遇到再改。

### 与 ADR D1 的关系

ADR D1 的出发点是「同样内容永远同样 id，靠纯函数保证幂等」。
本 spec **没有推翻这个目标**，只是换了「什么算同样内容」：

- 旧：同样的摘要+类型+实体+时间 = 同一件事
- 新：**同一条原文** = 同一件事

后者更符合事实层语义 —— 一件事情是由「哪些话」定义的，不是由「怎么概括」定义的。
概括会变（人也会改口），原文不会。

**对老卡（无 anchor）完全兼容**，不需要迁移。
