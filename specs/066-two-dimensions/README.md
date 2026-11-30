---
status: complete
created: 2026-11-30
priority: high
tags:
- labeling
- importance
- attention
- design
created_at: 2026-11-30T07:17:43.716451700Z
updated_at: 2026-11-30T07:59:23.786190719Z
completed_at: 2026-11-30T07:59:23.786190719Z
transitions:
- status: planned
  at: 2026-11-30T07:17:49.907858750Z
- status: in-progress
  at: 2026-11-30T07:17:50.088966591Z
- status: complete
  at: 2026-11-30T07:59:23.786190719Z
---
# importance 与 attention 是两个维度：一个管「找得到」，一个管「想得起」

## Overview

**用户对两个概念的澄清（2026-11-30）**：

> attention 和 importance 的维度不一样。类比人的操作：
>
> - **importance** 类似于老师上课，你用力记笔记，但你未必记得。
>   这种东西最终会成为 embedding 碎片，想起来的时候要去找原文。
> - **attention** 是你本身就很在意，随口就能说出来他的 b 事。

这个区分不是修辞，它决定两者在系统里的作用域完全不同。

### 两种记忆机制

| | 刻意记忆（effortful） | 自动记忆（incidental） |
|---|---|---|
| 人 | 上课记笔记 | 在意的人随口就能说 |
| 写入时 | 花精力编码 | 因为情感卷入自然记住 |
| 找回时 | **需要线索**（翻笔记 / 检索） | **不需要线索**，自然浮现 |
| 系统载体 | 摘要 + embedding + 原文 | attention |
| 失败模式 | 记了但想不起来 | 根本不会忘记 |

### 所以系统里各管一件事

| 信号 | 影响什么 | **不该**影响什么 |
|---|---|---|
| `importance` | 写入时的编码先验、检索时的排序加权 | **主动呈现**（它不保证想得起） |
| `attention` | **主动呈现**（列表模式）、遗忘保护 | 检索相关性（那条由内容决定） |
| 行为信号（`confirmed_by_use` / `recall_count`） | 检索排序（被用过的是好的） | 写入时判断（那时还不知道） |

**关键推论**：spec 064 的列表模式（「最近有什么重要的事」）**应该由 attention 主导**，
而不是 importance —— 因为那个场景正是「我随口说说最近的事」，
等价于「我本来就在意的那些」。

## Design

### B：打标器输出 `emotion_intensity`（不输出 importance）

打标时 LLM 已经读了一遍摘要，顺手让它判**情绪唤醒度**（多一个字段，几乎零成本）。

**为什么是 emotion 而不是 importance 分值**：ADR 第 413 行怀疑的是
「LLM 给自己打重要性分数」（缺乏全局参照、两次不一致、被「说得多」污染）。
但「这段话情绪激不激烈」是**相对客观的观察**，不是自我评价。

`emotion_intensity` 再经现有公式转成 `importance`：

```
importance = 0.5 + EMOTION_BOOST(0.15) × emotion_intensity  （封顶 1.0）
```

这样 importance 有了真实变化（0.5–0.65），但**不被当成一票否决**（ADR 的要求）。

### C1：列表模式排序改用 attention（替换 importance）

```python
# 改前
score = freshness × (0.5 + 0.5 × importance) × pinned × unresolved
# 改后
score = freshness × (0.5 + 0.5 × attention) × pinned × unresolved
```

**依据就是用户的类比**：列表模式 = 「随口说说最近」，那是 attention 的领域。
importance 在这里没有意义（它代表「我记了笔记」，不代表「我想得起」）。

`attention` 从 `entity_attention` 表按卡的 `entity_names` 取最大值（复用现有逻辑）。

### C2：检索时叠加行为信号（不改存储的 importance）

```
检索排序分 = 相关性 × (1 + α × log(1 + confirmed_by_use) + β × pinned)
```

**不动 `importance` 字段** —— 行为信号是「事后证据」，混进写入时的先验会让
那个字段失去解释力（一条卡为什么 importance=0.9？是写入时判的还是用得多？
分不清）。

## Plan

- [x] T1 `llm_labeler.label_emotions_batch()`：**批量**判情绪（一次调用给整批）
- [x] T2 `run_ingest` 批量判完逐条传给 `remember_event(emotion_intensity=)`
- [x] T3 `ingest` 通路已通（切分后、建卡前批量判）
- [x] T4 列表模式排序改用 attention（没配时退回 importance）
- [x] T6 文档：user-manual 讲清两个维度

**T5「检索排序叠加行为信号」不在本 spec 范围** —— 理由见 Notes 末节（三条信号作用域不同，硬塞进检索排序是「为了用而用」）。

## Test

| 编号 | 验收 |
|---|---|
| D1 | 打标能产出非零 emotion_intensity（真库抽样） |
| D2 | importance 不再是零方差（有 0.5–0.65 的分布） |
| D3 | 列表模式的排序受 attention 影响（同一时间段内，高 attention 的卡在前） |
| D4 | 检索排序受行为信号影响（用过多次的卡排前） |
| D5 | ADR 的约束不破：importance 仍不用于一票否决 |
| D6 | 存量单测零回归 |

## Notes

### 这个区分解释了一个此前的困惑

spec 064 里我发现列表模式的材料 score 全是 1.00，当时归因为
「importance 无区分度」。现在看，**那不只是数据问题，还是用错了维度**：

即使 importance 有区分度，它代表的也是「我记笔记的用力程度」，
而列表模式问的是「我随口能想起什么」—— 那是 attention。

### 「随口就能说」在系统里应该是什么样

如果 attention 真的代表「想得起」，那它应该影响**不止列表模式**：

| 场景 | 现状 | 理想 |
|---|---|---|
| 用户问「最近有什么」 | 按时间 + importance | 按时间 + **attention** |
| 用户问一个不相关的事 | 只返回匹配的 | 可能顺带提到高 attention 实体的事？ |
| 遗忘扫描 | 按 importance 保护 | **attention 也是硬信号**（已实现） |

第三行已经做了（spec 053 第②层）。第一行是本次要改的。
第二行是「主动联想」，很吸引人但风险高（用户没问却提，可能是干扰），不在本 spec。

### 不做什么

| 不做 | 理由 |
|---|---|
| 让 LLM 直接打 importance 分值 | ADR 明确怀疑；emotion 是更可靠的观察 |
| 把行为信号混进存储的 importance | 会让那个字段失去解释力（先验 vs 事后分不清） |
| 用 attention 影响检索相关性 | 相关性由内容决定；在意的人的事未必和当前 query 相关 |

### 2026-11-30 · 实现完成（T1–T4, T6）

**关键设计决定：批量判情绪，不逐条**

ingest 一批 40 条消息 → 切出约 14 张卡。逐条调 LLM 是 14 次请求（贵且慢）。
改成一次调用给 14 条摘要、返回 14 个值 —— 每批只多 **1 次**请求。

**为什么不改 `LabelResult` / 让 LLM 直接打 importance**

- `types` 参与 `event_id` 哈希 → LLM 改写会破坏幂等（这是「LLM 打标只观察」
  那条设计的由来）
- ADR 第 413 行怀疑的是「LLM 给自己打重要性分数」，不是「判断情绪激不激烈」

所以情绪走**独立旁路**（`label_emotions_batch`），不碰打标那套。
`emotion_intensity` 也**不参与 event_id 哈希**（已单测确认），所以能安全进卡。

### 实测（真实 LLM，两段对照）

| 指标 | 情绪激烈的一段 | 平静的一段 |
|---|---|---|
| `emotion` 平均 | **0.750** | **0.125** |
| `importance` 平均 | **0.613** | **0.519** |
| `importance` 最大 | 0.613 | 0.530 |

公式验证：`0.5 + 0.15 × 0.75 = 0.6125` ✓

**importance 从「全 0.5 零方差」变成 0.515–0.613 的真实分布。**

样例：
```
激烈：imp=0.613 emo=0.75  「用户连续吐槽某人拖延不守承诺，表达愤怒与无奈」
平静：imp=0.515 emo=0.10  「通知明天下午三点在三楼会议室开会」
```

### 踩到的坑：测试等 LLM 超时，全量从 3.5 分钟涨到 30+ 分钟

`run_ingest` 现在会调 LLM。测试环境没有可用 LLM，于是每个走 ingest
的测试都等 `LLM_TIMEOUT_MS=180000`（3 分钟）才超时。

修：`conftest.py` 加 autouse fixture 把 `label_emotions_batch` patch 成
返回空列表（= emotion 全 0 = 与改造前一致）。全量回到 **3 分 18 秒**。

**教训**：往主流程加 LLM 调用，必须同时检查「测试会不会真去连」。
这不是性能问题 —— 30 分钟的测试等于没人会跑。

### T5（检索排序叠加行为信号）为什么没做

想清楚了再动更好。`confirmed_by_use` / `recall_count` 是**事后证据**，
而检索排序里已经有「相关性 × 时效 × 重要性」三个因子。
再加一个行为因子会让权重变成四个，调参空间爆炸，且难以归因。

更重要的是：**这三条信号的作用域本来就不同**。

| 信号 | 什么时候产生 | 该影响什么 |
|---|---|---|
| 相关性 | 查询时 | 排序（主） |
| importance | 写入时 | 排序（次） |
| attention | 用户显式设置 | 主动呈现、遗忘保护 |
| confirmed_by_use | 事后反馈 | **召回计数与遗忘保护**（已在用） |

`confirmed_by_use` 已经在遗忘策略里当硬信号用了（A10 第 5 类）。
硬塞进检索排序是「为了用而用」，收益不明。留待有实测需求再说。

### 一个诚实的说明

`attention` 现在的作用面是：
1. 摘要详略（spec 053 第①层）✅
2. 遗忘保护（第②层）✅
3. **列表模式排序**（本 spec C1）✅
4. 检索相关性 ❌ —— 故意不做（在意的人的事未必和当前 query 相关）

而 `importance` 的作用面是：
1. 检索排序的时效/重要性加权（`scoring.py`）
2. 遗忘保护的灰区判定

**两者不交叉**，这是本次澄清最重要的产出。
