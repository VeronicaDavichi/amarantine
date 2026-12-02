#!/usr/bin/env python3
"""核对：qq-485490399 的语料条数 vs raw_quote 条数。

## 为什么这是前置条件

用户选了「原文也清」。如果语料覆盖不全，清掉原文就永久丢数据。
必须先算清差多少，再决定能否执行。
"""
import os
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

GROUP = "485490399"
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
ROOT = Path("/mnt/e/PycharmProjects/amarantine/harness/corpus")
s = load_settings_from_project()

print("=" * 62)
print(f"1) 语料里 {GROUP} 的条数（所有语料目录）")
print("=" * 62)
corpus_total = 0
seen_msgs: set[str] = set()
for d in sorted(ROOT.glob("qq*")):
    f = d / f"qq-{GROUP}.json"
    if not f.exists():
        continue
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"  {d.name:<22} 读取失败 {exc}")
        continue
    msgs = doc.get("messages") if isinstance(doc, dict) else doc
    if not isinstance(msgs, list):
        msgs = []
    n = len(msgs)
    corpus_total += n
    # 用内容指纹去重（不同批次可能重叠）
    for m in msgs:
        key = str((m.get("time") or m.get("ts") or "", m.get("sender") or "",
                   str(m.get("text") or "")[:120]))
        seen_msgs.add(key)
    print(f"  {d.name:<22}{n:>7} 条  ({f.stat().st_size/1024:.0f} KB)")

print(f"\n  合计（含重叠）：{corpus_total} 条")
print(f"  去重后：{len(seen_msgs)} 条")

print()
print("=" * 62)
print(f"2) raw_quote 里 {GROUP} 的条数")
print("=" * 62)
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
n_raw = con.execute(
    "SELECT count(*) FROM raw_quote WHERE namespace=? AND session_id=?",
    (NS, f"qq-{GROUP}")).fetchone()[0]
print(f"  raw_quote：{n_raw} 条")

# 按 source 拆
srcs = con.execute(
    "SELECT source, count(*) FROM raw_quote WHERE namespace=? AND session_id=? "
    "GROUP BY source ORDER BY count(*) DESC", (NS, f"qq-{GROUP}")).fetchall()
print("  按 source：")
for src, n in srcs:
    print(f"    {str(src):<16}{n:>7} 条")

# 按日期跨度
rng = con.execute(
    "SELECT min(ts), max(ts) FROM raw_quote WHERE namespace=? AND session_id=?",
    (NS, f"qq-{GROUP}")).fetchone()
print(f"  时间跨度：{rng[0]} .. {rng[1]}")
con.close()

print()
print("=" * 62)
print("3) 判定")
print("=" * 62)
if len(seen_msgs) >= n_raw:
    print(f"  ✓ 语料去重 {len(seen_msgs)} ≥ raw_quote {n_raw}"
          f" —— **可以安全清原文**")
else:
    gap = n_raw - len(seen_msgs)
    print(f"  ✗ 语料去重 {len(seen_msgs)} < raw_quote {n_raw}"
          f" —— 差 {gap} 条（{gap/n_raw:.1%}）")
    print("  → 清原文会丢这 %d 条，**不该清**；或先补导语料" % gap)
