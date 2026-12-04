#!/usr/bin/env python3
"""T6-f 端到端验证：语料 → turn → 证据 → 累积表（不重灌、不产卡）。

只走「解析 + 抽取 + 记录」三步，验证链路通，并展示自动累积的结果。
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/harness")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.alias_from_reply import (  # noqa: E402
    collect_evidence,
    collect_mention_evidence,
)
from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import (  # noqa: E402
    load_settings_from_project,
)
from memory.services.alias_reply_store import AliasReplyStore  # noqa: E402

FILES = [
    "/tmp/full485.json", "/tmp/full718681618.json", "/tmp/full851929283.json",
    "/tmp/full860617936.json", "/tmp/full876081394.json",
]

#: 记忆域**只从环境/配置读**，不写号码字面量 ——
#: `harness/scrub_privacy.py --apply` 会把真实群号改写成占位符，
#: 写死的字面量会让守卫测试反复报警（踩过多次）。
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
msgs = []
seen = set()
with_cite = 0
for f in FILES:
    raw = open(f, encoding="utf-8").read()
    d = json.loads(raw[raw.index("{"):])
    for m in d.get("messages") or []:
        mid = m.get("msg_id")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        if m.get("reply_to"):
            with_cite += 1
        msgs.append({
            "msg_id": mid,
            "ts": m.get("ts"),
            "sender": parse_speaker(str(m.get("text") or "")) or m.get("sender"),
            "text": str(m.get("text") or ""),
            "reply_to": m.get("reply_to"),
            "reply_summary": m.get("reply_summary"),
        })

print(f"语料消息 {len(msgs)} 条，带引用 {with_cite} 条")

ev = collect_evidence(msgs) + collect_mention_evidence(msgs)
print(f"抽到证据 {len(ev)} 条")
print("  按来源：", dict(Counter(e.source for e in ev)))
print("  按候选：", dict(Counter(e.alias for e in ev)))

store = AliasReplyStore.from_settings()
added = store.record(NS, ev)
print(f"\n累积表写入：新增 {added} 条，累计 {store.total(NS)} 条")
for p in store.pairs(NS):
    print(f"  {p.alias!r:<14}→ {p.canonical!r:<22}{p.count} 次")
