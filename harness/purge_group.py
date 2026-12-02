#!/usr/bin/env python3
"""备份 + 清空指定群的卡片/原文/图节点。

## 只清一个群，不动其它 11 个

用户：「清除重灌吧，只灌一个群就行」—— 意思是**只对这个群做清空重灌**，
不是把整个域清成只剩一个群。

## 备份三份

- `backups/cards-<群>-<时间>.json`：该群的卡（event_id + 全字段）
- `backups/raw-<群>-<时间>.json`：该群的原文（可据此重建）
- `backups/graph-events-<群>-<时间>.json`：该群 Event 节点及其边

## 清空顺序

1. 图：`MATCH (e:Event {event_id}) DETACH DELETE e`（只删该群的 Event，
   连带它的边；共享的 Person/Entity 节点留着 —— 别域/别群还在用）
2. Weaviate：按 event_id 逐批删
3. SQLite：`DELETE FROM raw_quote WHERE session_id = ?`
"""
from __future__ import annotations

import os
import argparse
import base64
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings
from memory.services.weaviate_store import COLLECTION

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
BACKUPS = Path("/mnt/e/PycharmProjects/amarantine/backups")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--group", required=True, help="群号，如 485490399")
    ap.add_argument("--apply", action="store_true", help="真删；不加只备份")
    args = ap.parse_args()
    group = str(args.group)
    session = f"qq-{group}"

    s = load_settings_from_project()
    base = str(s.WEAVIATE_URL).rstrip("/")
    auth = "Basic " + base64.b64encode(
        f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    BACKUPS.mkdir(parents=True, exist_ok=True)

    def gql(q: str) -> dict:
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=600).read())

    def cy(statements: list[dict]) -> dict:
        req = urllib.request.Request(
            "http://127.0.0.1:7474/db/neo4j/tx/commit",
            data=json.dumps({"statements": statements}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": auth})
        return json.loads(urllib.request.urlopen(req, timeout=600).read())

    # ---------- 1) 备份卡片 ----------
    print("=== 1) 备份卡片 ===")
    cards: list[dict] = []
    offset = 0
    while True:
        q = ('{ Get { ' + COLLECTION
             + f'(where: {{operator: And, operands: ['
               f'{{path:["namespace"], operator: Equal, valueText: "{NS}"}},'
               f'{{path:["session_id"], operator: Equal, '
               f'valueText: "{session}"}}]}}, '
               f'limit: 500, offset: {offset}) '
               + '{ event_id session_id summary date_start date_end '
               'importance pinned retention entity_names raw_quote_ids '
               'ingested_at } } }')
        d = gql(q)
        got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
        if not got:
            break
        cards.extend(got)
        if len(got) < 500:
            break
        offset += 500
    f_cards = BACKUPS / f"cards-{session}-{stamp}.json"
    f_cards.write_text(json.dumps(cards, ensure_ascii=False, indent=1),
                       encoding="utf-8")
    print(f"  {len(cards)} 张 → {f_cards}（{f_cards.stat().st_size/1024:.0f} KB）")
    event_ids = [str(c["event_id"]) for c in cards if c.get("event_id")]

    # ---------- 2) 备份原文 ----------
    print("=== 2) 备份原文 ===")
    con = sqlite3.connect(db_path_from_settings(s))
    rows = con.execute(
        "SELECT quote_id, text, role, ts, source, created_at FROM raw_quote "
        "WHERE namespace=? AND session_id=?", (NS, session)).fetchall()
    f_raw = BACKUPS / f"raw-{session}-{stamp}.json"
    f_raw.write_text(json.dumps(
        [{"quote_id": r[0], "text": r[1], "role": r[2], "ts": r[3],
          "source": r[4], "created_at": r[5]} for r in rows],
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  {len(rows)} 条 → {f_raw}（{f_raw.stat().st_size/1024:.0f} KB）")

    # ---------- 3) 备份图切片 ----------
    print("=== 3) 备份图（该群 Event + 它们的边）===")
    graph: dict = {"nodes": [], "edges": []}
    for i in range(0, len(event_ids), 300):
        chunk = event_ids[i:i + 300]
        resp = cy([{
            "statement": (
                "MATCH (e:Event {namespace:$ns}) WHERE e.event_id IN $ids "
                "OPTIONAL MATCH (e)-[r]-(n) "
                "RETURN e.event_id AS eid, properties(e) AS props, "
                "type(r) AS rel, startNode(r) = e AS outgoing, "
                "labels(n) AS nlabels, properties(n) AS nprops"),
            "parameters": {"ns": NS, "ids": chunk}}])
        rows2 = resp["results"][0]["data"] if not resp.get("errors") else []
        for item in rows2:
            row = item["row"]
            eid, props, rel, outgoing, nlabels, nprops = row
            if props and not any(n["event_id"] == eid
                                 for n in graph["nodes"]):
                graph["nodes"].append({"event_id": eid, "props": props})
            if rel and nprops is not None:
                graph["edges"].append({
                    "event_id": eid, "type": rel, "outgoing": outgoing,
                    "other_labels": nlabels, "other_props": nprops,
                })
    f_graph = BACKUPS / f"graph-events-{session}-{stamp}.json"
    f_graph.write_text(json.dumps(graph, ensure_ascii=False, indent=1),
                       encoding="utf-8")
    print(f"  {len(graph['nodes'])} 节点 / {len(graph['edges'])} 边 "
          f"→ {f_graph}（{f_graph.stat().st_size/1024:.0f} KB）")

    if not args.apply:
        con.close()
        print("\n（未加 --apply，只备份不删）")
        return 0

    # ---------- 4) 删图 ----------
    print("\n=== 4) 删图（该群 Event，连带边）===")
    deleted = 0
    for i in range(0, len(event_ids), 300):
        chunk = event_ids[i:i + 300]
        resp = cy([{
            "statement": (
                "MATCH (e:Event {namespace:$ns}) WHERE e.event_id IN $ids "
                "DETACH DELETE e RETURN count(*) AS n"),
            "parameters": {"ns": NS, "ids": chunk}}])
        if resp.get("errors"):
            print("  ERR:", str(resp["errors"])[:200])
            break
        deleted += resp["results"][0]["data"][0]["row"][0]
    print(f"  删除 {deleted} 个 Event 节点")

    # ---------- 5) 删卡片 ----------
    print("=== 5) 删卡片（Weaviate）===")
    gone = 0
    for i in range(0, len(event_ids), 200):
        chunk = event_ids[i:i + 200]
        resp = cy([{  # 借 Neo4j 的 HTTP 通道不行，单独用 curl 风格批删
            "statement": "RETURN 1",
        }])
        # Weaviate 批量删：用 REST batch delete 的 where
        where = {"operator": "And", "operands": [
            {"path": ["namespace"], "operator": "Equal", "valueText": NS},
            {"path": ["event_id"], "operator": "ContainsAny",
             "valueTextArray": chunk},
        ]}
        req = urllib.request.Request(
            f"{base}/v1/batch/objects",
            data=json.dumps({"match": {"class": COLLECTION, "where": where}})
            .encode(),
            headers={"Content-Type": "application/json"}, method="DELETE")
        try:
            out = json.loads(urllib.request.urlopen(req, timeout=600).read())
            gone += int(out.get("results", {}).get("successful", 0))
        except Exception as exc:  # noqa: BLE001
            print(f"  批删失败（{len(chunk)} 个）: {exc}")
    print(f"  删除 {gone} 张卡")

    # ---------- 6) 删原文 ----------
    print("=== 6) 删原文（SQLite）===")
    cur = con.execute(
        "DELETE FROM raw_quote WHERE namespace=? AND session_id=?",
        (NS, session))
    con.commit()
    print(f"  删除 {cur.rowcount} 条原文")
    con.close()

    print("\n=== 完成 ===")
    print(f"  备份在：{BACKUPS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
