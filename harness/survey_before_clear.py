#!/usr/bin/env python3
"""清空前盘点：各库里到底有什么、哪个 namespace 多少量。"""
import base64
import json
import os
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()

# ---------- 1) Neo4j ----------
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def cy(q, params=None):
    stmt = {"statement": q}
    if params:
        stmt["parameters"] = params
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": [stmt]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=180).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


print("=== 1) Neo4j：按 namespace 的节点数 ===")
d = cy("""
MATCH (n) WHERE n.namespace IS NOT NULL
RETURN n.namespace AS ns, count(*) AS n
ORDER BY n DESC
""")
for r in d:
    print(f"  {r['row'][0]:<24}{r['row'][1]:>7}")

d2 = cy("MATCH (n) WHERE n.namespace IS NULL RETURN count(*) AS n")
print(f"  {'（无 namespace 的节点）':<24}{d2[0]['row'][0]:>7}")

print("\n=== 2) Neo4j：边总数 ===")
d3 = cy("MATCH ()-[r]->() RETURN count(*) AS n")
print(f"  {d3[0]['row'][0]}")

# ---------- 2) Weaviate ----------
print("\n=== 3) Weaviate：按 namespace 的卡数 ===")
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


for ns in ("qq-10000000001", "qq-10000000001-v2", "njzq-dingtalk",
           "qq-2751722562", "work"):
    d4 = gql('{ Aggregate { MemoryEvent(where: {path:["namespace"], operator: '
             'Equal, valueText: "' + ns + '"}) { meta { count } } } }')
    cnt = (((d4.get("data") or {}).get("Aggregate") or {})
           .get("MemoryEvent") or [{}])[0].get("meta", {}).get("count")
    print(f"  {ns:<24}{cnt}")

# ---------- 3) SQLite ----------
print("\n=== 4) SQLite（memory.db）各表行数 ===")
db = os.path.join("/mnt/e/PycharmProjects/amarantine/back_end/data", "memory.db")
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
tables = [r[0] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
for t in tables:
    try:
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    except Exception:  # noqa: BLE001
        continue
    if n:
        print(f"  {t:<26}{n:>8}")

print("\n=== 5) SQLite：原文按 namespace ===")
for r in con.execute(
        "SELECT namespace, COUNT(*) FROM raw_quote GROUP BY 1 ORDER BY 2 DESC"):
    print(f"  {r[0]:<24}{r[1]:>8}")

print("\n=== 6) Weaviate：按 namespace 的原文索引 ===")
con.close()

# ---------- 4) 备份 ----------
print("\n=== 7) 已有备份 ===")
bdir = "/mnt/e/PycharmProjects/amarantine/backups"
if os.path.isdir(bdir):
    files = sorted(os.listdir(bdir))[-6:]
    for f in files:
        sz = os.path.getsize(os.path.join(bdir, f)) / 1024 / 1024
        print(f"  {f:<40}{sz:>8.1f} MB")
else:
    print("  （没有 backups 目录）")
