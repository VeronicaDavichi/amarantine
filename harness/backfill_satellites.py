#!/usr/bin/env python3
"""为现有卡片补建延伸节点（spec 076 + 别名感知 spec 077）。

## 为什么只跑少数卡

只有 `entity_names` 里含**高 attention 主体**（含别名组）的卡才需要跑。
实测 1793 张里只有 28 张含 `🐟`（鱼鱼子的别名）—— 成本很小。

## 流程

1. 扫卡片，按别名组解析出「这批卡里哪些主体 attention 达标」
2. 只对这些卡：取原文 → LLM 抽长期事实 → 按 f(attention) 筛 → 写 EXTENDS
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    ns = args.namespace

    from memory.core.attention_alias import build_groups
    from memory.core.generic_terms import is_generic
    from memory.core.satellite import (
        filter_by_reliability,
        parse_alias_pairs,
        subjects_with_attention,
    )
    from memory.services.local_paths import load_settings_from_project
    from memory.services.raw_quote import RawQuoteStore, db_path_from_settings
    from memory.services.satellite_graph import (
        extract_with_llm,
        write_satellite_edges,
    )
    from memory.services.weaviate_store import COLLECTION

    s = load_settings_from_project()
    base = str(s.WEAVIATE_URL).rstrip("/")

    def gql(q):
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=600).read())

    # 1) 拉卡
    cards: list[dict] = []
    offset = 0
    while True:
        q = ('{ Get { ' + COLLECTION
             + f'(where: {{path:["namespace"], operator: Equal, '
               f'valueText: "{ns}"}}, limit: 500, offset: {offset}) '
             + "{ event_id entity_names summary raw_quote_ids "
               "ingested_at } } }")
        d = gql(q)
        rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
        if not rows:
            break
        cards.extend(rows)
        if len(rows) < 500:
            break
        offset += 500
    print(f"卡片 {len(cards)} 张")

    # 2) 找出需要跑的卡
    pairs = parse_alias_pairs(getattr(s, "ATTENTION_ALIAS_PAIRS", ()) or ())
    groups = build_groups(ns, settings=s, extra_pairs=pairs)
    targets = []
    for c in cards:
        names = [str(n) for n in (c.get("entity_names") or [])]
        hits = subjects_with_attention(names, ns, settings=s)
        if hits:
            targets.append((c, hits))
    if args.limit:
        targets = targets[: args.limit]
    print(f"需要建延伸节点的卡：{len(targets)} 张")
    for c, hits in targets[:5]:
        print(f"  {c['event_id']} 主体={hits}")

    if not args.apply:
        print("\n（未加 --apply，只统计）")
        return 0

    store = RawQuoteStore(db_path_from_settings(s))
    from neo4j import GraphDatabase

    drv = GraphDatabase.driver(
        str(s.NEO4J_URI),
        auth=(str(s.NEO4J_USER), str(s.NEO4J_PASSWORD)))

    total_facts = total_kept = total_edges = 0
    for i, (c, hits) in enumerate(targets, 1):
        qids = [str(x) for x in (c.get("raw_quote_ids") or [])]
        texts = store.texts_for(ns, qids) if qids else []
        text = "\n".join(texts) if texts else str(c.get("summary") or "")
        if not text.strip():
            continue
        for subject, att in hits[: int(getattr(s, "SATELLITE_MAX_SUBJECTS", 2))]:
            got = extract_with_llm(text=text, subject=subject, settings=s)
            kept = filter_by_reliability(got, att, settings=s)
            total_facts += len(got)
            total_kept += len(kept)
            # 泛词不当主体（防御）
            kept = [f for f in kept if not is_generic(f.subject, s)]
            if not kept:
                continue
            with drv.session() as session:
                n = write_satellite_edges(
                    session, namespace=ns, facts=kept,
                    created_at=str(c.get("ingested_at") or ""))
            total_edges += n
        if i % 5 == 0 or i == len(targets):
            print(f"  {i}/{len(targets)}  抽出 {total_facts} 保留 {total_kept} "
                  f"写入 {total_edges}")
    drv.close()
    print(f"\n=== 完成：抽出 {total_facts}，按 f(attention) 保留 {total_kept}，"
          f"写入 {total_edges} 条 EXTENDS ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
