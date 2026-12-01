---
status: complete
created: 2026-12-01
priority: high
tags:
- recall
- api
created_at: 2026-12-01T13:20:59.725432600Z
updated_at: 2026-12-01T13:21:04.987064695Z
completed_at: 2026-12-01T13:21:04.987064695Z
transitions:
- status: planned
  at: 2026-12-01T13:21:04.587711155Z
- status: in-progress
  at: 2026-12-01T13:21:04.785815428Z
- status: complete
  at: 2026-12-01T13:21:04.987064695Z
---
# recall 默认只查图，`need_detail` 作为入参 bool

## Overview

用户指示：

> recall 的时候默认状态就是只查图，只有意图判定
> （这个意图判定我希望成为 recall 的入参 bool）是细节再拉向量

**意图判定从「猜关键词」改成「调用方传参」** —— 这是架构性改变：
谁更清楚「这次要不要细节」？是调用方（agent），不是 rewrite 规则。

## Design

### 两种模式

| `need_detail` | 跑哪些通道 | 附原文 |
|---|---|---|
| **`False`（生产默认）** | graph / provenance / hierarchy + 交集 / 并集 / 两跳 | 否 |
| `True` | 上面全部 + vector / bm25 / raw_text（+ rerank + min_score 阈值） | 是 |

图的广度与关系足够应对日常聊天（用户判断）；向量只在要细节时拉。

### 三层优先级

```
recall(need_detail=...)        显式传入 → 用它
  ↓ 未传（None）
_NEED_DETAIL_DEFAULT           进程级开关（测试用）
  ↓ None
RECALL_GRAPH_ONLY_DEFAULT      配置项（生产 True = 只查图）
```

**为什么加中间那层**：spec 075 一改默认，**49 条存量测试全红** ——
它们验证的是 vector/bm25/rerank/原文。逐条改 49 处调用既啰嗦又容易漏。
用 `_NEED_DETAIL_DEFAULT` 让 conftest 一行切换，存量测试零改动。

### 一个必须记的坑

我把「跳过 graph 通道」和 `_graph_only` 绑在一起（那是 spec 074 为
`activity` 意图加的）。默认变 graph-only 后，**graph 通道被一起跳掉了**：

```
'关于乌角鲨的事'  通道={}  材料 0     ← 一条候选都没有
'猫猫糕'          通道={}  材料 0
```

**graph 通道恰恰是图的主路**，graph-only 模式下必须跑。
改用独立开关 `_skip_graph_channel = _prov_intent in GRAPH_ONLY`。

### 锚点解析改为无条件兜底

`need_detail=False` 时「猫猫糕」返回 0：图里它是实体，但 jieba 没抽出来
→ `persons/entities` 空 → graph 通道无事可做。

`resolve_names_from_graph` 之前只在识别到溯源意图时调用。改成
**只要 `persons + entities` 为空就兜底**，含 emoji 的名字也一并救回来。

### 入口

| 入口 | 字段 |
|---|---|
| HTTP `POST /admin/recall` | `need_detail: bool = false` |
| MCP `memory_recall` | `need_detail: boolean`，schema 里写清「这是你的判断，不要因为 query 里出现某些词就猜」 |

## Plan

- [x] T1 `recall(..., need_detail: bool | None = None)`
- [x] T2 三层优先级（显式 / 模块开关 / 配置）
- [x] T3 `RECALL_GRAPH_ONLY_DEFAULT = True`
- [x] T4 修 `_skip_graph_channel`（graph 通道不能被绑掉）
- [x] T5 锚点解析无条件兜底
- [x] T6 附原文也由 `need_detail` 决定（不再 `needs_detail(query)` 猜）
- [x] T7 HTTP / MCP / 工具 schema 暴露
- [x] T8 conftest 让存量测试走旧行为
- [x] T9 单测 11 条

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 签名有 `need_detail` 且默认 None | ✅ |
| D2 | 配置默认只查图 | ✅ |
| D3 | 默认不跑 vector/bm25/raw_text | ✅ |
| D4 | `need_detail=True` 跑内容通道 | ✅ |
| D5 | 默认不附原文 | ✅ `detail_carried=False` |
| D6 | `need_detail=True` 附原文 | ✅ |
| D7 | **graph 通道在默认模式必须跑** | ✅ 独立开关 |
| D8 | HTTP 请求体有 `need_detail` | ✅ |
| D9 | MCP 工具 schema 有 `need_detail` | ✅ |
| D10 | 存量 49 条测试零改动通过 | 2229 passed |

## Notes

### 实测对比（同一批 query）

```
'便携式最近在忙什么东西'
  need_detail=False  通道=provenance          材料 88  带原文 0
  need_detail=True   通道=provenance          材料 88  带原文 39

'关于乌角鲨的事'
  need_detail=False  通道=graph               材料 98  带原文 0
  need_detail=True   通道=vector,bm25,raw_text,graph  材料 120  带原文 18

'候潮城'
  need_detail=False  通道=graph               材料 66  带原文 0
  need_detail=True   通道=vector,bm25,raw_text,graph  材料 66  带原文 13
```

### 已知局限（如实记录）

只查图时**没有内容相似度排序**，纯内容型查询会退化：

```
'猫猫糕'  need_detail=False → 材料 70，但 top1 是
          「澜带头刷厂长摇一摇的梗」——不是字面命中
'中午吃什么' need_detail=False → top1「沉吟询问什么时候再开团」
```

这是「不查向量」的必然代价。判断依据：图的关系扩展找的是
「与它相关的事」，不是「字面像它的句子」。调用方要字面命中时应传
`need_detail=True`。

### 不做什么

| 不做 | 理由 |
|---|---|
| 删掉 `needs_detail(query)` | 它是 `query_kind` 的公开函数，可能别处用；只是 recall 不再调它 |
| 让 graph-only 也跑 rerank | rerank 是内容相似度，与「只查图」矛盾 |
| 逐条改 49 个测试调用 | 用 conftest 开关，零改动、不遗漏 |
