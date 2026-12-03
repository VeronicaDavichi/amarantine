#!/usr/bin/env python3
"""验证回填的 actions（直接拉取，不用数组比较）。"""
import os
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION, decode_actions

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q: str) -> dict:
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


rows: list[dict] = []
offset = 0
while len(rows) < 400:
    d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + NS + '"}, limit: 200, offset: ' + str(offset) + ') '
            '{ event_id summary actions } } }')
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 200:
        break
    offset += 200

with_actions = [r for r in rows if r.get("actions")]
with_sub = [r for r in with_actions
            if any(a.get("subject") for a in decode_actions(r.get("actions")))]
print(f"抽样 {len(rows)} 张：")
print(f"  有 actions：{len(with_actions)}")
print(f"  其中有 subject：{len(with_sub)}")

print("\n=== 样例 ===")
for r in with_actions[:5]:
    acts = decode_actions(r.get("actions"))
    print(f"\n  {r['event_id']} | {str(r.get('summary'))[:40]}")
    for a in acts:
        print(f"    verb={a['verb']!r:<10} subject={a['subject']!r:<12} "
              f"patient={a['patient']!r:<10} primary={a['primary']}")

print("\n=== 判定 ===")
if with_sub:
    print(f"  ✓ 回填正确（{len(with_sub)}/{len(with_actions)} 有 subject）")
else:
    print("  ✗ 没有 subject")
