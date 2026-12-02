---
status: complete
created: 2026-12-02
priority: high
tags:
- graph
- attention
created_at: 2026-12-02T04:24:31.249659Z
updated_at: 2026-12-02T04:24:36.947670621Z
completed_at: 2026-12-02T04:24:36.947670621Z
transitions:
- status: planned
  at: 2026-12-02T04:24:36.543730084Z
- status: in-progress
  at: 2026-12-02T04:24:36.745128756Z
- status: complete
  at: 2026-12-02T04:24:36.947670621Z
---
# 延伸关系名归一（有限谓词集）

## Overview

spec 077 补建延伸节点时抽出 9 条边，`relation` 是**自由文本**：

```
主人 / 群身份 / 群内身份 / 拥有/相关的画作 / 归属（家庭或主人）
家人/监护人 / 拥有物/相关物件 / 身份
```

`主人`、`归属（家庭或主人）`、`家人/监护人` 说的是同一件事，
但字符串不同 → **无法聚合查询**。「谁没有主人」这种问题写不出来。

## Design

### 谓词集（从实测数据归纳，不是凭想象）

| 谓词 | 含义 | 实测对应 |
|---|---|---|
| `OWNER` | 归属于谁（被拥有） | 主人 / 归属（家庭或主人） |
| `FAMILY` | 亲属关系 | 家人/监护人 |
| `MEMBER_OF` | 属于哪个群/组织 | 群身份 / 群内身份 |
| `OWNS` | 拥有什么 | 拥有的物件 / 拥有物 / 画作 |
| `IDENTITY` | 本质身份 | 身份（AI / 野生） |
| `ROLE` | 群内角色 | 群主 / 管理 / 普通成员 |
| `LOCATION` | 所在位置 | 住哪 |
| `ATTRIBUTE` | 其它稳定属性 | **兜底，不可省** |

**兜底必须有**：宁可归到 `ATTRIBUTE`，也不能丢事实或硬塞错谓词。

### 两条来源，确定性优先

1. **LLM 直接给 `predicate`**（提示词列出 8 个枚举值）
2. LLM 没给或给了集合外的值 → **按 `relation` 关键词归一**
   （`_PREDICATE_RULES`，保序）

第 2 条是保证：查询侧只认 `PREDICATES`，不能让幻觉值漏进图。

### 匹配顺序有意义

「家人/监护人」同时含「家人」和「监护」：

```
FAMILY 规则在前 → 归 FAMILY（亲属义，实测短语就是这个意思）
```

若 OWNER 在前，「监护人」会被吞成归属。**顺序是语义决策，不是实现细节。**

### 原文保留

`relation` 存原文（可审计、可回溯），`predicate` 存归一值。
查询用 `predicate`，解释用 `relation`。

### 为什么用关键词而不是纯靠 LLM

谓词必须**确定**：同一句话两次抽取要落到同一个谓词。
纯靠 LLM 会漂移（今天 OWNER 明天 ATTRIBUTE），聚合又不可用了。

## Plan

- [x] T1 `PREDICATES` 8 个谓词 + `FALLBACK_PREDICATE`
- [x] T2 `_PREDICATE_RULES` 保序关键词映射 + `normalize_predicate`
- [x] T3 `SatelliteFact.predicate` 字段
- [x] T4 提示词列枚举，解析时校验（集合外按 relation 归一）
- [x] T5 图上写 `r.predicate`，保留 `r.relation`
- [x] T6 给已有 9 条边补 predicate
- [x] T7 单测 17 条

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 谓词集有限（5~12 个） | ✅ 8 个 |
| D2 | 实测 9 种关系名都有归属 | ✅ 无一个落兜底 |
| D3 | OWNER 三种说法归一 | ✅ 主人/归属/领养 |
| D4 | **FAMILY 优先于 OWNER** | ✅ 家人/监护人 → FAMILY |
| D5 | OWNS / MEMBER_OF 同义词 | ✅ |
| D6 | ROLE 优先于 MEMBER_OF | ✅ 群主 → ROLE |
| D7 | 未知关系落兜底 | ✅ 天马行空 → ATTRIBUTE |
| D8 | 任意输入都在集合内 | ✅ |
| D9 | LLM 幻觉谓词被拒 | ✅ 按 relation 归一 |
| D10 | 小写谓词接受 | ✅ `family` → FAMILY |
| D11 | 边上存 predicate，relation 保留 | ✅ |
| D12 | 存量单测零回归 | 2286 passed |

## Notes

### 真库验证（9 条旧边补谓词）

```
补写 9 条
  '主人'           -> OWNER
  '归属（家庭或主人）'  -> OWNER
  '家人/监护人'      -> FAMILY
  '群身份'          -> MEMBER_OF
  '群内身份'         -> MEMBER_OF
  '拥有的物件'        -> OWNS
  '拥有物/相关物件'     -> OWNS
  '拥有/相关的画作'     -> OWNS
  '身份'           -> IDENTITY

按谓词聚合：
  OWNS       3  ['扇子','这张画','盆']
  OWNER      2  ['家庭／主人','主人']
  MEMBER_OF  2  ['群','群成员']
  IDENTITY   1  ['AI']
  FAMILY     1  ['家人/监护人']
集合外谓词：无 ✓
```

### 归一之后才可能做的事

```
MATCH (p)-[r:EXTENDS {predicate:'OWNER'}]->(sat)
RETURN p.name, sat.name, sat.state
→ 🐟 的 家庭／主人：state=无，野生无主
→ 🐟 的 主人：state=没有主人，自己跑出来的
```

一条可执行查询回答了「谁没有主人」。归一前做不到。

### 一个测试期望被我改掉

我最初在测试里断言「监护人」→ OWNER（养宠语境的直觉），
但规则把它归 FAMILY，且实测短语是「家人/监护人」。

**改测试而不是强改规则**：数据里只有亲属义的用法；
将来真出现单用且语义是归属的样本，再加更具体的规则 ——
不要现在凭想象拆同义词。

### 仍未做（原计划第 2 项）

**同义事实去重**：`主人` / `归属（家庭或主人）` 归一到 OWNER 后，
两条边指向不同 Satellite 节点（`主人` / `家庭／主人`），语义重复仍在。

归一让重复**可见**了（同 predicate 多条），但去重是下一步。
