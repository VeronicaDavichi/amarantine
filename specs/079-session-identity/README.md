---
status: complete
created: 2026-12-03
priority: high
tags:
- data-model
- ingest
created_at: 2026-12-03T06:05:10.480256300Z
updated_at: 2026-12-03T06:05:15.945420990Z
completed_at: 2026-12-03T06:05:15.945420990Z
transitions:
- status: planned
  at: 2026-12-03T06:05:15.453511616Z
- status: in-progress
  at: 2026-12-03T06:05:15.682980975Z
- status: complete
  at: 2026-12-03T06:05:15.945420990Z
---
# 会话身份：`平台-群/人标记-号`

## Overview

用户的要求：

> 身份按照 平台-群/人标记-群号/人号 的结构来命名
> 如 `qq-p-505456846`、`qq-g-485490399`，用这样的方式，可以看到前文导入/说的语句

**「能看到前文」不是附赠品，是动机**。它指出两个已经在损失质量的 bug。

## Design

### 格式

```
{platform}-{kind}-{id}
  platform: qq / wechat / dingtalk
  kind:     g（群聊）/ p（单聊）
  id:       群号 / 对方账号
```

### 问题 ①：`#wN` 泄漏进了 `session_id`

```python
# harness/seed_qq.py 原来
# 切窗后每批是独立会话：cid 加 #wN，dedupe_key 才不会互相顶掉
bcid = cid if len(batches) == 1 else f"{cid}#w{bi}"
post_ingest(..., bcid, batch, ...)
```

`#wN` 的本意只是**让 dedupe_key 唯一**（分批提交不被当成重复），
但它同时改了 `session_id`。而这两个函数按 session 取上下文：

```
recent_for_session(namespace, session_id, before_ts=...)   # 切分时的上文
_recent_cards(namespace, session_id, ...)                  # merge_into 判断
```

**后果（实测）**：`qq-485490399` 被切成 13 个「会话」（`#w1`…`#w13`）。
- 窗口开头那条消息**拿不到上一批消息** → 切分/摘要质量退化
- `merge_into`（判断「这是不是同一件事的续」）只在窗口内匹配
  → 跨窗口的同一件事被拆成两张卡

### 问题 ②：群/单聊辨识不出

`qq-485490399`（群）与 `qq-293472159`（单聊）字符串上毫无区别，
后续做「按会话回溯」时无法区分聚合粒度。

### 与 dedupe_key 的关系（必须分开）

| | 作用 | 需要唯一到批次 |
|---|---|---|
| `session_id` | 会话身份（上下文范围） | 否 —— 一会话一值 |
| `dedupe_key` | 摄入幂等键 | **是** |

批次信息（窗口序号 / 时间范围）只进 `dedupe_key`。

### 分类判据

`g` 当且仅当满足任一：
- 不同发言人数 ≥ 3
- 出现群专属特征：`@全体成员` / `群公告` / `邀请你加入` / `群主` / `管理员`

否则 `p`。**有歧义的会被列出来**，不静默决定。

### 只改 `session_id`，不动 `quote_id` / `event_id`

`quote_id = sha256(namespace, source, session_id, ts, text)` ——
`session_id` 参与哈希，所以迁移动了它。但：

- `quote_id` 是**不透明标识符**：卡片 `raw_quote_ids` 指向它、原文索引指向它
- 不改它 → 卡片与图完全不受影响
- `event_id`（anchor = `raw_quote_ids[0]`）也不变

**代价（必须记住）**：迁移后这批行的 `quote_id` **不再能由内容重现** ——
用新会话名重灌同一批原文会生成新 id → 重复行。

想彻底一致需要重算 `quote_id` → 连带 `event_id` → 重建 3016 张
Weaviate 对象。风险远大于收益，本次不做。

## Plan

- [x] T1 `core/session_identity.py`：`session_identity` / `parse_session_identity` / `strip_window` / `to_legacy`
- [x] T2 `seed_dingtalk.post_ingest` 加 `session_key` + `batch_tag`（拆开身份与幂等键）
- [x] T3 `seed_qq` 不再把 `#wN` 塞进 `session_id`
- [x] T4 迁移存量：25 个分散 session → 12 个规范会话
- [x] T5 `recent_for_session` 按 `(ts, text)` 去重（重复行不占上下文）
- [x] T6 单测 19 条

## Test

| 编号 | 验收 | 结果 |
|---|---|---|
| D1 | 用户给的两个例子 | ✅ `qq-g-485490399` / `qq-p-505456846` |
| D2 | 三平台都支持 | ✅ qq / wechat / dingtalk |
| D3 | 非法平台 / kind 被拒 | ✅ ValueError |
| D4 | 已经是完整身份时不叠前缀 | ✅ 幂等 |
| D5 | **存量旧格式解析返回 None**（不抛异常） | ✅ |
| D6 | `strip_window` 去掉 `#wN` | ✅ |
| D7 | `seed_qq` 代码里无窗口拼接 | ✅ 只查代码行，跳过注释 |
| D8 | `post_ingest` 两参数分离 | ✅ |
| D9 | 上下文按 `(ts,text)` 去重 | ✅ |
| D10 | 去重键是 `(ts,text)` 而非 `text` | ✅ 同句不同时不算重复 |
| D11 | 存量单测零回归 | 2327 passed |

## Notes

### 迁移结果（实测）

```
迁移前 25 个分散 session（含 13 个 #wN）
迁移后 12 个规范会话：
  qq-g-485490399  4902    qq-g-718681618  1443
  qq-g-860617936  1418    qq-g-851929283  1235
  qq-g-876081394   957    qq-g-321287174   606
  qq-g-1029509055  527    qq-g-293472159    79
  qq-g-753778521     6    qq-g-637743526     5
  qq-g-633794925     4    qq-p-758463179     3
```

上下文连续性验证（原 `#w1` 结尾 → `#w2` 开头）：

```
基准 ts=2026-11-06T08:30:24Z，取前 10 条：
  08:21:46  我是不是要引入prolog
  08:22:10  妈的真头痛啊
  08:22:12  我是弱智
  08:29:36  @念月胧 你的群昵称是 念月胧…
  08:30:07  前面三个名字是从你的昵称里面推理出来的…
```

跨原窗口边界连续、无重复。

卡片引用：7731/7731 = **100%** 仍有效。

### 四个「人少但判成群聊」的歧义项

靠群特征判的，已列出供复核：

```
qq-293472159  2 人  @全体成员
qq-753778521  2 人  @全体成员
qq-637743526  1 人  @全体成员
qq-633794925  1 人  群公告
```

这些都是**推送/服务号类会话**（公告、尾款提醒、抽奖活动）。
`@全体成员` 在 QQ 里只有群主/管理能用，所以判群是合理的。

### 三个我自己踩的坑

**① 删重复行删掉了卡片引用**

`dedupe_keep_referenced.py` 假设「一组重复里只有一行被卡片引用」。
实际**多行都被引用**（不同卡片指向不同副本）→ 只留一行 → 1314 个引用悬空。

修：`dedupe_safe.py` 只删「没被任何卡引用」的行。
但实测 702 组**全部**都有多行被引用 → 一行都不能删。

**② 最终选择「查询时去重」而不是数据手术**

删行会让卡片悬空；重写 3016 张卡的 `raw_quote_ids` 风险又太高。
所以改成 `recent_for_session` 按 `(ts, text)` 去重 —— 零数据风险，立刻生效。

去重键用 `(ts, text)` 而不是 `text`：同一句话在不同时间说两次是**真实重复**
（刷屏），不该合并。

**③ `cp memory.db` 备份是错的**

SQLite 的 WAL 里可能有已提交但未 checkpoint 的改动。
`cp` 只拷主文件 → 备份可能是**旧版本**（这次踩了：备份里 session 还是旧格式，
恢复时把 1314 行旧格式 session 带了回来）。

正确做法：`sqlite3` 的 `backup()` API，或先 `PRAGMA wal_checkpoint`。

### 不做什么

| 不做 | 理由 |
|---|---|
| 重算 `quote_id` / `event_id` | 要重建 3016 张 Weaviate 对象，风险远大于收益 |
| 删重复行 | 每行都被卡片引用，删了悬空 |
| 重写卡片的 `raw_quote_ids` | 同上，且收益只是省 13% 上下文 |
| 自动判 g/p 不报歧义 | 4 个推送类会话判错了没人知道 |
