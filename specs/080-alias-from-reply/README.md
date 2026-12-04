---
status: complete
created: 2026-12-03
priority: high
tags:
- alias
- graph
created_at: 2026-12-03T08:17:13.547419600Z
updated_at: 2026-12-04T03:11:50.547133411Z
completed_at: 2026-12-04T03:11:50.547133411Z
transitions:
- status: planned
  at: 2026-12-03T08:49:44.535279516Z
- status: in-progress
  at: 2026-12-03T08:49:44.777312682Z
- status: complete
  at: 2026-12-04T03:11:50.547133411Z
---
# 别名推断：从「称呼 → 引用回应」累积低置信度别名

## Overview

用户的需求：

> 是否可以通过 a 用某个名称叫了 b，然后 b 响应了，就认为 b 可能有这个名称的别名
> 但置信度不要太高，只有反复触发这个过程才拉高置信度

引入动机：同一个人在不同群有不同旧昵称（「苏联球」「希云」），
换个群就认不出来。

用户给的判据：

```
A：球。今天xxx            ← A 用称呼点人，**没 @ 任何人**
B：【引用 A 这条】是这样的   ← B 明确引用 A 那条消息
```

## Design

### 为什么必须先有「引用关系」

早期只试「A 的句子里有词 + 下一条来自 B」，实测全是噪声：

```
称呼='响应错误' → 可能属于 '小⑨'
称呼='failed'   → 可能属于 '小⑨'
称呼='来了来了' → 可能属于 '爱丽希雅的狗'
```

因为「句子里出现某个词」≠「在叫某人」。

加**引用关系**才成为结构化锚点：B 主动引用了 A 那条**具体消息**，
等于说「我在回你这条」。

### 数据可得性（实测）

源头有引用：`qq-mcp` 的 `segments` 里有
`{"type":"reply","replyMsgId":...,"replySummary":...}`，
200 条样本中 14 条带引用（**7.5%**）。

但 `export_qq.mjs::toCorpus()` 原来把它丢了（语料只有
type/text/ts/sender/sender_uid/sender_name）。**本 spec 同时修了导出管线。**

### 称呼抽取规则（只认句首）

`extract_vocative` 只接受**句首 + 紧跟句读**：

| 输入 | 结果 |
|---|---|
| `球。今天xxx` | `球` ✅（用户的例子是单字）|
| `肥鱼，你在吗` | `肥鱼` ✅ |
| `球是圆的` | None（后面没句读）|
| `响应错误: failed` | None（非名字前缀）|
| `肘击听着疼，不过…` | None（中文 >4 字）|

拒绝条件：泛词、含虚词/助词、纯数字、非名字前缀、中文 >4 字、纯拉丁 ≤2 字。

**为什么不认句中**：实测会把任意短语当称呼（噪声列表见上）。

### 置信度：低起点 + 反复触发

用既有的 `saturating_confidence(prior, n, tau)`，`prior=0.25`、`tau=3`：

| 触发次数 | 置信度 | 等级 |
|---|---|---|
| 1 | 0.250 | **不成边**（只记候选）|
| 2 | 0.463 | `uncertain` |
| 3 | 0.615 | `uncertain` |
| 5 | 0.802 | `probable` |
| 7 | 0.899 | `probable` |
| 10 | 0.963 | `probable` |

三个关键选择：

1. **起点低于 `uncertain`（0.4）** —— 第 1 次只记候选，不建边
2. **`tau=3` 而非 2** —— 2 次就到 probable 太快，不符合「反复触发」
3. **永远不发 `exact`** —— 那是「用户自己说」的专属（`ALIAS_CONFIDENCE` 已表达）

来源标 `source="rule"`（不是 `user_declared`），保住「这条关系谁说的」可追溯性。

### 方向

`canonical` = **回应者**（B），`alias` = **被称呼的词**（X）。

## Plan

- [x] T1 `core/alias_from_reply.py`：`extract_vocative` / `collect_evidence` / `build_claims`
- [x] T2 修 `export_qq.mjs`：保留 `msg_id` / `reply_to` / `reply_summary`
- [x] T3 `harness/infer_alias_from_reply.py`：报告 + 可选 `--apply`
- [x] T4 单测 24 条
- [x] T5 全量导出并落库 —— **用户决定不做**（老群数据已不存在）

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 用户的单字例子 `球。` 能抽出来 | ✅ `球` |
| D2 | 六条实测噪声全部拒绝 | ✅ |
| D3 | 泛词/`@`/超长拒绝 | ✅ |
| D4 | 第 1 次触发不建边 | ✅ `claims=[]`，进候选 |
| D5 | 第 2 次 → `uncertain` | ✅ |
| D6 | ≥5 次 → `probable` | ✅ |
| D7 | 从不发 `exact` | ✅ 1–59 次全查 |
| D8 | 置信度单调上升 | ✅ |
| D9 | 自己引用自己不产证据 | ✅ |
| D10 | 无引用不产证据 | ✅ |
| D11 | 称呼等于回应者名字时不产证据 | ✅ |
| D12 | `source="rule"` | ✅ |
| D13 | 候选项带样本便于排查 | ✅ |
| D14 | 导出管线保留三个字段 | ✅ |
| D15 | 全部单测 | ✅ 24 passed |

## Notes

### 激活被环境阻塞

导出大窗口时 WSL 崩溃：`vmmemWSL` 卡在 14.3 GB 不释放，
可用内存剩 0.9 GB，`wsl -e` 一律返回 `CreateInstance/0x80072746`。
`wsl --shutdown`、`--terminate` 都无效；`Stop-Process vmmemWSL` 与
`Restart-Service WslService` 因无管理员权限失败。

连带影响：Docker、Weaviate、Neo4j、admin(8799) 全部不可用
（它们跑在 WSL 里）。需要重启机器或提权重启 WSL 才能继续 T5。

**代码本身已验证**：24 条单测通过；小样本导出（187 条）跑通，
7.5% 带引用；该窗口内被引用的句子恰好不含句首称呼，所以证据为 0。

### 待办

1. 环境恢复后：分段导出（`--since/--until` 小窗口，大 limit 会让 qq-mcp 报
   `database disk image is malformed`）
2. 跑 `harness/infer_alias_from_reply.py` 看真实候选，人工过一遍
3. 确认无误后 `--apply` 落库
4. 可选：加 `raw_quote.reply_to` 列，让摄取时自动累积

### 不做什么

| 不做 | 理由 |
|---|---|
| 认句中称呼 | 实测全是噪声 |
| 第 1 次就建边 | 用户明确要求「置信度不要太高」|
| 发 `exact` | 那是用户口述的专属等级 |
| 用 LLM 判断 | 规则能做的不用模型；且 LLM 会编名字 |

## 追加判据：`@账号 + 紧邻称呼`（用户给的 100% 样本）

### 样本

```
我是给AI大人散热的工程师…：@Valhalla 加雷斯，看看你的
                          ↑@账号    ↑称呼
```

同一句话里 @ 了账号 X，又用称呼 Y 叫他 → **Y 是 X 的别名**。

### 为什么它比「引用回应」强

| 判据 | 强度 | 实测 |
|---|---|---|
| 引用回应 | 弱 | 3 条证据里 2 条噪声（`哇`/`写代码`）|
| **@+称呼** | **强** | 同一条消息内显式并置，不用猜「在叫谁」|

两者并存，作为**不同先验的两个来源**。

### 但仍不是 100%（实测打脸）

15 对候选里混进：

```
@Ling       → 先生     尊称不是别名
@美丽的怪物  → 草       网络语
@乌角鲨邀请您加入大群 → 群   正则回溯把 @名切碎
```

三道约束：

1. **`@名` 后必须有空白** —— 否则贪心匹配会回溯，
   把 `@乌角鲨邀请您加入大群` 切成 `@乌角鲨邀请您加入大` + `群`
2. 称呼必须过名字形状检查（复用 `_looks_like_name`）
3. 排除尊称（`TITLES`：先生/老师/老板…）与网络语（`SLANG`：草/靠/卧槽…）

### 先验与曲线

| 来源 | 先验 | n=1 | n=2 | n=3 |
|---|---|---|---|---|
| `reply`（引用回应）| 0.25 | 0.250 候选 | 0.463 uncertain | 0.615 uncertain |
| `mention`（@+称呼）| **0.70** | 0.700 uncertain | 0.785 uncertain | **0.846 probable** |

**仍不给 `exact`** —— 那是用户口述专属。

先验取 0.7 而不是 0.6：0.6 时两次才 0.713，够不到 probable，
与用户「这个是百分百别名」的直觉差太远；0.7 时三次到 probable，
既不冒进也不忽视。

### 实测命中（5 个群 4769 条）

mention 来源 4 条候选，1 条可信：

```
'@. 小嘴巴，闭起来'      → 小嘴巴  ✅（@. 是显示名，小嘴巴是昵称）
'@活捉简郁珊 wdf？'      → wdf    ❌ 脏话
'@VV(槻泉的鱼） 多快好省，' → 多快好省 ❌ 成语
'@美丽的怪物 对，'        → 对      ❌ 是
```

**用户给的 `加雷斯` 样本不在这 5 个群里**（`加雷斯` 0 命中）——
它来自未导出的群。

## 证据累积表（关键：让「反复触发」真正成立）

### 为什么必须有

harness 原来每次从零扫语料，同一个触发下次运行又变成「第 1 次」——
**证据永远累不起来**，用户要的「反复触发才拉高」就永远不生效。

### 表结构

```
alias_reply_evidence(
  namespace, alias, canonical, msg_id, ts, caller, quoted, source, created_at
)
PRIMARY KEY (namespace, alias, canonical, msg_id)
```

**去重键是 `msg_id`**：「触发次数」的语义是**不同的消息**，
不是「跑了几次脚本」。否则重跑一次就能把候选刷成正例。

实测幂等：

```
第一次 --record → 新增 3 条，累积 3 条
第二次 --record → 新增 0 条，累积 3 条    ← 幂等
```

### 为什么不直接写图边

`append_alias_edges` 只接受 `AliasClaim`（label ∈ exact/probable/uncertain）。
第 1 次触发时置信度 0.25 **低于** uncertain 的 0.4 ——
硬写进图就是把「候选」伪装成「不确定的别名」，违反低置信度要求。

所以：候选留表里，够格了才升进图。

## T6-f：接进摄取（已完成）

### 目标

原来只能手动跑 `harness/infer_alias_from_reply.py`。接进摄取之后，
**每次聊天的新消息自动累积证据**，不用再想起手动跑。

### 链路（每一环都可能丢字段，逐环都测了）

```
导出语料 reply_to
  → load_turns 带进 turn                    seed_dingtalk.py
  → IngestTurn 收下（extra=ignore 会静默丢）  admin_http.py
  → normalize_turn 保留（重建 dict 会丢）     raw_quote.py
  → put 落 raw_quote.msg_id / reply_to       raw_quote.py
  → 抽证据 + AliasReplyStore.record          admin_http.py / commit.py
```

两条原文入口都接了：`/admin/ingest` 的循环 + `commit.py` 的
`raw.put(...)`。只接一条的话，走另一条路径的语料永远拿不到引用信息。

### 为什么不动 `quote_id`

```
quote_id = sha256(namespace, source, session_id, ts, text)
```

引用是**派生标注**，不是身份。加进哈希会让同一句话因为「有没有被回复」
变成两条原文，直接破坏幂等。测试 `test_quote_id_ignores_reply_fields`
把这条钉住（连函数签名都不许有这两个参数）。

### 旧库迁移

`CREATE TABLE IF NOT EXISTS` 不会给已存在的表加列，所以 `_ensure_schema`
里单独做 `PRAGMA table_info` + `ALTER TABLE ADD COLUMN`。
测试 `test_old_db_gets_new_columns` 用一张手写的旧表验证。

### 失败不能拖垮摄取

证据抽取与记录整段包在 `try/except` 里，异常只 `logger.warning`。
别名是增强项，摄取是主流程 —— 主流程绝不为增强项失败。

### 实测（4769 条语料，幂等）

```
语料消息 4769 条，带引用 179 条
抽到证据 7 条   按来源：reply 3 / mention 4
累积表写入：新增 0 条，累计 7 条   ← 之前已记过，幂等
```

## Plan 收尾

| 任务 | 状态 |
|---|---|
| T1 `extract_vocative` / `collect_evidence` / `build_claims` | ✅ |
| T2 导出管线保留 `msg_id` / `reply_to` / `reply_summary` | ✅ |
| T3 harness 报告 + `--apply` | ✅ |
| T4 规则收紧（感叹词/动词/短呼语/词频）| ✅ |
| T5 LLM 昵称复核（失败按未复核，不建边）| ✅ |
| T6 `@+称呼` 判据（用户给的 100% 样本）| ✅ |
| T7 证据累积表（`msg_id` 去重，跨次幂等）| ✅ |
| T8 接进摄取（`raw_quote.msg_id/reply_to` + 自动累积）| ✅ |
| T9 导出剩余群 + 人工过候选 + `--apply` | ⛔ **不做**（见下）|

## Test 汇总

| 文件 | 条数 |
|---|---|
| `test_080_alias_from_reply.py` | 24 |
| `test_080_alias_tightened.py` | 13 |
| `test_080_alias_store.py` | 11 |
| `test_080_alias_mention.py` | 18 |
| `test_080_ingest_wiring.py` | 11 |
| **080 合计** | **77** |

全量回归 **2414 passed**。

### 关键验收

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 用户的单字例子 `球。` 抽出 `球` | ✅ |
| D2 | 实测噪声 `哇` / `写代码` 全拒 | ✅ |
| D3 | `乌角鲨，你现在还有…`（18 字）不被长度误杀 | ✅ |
| D4 | 用户样本 `@Valhalla 加雷斯，` 命中 | ✅ |
| D5 | `@名` 后无空白不匹配（防正则回溯切碎）| ✅ |
| D6 | 第 1 次触发不建边（只记候选）| ✅ |
| D7 | 从不发 `exact`（1–59 次全查）| ✅ |
| D8 | 累积表幂等（同 `msg_id` 不重复计数）| ✅ |
| D9 | 带不带引用都是同一个 `quote_id` | ✅ |
| D10 | 旧库自动补 `msg_id`/`reply_to` 两列 | ✅ |
| D11 | 别名累积失败不拖垮摄取 | ✅ |

## 收口（2026-12-04）

### T5/T9 为什么不做

用户：

> 080 走收口，T5 暂时不做了 …… 本来就是个低频场景，我现在数据都没有，
> 是一个几年前了

也就是说：「苏联球」「希云」这些昵称所属的老群**数据本身已不在**，
不是导出不全、也不是机制找不到。继续导出剩余群只是在找不存在的东西。

机制侧已经完备，等这类数据真的出现时会自动生效：

- 摄取时自动累积证据（`raw_quote.msg_id` / `reply_to` → `alias_reply_evidence`）
- `msg_id` 去重 → 重跑不虚增，跨次运行能真正累加
- `reply` 先验 0.25（2 次 uncertain / 5 次 probable）
- `mention` 先验 0.70（1 次 uncertain / 3 次 probable）
- 永不发 `exact`（用户口述专属）

### 现状快照

```
累积表 alias_reply_evidence：7 条候选，全部 1 次触发（都未达建边阈值）
其中可信：'乌角鲨'（用户的旧昵称，1 次）、'小嘴巴'（@+称呼，1 次）
其余：高度近视 / emmm / wdf / 多快好省 / 对 —— 单次噪声，
      按设计永远不会升档（这正是用户要的「反复触发才是真」）
```

### 如果以后要做

前提是**数据回来了**。届时的动作：

1. 分段导出（`--since/--until` 小窗口；`--limit ≥900` 会让 qq-mcp 报
   `database disk image is malformed`）
2. `python3 harness/infer_alias_from_reply.py --corpus ... --record`
3. 够格的候选会由报告列出，人工过一遍再 `--apply`
