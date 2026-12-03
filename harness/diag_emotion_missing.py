#!/usr/bin/env python3
"""查：为什么 848 张卡没有 emotion_intensity？

## 假设逐个验证

H1. 字段真的缺失（None），不是 0
H2. 某条写入路径没传 `emotion_intensity`
H3. 那批 `label_emotions_batch` 返回空/条数不匹配
H4. 那些卡的时间段/来源不同
"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION

s = load_settings_from_project()
NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


rows: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id emotion_intensity importance "
           "ingested_at session_id time_source } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

print(f"总数 {len(rows)}")

print("\n=== H1：字段是 None 还是 0 ===")
none_n = sum(1 for r in rows if r.get("emotion_intensity") is None)
zero_n = sum(1 for r in rows if r.get("emotion_intensity") == 0)
pos_n = sum(1 for r in rows if (r.get("emotion_intensity") or 0) > 0)
print(f"  None：{none_n}   0：{zero_n}   >0：{pos_n}")

if none_n:
    print("\n=== H4：缺字段的卡有什么共同点 ===")
    missing = [r for r in rows if r.get("emotion_intensity") is None]
    have = [r for r in rows if r.get("emotion_intensity") is not None]

    print("  按 time_source：")
    print("    缺：", dict(Counter(str(r.get("time_source")) for r in missing)))
    print("    有：", dict(Counter(str(r.get("time_source")) for r in have)))

    print("  按 session（前 5）：")
    for sid, n in Counter(str(r.get("session_id")) for r in missing).most_common(5):
        print(f"    缺 {sid:<22}{n}")

    print("  importance 分布：")
    print("    缺：", dict(Counter(round(float(r.get("importance") or 0), 2)
                                for r in missing).most_common(4)))
    print("    有：", dict(Counter(round(float(r.get("importance") or 0), 2)
                                for r in have).most_common(4)))

    print("  ingested_at 范围：")
    ts_m = sorted(str(r.get("ingested_at")) for r in missing)
    ts_h = sorted(str(r.get("ingested_at")) for r in have)
    print(f"    缺：{ts_m[0][:19]} .. {ts_m[-1][:19]}")
    print(f"    有：{ts_h[0][:19]} .. {ts_h[-1][:19]}")
