#!/usr/bin/env python3
"""清点：当前域里有哪些群（session_id），各多少原文/卡片。"""
import os
import base64
import json
import sqlite3
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings
from memory.services.weaviate_store import COLLECTION

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


print("=" * 66)
print("1) 原文（raw_quote）按 session 分布")
print("=" * 66)
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute(
    "SELECT session_id, count(*) FROM raw_quote WHERE namespace=? "
    "GROUP BY session_id ORDER BY count(*) DESC", (NS,)).fetchall()
print(f"  {len(rows)} 个 session，共 {sum(r[1] for r in rows)} 条原文：")
for sid, n in rows[:20]:
    print(f"    {str(sid):<28}{n:>7} 条")

print()
print("=" * 66)
print("2) 卡片（Weaviate）按 session 分布")
print("=" * 66)
cards: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    cards.extend(got)
    if len(got) < 500:
        break
    offset += 500
cnt = Counter(str(c.get("session_id") or "(空)") for c in cards)
print(f"  {len(cards)} 张卡，按 session：")
for sid, n in cnt.most_common(20):
    print(f"    {sid:<28}{n:>7} 张")

con.close()
