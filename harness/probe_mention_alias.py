#!/usr/bin/env python3
"""统计「@账号 + 紧邻称呼」模式（用户给的 100% 判据）。

## 样本

```
我是给AI大人散热的工程师，智械了别杀我：@Valhalla 加雷斯，看看你的
                                        ↑账号      ↑称呼
```

同一句话里 @ 了账号 X，又用称呼 Y 叫他 → **Y 是 X 的别名**。

## 为什么这比「引用回应」强

- 引用回应：只能说明「B 回了 A 那条」，还要猜 A 在叫谁（我实测 3 条里 2 条是噪声）
- @+称呼：**同一条消息内**把账号和称呼并排放，是显式绑定
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

FILES = [
    "/tmp/full485.json", "/tmp/full718681618.json", "/tmp/full851929283.json",
    "/tmp/full860617936.json", "/tmp/full876081394.json",
    "/tmp/full1029509055.json",
]

msgs: list[dict] = []
seen: set[str] = set()
for f in FILES:
    try:
        raw = open(f, encoding="utf-8").read()
        data = json.loads(raw[raw.index("{"):])
    except Exception:  # noqa: BLE001
        continue
    for m in data.get("messages") or []:
        mid = m.get("msg_id") or m.get("msgId")
        if mid and str(mid) in seen:
            continue
        if mid:
            seen.add(str(mid))
        msgs.append(m)

print(f"消息 {len(msgs)} 条")

#: `@名字` 后面紧跟「称呼 + 句读」
#: 允许 @ 后面有空白，称呼 1–6 字，后面跟 ，。！？空格
PAT = re.compile(
    r"@([^\s@，。！？:：]{1,24})"      # @账号
    r"[\s\u3000]*"
    r"([\u4e00-\u9fa5A-Za-z0-9_]{1,6})"   # 紧邻的称呼
    r"\s*[，。！？,]"                       # 后面是句读
)

from memory.core.alias_from_reply import _looks_like_name

hits: list[tuple[str, str, str, str]] = []
for m in msgs:
    text = str(m.get("text") or "")
    if "@" not in text:
        continue
    for mt in PAT.finditer(text):
        at_name, voc = mt.group(1).strip(), mt.group(2).strip()
        if at_name == voc:
            continue
        # **必须像名字** —— 否则 `@Valhalla 不是` 这种句子延续会被当成称呼
        if not _looks_like_name(voc):
            continue
        hits.append((at_name, voc, str(m.get("sender") or ""),
                     str(m.get("ts") or "")))

print(f"\n『@账号 + 紧邻称呼』命中 {len(hits)} 条")
print("=" * 76)
for at_name, voc, sender, ts in hits[:30]:
    print(f"  @{at_name:<22} 称呼={voc!r:<10} by {sender[:14]}  {ts[:10]}")

print()
print("=" * 76)
print("聚合：同一对出现 ≥2 次（更可信）")
print("=" * 76)
agg = Counter((a, v) for a, v, _s, _t in hits)
multi = [(k, n) for k, n in agg.items() if n >= 2]
print(f"  全部 {len(agg)} 对，其中 ≥2 次 {len(multi)} 对")
for (a, v), n in sorted(multi, key=lambda x: -x[1])[:20]:
    print(f"    @{a:<22} → {v!r:<14}{n} 次")

print()
print("=" * 76)
print("用户给的那条样本是否命中")
print("=" * 76)
for m in msgs:
    t = str(m.get("text") or "")
    if "加雷斯" in t:
        print(f"  sender={m.get('sender')!r}")
        print(f"  text={t[:90]!r}")
        got = [mt.groups() for mt in PAT.finditer(t)]
        print(f"  正则结果={got}")
