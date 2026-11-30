---
status: complete
created: 2026-11-30
priority: high
tags:
- recall
- feature
- entity
created_at: 2026-11-30T05:08:40.778587200Z
updated_at: 2026-11-30T05:09:02.310306398Z
completed_at: 2026-11-30T05:09:02.310306398Z
transitions:
- status: planned
  at: 2026-11-30T05:08:52.976906564Z
- status: in-progress
  at: 2026-11-30T05:08:53.140875543Z
- status: complete
  at: 2026-11-30T05:09:02.310306398Z
---
# 按人屏蔽：检索时过滤，不删历史

## Overview

**用户要求实现**（spec 061 检查后发现这个能力完全不存在）。

盘点过现状：

| 手段 | 能不能让人消失 |
|---|---|
| `attention=0` | ❌ 只是默认档，照样被召回 |
| 不在 query 里提他 | ❌ 召回照样命中 |
| `entity_suppress` | ❌ 只影响图上节点，且无写入入口 |
| `forget` | ⚠️ 要逐条 `event_id` 删，不是「按人」 |

## 语义：过滤，不是删除

用户要的是「别再拿他的事来烦我」，不是「把他说过的话抹掉」。

| | `forget` | **屏蔽** |
|---|---|---|
| 事实层 | 软删，不再可用 | **完整保留** |
| 检索 | 不再出现 | 过滤掉 |
| 可逆 | 可以 revive | **解除后立刻回来** |
| 粒度 | 单条 `event_id` | 整个实体 |

历史是事实，不该删。不想看到 ≠ 不存在。

## Design

### 存储：新表 `entity_block`，不复用 `entity_suppress`

`entity_suppress` 的语义是「这不是一个独立实体」（分词碎片，spec 044），
与「用户不想看到这个人」是两件事。混用会让 `auto_entity_repair` 的
判定链被污染 —— 它会把被屏蔽的名字当成「碎片」去尝试合并。

### 过滤位置：融合**之前**

```
四路召回 → **屏蔽过滤** → RRF 融合 → 倒排精排 → 动态 K
```

**为什么在融合之前**：RRF 按名次打分。先融合再过滤会让被屏蔽的卡
占掉位次，过滤后其他卡的分数不会补回来 —— 等于屏蔽一个人会连带
削弱其他结果。融合前排除，剩下的卡重新参与排名，位次连续。

### 怎么高效找到「涉及被屏蔽实体的卡」

Weaviate 的 `entity_names` 是 `text[]`，支持 `ContainsAny`，
一次查询拿到全部涉及的卡 id（实测含「海嗣」的有 125 张）。

**零成本**：没配屏蔽时只读一次 SQLite（通常空表），不发 Weaviate 查询。

### 三个入口

| 入口 | 形态 |
|---|---|
| 管理接口 | `GET/PUT/DELETE /admin/entities/block?name=X` |
| MCP 工具 | `memory_block(action=block/unblock/list, name=, reason=)` |
| （未来） | 与 attention 一样，可在写入时顺带传 |

MCP 工具的护栏与 `memory_attention` 同级但更严：屏蔽比调 attention 更狠
（调错了用户真的看不到内容），description 只允许「用户明确说不想再看到」。

## 实测（真实数据，namespace `qq-10000000001-v2`，目标「海嗣」）

| 阶段 | 「海嗣最近怎么样」材料数 | 含「海嗣」 | 事实层卡数 |
|---|---|---|---|
| 屏蔽前 | 79 | **70 条** | 125 |
| **屏蔽后** | 28 | **0 条** | **125（不变）** |
| 解除后 | 79 | **70 条** | 125 |

三件事同时成立：**屏蔽生效、历史没删、解除即恢复**。

## Plan

- [x] T1 `services/entity_block.py`：表 + add/remove/list/names
- [x] T2 `weaviate_store.event_ids_with_entities()`：`ContainsAny` 查卡
- [x] T3 `recall()` 融合前过滤 + trace 可解释字段
- [x] T4 管理接口三件 + MCP 工具 `memory_block`
- [x] T5 端到端验证（真实数据，三条断言全绿）
- [x] T6 文档：user-manual「屏蔽某人」一节 + 修正旧指引

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 屏蔽后召回里不再出现涉及该实体的卡 | ✅ 70 → **0** |
| D2 | 事实层卡数不变（没删历史） | ✅ 125 → **125** |
| D3 | 解除后立刻恢复 | ✅ 0 → **70** |
| D4 | 读屏蔽表失败不拖垮召回 | ✅ 返回空集（单测） |
| D5 | 与 `entity_suppress` 是两张表 | ✅ 单测断言 |
| D6 | 存量单测零回归 | 1872 passed |

## Notes

### 我引入了一个会让所有召回挂掉的 bug，端到端验证抓住了

在 `recall()` 里加屏蔽过滤时，我写了：

```python
from memory.services.weaviate_store import WeaviateStore   # 函数内 import
```

**函数内的 import 会把 `WeaviateStore` 变成局部变量**，遮蔽模块级同名符号
→ 第 212 行 `WeaviateStore(settings)` 报 `UnboundLocalError`
→ **所有召回全挂**（不只是有屏蔽时）。

单测全绿（因为测试都 monkeypatch 掉 store，不走那条路径），
是端到端验证抓到的。已加 `test_062_block_recall_guard.py` 四条守卫测试
（用 `inspect.getsource` 检查 `recall()` 里不许出现那个 import）。

**教训**：monkeypatch 掉的路径 = 测试盲区。凡是在 `recall()` 这种
「主流程」里加代码，必须有至少一条**走真实 store** 的验证。

### 另一个静默失效：`_graphql` 返回的已经是 data

`event_ids_with_entities` 第一版写：

```python
body = self._graphql(query)
rows = ((body.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
```

但 `_graphql()` 的 return 是 `body.get("data") or {}` —— **已经剥掉外层**。
于是永远拿到 None，**返回 0 条且不报错**。

这个静默失效特别坑：端到端验证第一版显示「含海嗣 0 条」，
看起来像「屏蔽生效了」，其实是「查询根本没返回数据」。
幸好我同时打印了「事实层 0 张卡涉及海嗣」——**与已知的 125 张矛盾**，
才发现不对。

**教训**：验证脚本里必须有**独立于被测逻辑的已知量**做对照
（这里就是「海嗣应该有 125 张卡」）。否则静默失效会被误读成成功。

### 不做什么

| 不做 | 理由 |
|---|---|
| 屏蔽时删除历史 | 历史是事实；用户可能日后想解除 |
| 复用 `entity_suppress` | 语义不同，会污染分词碎片修复 |
| 在融合之后过滤 | 会让被屏蔽的卡占位次，连带削弱其他结果 |
| 不区分「屏蔽」与「不关心」 | `attention=0` 是「不特别在意」，屏蔽是「不想看到」，两回事 |
