#!/usr/bin/env python3
"""用 groupBy 拿真实的 per-namespace 卡片数（前面的 where 聚合可能不可靠）。"""
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION

s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    raw = urllib.request.urlopen(req, timeout=300).read()
    d = json.loads(raw)
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:300])
        return {}
    return d


print("=== 真实分布（groupBy namespace）===")
d = gql('{ Aggregate { ' + COLLECTION
        + '(groupBy: ["namespace"]) { groupedBy { value } meta { count } } '
          '} }')
rows = (((d.get("data") or {}).get("Aggregate") or {})
        .get(COLLECTION) or [])
total = 0
for r in rows:
    val = (r.get("groupedBy") or {}).get("value")
    n = r.get("meta", {}).get("count", 0)
    total += n
    print(f"  {str(val):<24}{n}")
print(f"  合计 {total}")

print("\n=== 不带 where 的总数 ===")
d2 = gql('{ Aggregate { ' + COLLECTION + ' { meta { count } } } }')
print("  ", (((d2.get("data") or {}).get("Aggregate") or {})
             .get(COLLECTION) or [{}])[0].get("meta", {}).get("count"))
