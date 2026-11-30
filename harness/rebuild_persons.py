#!/usr/bin/env python3
"""用修好的词典重抽实体、重建图的「人」部分（spec 057 T4）。

## 为什么只重建人

问题只是 1139 张卡的名字被建成 `Entity` 而不是 `Person`。
`RELATED`（共现）、`AT`（时间）、`ACTION` 这些边与「人/物」判定无关，
不需要动。重跑整个 `write_event_node` 风险更大（会重复建边、
还会重放别名等派生关系）。

## 幂等

每张卡先 `DELETE` 它已有的 `INVOLVES` 边，再按新抽取结果 `CREATE`。
所以跑几遍结果都一样。

## 用法

    python3 harness/rebuild_persons.py --namespace <ns>            # 预演
    python3 harness/rebuild_persons.py --namespace <ns> --apply    # 真写
    python3 harness/rebuild_persons.py --namespace <ns> --apply --limit 100
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "back_end" / "src"))


def main() -> int:
    ap = argparse.ArgumentParser(description="重建图的 Person 边（spec 057）")
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--apply", action="store_true", help="真写")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--bootstrap-from", default="",
                    help="额外的域，参与词典引导（如老库）")
    args = ap.parse_args()

    from memory.services.identity import KIND_PERSON
    from memory.services.labeler import (
        bootstrap_dictionary,
        extract_entities,
    )
    from memory.services.local_paths import load_settings_from_project

    settings = load_settings_from_project()
    ns = args.namespace

    from neo4j import GraphDatabase

    # 用项目自己的驱动：`NEO4J_URI` 是 bolt 协议，不是 HTTP 端点。
    driver = GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
    )

    def cy(statements: list[dict]) -> None:
        """批量执行（每条一个 statement），失败直接退出。"""
        with driver.session() as session:
            for st in statements:
                session.run(st["statement"], **st["parameters"]).consume()

    # 1) 词典引导（这一步是修法的核心）
    extras = [args.bootstrap_from] if args.bootstrap_from else []
    got = bootstrap_dictionary(ns, settings, extra_namespaces=extras)
    print(f"词典引导：名字 {got.get('names', 0)}（人 {got.get('persons', 0)} / "
          f"其它 {got.get('others', 0)}） 新灌 {got.get('added', 0)}")
    if not got.get("added"):
        print("⚠ 没有新灌任何词 —— 检查 entity_names 是否为空")

    # 2) 拉卡（直接 GraphQL 分页：`list_all` 单次上限撑不到几千条）
    import json as _json
    import urllib.request as _ur

    base = str(settings.WEAVIATE_URL).rstrip("/")

    def _gql(q: str) -> dict:
        req = _ur.Request(f"{base}/v1/graphql", data=_json.dumps({"query": q}).encode(),
                          headers={"Content-Type": "application/json"})
        return _json.loads(_ur.urlopen(req, timeout=300).read())

    cards: list[dict] = []
    offset = 0
    page = 500
    while True:
        d = _gql(
            '{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + ns + '"}, limit: ' + str(page) + ', offset: '
            + str(offset) + ') { event_id summary entity_names } } }')
        rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
        if not rows:
            break
        cards.extend(rows)
        if len(rows) < page:
            break
        offset += page
        if args.limit and len(cards) >= args.limit:
            break
    if args.limit:
        cards = cards[: args.limit]
    print(f"卡片 {len(cards)} 张\n")

    # 3) 逐卡重抽 + 重建
    stats = Counter()
    t0 = time.monotonic()
    batch: list[dict] = []

    for i, c in enumerate(cards, 1):
        eid = c.get("event_id")
        summary = str(c.get("summary") or "")
        ents = extract_entities(summary) if summary else []
        persons = [
            {"key": e.key if getattr(e, "key", None) else e.name, "name": e.name}
            for e in ents if e.kind == KIND_PERSON
        ]
        if not persons:
            stats["no_person"] += 1
            continue
        stats["with_person"] += 1
        stats["edges"] += len(persons)
        if not args.apply:
            continue

        # 幂等：先删这张卡的 INVOLVES，再建
        batch.append({
            "statement": (
                "MATCH (e:Event {namespace: $ns, event_id: $eid})"
                "-[r:INVOLVES]->() DELETE r"
            ),
            "parameters": {"ns": ns, "eid": eid},
        })
        batch.append({
            "statement": (
                "MATCH (e:Event {namespace: $ns, event_id: $eid}) "
                "UNWIND $persons AS item "
                "MERGE (p {namespace: $ns, key: item.key}) "
                "ON CREATE SET p.name = item.name, p.first_seen = $ts "
                "SET p:Person "
                "CREATE (e)-[:INVOLVES {created_at: $ts}]->(p)"
            ),
            "parameters": {"ns": ns, "eid": eid, "persons": persons,
                           "ts": "2026-11-30T00:00:00+00:00"},
        })
        if len(batch) >= 200:  # 每 100 张卡提交一次
            cy(batch)
            batch = []

        if i % 200 == 0:
            el = time.monotonic() - t0
            print(f"  ...{i}/{len(cards)}  {el:.0f}s  有人物 {stats['with_person']}",
                  flush=True)

    if args.apply and batch:
        cy(batch)

    total = len(cards) or 1
    print(f"\n{'指标':<16}{'值':>10}")
    print(f"{'卡片总数':<16}{len(cards):>10}")
    print(f"{'有人物的卡':<16}{stats['with_person']:>10}"
          f"（{stats['with_person']/total:.1%}）")
    print(f"{'无人物的卡':<16}{stats['no_person']:>10}")
    print(f"{'INVOLVES 边数':<16}{stats['edges']:>10}")
    print(f"{'耗时':<16}{(time.monotonic()-t0):>9.0f}s")
    if not args.apply:
        print("\n（预演；加 --apply 才写）")
    driver.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
