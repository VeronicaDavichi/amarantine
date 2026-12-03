#!/usr/bin/env python3
"""导出某个 namespace 的图到 JSON（清空前的回滚备份）。

## 为什么用 Cypher 导出而不是 neo4j-admin dump

`neo4j-admin database dump` **要求数据库停止**（实测报
`The database is in use. Stop database`）。而只清一个 namespace
不值得停整库 —— 所以用 Cypher 分批导出。

## 导出什么

- 节点：`(n {namespace: X})` 的全部标签 + 属性
- 边：两端都在该 namespace 内的全部边 + 属性
- 另外记录「无 namespace 的节点」数量（那些不归任何域，不动）

## 格式

```json
{"namespace": "...", "exported_at": "...",
 "nodes": [{"labels": [...], "props": {...}}],
 "edges": [{"type": "...", "start": {...}, "end": {...}, "props": {...}}]}
```

边的两端用 `(labels, 主键)` 表示，回滚时按属性 MERGE。
"""
from __future__ import annotations

import base64
import glob
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

NS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get(
    "MEMORY_NAMESPACE", "qq-10000000001-v2")
OUT_DIR = "/mnt/e/PycharmProjects/amarantine/backups"

s = load_settings_from_project()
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
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:500])
    return d["results"][0]["data"]


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    now = datetime.now(timezone(timedelta(hours=8)))

    print(f"=== 导出 namespace: {NS} ===")

    # ---------- 节点 ----------
    nodes: list[dict] = []
    skip = 0
    while True:
        rows = cy("""
        MATCH (n) WHERE n.namespace = $ns
        RETURN labels(n) AS labels, properties(n) AS props
        SKIP $skip LIMIT 1000
        """, {"ns": NS, "skip": skip})
        if not rows:
            break
        for r in rows:
            nodes.append({"labels": r["row"][0], "props": r["row"][1]})
        skip += len(rows)
        print(f"  节点 {skip}...", end="\r")
        if len(rows) < 1000:
            break
    print(f"  节点 {len(nodes)} 个")

    # ---------- 边 ----------
    edges: list[dict] = []
    skip = 0
    while True:
        rows = cy("""
        MATCH (a)-[r]->(b)
        WHERE a.namespace = $ns AND b.namespace = $ns
        RETURN type(r) AS type,
               labels(a) AS la, properties(a) AS pa,
               labels(b) AS lb, properties(b) AS pb,
               properties(r) AS pr
        SKIP $skip LIMIT 1000
        """, {"ns": NS, "skip": skip})
        if not rows:
            break
        for r in rows:
            edges.append({
                "type": r["row"][0],
                "start": {"labels": r["row"][1], "props": r["row"][2]},
                "end": {"labels": r["row"][3], "props": r["row"][4]},
                "props": r["row"][5],
            })
        skip += len(rows)
        print(f"  边 {skip}...", end="\r")
        if len(rows) < 1000:
            break
    print(f"  边 {len(edges)} 条")

    # ---------- 不归域内的节点（不动，只记录） ----------
    orphan = cy("MATCH (n) WHERE n.namespace IS NULL RETURN count(n) AS n")
    print(f"  无 namespace 节点（不动）：{orphan[0]['row'][0]}")

    payload = {
        "namespace": NS,
        "exported_at": now.isoformat(timespec="seconds"),
        "nodes": nodes,
        "edges": edges,
        "orphan_count": orphan[0]["row"][0],
    }
    ts = now.strftime("%Y%m%d-%H%M%S")
    safe = NS.replace("/", "_")
    path = os.path.join(OUT_DIR, f"graph-{safe}-{ts}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    size_mb = os.path.getsize(path) / 1024 / 1024
    print(f"\n写出 {path}（{size_mb:.1f} MB）")

    # ---------- 自校验：读回来数一遍 ----------
    with open(path, encoding="utf-8") as f:
        back = json.load(f)
    assert len(back["nodes"]) == len(nodes), "节点数不符"
    assert len(back["edges"]) == len(edges), "边数不符"
    print(f"✓ 回读校验：{len(back['nodes'])} 节点 / {len(back['edges'])} 边")

    # ---------- 保留最近 3 份，防占满磁盘 ----------
    pattern = os.path.join(OUT_DIR, f"graph-{safe}-*.json")
    files = sorted(glob.glob(pattern))
    for old in files[:-3]:
        os.remove(old)
        print(f"  已删旧备份：{os.path.basename(old)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
