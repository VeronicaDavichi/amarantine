#!/usr/bin/env python3
"""核实 065 的前提是否还成立：importance 到底有没有方差。"""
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


values: list[float] = []
emos: list[float] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id importance emotion_intensity } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not rows:
        break
    for r in rows:
        if r.get("importance") is not None:
            values.append(float(r["importance"]))
        if r.get("emotion_intensity") is not None:
            emos.append(float(r["emotion_intensity"]))
    if len(rows) < 500:
        break
    offset += 500

print(f"域 {NS}：{len(values)} 张有 importance")
if values:
    mn, mx = min(values), max(values)
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    print(f"  min={mn:.4f}  max={mx:.4f}  mean={mean:.4f}  var={var:.6f}")
    print(f"  方差为 0？{'是（还是死值）' if var < 1e-9 else '否 —— 已有分布'}")
    dist = Counter(round(v, 2) for v in values)
    print(f"  分布（前 8）：{dict(sorted(dist.items(), key=lambda kv: -kv[1])[:8])}")

if emos:
    mn, mx = min(emos), max(emos)
    mean = sum(emos) / len(emos)
    var = sum((v - mean) ** 2 for v in emos) / len(emos)
    print(f"\nemotion_intensity：{len(emos)} 张")
    print(f"  min={mn:.4f}  max={mx:.4f}  mean={mean:.4f}  var={var:.6f}")
    nonzero = sum(1 for v in emos if v > 0)
    print(f"  非零：{nonzero}（{nonzero/len(emos):.1%}）")
