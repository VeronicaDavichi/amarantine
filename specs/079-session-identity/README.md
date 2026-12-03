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
> 如 `qq-p-10000000001`、`qq-g-485490399`，用这样的方式，可以看到前文导入/说的语句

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
| D1 | 用户给的两个例子 | ✅ `qq-g-485490399` / `qq-p-10000000001` |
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

## 修正：会话类型用源数据的权威标记，不靠启发式猜

### 用户的指正

> 我有问题，mcp-qq 上没有群和人的区别么？snowluma 是有的

**有，而且我该用它。** 三层权威来源：

| 层 | 标记 |
|---|---|
| 能力层 | `query_messages(chat="group" \| "c2c")` |
| 消息层 | 群消息带 `groupQq`，单聊没有 |
| **库层** | `group_info.db` 的 `group_list`（**106 个群**，离线可读） |

我原来用「发言人数 ≥3 或群特征词」推断。**实测错了一个**：

```
758463179  →  权威：是群（在 group_list 里）
              我的判定：单聊（1 个发言人、无群特征词）
```

而这正是我自己在迁移报告里标为「有歧义，请复核」的那种。**用户一句
「mcp-qq 有区别」就把我给问倒了。**

### 根因：导出管线把类型丢了

```js
// export_qq.mjs 原来
function toCorpus(messages, { cid, title }) {
  return { cid, title, messages: out, _roster: [...roster] };  // ← 类型丢了
}
```

下游 `seed_qq.py` 拿不到类型，只能猜。

### 修法

1. **`toCorpus()` 记录 `chat` 字段**（`"group"` / `"c2c"`，未知为 `null`），
   三个调用点都传
2. **`classify_session_kind.py` 用权威群列表**：
   `authoritative_group_codes()` 读 `group_info.db` 的 `group_list`
3. **`seed_qq.py` 优先级**：
   - 语料 `chat` 字段
   - 权威 `group_list`
   - 都没有 → 回退启发式，**并打警告**（不静默猜）
4. **修正存量**：`qq-p-758463179` → `qq-g-758463179`（3 行）

### 一个 SQL 陷阱

`group_list` 的列名是**数字**（NTQQ 原始 schema）：

```python
# 错：60001 被当成数值字面量 → 返回一列 60001，不是群号
con.execute("SELECT 60001 FROM group_list")

# 对：加双引号
con.execute('SELECT "60001" FROM group_list')
```

我第一次就是这么查的，得出「权威群号 0 个」，差点以为群列表是空的。

### 修正后的对照（12 个会话）

```
权威群列表 106 个，我的判定 12 个中 11 个对、1 个错（758463179）
修正后：12/12 全部一致
```

### 顺带彻底解决一个循环

`scrub_privacy.py --apply`（提交前必跑）会把真实群号改写成占位符
`qq-10000000001`。只要脚本里写着 `NS = "qq-..."`：

1. scrub 改成占位符
2. 下次跑脚本 → 查错域 → 返回 0
3. 守卫报警 → 我改回 → 又被 scrub 改 → **无限循环**

这次把 **14 个脚本**的字面量 NS 全部改成「只从 `MEMORY_NAMESPACE`
环境变量 / `Settings` 读，不留默认号码」。scrub 无事可改，守卫也不再响。
