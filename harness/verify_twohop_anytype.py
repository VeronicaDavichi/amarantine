#!/usr/bin/env python3
"""验证两跳不再区分节点类型后的效果。"""
import os
import sys
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.two_hop import expand_two_hops
from memory.services.local_paths import load_settings_from_project

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()

# 取几张真实卡当种子
import base64
import json
import urllib.request

auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def cy(q, params=None):
    st = {"statement": q}
    if params:
        st["parameters"] = params
    req = urllib.request.Request(
        "http://127.0.0.1:7474/db/neo4j/tx/commit",
        data=json.dumps({"statements": [st]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    return d["results"][0]["data"]


seeds = [r["row"][0] for r in cy(
    "MATCH (e:Event {namespace:$ns}) WHERE e.time_start IS NOT NULL "
    "RETURN e.event_id LIMIT 3", {"ns": NS})]
print(f"种子：{seeds}\n")

r = expand_two_hops(seeds, NS, settings=s, total=20)
print(f"error={r.error}  neighbors={r.neighbors}  hits={len(r.hits)}")

print(f"\n{'事件':<20}{'via':>5}  经过的节点类型/关系")
print("-" * 72)
for h in r.hits[:8]:
    labs = []
    for p in h.paths:
        labs.append(f"{p.node}:[{p.from_seed}→{p.to_target}]")
    print(f"{h.event_id:<20}{h.via_count:>5}  {'; '.join(labs)[:52]}")

# 统计经过的关系类型
rel = Counter()
for h in r.hits:
    for p in h.paths:
        rel[f"{p.from_seed}->{p.to_target}"] += 1
print(f"\n经过的关系类型分布：{dict(rel.most_common(8))}")
