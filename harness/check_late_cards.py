#!/usr/bin/env python3
"""查：这个域里有没有「晚于群聊数据截止日」的卡（可能是别的会话写进来的）。"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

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
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id date_start summary } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

print(f"总数 {len(rows)}")
by_day = Counter(str(r.get("date_start"))[:10] for r in rows)
print("\n=== 按 date_start ===")
for day, n in sorted(by_day.items()):
    print(f"  {day}  {n}")

late = [r for r in rows if str(r.get("date_start"))[:10] >= "2026-11-18"]
print(f"\n=== 晚于 11-17（群聊数据截止）的卡：{len(late)} 张 ===")
for r in late[:10]:
    print(f"  {str(r.get('date_start'))[:10]} session={r.get('session_id')!r}")
    print(f"    {str(r.get('summary'))[:68]}")
