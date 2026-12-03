#!/usr/bin/env python3
"""判定每个 session 是群（g）还是单聊（p），并给出迁移后的目标身份。

## 判据

QQ 群号与个人号数字形态相同，没有统一前缀。用**发言人数**判：
- 群里有很多不同 speaker
- 单聊只有 2 个 speaker

辅助判据：原文里出现「邀请你加入大群」「群主」「管理」等群特征词。
"""
import re
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

NS = "qq-505456846-v2"
s = load_settings_from_project()
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)

# 群特征词
GROUP_HINTS = ("邀请你加入", "群主", "管理员", "加入大群", "群公告", "群成员")

rows = con.execute(
    "SELECT session_id, text FROM raw_quote WHERE namespace=?", (NS,)
).fetchall()

per_sess: dict[str, dict] = {}
for sid, text in rows:
    sid = str(sid)
    d = per_sess.setdefault(sid, {"speakers": Counter(), "hints": 0})
    sp = parse_speaker(text or "")
    if sp:
        d["speakers"][sp] += 1
    if any(h in (text or "") for h in GROUP_HINTS):
        d["hints"] += 1
con.close()


def base_of(sid: str) -> str:
    return sid.split("#")[0]


def num_of(sid: str) -> str:
    m = re.search(r"(\d+)$", base_of(sid))
    return m.group(1) if m else ""


# 合并到 base 后再统计（#wN 是同一个会话的分片）
merged: dict[str, dict] = {}
for sid, d in per_sess.items():
    b = base_of(sid)
    m = merged.setdefault(b, {"speakers": Counter(), "hints": 0, "rows": 0})
    m["speakers"].update(d["speakers"])
    m["hints"] += d["hints"]
    m["rows"] += 1

print("=" * 74)
print(f"{'会话（合并后）':<24}{'条数':>6}{'发言人数':>8}{'群特征':>7}  判定")
print("=" * 74)
verdict: dict[str, str] = {}
for b, d in sorted(merged.items(), key=lambda kv: -kv[1]["rows"]):
    n_sp = len(d["speakers"])
    num = num_of(b)
    if not num:
        kind = "skip"     # probe-test 之类
    elif n_sp >= 3 or d["hints"] >= 2:
        kind = "g"
    elif n_sp <= 2:
        kind = "p"
    else:
        kind = "p"
    verdict[b] = kind
    new = f"qq-{kind}-{num}" if kind in ("g", "p") else "（跳过）"
    print(f"{b:<24}{d['rows']:>6}{n_sp:>8}{d['hints']:>7}  "
          f"{kind}  → {new}")

print()
print("=" * 74)
print("迁移映射（旧 → 新）")
print("=" * 74)
for b in sorted(verdict):
    kind = verdict[b]
    num = num_of(b)
    if kind not in ("g", "p"):
        print(f"  {b:<26}→（保持不动）")
        continue
    print(f"  {b + '#w*': <26}→ qq-{kind}-{num}")
