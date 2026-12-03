#!/usr/bin/env python3
"""那 1098 张「新建」的卡到底在哪？按 ingested_at 看最近写入。"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:200])
        return []
    return d["results"] if "results" in d else d


def get_all(ns):
    rows, offset = [], 0
    while True:
        q = ('{ Get { MemoryEvent'
             + f'(where: {{path:["namespace"], operator: Equal, '
               f'valueText: "{ns}"}}, limit: 500, offset: {offset}) '
             + "{ event_id session_id ingested_at date_start } } }")
        d = gql(q)
        got = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
        if not got:
            break
        rows.extend(got)
        if len(got) < 500:
            break
        offset += 500
    return rows


for ns in ("qq-10000000001-v2",):
    rows = get_all(ns)
    print(f"{ns}：{len(rows)} 张")
    by_ing = Counter(str(r.get("ingested_at"))[:16] for r in rows)
    print("  最近 ingested_at（前 6）：")
    for t, n in sorted(by_ing.items(), reverse=True)[:6]:
        print(f"    {t}  {n}")
    by_sess = Counter(str(r.get("session_id")) for r in rows)
    print("  session 前 6：")
    for sid, n in by_sess.most_common(6):
        print(f"    {sid:<24}{n}")
