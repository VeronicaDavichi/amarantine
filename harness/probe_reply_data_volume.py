#!/usr/bin/env python3
"""引用回复数据到底有多少？—— 决定这个功能值不值得做。

## 判据需要

```
A: 球。今天xxx        B: 【引用 A 这条】是这样的
```

`B 引用了 A 的那条消息` 是唯一强锚点，而它需要 `replyMsgId`。

## 已知

- qq-mcp `dist/messages.js` 有提取：元素 47401=replyMsgId，47413=replySummary
- `export_qq.mjs` 把它**丢了**（语料无 reply、无 msgId）
- SQLite raw_quote 无引用列

## 本脚本

直接查解密的 `nt_msg.db` 副本，数一下带 reply 元素的消息占比。
"""
import glob
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")

PLAIN = "/mnt/c/Users/EDY/.qq-mcp/plain"
cands = sorted(glob.glob(f"{PLAIN}/nt_msg.db.*.plain.db"))
print(f"nt_msg 解密副本：{len(cands)} 个")
if not cands:
    print("✗ 没有副本")
    sys.exit(1)
path = cands[-1]
print(f"用：{path.split('/')[-1]}")

con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
tabs = [r[0] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
print(f"\n表 {len(tabs)} 个，前 20：")
for t in tabs[:20]:
    try:
        n = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
        print(f"  {t:<34}{n}")
    except Exception as exc:  # noqa: BLE001
        print(f"  {t:<34}（读失败 {type(exc).__name__}）")
con.close()
