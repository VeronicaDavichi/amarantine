#!/usr/bin/env python3
"""评估「同义去重」的风险：先看清重复到底长什么样。

## 要回答

1. 现在有多少条边、多少个「同主体同谓词」组
2. 组内的 state 是「真重复」还是「不同侧面/不同时间」
3. 如果去重，会丢什么
"""
import os
import base64
import json
import sys
import urllib.request
from collections import defaultdict

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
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
    if d.get("errors"):
        return {"__error__": str(d["errors"])[:200]}
    return d["results"][0]["data"]


rows = cy("""
MATCH (p)-[r:EXTENDS]->(sat:Satellite)
WHERE p.namespace = $ns
RETURN p.name AS subj, r.predicate AS pred, sat.name AS sat,
       sat.state AS state, r.reliability AS reli
ORDER BY subj, pred, reli DESC
""", {"ns": NS})
if isinstance(rows, dict):
    print("ERR", rows)
    raise SystemExit(1)

print("=" * 68)
print(f"共 {len(rows)} 条 EXTENDS 边")
print("=" * 68)

groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
for row in rows:
    subj, pred, sat, state, reli = row["row"]
    groups[(subj, pred)].append({
        "sat": sat, "state": state, "reli": reli,
    })

multi = {k: v for k, v in groups.items() if len(v) > 1}
print(f"\n「同主体同谓词」有多条边的组：{len(multi)} 个")
for (subj, pred), items in sorted(multi.items()):
    print(f"\n  ({subj}) --{pred}--> {len(items)} 条：")
    for it in items:
        print(f"      {it['sat']!r:<16}state={it['state']!r:<30}"
              f"reli={it['reli']}")

print()
print("=" * 68)
print("如果「合并同谓词组」会丢什么？")
print("=" * 68)
for (subj, pred), items in sorted(multi.items()):
    states = [str(it["state"] or "") for it in items]
    uniq = set(states)
    print(f"\n  ({subj}) --{pred}-->  {len(items)} 条，{len(uniq)} 种不同 state")
    if len(uniq) == len(items):
        print("    → state 各不相同：**合并会丢信息**")
    else:
        print("    → 有完全相同的 state：可安全合并那些")
    for st in sorted(uniq):
        print(f"       · {st!r}")
