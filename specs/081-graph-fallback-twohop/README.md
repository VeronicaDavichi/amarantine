---
status: complete
created: 2026-12-04
priority: high
tags:
- recall
- graph
created_at: 2026-12-04T02:12:37.292471900Z
updated_at: 2026-12-04T02:12:41.495853901Z
completed_at: 2026-12-04T02:12:41.495853901Z
transitions:
- status: planned
  at: 2026-12-04T02:12:41.375710100Z
- status: in-progress
  at: 2026-12-04T02:12:41.437679644Z
- status: complete
  at: 2026-12-04T02:12:41.495853901Z
---
# 图查空回退内容通道 + 二跳不从中段扩散

## Overview

用户的观察与要求：

> 你说得对，这种时候只能回退到向量查询。并且也提示我图查询会也会有另外一个
> 问题，需要的实体并不能通过一跳连接在一起。这种时候，要把整个图链路打通，
> 那么这种时候的二跳可能非常多，那么二跳的逻辑应该不含锚点的一级查询结果
> 以外的数据进行二跳，举例 a e 是锚点，a-b-c-d-e，二跳只对 a b d e 做，
> c 就不用做二跳了

两件事：**A 图查空回退向量**、**B 二跳只对锚点+一级结果做**。

## Design

### A. 图查空 → 回退内容通道

`need_detail=False` 是生产默认（graph-only）。当 query 里的词**不是图实体**时，
图通道没有任何锚点，全部通道为空。实测：

```
query='关于记忆库的事'   graph-only → materials=0，channels={}
                         need_detail=True → materials=75
                                            channels=[vector,bm25,raw_text]
```

「记忆库」没被抽成图实体，但内容里有 75 张卡讲到它。

**实现是二次调用**（显式 `need_detail=True`），不是把内容通道硬塞进同一次：

- 内容通道的注册与融合都写在 `_graph_only` 分支里，硬改要在扇出处和融合处
  各加一套条件，容易漏路径
- 二次调用走同一份代码，不产生两套融合逻辑（避免行为漂移）
- 只在图全空时触发，罕见路径，多一次往返可接受

**防递归**：回退时传 `_is_fallback=True`，且 `need_detail=True` 使
`_graph_only=False`，双重保证不会再回退。

### B. 二跳只对「锚点 + 一级结果」做

现有 Cypher 是 `种子事件 -[r1]- 邻居 -[r2]- 目标事件`：

- 种子事件 = 一级查询结果（锚点级）
- 邻居 = 一级邻居（用户例子里的 b / d）
- 目标事件 = 二跳结果（**不再当种子**）

所以**结构上已满足**「不从中段扩」。但这是**巧合般成立** —— 没有任何机制
阻止将来有人把结果再喂回去。所以加 `exclude_ids` 参数：

- 多跳时把已扩过的结果传进来，就不会再从中段扩散
- 文档写清不变量，单测钉住

## Plan

- [x] T1 `recall` 加 `_try_content_fallback` 局部函数
- [x] T2 挂在**两个**空出口（`not channels` / `not ranked`）
- [x] T3 `trace["fallback"]` 标记来源与原因
- [x] T4 `expand_two_hops` 加 `exclude_ids`
- [x] T5 模块文档写清扩散规则
- [x] T6 单测 13 条

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 回退 helper 存在 | ✅ |
| D2 | **两个空出口都挂了回退**（≥3 处引用）| ✅ |
| D3 | 回退只在 graph-only 模式触发 | ✅ |
| D4 | 回退传 `need_detail=True` + `_is_fallback=True`（防递归）| ✅ |
| D5 | 回退结果带 `trace["fallback"]` | ✅ |
| D6 | 集成：图查空时回退后有材料 | ✅ 0 → 75 条 |
| D7 | `exclude_ids` 参数存在 | ✅ |
| D8 | 被 exclude 的 id 不进种子（剔空则直接返回，不连库）| ✅ |
| D9 | Cypher 结构固定（目标事件不重复当种子）| ✅ |
| D10 | recall 不链式调用两次两跳 | ✅ |
| D11 | 规则写在模块文档里 | ✅ |
| D12 | 全量回归 | ✅ 2318 passed |

## Notes

### 一个我自己踩的坑：回退挂错了出口

第一次只把回退挂在 `if not ranked:` 上，实测**完全不生效** ——
`recall` 有**两个**空结果出口：

```
1. if not channels:   图通道一个 key 都没产生        ← 「关于记忆库的事」走这个
2. if not ranked:     有候选但元数据全缺
```

「关于记忆库的事」走的是第 1 个（trace 里 `empty_reason=no_candidate,
channels={}`），所以我的回退根本没被执行。改成局部函数 `_try_content_fallback`
后两处都调，立刻生效。

### 实测效果

```
query='关于记忆库的事'
  before: materials=0,   channels=[],                          fallback={}
  after:  materials=75,  channels=[vector,bm25,raw_text],
          fallback={reason: no_channel, from: graph_only}
```

### 顺带根治一个循环

`harness/scrub_privacy.py --apply`（提交前必跑）会把真实群号改写成占位符。
我在新脚本里写了 `NS = "qq-..."` 字面量 → scrub 改写 → 守卫测试报警 →
我改回 → 又被改写，**无限循环**。

已把 harness 里所有字面量 NS 改成「只从 `MEMORY_NAMESPACE` / `Settings` 读」，
脚本里不再出现号码。

### 不做

| 不做 | 理由 |
|---|---|
| 把内容通道塞进同一次调用 | 两套融合逻辑会漂移 |
| 无条件回退 | 图有结果时不回退，省一次查询 |
| 现在就做三跳 | 用户要的是先把扩散范围约束住，不是加深度 |
'''

<｜｜DSML｜｜ parameter name="created" string="true">2026-12-04