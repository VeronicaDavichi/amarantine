import json
import sys

sys.stdout.reconfigure(encoding="utf-8")

raw = open("/tmp/raw200.json", encoding="utf-8").read()
# 导出脚本前面会打「时间窗 / 可用工具」日志，从第一个 { 起才是 JSON
d = json.loads(raw[raw.index('{'):])
msgs = d.get("messages") or []
print(f"消息 {len(msgs)} 条")

by_id = {str(m.get("msgId")): m for m in msgs}
reply = []
for m in msgs:
    for s in (m.get("segments") or []):
        if s.get("type") == "reply":
            reply.append((m, s))
            break

print(f"带引用的 {len(reply)} 条（{len(reply)/len(msgs):.1%}）")
print("=" * 76)
for m, s in reply[:14]:
    tgt_id = s.get("replyMsgId")
    tgt = by_id.get(str(tgt_id))
    print(f"引用者：{m.get('senderName')}")
    print(f"  引用MsgId: {tgt_id}  在同页:{'是' if tgt else '否'}")
    print(f"  replySummary: {str(s.get('replySummary'))[:44]}")
    print(f"  本条正文: {str(m.get('text'))[:60]!r}")
    if tgt:
        print(f"  被引用者: {tgt.get('senderName')}"
              f"  原文: {str(tgt.get('text'))[:44]!r}")
    print()

print("=" * 76)
print("统计：引用者 != 被引用者 的比例")
diff = same = unknown = 0
for m, s in reply:
    tgt = by_id.get(str(s.get("replyMsgId")))
    if not tgt:
        unknown += 1
        continue
    if tgt.get("senderName") != m.get("senderName"):
        diff += 1
    else:
        same += 1
print(f"  被引用者不同 {diff}，相同 {same}，不在本页 {unknown}")
