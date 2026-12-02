#!/usr/bin/env python3
"""看重灌进度：卡片数 / 原文数 / 图节点数。"""
import os
import json
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings
from memory.services.weaviate_store import COLLECTION

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
GROUP = "485490399"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


q = ('{ Aggregate { ' + COLLECTION
     + '(where: {operator: And, operands: ['
       '{path:["namespace"], operator: Equal, valueText: "' + NS + '"},'
       '{path:["session_id"], operator: Equal, valueText: '
       '"qq-' + GROUP + '"}]}) { meta { count } } } }')
d = gql(q)
n_cards = (((d.get("data") or {}).get("Aggregate") or {})
           .get(COLLECTION) or [{}])[0].get("meta", {}).get("count")

con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
n_raw = con.execute(
    "SELECT count(*) FROM raw_quote WHERE namespace=? AND session_id=?",
    (NS, f"qq-{GROUP}")).fetchone()[0]
jobs = con.execute(
    "SELECT status, count(*) FROM job WHERE namespace=? GROUP BY status",
    (NS,)).fetchall() if con.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='job'"
    ).fetchone()[0] else []
con.close()

print(f"卡片（qq-{GROUP}）：{n_cards}")
print(f"原文（qq-{GROUP}）：{n_raw}")
if jobs:
    print("job 状态：", dict(jobs))
