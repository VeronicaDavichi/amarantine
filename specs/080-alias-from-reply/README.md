---
status: draft
created: 2026-12-03
tags:
- alias
- graph
created_at: 2026-12-03T08:17:13.547419600Z
updated_at: 2026-12-03T08:17:13.547419600Z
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
- [ ] T5 全量导出并落库（**被环境阻塞**，见 Notes）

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
