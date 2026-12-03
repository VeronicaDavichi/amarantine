import json
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.alias_from_reply import (
    MAX_QUOTED_LEN,
    extract_vocative,
    _body,
)

raw = open("/tmp/full485.json", encoding="utf-8").read()
data = json.loads(raw[raw.index("{"):])
msgs = data.get("messages") or []

short = []
for m in msgs:
    if not m.get("reply_to"):
        continue
    q = _body(str(m.get("reply_summary") or "")).strip()
    if q and len(q) <= MAX_QUOTED_LEN:
        short.append((m, q))

print(f"引用 {sum(1 for m in msgs if m.get('reply_to'))} 条")
print(f"其中被引用文本 ≤{MAX_QUOTED_LEN} 字的：{len(short)} 条")
print("=" * 72)
for m, q in short:
    v = extract_vocative(q)
    print(f"  quoted={q!r:<24} vocative={v!r}")
    print(f"      by {str(m.get('sender'))[:12]}")

# 也看长句里有呼语开头的（会不会是门槛太严）
print()
print("=" * 72)
print("句首「词+句读」但被长度门槛挡掉的：")
n = 0
for m in msgs:
    if not m.get("reply_to"):
        continue
    q = _body(str(m.get("reply_summary") or "")).strip()
    if not q or len(q) <= MAX_QUOTED_LEN:
        continue
    v = extract_vocative(q[:MAX_QUOTED_LEN])
    if v:
        n += 1
        if n <= 8:
            print(f"  vocative={v!r}  quoted={q[:44]!r}")
print(f"  共 {n} 条")
