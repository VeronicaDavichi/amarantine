#!/usr/bin/env python3
"""清掉写错域（`qq`）的卡片和原文，准备用正确域重灌。"""
import json
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings
from memory.services.weaviate_store import COLLECTION

WRONG = "qq"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


print("=== 1) 各 namespace 卡片数 ===")
for ns in (WRONG, "qq-10000000001-v2", "qq-10000000001"):
    q = ('{ Aggregate { ' + COLLECTION
         + '(where: {path:["namespace"], operator: Equal, valueText: "'
           + ns + '"}) { meta { count } } } }')
    d = gql(q)
    n = (((d.get("data") or {}).get("Aggregate") or {})
         .get(COLLECTION) or [{}])[0].get("meta", {}).get("count")
    print(f"  {ns:<22}{n}")

print("\n=== 2) 清掉 qq 域（写错的那批）===")
q = ('{ Get { ' + COLLECTION
     + '(where: {path:["namespace"], operator: Equal, valueText: "' + WRONG
       + '"}, limit: 500) { event_id } } }')
d = gql(q)
got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
print(f"  待删 {len(got)} 张")
if got:
    where = {"operator": "Equal", "path": ["namespace"], "valueText": WRONG}
    req = urllib.request.Request(
        f"{base}/v1/batch/objects",
        data=json.dumps({"match": {"class": COLLECTION, "where": where}})
        .encode(),
        headers={"Content-Type": "application/json"}, method="DELETE")
    out = json.loads(urllib.request.urlopen(req, timeout=300).read())
    print(f"  删除结果：{out.get('results')}")

print("\n=== 3) 清掉 qq 域写错原文 ===")
con = sqlite3.connect(db_path_from_settings(s))
n_before = con.execute(
    "SELECT count(*) FROM raw_quote WHERE namespace=?", (WRONG,)).fetchone()[0]
cur = con.execute("DELETE FROM raw_quote WHERE namespace=?", (WRONG,))
con.commit()
print(f"  原文 {n_before} 条 → 删除 {cur.rowcount} 条")
con.close()

print("\n=== 4) 确认目标域仍为空（等重灌）===")
for ns in ("qq-10000000001-v2",):
    q = ('{ Aggregate { ' + COLLECTION
         + '(where: {path:["namespace"], operator: Equal, valueText: "'
           + ns + '"}) { meta { count } } } }')
    d = gql(q)
    n = (((d.get("data") or {}).get("Aggregate") or {})
         .get(COLLECTION) or [{}])[0].get("meta", {}).get("count")
    print(f"  {ns}: {n} 张")
