#!/usr/bin/env python3
"""验证判据：A 用称呼点人（不 @），被点的 B 回应时 @ 了 A → X 可能是 B 的别名。

## 判据（用户给的）

```
A: 球。今天xxx            ← A 用称呼 "球"，没 @ 任何人
B: @A 是这样的blabla      ← B 回应，且 @ 了 A
```

推导：A 在叫「球」，而**回应的是 B**，回应时还 @ 了 A（确认「我在回你」）
→ 「球」可能是 B 的别名。

## 为什么这个信号可信

1. **@ 出现在回应方**，不是称呼方 —— 它标识的是「我在回谁」，不是「我叫谁」
2. A 没用 @ 等现代方式点名 → 用了**自然称呼**，那正是我们要找的别名
3. 双端都有人：说话人 A、回应人 B、称呼 X 三者互相约束

## 本次只验证「能不能提出来 + 噪声多大」，不写库
"""
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.generic_terms import is_generic  # noqa: E402
from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
GEN = set()

con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute(
    "SELECT session_id, ts, text FROM raw_quote WHERE namespace=? "
    "ORDER BY session_id, ts", (NS,)).fetchall()
con.close()
print(f"原文 {len(rows)} 条，域 {NS}")

by_sess: dict[str, list] = defaultdict(list)
for sid, ts, text in rows:
    by_sess[str(sid)].append((str(ts or ""), str(text or "")))


def parse_ts(v: str) -> datetime | None:
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None


#: 从 A 的正文里切出「候选称呼」：句首或标点后的 1–6 字短词，
#: 后面紧跟标点（`。，！？` 或换行）
CALL_RE = re.compile(r"(?:^|[\s。，！？、；\n])([\u4e00-\u9fa5A-Za-z0-9_]{1,6})[。，！？：:！?]")


def body_of(text: str) -> tuple[str, str]:
    sp = parse_speaker(text) or ""
    body = text.split("：", 1)[1] if "：" in text else text
    return sp, body


WINDOW_S = 180
found: list[dict] = []

for sid, items in by_sess.items():
    items.sort()
    for i in range(len(items) - 1):
        ts1, t1 = items[i]
        sp1, body1 = body_of(t1)
        if not sp1:
            continue
        # A 不能 @ 谁（@ 了就说明是显式点名，不是自然称呼）
        if "@" in body1:
            continue
        # 候选称呼
        cands = [m.group(1).strip() for m in CALL_RE.finditer(body1)]
        cands = [c for c in cands if c and not is_generic(c)
                 and not c.isdigit() and len(c) >= 2]
        if not cands:
            continue
        # 找回应：往后最多 3 条内，来自别人且 @ 了 A
        d1 = parse_ts(ts1)
        if not d1:
            continue
        for j in range(i + 1, min(i + 4, len(items))):
            ts2, t2 = items[j]
            sp2, body2 = body_of(t2)
            if not sp2 or sp2 == sp1:
                continue
            d2 = parse_ts(ts2)
            if not d2 or (d2 - d1).total_seconds() > WINDOW_S:
                break
            # 回应方 @ 了 A
            if f"@{sp1}" in body2 or f"@{sp1}" in t2:
                for c in cands:
                    found.append({
                        "session": sid, "ts": ts1, "caller": sp1,
                        "reply_by": sp2, "cand": c,
                        "a": body1[:46], "b": body2[:46],
                    })
                break

print(f"\n候选（称呼→被回应者）：{len(found)} 条")
print("=" * 78)
for f in found[:16]:
    print(f"  {f['ts'][:16]}  称呼={f['cand']!r}  可能属于 {f['reply_by']!r}")
    print(f"    A({f['caller'][:10]})：{f['a']}")
    print(f"    B({f['reply_by'][:10]})：{f['b']}")

print()
print("=" * 78)
print("按 (称呼 → 被回应者) 聚合（重复出现才算证据）")
print("=" * 78)
agg = Counter((f["cand"], f["reply_by"]) for f in found)
for (cand, who), n in agg.most_common(14):
    print(f"  {cand!r:<10} → {who!r:<22}{n} 次")
