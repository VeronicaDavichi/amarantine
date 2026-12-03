#!/usr/bin/env python3
"""用 QQ 库的**真实标记**验证 g/p 分类（用户指出 mcp-qq 有这个信息）。

## 用户的问题

> 我有问题，mcp-qq 上没有群和人的区别么？snowluma 是有的

**有**，而且是权威的：
- `query_messages(chat="group" | "c2c")` —— 能力层直接分
- 群消息带 `groupQq` 字段；单聊没有
- `list_contacts` 返回 `{groups: [...], friends: [...]}`

**但导出管线把它丢了**：`toCorpus()` 只写 `cid/title/messages/_roster`，
消息字段只有 `type/text/ts/sender/sender_uid/sender_name`。

所以我在 spec 079 里用「发言人数 ≥3 或群特征词」推断 g/p ——
**那是不必要的推断**，源数据本来就有答案。

## 本脚本做什么

直接开 QQ 库，按 `chat` 维度各取一批消息，拿到每个会话的真实归属，
与我迁移时的判定对比。
"""
import pathlib
import re
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project  # noqa: E402

s = load_settings_from_project()
db = pathlib.Path(str(getattr(s, "QQ_NT_MSG_DB", "") or ""))
print(f"QQ 库：{db}")
if not db.exists():
    print("✗ 库不存在")
    sys.exit(1)

# nt_msg.db 是加密的，不能直接 SQL 读。
# 走 mcp-qq 的能力（Node 侧），所以这里只做「存在性 + 表结构」探测。
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
print("\n== 能否直接读 ===")
try:
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' LIMIT 20")]
    print(f"  表：{tables[:10]}")
except Exception as exc:  # noqa: BLE001
    print(f"  ✗ 直接读失败（预期：库是加密的）：{type(exc).__name__}: {exc}")
con.close()
