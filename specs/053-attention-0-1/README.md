---
status: complete
created: 2026-11-27
priority: high
tags:
- memory
- graph
- forget
- attention
created_at: 2026-11-27T04:21:47.963026300Z
updated_at: 2026-11-30T01:55:22.691180010Z
completed_at: 2026-11-30T01:55:22.691180010Z
transitions:
- status: planned
  at: 2026-11-30T01:16:47.748801173Z
- status: in-progress
  at: 2026-11-30T01:16:47.892802128Z
- status: complete
  at: 2026-11-30T01:55:22.691180010Z
---
# 实体关注度：attention 0–1 控制摘要详略、遗忘与弱边召回

## Overview

**主人提的想法**：给指定的人/事物一个 0–1 的关注度，交给 LLM 输入；
不输入就是日常记忆。数值越大，摘要越长、内容越丰富。

**语义澄清（2026-11-30）**：它是**情感卷入强度**，不是「亲密度」。
情感激烈的都算高，**不分正负** —— 极度喜欢 / 极度恐慌 / 极度在意 /
极度厌恶都该给高值。详见 [emotional-involvement.md](emotional-involvement.md)。

**用户的补充澄清（决定了本 spec 的边界）**：

> attention，核心是关注度，关注多的人记住他的细节越多，重要性越高，
> 内容越丰富，不仅仅是要不要遗忘，更是他的**弱边也会被更多的考虑进来**。

所以 attention 有**三层作用**，不是单纯的「摘要长度开关」：

| 层 | 作用 | 现状 |
|---|---|---|
| ① 写入 | 摘要详略分档（一句话 / 两三句 / 完整段落） | ❌ 全是「一句话」 |
| ② 遗忘 | 关注对象更难被忘 | ⚠️ 只有 `importance`，与「是谁」无关 |
| ③ 召回 | **弱边（probable/低 confidence）被更多考虑** | ❌ 图通道不看 attention |

**而且 attention 是随时间变化的**（主人补充）：

> 模拟一个人刚开始认识某个人，对他其实没那么多好奇心……后来觉得他还不错，
> 便会多留意一些细节。

所以记忆应该像人的记忆一样**分层**：早期浅、后期深，且**早期卡永不回改**。
这不是技术限制，是要保留「当时有多了解他」这个真实状态 ——
详见 Design 的「时间维度」一节。

### 与现有 `importance` 的区别

`importance` 是**单条记忆**的属性（影响排序与遗忘，不影响摘要长度）；
`attention` 是**实体**的属性，跨记忆持久 ——「小张换了工作」只发生一次，
但我对小张的卷入是长期的。这就是不能合并的原因（用户明确选新增）。

## 分期：三层不等价，必须拆开做

三层的作用面完全不同，**依赖的前置条件也不同**。实测数据（2026-11-30，
namespace `qq-10000000001-v2`，3964 张卡）：

| 层 | 作用 | 前置依赖 | 现在能做吗 |
|---|---|---|---|
| **① 摘要详略** | 关注对象的事记得更细 | 无（只改提示词） | ✅ 能做 |
| **② 遗忘保护** | 关注对象的卡不被自动清 | 无（SQLite 表） | ✅ 能做 |
| **③ 弱边扩展** | 关注对象的间接关联被召回 | **图里得有人物/实体边** | ❌ **做不了** |

### 第③层为什么现在做不了

它作用在图通道的扩展路（`INVOLVES` / `MENTIONS` / `RELATED`）。
但 v2 实测：**3964 张卡里只有 698 张（17.6%）连得上人物**，平均每卡 0.2 个人。
82.4% 的卡在起点就断了 —— 放大扩展范围只会放大噪声。

完整数据与解锁条件见 [graph-weak-edges.md](graph-weak-edges.md)。

### 所以本 spec 只做 ①②

第③层的设计保留在下面（思路是对的），但**标为 blocked**，
等「按卡补图」做完后另起 spec。

## Design

### 存储：SQLite 表（不挂图上）

```
entity_attention(
  namespace TEXT, name TEXT,
  attention REAL,          -- 0.0–1.0
  since TEXT,              -- 当前这个值从什么时候开始生效（解释记忆分层用）
  note TEXT DEFAULT '',    -- 为什么关注（人可读）
  decided_by TEXT,         -- 'manual' | 'llm'
  updated_at TEXT,
  PRIMARY KEY (namespace, name)
)
```

**为什么不用图节点属性**：图是派生层、可整张重建（ADR D2）；
关注度是**人给的意愿**，不能因为重建图就丢。与 `entity_suppress` 同思路
（也是 SQLite，理由相同）。

**为什么要有 `since`**：它让「为什么 2026-03 的卡这么短」有据可查 ——
那时 attention 还是 0.1。**不建完整变更历史表**：只需要「当前值 + 起始时间」
就足以解释记忆分层，完整历史是元数据管理需求，等真有人问再加。

**卡上不记 `detail_level`**：`summary` 的长度本身就是档位的直接体现，
再存一个枚举是冗余（还多一个 schema 字段要同步）。

### 写入路径：attention 影响摘要详略

**循环依赖问题**：摘要 → 提实体 → 查 attention → 改摘要长度。

**解法**：用**原文**粗提实体，不用摘要。原文里出现「小张」就能匹配到 attention：

```
ingest 原文
  → extract_entities(原文)（jieba + 名册，已有）
  → 查 entity_attention，取 max
  → 分档决定提示词要求
  → split_with_sources(..., detail_level=...)
  → 逐条 remember_event
```

分档（用户选定「改提示词分档」）：

| attention | 摘要要求 | 预期长度 | 与现状对比 |
|---|---|---|---|
| 未配置 / < 0.3 | 一句话事件描述（现状） | ~17 字 | 不变 |
| 0.3–0.7 | 两三句：含时间、人物、动作、结果 | ~50 字 | 3× |
| ≥ 0.7 | 完整段落：再加背景、原因、后续影响 | ~120 字 | 7× |

现状实测：P50 17 字 / P90 31 字 / max 66 字。所以 120 字是**上限档**，不是平均。

**分档边界 0.3 / 0.7 是初始值**，不是算出来的。依据只有「默认档要让绝大多数
实体落在里面」：大部分实体不配置 = 低档；`0.7` 以上留给"明确说我很在意他"。
按真实使用反馈再调，不假装它是理论最优。

### 和 spec 052 的配合：摘要变长不会把向量带歪

这点值得单独说。**052 之后向量由原文窗口生成，不再用 summary**
（摘要只有 17 字时向量信息量太低）。

所以「关注度高 → 摘要写长」**只影响 LLM 读到的文字**，
不影响向量语义 —— 两者已经解耦。如果没有 052，摘要变长会改变向量，
那就得重新评估召回分布漂移。

### 多实体取 max 的副作用（已知，接受）

一条记忆涉及多个实体时取 **max**：只要有一个高关注对象，这条就值得记细。

**副作用**：「A 和 B 聊天时顺带提到小张」，也会按小张的高 attention 写成完整段落——
即使那件事跟小张关系不大。

**为什么仍然选 max**：换成"加权平均"或"只算主角"需要判断谁是主角，
而现在没有可靠的判定（摘要还没生成，用什么判断？）。
max 至少不会漏掉"真的在讲他"的情况。副作用表现为**多记了一些细节**，
比漏记便宜。留着观察，真成问题再改。

### `attention=0` 与「未配置」不做区分

两者都进低档。「不想让他出现」不是 attention 的职责 —— 那是
`entity_suppress`（spec 044）。避免有人把 attention=0 当屏蔽用。

### 两条切分路径都要支持

`ingest` 有分支：有 `session_id` 走 `split_with_sources`（带上下文），
否则走 `split_all`（二分不丢）。`detail_level` 两条都要能传，
否则「有会话的导入」和「没会话的导入」行为不一致，排查时会很困惑。

### 遗忘路径：attention 抬高保护

`forget` 现在分三桶（`core/forget_policy.classify`），判定顺序是：

```
PROTECTED      人工 keep / pinned / retention=long / unresolved
               / graph_hub（度≥8）/ confirmed_by_use / 宽限期
SAFE_TO_DELETE 人工 delete
NEED_REVIEW    importance ≥ PROTECT_IMPORTANCE_REVIEW（灰区，交人工看）
SAFE_TO_DELETE 其余（空闲超期且没被召回过）
```

**落点：紧挨 `importance` 灰区那一步，加一条同等级的判定**

```python
if candidate.attention >= PROTECT_ATTENTION:      # 新增
    return verdict(BUCKET_NEED_REVIEW, "high_attention")
```

**为什么放 NEED_REVIEW 而不是 PROTECTED**：

- `PROTECTED` 里全是**硬信号**（人工钉住、图谱枢纽、被确认引用过），
  它们的意思是「绝对不删」。attention 是人给的意愿，不该和它们同级。
- `NEED_REVIEW` 是「不确定，交人看」—— 正合适：关注对象的卡不该被自动清掉，
  但也不是神圣不可删。人看一眼决定。

**为什么和 `importance` 分开判**：一条卡可能 `importance` 很低（当时看着是琐事），
但涉及你在意的人（"小张说他妈住院了"）—— 这种不该被当垃圾清掉。

**实现要点**：`ForgetCandidate` 要加 `attention: float = 0.0` 字段；
`forget_scan.load_candidates()` 批量查一次 `entity_attention`，
按卡的 `entity_names` 取 max 填进去（**批量查，不是每卡一次**）。

### 召回路径：弱边按 attention 放宽（⚠️ 第③层 · blocked）

这一层的完整设计（7 条图路、RELATED 共现边、为什么只加不减）
已拆到 [graph-weak-edges.md](graph-weak-edges.md)。

**当前 blocked**：v2 的图里只有 17.6% 的卡连得上人物，
放大扩展范围只会在稀疏图上放大噪声。前置工作是「按卡补人物/实体抽取」。

### 输入方式

| 入口 | 形态 | 谁用 |
|---|---|---|
| 管理接口 | `PUT /admin/entities/{name}/attention` body `{"attention":0.8,"note":"核心同事"}` | 人（主入口） |
| 查询 | `GET /admin/entities/attention` 列出已设置的 | 人 |
| 删除 | `DELETE /admin/entities/{name}/attention` 回到默认档 | 人 |
| MCP 工具 | `memory_attention(name, attention, note)` | LLM（**有限制**，见下） |
| 默认 | 没有记录 = 日常（<0.3 档），**不预先写库** | — |

#### MCP 工具要有护栏

LLM 会自己猜「用户大概很关注小张吧」——那样 attention 就不准了，
而它会长期影响之后所有摘要长度。三条限制：

1. **description 只允许一种触发**：「用户**明确表达**了对某人的重视程度」
   （原话如「我很在意小张」「小张的事多记一点」）。禁止从交互频次、
   提到次数自己推断 —— 那是自动学习，本 spec 明确不做。
2. **必须带 `note`**：写清用户原话依据（如「用户说：小张的事多记点」）。
   空 note 直接拒绝，逼 LLM 留下可审计的理由。
3. **管理接口可以看 `decided_by`**：区分是人设的（`manual`）还是 LLM 设的（`llm`），
   人对 LLM 设的可以一眼推翻。

**为什么还要给 LLM 这个工具**：用户说「以后小张的事多记点」时，
如果只能人去开管理接口，就不会有人真的去设 —— 这是「功能存在但没人用」。
让 LLM 转达，但要留痕。

### 时间维度：attention 是会变的，而记忆应该保留「当时有多了解他」

**这是本 spec 的核心语义，不是技术妥协。**

主人原话：

> 建好的卡就不改 summary。模拟一个人刚开始认识某个人，对他其实没那么多好奇心、
> 也没那么多关注度，早期记得的事情就很少且简单；后来觉得他还不错，
> 便会多留意一些细节。

所以 memory 的形态应该像人的记忆一样**分层**：

```
2026-03  刚认识小张   attention 0.1  →「小张来了」
2026-06  开始合作     attention 0.5  →「小张负责后端，提到接口会在月底冻版」
2026-10  很信任他     attention 0.9  →「小张说他会先做数据迁移再做灰度，
                                          因为上次直接切流量出过事故，
                                          他倾向先小流量验证两周」
```

**建好的卡永不回改。** 这不是「因为改 `event_id` 会破幂等所以算了」，
而是**要让早期记忆保持它当时的样子** —— 那时候你确实只知道这么多。

「后来想多了解他」体现为**之后**写入的更细，而不是把过去的浅记忆强行填充。
把早期卡改写成长摘要，等于伪造记忆：那段时间你并没有那么在意他。

### 早期简摘要的损失由什么兜住

早期卡摘要只有一句话，不代表那段信息丢了 —— 原文一直都在
（spec 005 的 `raw_quote` 是事实层、只增不删）。查早期的事时：

- **原文 BM25**（spec 051）能吃字面命中
- **原文向量**（spec 052）能让「我记得有句话…」找回那张卡

所以「早期记得简单」只影响**默认返回的摘要详略**，不影响**能不能找回来**。
这也是为什么本 spec 敢让摘要随 attention 变：底层有原文兜底。

### 副作用：`event_id` 会随 attention 变

`event_id` 的哈希里含 `summary`。attention 变了 → 摘要长度变 → `summary` 变
→ `event_id` 变。所以**同一件事在 attention 变化前后重报，会得到两张卡**。

这是可接受的：两条卡各自带着「当时的了解程度」，本来就该是两条。
不需要特殊处理，但要在文档里说清，避免有人把它当 bug。

**不提供**「按当前 attention 重写历史摘要」的批量操作 —— 那正好违背本 spec 的意图。

## Plan

### 本期做 ①②（不依赖图）

- [x] T1 `services/entity_attention.py`：表（含 `since`）+ CRUD + `max_attention` 批量查（26 条测试）
- [x] T2 `/admin/entities/attention` 三件（9 条测试）
- [x] T3 `llm_split`：三档提示词，**两条切分路径都支持**（12 条测试）
- [x] T4 `ingest` 接线：原文提实体 → 查 attention 取 max → 传档位（8 条测试）
- [x] T5 `forget`：`ForgetCandidate.attention` + 批量填 + `high_attention → NEED_REVIEW`（10 条测试）
- [x] T6 MCP 工具 `memory_attention`（三道护栏，9 条测试）
- [x] T7 文档：user-manual「关注度」一节
- [x] T8 **attention 由写入方传入**（用户要求）：`memory_remember` /
      `/admin/ingest` / `/admin/realtime` 都收 `attention` 参数

### 第③层：不在本 spec 范围（blocked）

原计划两项（`graph_search` 按 attention 加码扩展 / 按卡补人物实体抽取）
**不列为本 spec 的交付物**，原因：

- 前者依赖后者，而后者是独立工作量（3964 张卡过 LLM，约 1–2 小时）
- 当前图太稀疏（只有 17.6% 的卡连得上人物），改扩展范围无法验证效果

设计已完整记录在 [graph-weak-edges.md](graph-weak-edges.md)，
等「按卡补图」做完后另起 spec 承接。

## Test

| 编号 | 验收 | 手段 |
|---|---|---|
| D1 | 未配置时摘要长度与今天一致（不回归） | 真库：同一段原文前后摘要比对 |
| D2 | attention=0.8 时摘要明显更长，且含时间/人物/动作 | 真库：写入 5 条对比字数分布 |
| D3 | 多实体取 max：A=0.9 B=0.1 → 走高档 | 单测 |
| D4 | 空/未配置的名字不报错，按日常档 | 单测 |
| ~~D5~~ | ~~图通道按 attention 放大扩展~~ | **blocked**：挂到第③层 |
| ~~D5b~~ | ~~低档召回与改动前一致~~ | **blocked**：挂到第③层 |
| D6 | 遗忘：涉及高 attention 实体的卡进 `NEED_REVIEW`（不是 `PROTECTED`，也不是 `SAFE_TO_DELETE`） | 单测 |
| D7 | **attention 升高后，早期卡一字不改**（这是设计意图，不是妥协） | 真库：设 0.1 写卡 → 改成 0.9 → 查旧卡 summary/event_id 完全不变 |
| D7b | attention=0.9 之后新写的卡明显更细，新旧两批并存 | 真库：同话题前后各写一条，对比字数 |
| D7c | 早期浅卡仍可被召回（原文向量/BM25 兜底） | 真库：用早期原话查，能命中那张老卡 |
| D9 | MCP 工具拒绝空 note；`decided_by` 记为 `llm` | 单测 |
| D10 | 两条切分路径（有/无 session_id）都受 detail_level 影响 | 单测 |
| D11 | 存量单测零回归 | pytest |

## Notes

### 不做什么

| 不做 | 理由 |
|---|---|
| 合并 `importance` 与 `attention` | 一个是单条属性、一个是实体属性，语义不同（用户明确选择） |
| attention 变更后重写历史摘要 | 会改 `event_id`，一条记忆裂成两条；要重灌，属另一件事 |
| attention 自动学习（从交互频次推断） | 先做显式输入；自动推断需要行为数据，目前没有 |
| 让 attention 影响 `event_id` | 哈希已含 summary，再加 attention 会让幂等更脆 |

### 2026-11-30 · 第①②层实现完成（T1–T7）

**改动**

| 文件 | 内容 |
|---|---|
| `services/entity_attention.py` | 新增。表（含 `since`）+ CRUD + `max_attention` + `detail_level` |
| `core/forget_policy.py` | `ForgetCandidate.attention` + `PROTECT_ATTENTION` + `high_attention` 分桶 |
| `services/forget_scan.py` | 批量读关注度表（禁 N+1），逐卡取 max |
| `services/llm_split.py` | 三档提示词，两条切分路径都支持 |
| `services/raw_quote.py` | `_detail_level_for()`：原文提实体 → 查表 → 传档位 |
| `entrypoints/admin_http.py` | `/admin/entities/attention` GET/PUT/DELETE |
| `entrypoints/mcp_stdio.py` | `_tool_attention` + `_text_result` helper |
| `core/tools.py` | `memory_attention` 工具定义（含 `additionalProperties: false`） |

**新增测试 65 条**：store 26 / api 9 / detail_level 12 / ingest wiring 8 /
forget 10 / tool 9。全量 **1811 passed**。

### 端到端验证（真实 LLM，同一段 170 字对话）

| 档位 | 条数 | 总字数 | **平均每条** |
|---|---|---|---|
| brief | 14 | 145 | **10.4** |
| normal | 18 | 478 | **26.6** |
| rich | 10 | 558 | **55.8** |

**rich / brief = 5.39×** —— 高档确实写得更细，提示词被遵守。

**一个值得注意的现象**：rich 档切出的**条数更少**（10 vs 14）。
因为高档要求写完整段落（含背景/起因/后续），相邻的短事件会被合并进同一段。
这在语义上是对的（一个完整事件本该包含起因和结果），但意味着：
**attention 高时，卡的粒度会变粗**。如果以后发现「关注对象的记忆太粗」，
这是第一个该看的地方。

### 实现中踩的坑

1. **定义顺序**：`_split_once(..., detail_level=DEFAULT_DETAIL_LEVEL)` 在函数定义时
   就要解析默认值，而常量当时在文件后半 → `NameError`。常量必须先定义。
2. **占位符与插入点**：往模板字符串里插代码时，`\n` 被解释成真实换行，
   把字符串提前截断。改文件要用 `edit` 而不是在脚本里拼字符串。
3. **测试的短路过早**：`_split_once` 对「≤40 字且无换行」直接返回，不调 LLM。
   测提示词必须给够长的文本，否则截获到 None。

### 第③层当前状态

**blocked**，原因见上面「分期」一节：v2 的图里只有 17.6% 的卡连得上人物。
前置工作是「按卡补人物/实体抽取」，另起 spec。

### 2026-11-30 · attention 改为「写入时由调用方传入」

用户要求：不预先配死，让 LLM 存数据时能输入。

三个写入入口都能带 `attention`：`memory_remember` / `/admin/ingest` / `/admin/realtime`。
优先级：**请求传的 > 表里的 > 默认低档**。

**只有 `/admin/ingest` 能影响摘要长度**（它在切分之前拿到 attention）；
另两个拿到的是已定型的文本，只能写表、影响之后。
细节与实现见 [write-path-attention.md](write-path-attention.md)。

测试 1833 passed（新增 12 条）。
