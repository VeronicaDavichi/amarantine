---
status: complete
created: 2026-12-01
priority: high
tags:
- recall
- graph
created_at: 2026-12-01T12:42:48.635012700Z
updated_at: 2026-12-01T12:42:53.729412773Z
completed_at: 2026-12-01T12:42:53.729412773Z
transitions:
- status: planned
  at: 2026-12-01T12:42:53.374286740Z
- status: in-progress
  at: 2026-12-01T12:42:53.552596948Z
- status: complete
  at: 2026-12-01T12:42:53.729412773Z
---
# 人物活动查询只查图

## Overview

用户在【验证】「便携式最近在忙什么东西」时指出：

> 按照我们对这个问题的记忆检索，理论上应该只查图

实测原实现返回 top1 = 「✺◟(*◕ω◕)◞✺询问小鲸鱼能做什么」——**完全无关**。
正确答案在图里是精确的：`便携式🦆🍗` 有 47 件事。

## Design

### 为什么这类问题只该查图

```
人（便携式🦆🍗） --INVOLVES--> 事件列表 → 按 time_start 倒序
```

纯结构，不需要内容相似度。而三个内容通道在这里是**纯噪声**：
`vector`/`bm25` 把「东西」「忙」当内容匹配，召回一堆
「XX 询问是什么东西」的卡。

### 修了五处（每处都是实测发现的）

#### 1. 加 `activity` 意图

```
activity: 在忙什么 / 最近在忙 / 在做什么 / 近况 / 最近怎么样
```

放**最前**判 —— 「谁在忙什么」若排在 `agent` 后会误判。

`GRAPH_ONLY_INTENTS = {"activity"}`：这类意图不注册内容通道。

#### 2. 锚点从图里解析（不依赖 jieba）

实测：

```
extract_entities('便携式在忙什么')       = []              ← 空
extract_entities('便携式最近在忙什么东西') = [('东西','person')] ← 抽错
```

名字带 emoji（`便携式🦆🍗`），jieba 对不稳。

修法：`resolve_names_from_graph()` —— 从图里按**前缀匹配**找锚点
（用户写「便携式」，图名 `便携式🦆🍗` → 命中），按度数降序。

**泛词排除**：`东西` 度数高，若不排除会被当锚点，top1 变成
「乌角鲨发了图片…」。

#### 3. 跳过 rerank 和倒排精排

rerank 是 cross-encoder，打「query 与 summary 的内容相似度」。
答案卡「便携式说内穿不稳定」不含「忙」「最近」→ 分数被压到阈值下
→ `decide_k(min_score)` 全砍 → materials=0。

结构命中不需要内容重排：`provenance` 已按时间倒序排好。

`min_score` 在同路径下调成 0.0。

#### 4. 元数据回填补全（**同一个坑踩了第三次**）

```python
# 错：只回填 graph
graph_ids = list(channels.get("graph") or [])
```

`provenance` / `hierarchy` 也只返回 event_id，不回填就被第 7 步
`if eid in meta` 全滤掉 —— 表现为「通道返回 50 条，materials=0」。

修法：`_ID_ONLY_CHANNELS = ("graph", "provenance", "hierarchy")`。

**这是 spec 051 踩过的同一个坑**（原文通道忘了加进 meta），
spec 071 又踩了一次。列成常量避免第四次。

#### 5. 词典引导翻页

`list_all` 默认 `limit=1000`，v2 有 **3964 张卡** ——
`bootstrap_dictionary` 只读到前 1000 张，拿到 **209** 个名字
（实际 2479 个 Person）。

修法：`list_all` 加 `offset`，`bootstrap_dictionary` 按 500 翻页。
修后：**703** 个名字。

## Plan

- [x] T1 `activity` 意图词 + `GRAPH_ONLY_INTENTS`
- [x] T2 `resolve_names_from_graph`（前缀匹配 + 泛词排除 + 度数降序）
- [x] T3 `_find_activity`（不分主宾，按时间倒序）+ 名次递减打分
- [x] T4 recall：graph-only 跳过内容通道 / rerank / 倒排 / min_score
- [x] T5 元数据回填覆盖所有「只给 id」通道
- [x] T6 `list_all` offset + bootstrap 翻页
- [x] T7 `find_provenance` 入口过滤泛词种子
- [x] T8 单测 14 条

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | activity 意图识别 | ✅ 6 种说法全中 |
| D2 | activity 在 agent 之前判 | ✅ |
| D3 | activity 属 graph-only | ✅ |
| D4 | 泛词不当种子 | ✅ 纯泛词种子返回空 |
| D5 | 锚点前缀匹配 | ✅ 便携式 → 便携式🦆🍗 |
| D6 | 锚点排除泛词 | ✅ 东西被排除 |
| D7 | 只查图 | ✅ 通道={provenance: N} |
| D8 | 跳过 rerank | ✅ |
| D9 | 元数据回填三通道 | ✅ |
| D10 | 词典翻页 | ✅ 209 → 703 名字 |
| D11 | 存量单测零回归 | 2218 passed |

## Notes

### 实测对比（同一 query）

修前：
```
'便携式最近在忙什么东西'
  通道={vector: 200, bm25: 132, raw_text: 200, graph: 33}
  top1 = 「✺◟(*◕ω◕)◞✺询问小鲸鱼能做什么」     ← 无关
  正确答案「棉棉询问要装点什么…」排第 6
```

修后：
```
'便携式最近在忙什么东西'
  通道={provenance: 39}
  top1 = 「辰暄询问便携式是否要筹备纯净外网节点…」  ← 正确
  top2 = 「便携式说内穿不稳定」
  top3 = 「便携式解释该服务器是让各家鱼待在一起…」
```

「便携式在忙什么」与带「什么东西」的版本现在**结果完全一致** ——
泛词不再影响锚点。

### 一条经验

「只给 id 的通道」这个坑已经踩了三次（spec 051 原文通道、
spec 071 provenance、spec 071 hierarchy）。这次列成常量
`_ID_ONLY_CHANNELS`，加新通道时一眼能看出该改哪里。

### 不做什么

| 不做 | 理由 |
|---|---|
| 给 activity 调 rerank 权重 | 结构查询不该经过内容打分 |
| 让 jieba 支持 emoji 名字 | 分词器层面改不动，从图解锚点更稳 |
| 对 activity 也跑内容通道 | 用户明确要求只查图 |
