#!/usr/bin/env python3
"""语料/库里有没有「引用回复」信息？—— 这个判据的前提。

## 判据（用户给的）

```
A: 球。今天xxx          ← A 用称呼，没 @B
B: [引用 A 那条] 是这样的  ← B 明确引用了 A 的消息
```

这是**高可信**信号：B 主动引用 A 的具体消息 = 「我在回你」。

## 要查

1. 导出语料 JSON 里有没有 reply/quote 字段
2. SQLite raw_quote 有没有存（现在只存 text/role/ts/source/session）
3. QQ 原始库里有没有（`nt_msg.db` 的元素类型里有 reply）
"""
import glob
import json
import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

print("=" * 68)
print("1) 语料 JSON 的消息字段（找 reply/quote/ref 相关）")
print("=" * 68)
seen_fields: dict[str, int] = {}
sample = None
for f in sorted(glob.glob(
        "/mnt/e/PycharmProjects/amarantine/harness/corpus/*/*.json"))[:40]:
    try:
        d = json.load(open(f, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        continue
    for m in (d.get("messages") or [])[:50]:
        for k in m:
            seen_fields[k] = seen_fields.get(k, 0) + 1
        if sample is None and len(m) > 4:
            sample = (f.split("/")[-1], m)
print("  出现过的字段：")
for k, n in sorted(seen_fields.items(), key=lambda kv: -kv[1]):
    mark = "  ← 引用相关" if any(
        x in k.lower() for x in ("reply", "quote", "ref", "src", "origin")) else ""
    print(f"    {k:<16}{n}{mark}")
if sample:
    print(f"\n  样例（{sample[0]}）：")
    print(f"    {json.dumps(sample[1], ensure_ascii=False)[:300]}")

print()
print("=" * 68)
print("2) SQLite raw_quote 的表结构")
print("=" * 68)
import sqlite3  # noqa: E402

from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

s = load_settings_from_project()
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
cols = [r[1] for r in con.execute("PRAGMA table_info(raw_quote)")]
print(f"  列：{cols}")
print(f"  {'← 无引用字段' if not any('reply' in c or 'quote_id' in c and c != 'quote_id' for c in cols) else ''}")

# 原文里有没有「[回复]」「@」这类残留
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
n_reply_mark = 0
n_at = 0
total = 0
for (text,) in con.execute(
        "SELECT text FROM raw_quote WHERE namespace=?", (NS,)):
    total += 1
    t = str(text or "")
    if "[回复" in t or "回复@" in t or "⤷" in t:
        n_reply_mark += 1
    if "@" in t:
        n_at += 1
con.close()
print(f"\n  原文 {total} 条：含『[回复/⤷』标记 {n_reply_mark}，含 @ {n_at}")

print()
print("=" * 68)
print("3) QQ 原始库的 reply 元素类型（加密库，看 plain 副本）")
print("=" * 68)
import base64  # noqa: E402,F401
plain = glob.glob("/mnt/c/Users/EDY/.qq-mcp/plain/nt_msg.db.*.plain.db")
print(f"  plain 副本：{len(plain)} 个")
if plain:
    p = sqlite3.connect(f"file:{sorted(plain)[-1]}?mode=ro", uri=True)
    try:
        tabs = [r[0] for r in p.execute(
            "SELECT name FROM sqlite_master WHERE type='table' LIMIT 40")]
        print(f"  表（前 12）：{tabs[:12]}")
        # 找带 reply 的列
        for t in tabs:
            cs = [r[1] for r in p.execute(f"PRAGMA table_info({t})")]
            hits = [c for c in cs if "reply" in c.lower() or "src" in c.lower()]
            if hits:
                print(f"    {t}: {hits}")
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ {type(exc).__name__}: {exc}")
    p.close()
