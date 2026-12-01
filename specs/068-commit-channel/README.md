---
status: complete
created: 2026-12-01
priority: high
tags:
- commit
- ingest
- raw-quote
- design
created_at: 2026-12-01T01:45:38.241260900Z
updated_at: 2026-12-01T01:55:42.689637940Z
completed_at: 2026-12-01T01:55:42.689637940Z
transitions:
- status: planned
  at: 2026-12-01T01:53:48.697514906Z
- status: in-progress
  at: 2026-12-01T01:54:14.006505461Z
- status: complete
  at: 2026-12-01T01:55:42.689637940Z
---
# commit 通道：让外接 LLM 一次说清记忆决策

## Overview

**问题**：`POST /admin/ingest` 收到一批消息后，系统自己替 LLM 做三件事：

1. 30 条攒成一批，用 `llm_split.split_all()` 二分切分成 N 个事件
2. 用 jieba 抽实体
3. 用 `source_indices` 猜每张卡挂哪些原文

这三件事系统都做得不好，而且**前提本身是错的**：外接的聊天 LLM 每一轮都在读
完整上下文（否则它没法回应），它**已经知道**这段讲了 3 件事、各是谁、挂了哪句话。
再让系统切一次，既重复劳动又切不准。

已有的实测代价：

| 现象 | 出处 |
|---|---|
| 同输入两次切分结果不同，丢过一整段 | spec 036 |
| 一窗 14 张卡，90% 原话与卡摘要零内容交集 | spec 055 |
| 每卡原文条数 P50 = P90 = max = 30（本该 2-3 条） | spec 055 |

**这个通道的语义**：

> 我刚理解了一轮对话，这是我的记忆决策。

系统只落库，不切分、不抽取、不调 LLM。

## Design

### 接口形状

    POST /admin/memory/commit

    {
      "namespace": "personal",          # 空则用 MEMORY_NAMESPACE
      "source": "chat",
      "session_id": "g_123",
      "trigger": {"speaker": "鱼鱼子", "text": "老板又说要加班"},   # 可选，只留痕
      "context": [                       # 这一轮读到的消息，顺序 = 1-based 序号
        {"speaker": "鱼鱼子", "text": "今天好累", "ts": "2026-11-30T21:00:00+08:00"},
        {"speaker": "鱼鱼子", "text": "老板又说要加班", "ts": "2026-11-30T21:02:00+08:00"}
      ],
      "events": [                        # LLM 自己切好的卡
        {"summary": "鱼鱼子今天很累",
         "source_indices": [1],
         "entities": [{"name": "鱼鱼子", "kind": "person"}],
         "attention": {"鱼鱼子": 0.9},
         "emotion_intensity": 0.6,
         "conclusion": "状态需要被关注",
         "unresolved": ["累到什么程度没说"]}
      ]
    }

响应：

    {
      "quote_ids": ["msg_...", "msg_..."],   # 与 context 等长同序
      "event_ids": ["evt_..."],
      "created": [true],
      "entities_used": {"speaker": 1, "explicit": 1, "added": 2}
    }

失败语义：整批参数非法 → 400（**什么都不写**）；embedding / Weaviate 不可用 → 503。

### 系统只做三件事

| 步骤 | 做什么 | 不做什么 |
|---|---|---|
| 1. 写原文 | `context` 每条 → `raw_quote`（`RawQuoteStore.put`，幂等） | 不改写、不概括、不翻译 |
| 2. 建卡 | 每个 `events[i]` → `remember_event`（`raw_quote_ids` 按 `source_indices` 精确挂） | 不切分、不调 LLM |
| 3. 写图 | `remember_event` 内部已完成 | 不额外写、不改图逻辑 |

实体处理是**灌词典**而不是抽实体：

- `CommitEvent.entities` 里 `kind=="person"` → `nr`，其余 → `nz`
- 每个 `speaker` 也灌进去（说话人是确定的真人名）
- 之后 `remember_event` 内部照常跑 jieba —— 它现在**认识**这些名字了
  （否则 `鱼鱼子` 会被切成 `鱼` + `鱼子`，抽出来的实体和 LLM 说的对不上）

`attention` 逐名字写 `entity_attention` 表，`decided_by="llm"`（人能一眼
分辨「LLM 转达的」还是「人工设的」并推翻）。

### 幂等怎么保证

两层都是**纯函数**，不查库、不看时间：

1. `quote_id = sha256(namespace, source, session_id, ts, text)[:16]`
   —— 同一条消息永远同一个 id，`INSERT OR IGNORE` 天然去重
2. `event_id = sha256(namespace, anchor)`（spec 067）
   —— 同一批原文永远同一张卡；**摘要措辞不进哈希**，所以「重新总结」不会裂卡

因此同一份请求重发两次：`quote_ids` / `event_ids` 完全一致，`created` 第二次
全为 `false`。verify 脚本实测两次输出的 id 一模一样，库里的卡数没涨。

### 锚点：为什么 commit 要能自己指定

`remember_event` 默认 `anchor = raw_quote_ids[0]`。commit 通道最典型的形态是
「2 条消息里 3 件事」，其中两件事的首条原文可能相同 —— 那样第二张卡的
`event_id` 会和第一张撞上，被当成「重复上报」**静默丢掉**。这正是 spec 067
Notes 里预言的边界（「将来允许多卡共享同一条原文，就要在 anchor 里加区分度」）。

做法（见 `services/commit.py::anchor_for`）：

| 证据 | 锚点 | 效果 |
|---|---|---|
| 一张卡挂 1 条原文 | `msg_xxx` | 与 ingest **完全同锚**，跨通道去重仍成立 |
| 挂多条原文 | `msg_xxx\|q<证据集签名>` | 同首条、不同证据 = 两件事 |
| 证据集与前面某张卡完全相同 | 再拼 `\|s<摘要哈希>` | 证据一样时只剩摘要能区分 |

前两行是纯函数（同一个事件无论跟谁一起提交都是同一个锚点），第三行只在
「证据集完全相同」时触发。

### 与 ingest 的分工

| | `/admin/ingest` | `/admin/memory/commit` |
|---|---|---|
| 输入 | 一批原始消息（30 条窗口） | 一轮上下文 + 已定好的事件 |
| 谁切分 | 系统（二分，可能切歪） | **LLM**（已经在读上下文时想清楚了） |
| 谁抽实体 | jieba | jieba 只复核 LLM 给的名字 |
| 额外 LLM 成本 | 有（切分 + 情绪打标） | **零** |
| 延迟 | 202 + 后台 job | 同步返回（本轮就落库） |
| 适合 | 补历史、批量导入 | 在线陪聊，每轮提交 |
| 幂等键 | `dedupe_key` | 内容哈希（quote_id / event_id） |

两者**不互斥**：同一个 namespace 可以历史用 ingest、日常用 commit。

## Plan

- [x] T1 `services/commit.py`：写原文 / 建卡 / 灌词典 / 写关注度（无 LLM 调用）
- [x] T2 `remember_event` 加可选 `anchor`（缺省逐字等价于 `raw_quote_ids[0]`）
- [x] T3 `POST /admin/memory/commit` + 四个 Pydantic 模型 + 400/503 映射
- [x] T4 单测 26 条（`tests/test_068_commit.py`）
- [x] T5 `harness/verify_068_commit.py` 真库跑通（TestClient → 真卡 → 清理）
- [x] T6 文档：本 spec + `docs/user-manual.md` 新增一节

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| A1 | 2 条 context + 1 event → 1 张卡、2 条原文 | ✅ |
| A2 | `source_indices` 精确挂原文（3 条只挂第 2 条） | ✅ |
| A3 | 同一请求两次 → 同 quote_ids / event_ids，第二次 created 全 False | ✅ |
| A4 | `speaker` 空时从前缀解析（`鱼鱼子：今天好累`） | ✅ |
| A5 | 显式 speaker 不把前缀拼两遍 | ✅ |
| A6 | `attention` 写进 `entity_attention`，`decided_by="llm"` | ✅ |
| A7 | `entities` 给的名字出现在卡的 `entity_names` 里 | ✅ |
| A8 | 空 `context` → 400（服务层抛 `CommitError`） | ✅ |
| A9 | `source_indices` 全越界 → 回退整批，不崩 | ✅ |
| A10 | 部分越界 → 只用合法的，跳过越界 | ✅ |
| A11 | 2 条原文里 3 件事 → **3 张卡**（锚点不撞） | ✅ |
| A12 | 证据相同、摘要相同 → 1 张卡（幂等） | ✅ |
| A13 | 不传 `anchor` 时 `event_id` 与 spec 067 逐字一致 | ✅ |
| A14 | embedding 挂了 → 503，不是 500 | ✅ |
| A15 | 存量单测零回归 | 1920 passed（基线 1894 + 26） |

真库验证（`harness/verify_068_commit.py`，namespace `verify068`，跑完自动清理）：

    第一次提交：HTTP 200
      quote_ids  2 条
      event_ids  3 个（互不相同）  created [true, true, true]
      entities   {'speaker': 1, 'explicit': 2, 'added': 2}
    落库真相：卡数 3
      evt_46f6… | 鱼鱼子今天很累        | 原文 1 条 | entities=['鱼鱼子']
      evt_b93e… | 老板要求鱼鱼子加班    | 原文 1 条 | entities=['老板','鱼鱼子']
      evt_f571… | 鱼鱼子明天要早起      | 原文 2 条 | entities=['鱼鱼子']
      原文条数：2
    第二次提交（幂等）：quote_ids 一致 ✓  event_ids 一致 ✓  created [false×3]
    清理后 cards=0 / raw_quote=0

## Notes

### 为什么改 `remember_event`（本 spec 唯一碰老代码的地方）

加了一个可选参数 `anchor`，缺省 `anchor or raw_quote_ids[0]` —— **不传时逐字
等价于 spec 067**（有专门单测钉住）。

不这么做的唯一替代是让 commit 用 `raw_quote_ids[0]` 当锚点，代价是
「同一批原文里的第二件事」被静默当成重复上报丢掉 —— 对一个语义是
「我决定记住这个」的通道来说，静默丢卡是最坏的失败方式。

也考虑过在 commit 里合成一条 `raw_quote` 当锚点：那是在事实层里造假原文，
召回时会把摘要当原话捞出来。否决。

### 只接收、不落库的两个字段

`conclusion` / `unresolved` 出现在请求模型里，但 `remember_event` 没有这两个
参数。**没有顺手加**：本 spec 的边界是「新增一个接收完整决策的入口」，
给它加写卡字段是另一件事（要动 `EventCard` 的写入面与召回材料的呈现）。
先接收是为了客户端可以照最终形状写，将来落库不用改协议。

同理 `trigger` 只写日志、不落原文：`quote_ids` 必须与 `context` 等长，
把 trigger 塞进原文列表会让调用方的下标对不上号。要记住它就把它也放进
`context`。

### 一次"不静默"的取舍：整批校验放在写之前

`_validate` 在写任何东西之前把整批过一遍（非空摘要、`emotion_intensity` 与
`attention` 的范围）。理由：原文是**只增不删**的事实层，写进去撤不回。
如果第 3 条事件才发现参数错，前两张卡已经落了 —— 调用方看到 400，库里却多
了半批数据，重试还会因为幂等命中而"看起来成功"。

代价是 `attention` 里一个坏值会让整批被拒（而不是跳过那一项）。选**大声失败**
而不是静默写一半。

### 已知边界（写在这里，等真遇到再改）

1. **同一批原文 + 同一句摘要** → 一张卡。证据和措辞都一样，本质就是同一件事。
2. **证据集完全相同的两件事，锚点依赖请求内的先后**：先提交的那件拿基础锚点，
   后提交的加 `|s<摘要哈希>`。同一份请求重发没问题（顺序固定），但如果把
   其中一件**单独**再提交一次，它的角色从"第一件"变成"唯一一件"，会拿到
   与原请求不同的锚点 → 可能多一张卡。彻底修需要锚点里包含一个稳定的
   事件序号，那要么改 `event_id` 的语义，要么让 LLM 自己给 id —— 都不比现状好。
3. **多卡共享同一批原文**是 spec 067 明确列为"将来"的能力，本 spec 兑现了它，
   代价就是上面第 2 条。真实用法（一轮消息一个窗口，事件各挂自己的消息）里
   不会触发 —— verify 脚本的 3 件事分别挂 `[1]` / `[2]` / `[1,2]`，全是纯函数锚点。

### 没有碰的东西

`recall()` 的检索逻辑、`entity_id`、图的写入、`make_event_id` 本身、摘要更新
（`update_summary`）。commit 只是新增的一条写入路径，不改任何读取侧语义。

## 复核（主代理独立审查，2026-12-01）

子代理交付后，主代理按【验证】约定**独立跑了一遍**，发现两个真缺口并修掉。

### 复核方式

1. 自己跑 `pytest -q` → 1920 passed（与子代理汇报一致）
2. 自己跑 `harness/verify_068_commit.py` → EXIT=0（真实 Weaviate/Neo4j/SQLite）
3. **另写 `harness/review_068_edges.py` 专攻三个保守取舍**，走真实 HTTP

### 缺口一：`trigger` 不落库 → 消息永久丢失

子代理的设计是「`trigger` 只写日志」，理由是「否则 `quote_ids` 与 `context`
对不上号」。

**实测发现问题**：如果调用方**没把 trigger 放进 `context`**，那条消息就
永久丢了 —— 事实层缺口，不可恢复。

```
修复前：原文表含 TRIGGER_ONLY → 0 条   ← 丢了
修复后：原文表含 TRIGGER_ONLY → 1 条   ✓
```

**修法**：`run_commit` 接受 `trigger`，若它不在 context 里则一并写入原文表。
幂等靠 `quote_id`（内容哈希），在 context 里时不重复写。

「`quote_ids` 对不上号」的顾虑仍然成立，所以 `quote_ids` 仍然只对应 context ——
trigger 写库但不出现在响应里。语义清楚：**响应描述 context，trigger 是额外保全**。

### 缺口二：`conclusion` / `unresolved` 静默丢弃

子代理写「只接收不落库（不顺手扩 `remember_event`）」。

**这是个真问题**：`EventCard` 早就有这两个字段、`_BACKFILL_FIELDS` 也认它们，
只是 `remember_event` 从来没接过 —— 又是**「组件在、接线没接」**
（与 spec 057 / 062 / 065 同一类）。

用户传了字段却不生效，比不提供这个字段更糟：**它静默骗人**。

**修法**：`remember_event` 加两个可选参数，透传到 `EventCard`；commit 传下去。
默认 `None` / `[]`，与改造前逐字等价。

```
修复前：conclusion=None  unresolved=[]
修复后：conclusion='结论应该是这句话'  unresolved=['待办A','待办B']  ✓
```

### 三个「担心」里有一个是多余的

担心：兜底锚点第三层用摘要 → 改摘要后重报会算出新 id，破坏 spec 067。

**实测证明不会**：兜底锚点用的是**请求里的**摘要，不是库里的。
改库里的摘要不影响重报。

```
证据集相同的两张卡 → id 不同 ✓
改其中一张的摘要后重报 → id 与首次一致 ✓
一般情况（单条原文）改摘要后重报 → id 一致 ✓
```

已加单测锁住（`test_summary_change_does_not_change_id`）。

### 测试自身的坑（记下来）

写回归测试时踩了两次：

1. `db_path_from_settings(Settings())` 会算出**真实开发库**，
   而 fixture 把 store 指向 tmp → 断言去查真库拿到空结果
2. `commit.py` / `entity_attention.py` 都在**模块级** import 了
   `db_path_from_settings`，只 patch `raw_quote` 不影响它们

修法：fixture 返回 `(client, db_path)`，并 patch 每一个使用方模块。

**与 recall.py 那个「函数内 import 遮蔽模块级符号」是同一类陷阱的两面**：
一个是遮蔽，一个是绑定 —— 都导致 patch 打不中。

### 复核后的证据

```
全量测试    1926 passed（原 1920 + 新增 6 条回归）
verify_068  EXIT=0
review_068  trigger ✓ / conclusion ✓ / unresolved ✓ / 锚点边界 ✓
```

新增 `tests/test_068_commit_review.py`（6 条）锁住这些修复。
