#!/usr/bin/env python3
"""确认 Weaviate 里各 session 现在有多少卡（用户要求删「其他群内容」）。"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


cnt: Counter = Counter()
offset = 0
while True:
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not rows:
        break
    for r in rows:
        cnt[str(r.get("session_id"))] += 1
    if len(rows) < 500:
        break
    offset += 500

print(f"域 {NS} 卡片按 session：")
for sid, n in cnt.most_common():
    tag = "（目标群）" if "485490399" in sid else ""
    print(f"  {sid:<26}{n:>6}{tag}")
print(f"\n合计 {sum(cnt.values())}")
others = {k: v for k, v in cnt.items() if "485490399" not in k}
print(f"\n非目标群的卡：{sum(others.values())} 张 {others if others else '（无，无需删）'}")
