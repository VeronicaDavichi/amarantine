import json
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.alias_from_reply import collect_evidence

raw = open("/tmp/b900.json", encoding="utf-8").read()
data = json.loads(raw[raw.index("{"):])
msgs = data.get("messages") or []
for m in msgs:
    if "msg_id" not in m and "msgId" in m:
        m["msg_id"] = m.get("msgId")

ev = collect_evidence(msgs)
print(f"证据 {len(ev)} 条：")
for e in ev:
    print(f"  alias={e.alias!r}  canonical={e.canonical!r}")
    print(f"    caller={e.caller!r}  ts={e.ts[:19]}")
    print(f"    quoted={e.quoted_text!r}")
    print()

# 也看看所有带引用的消息长什么样
print("=" * 70)
print("所有带引用的消息（引用文本 + 本句）")
print("=" * 70)
n = 0
for m in msgs:
    if not m.get("reply_to"):
        continue
    n += 1
    if n > 22:
        break
    print(f"  [{str(m.get('sender'))[:10]}] quoted={str(m.get('reply_summary'))[:40]!r}")
    print(f"       own={str(m.get('text'))[:48]!r}")
