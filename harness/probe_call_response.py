#!/usr/bin/env python3
"""「苏联球」「希云」在实际语料里怎么出现的？—— 设计前的地面实况。

## 用户的需求

> 有的群里会有人叫苏联球，有的群里会叫我希云，这都是我很早以前的昵称
> 是否可以通过 a用某个名称叫了b，然后b响应了，就认为b可能有这个名称的别名
> 但置信度不要太高，只有反复触发这个过程才拉高置信度

所以要验：**「被叫 → 回应」这个信号在真实数据里长什么样**，
用什么判据能稳定抓到、误报有多少。
"""
import os
import re
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")

con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute(
    "SELECT session_id, ts, text, role FROM raw_quote "
    "WHERE namespace=? ORDER BY session_id, ts", (NS,)).fetchall()
con.close()
print(f"原文 {len(rows)} 条")

# 1) 这两个昵称出现在哪
for kw in ("苏联球", "希云"):
    hits = [r for r in rows if kw in str(r[2] or "")]
    print(f"\n{'='*66}")
    print(f"「{kw}」出现 {len(hits)} 条")
    print("=" * 66)
    for sid, ts, text, role in hits[:8]:
        sp = parse_speaker(str(text or "")) or "?"
        body = str(text).split("：", 1)[1] if "：" in str(text) else str(text)
        print(f"  {str(ts)[:16]} [{sp[:14]}] {body[:56]}")

# 2) 「被叫 → 回应」的通用形态：A 的句子里出现名字 X，
#    紧接着（同一 session、时间差 <= N 秒）B 说话
print()
print("=" * 66)
print("『被叫 → 回应』的通用样本（同一 session，下一条来自别人且 <=60 秒）")
print("=" * 66)
from collections import defaultdict  # noqa: E402

by_sess: dict[str, list] = defaultdict(list)
for sid, ts, text, role in rows:
    by_sess[str(sid)].append((str(ts or ""), str(text or ""), str(role or "")))

import datetime as dt  # noqa: E402


def parse_ts(v: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None


# 找「句子里有 @X 或直呼 X，下一条是 X 本人说的」
samples = []
for sid, items in by_sess.items():
    items.sort()
    for i in range(len(items) - 1):
        ts1, t1, _r1 = items[i]
        ts2, t2, _r2 = items[i + 1]
        sp1 = parse_speaker(t1) or ""
        sp2 = parse_speaker(t2) or ""
        if not sp1 or not sp2 or sp1 == sp2:
            continue
        d1, d2 = parse_ts(ts1), parse_ts(ts2)
        if not d1 or not d2:
            continue
        gap = (d2 - d1).total_seconds()
        if gap < 0 or gap > 60:
            continue
        body1 = t1.split("：", 1)[1] if "：" in t1 else t1
        # A 的句子里点了名（@ 或直接出现对方名）
        named = ("@" in body1 and sp2 in body1) or (sp2 and sp2 in body1)
        if named:
            body2 = t2.split("：", 1)[1] if "：" in t2 else t2
            samples.append((sid, ts1, sp1, body1[:40], sp2, body2[:40], gap))

print(f"  命中 {len(samples)} 对（取前 10）")
for sid, ts, a, b1, b, b2, gap in samples[:10]:
    print(f"    {ts[:16]} {a[:10]}→{b[:10]} 间隔{gap:.0f}s")
    print(f"      A: {b1}")
    print(f"      B: {b2}")
