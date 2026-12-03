import glob
import json

print(f"{'文件':<26}{'cid':<20}{'发言人数':>8}  判定")
print("-" * 62)
seen = {}
for f in sorted(glob.glob("/mnt/e/PycharmProjects/amarantine/harness/"
                          "corpus/qq-*/qq-*.json")):
    d = json.load(open(f, encoding="utf-8"))
    cid = str(d.get("cid") or "")
    msgs = d.get("messages") or []
    senders = {str(m.get("sender") or m.get("name") or "") for m in msgs}
    senders.discard("")
    if not cid:
        continue
    if cid in seen:
        continue
    kind = "g" if len(senders) >= 3 else "p"
    seen[cid] = (len(senders), kind)
    print(f"{f.split('/')[-1]:<26}{cid:<20}{len(senders):>8}  {kind}")

print(f"\n共 {len(seen)} 个会话")
