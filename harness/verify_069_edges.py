#!/usr/bin/env python3
"""spec 069 B 阶段真库验证：语义边证据累加 + 饱和公式 + 迁移结果。

用法（仓库根目录）：

    back_end/.venv-linux/bin/python3 harness/verify_069_edges.py

做三件事，全部**真读真写** Neo4j：

1. 在临时 namespace 里，用**生产写入路径**（`write_event_node`）把
   `(鱼鱼子)-[:ALIAS_OF]->(小鱼)` 写 3 次，逐次打印
   `evidence_count` / `evidence` / `confidence`，验证：
   计数 3、3 个 event_id、`confidence` 单调上升、`prior` 不动；
2. 重放第 2 个 event_id，验证幂等（计数和证据都不涨）；
3. 只读地核对迁移结果：所有带 `confidence` 的边都补上了
   `prior_confidence`，且 `confidence` 与 `prior_confidence` 逐位相等
   （存量 n=1，公式退化成 prior）。

**为什么要有这个脚本**：单测里的 fake driver 不执行 Cypher。
`WITH` 丢变量、同一 `SET` 子句里 `size()` 读到旧值这类错，单测全绿而
线上一条边都写不进去 —— `build_relations.py` 里就为此留过注释。

临时 namespace 在 `finally` 里整个删掉（spec 027 的教训：造数据的脚本
不在 finally 里清，中断一次就留一堆垃圾）。
"""

from __future__ import annotations

import pathlib
import sys
import uuid
from datetime import date, datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "back_end" / "src"))

from memory.config import load_settings  # noqa: E402
from memory.models.event_card import AliasClaim, Entity, EventCard  # noqa: E402
from memory.services import graph_outbox as GO  # noqa: E402

ALIAS = "小鱼"
CANONICAL = "鱼鱼子"

READ_EDGE = """
MATCH ()-[r:ALIAS_OF]->(:Alias {namespace: $ns})
RETURN r.evidence AS evidence, r.evidence_count AS count,
       r.prior_confidence AS prior, r.confidence AS confidence,
       r.first_seen AS first_seen, r.last_seen AS last_seen
"""

CHECK_MIGRATED = """
MATCH ()-[r]->()
WHERE r.confidence IS NOT NULL
RETURN type(r) AS type,
       count(*) AS n,
       sum(CASE WHEN r.prior_confidence IS NULL THEN 1 ELSE 0 END) AS missing_prior,
       sum(CASE WHEN coalesce(r.evidence_count, 0) <= 1 THEN 1 ELSE 0 END) AS n1,
       sum(CASE WHEN coalesce(r.evidence_count, 0) <= 1
                 AND r.confidence = r.prior_confidence THEN 1 ELSE 0 END) AS n1_equal,
       sum(CASE WHEN coalesce(r.evidence_count, 0) > 1 THEN 1 ELSE 0 END) AS many,
       sum(CASE WHEN coalesce(r.evidence_count, 0) > 1
                 AND r.confidence > r.prior_confidence
                 AND r.confidence < 1.0 THEN 1 ELSE 0 END) AS many_ok
ORDER BY type
"""


def check_migrated(driver) -> list[str]:
    """只读核对：prior 齐全；n<=1 的边 conf==prior；n>1 的边 prior<conf<1。"""
    problems: list[str] = []
    with driver.session() as session:
        rows = [dict(r) for r in session.run(CHECK_MIGRATED)]
    header = (f"{'类型':<20}{'边数':>6}{'缺 prior':>10}{'n=1 相等':>12}"
              f"{'n>1 递增':>12}")
    print(header)
    print("-" * 62)
    total = 0
    for r in rows:
        total += r["n"]
        print(f"{r['type']:<20}{r['n']:>6}{r['missing_prior']:>10}"
              f"{r['n1_equal']:>7}/{r['n1']:<4}{r['many_ok']:>7}/{r['many']:<4}")
        if r["missing_prior"]:
            problems.append(
                f"{r['type']} 有 {r['missing_prior']} 条边没有 prior_confidence"
            )
        if r["n1_equal"] != r["n1"]:
            problems.append(
                f"{r['type']} 有 {r['n1'] - r['n1_equal']} 条 n=1 的边 "
                "confidence != prior_confidence"
            )
        if r["many_ok"] != r["many"]:
            problems.append(
                f"{r['type']} 有 {r['many'] - r['many_ok']} 条 n>1 的边 "
                "不满足 prior < confidence < 1"
            )
    print("-" * 62)
    print(f"{'合计':<20}{total:>6}")
    return problems


def _card(namespace: str, event_id: str, when: datetime) -> EventCard:
    return EventCard(
        namespace=namespace,
        event_id=event_id,
        date_start=date(2026, 12, 1),
        types=["general"],
        entities=[Entity(name=CANONICAL, kind="person")],
        summary=f"{ALIAS}就是{CANONICAL}",
        retention="normal",
        ingested_at=when,
        alias_claims=[
            AliasClaim(alias=ALIAS, canonical=CANONICAL,
                       label="probable", source="user_declared")
        ],
    )


def main() -> int:
    from neo4j import GraphDatabase

    settings = load_settings()
    namespace = f"verify069_{uuid.uuid4().hex[:8]}"
    driver = GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
    )
    failures: list[str] = []

    def read_edge() -> dict:
        with driver.session() as session:
            record = session.run(READ_EDGE, ns=namespace).single()
        if record is None:
            raise AssertionError("边没建出来")
        return dict(record)

    try:
        print(f"τ = {settings.EDGE_EVIDENCE_TAU:g}（settings.EDGE_EVIDENCE_TAU）")

        print("\n迁移结果核对（只读，先于下面的造数）")
        failures.extend(check_migrated(driver))

        print(f"\n临时 namespace = {namespace}")
        ids = ["evt_0690000000000001", "evt_0690000000000002",
               "evt_0690000000000003"]
        stamps = ["2026-12-01T10:00:00+00:00", "2026-12-01T11:00:00+00:00",
                  "2026-12-01T12:00:00+00:00"]
        previous: float | None = None
        for idx, (event_id, stamp) in enumerate(zip(ids, stamps), start=1):
            when = datetime.fromisoformat(stamp)
            result = GO.write_event_node(
                _card(namespace, event_id, when),
                settings=settings,
                weaviate_id=None,
                driver=driver,
            )
            row = read_edge()
            delta = "" if previous is None else f"  (+{row['confidence'] - previous:.6f})"
            print(f"第 {idx} 次写  event_id={event_id}  ok={result.ok}")
            print(f"  evidence_count = {row['count']}")
            print(f"  evidence       = {row['evidence']}")
            print(f"  prior          = {row['prior']}")
            print(f"  confidence     = {row['confidence']:.12f}{delta}")
            print(f"  first_seen     = {row['first_seen']}")
            print(f"  last_seen      = {row['last_seen']}")

            if row["count"] != idx:
                failures.append(f"第 {idx} 次写后 evidence_count={row['count']}，应为 {idx}")
            if len(row["evidence"]) != idx:
                failures.append(f"第 {idx} 次写后 evidence 有 {len(row['evidence'])} 条，应为 {idx}")
            if previous is not None and not row["confidence"] > previous:
                failures.append(f"第 {idx} 次写后 confidence 没有上升")
            previous = row["confidence"]

        print("\n重放第 2 个 event_id（幂等验证）")
        replay = GO.write_event_node(
            _card(namespace, ids[1], datetime.fromisoformat("2026-12-01T13:00:00+00:00")),
            settings=settings,
            weaviate_id=None,
            driver=driver,
        )
        row = read_edge()
        print(f"  ok={replay.ok}  evidence_count={row['count']}  "
              f"evidence={row['evidence']}")
        print(f"  confidence={row['confidence']:.12f}  "
              f"未变={row['confidence'] == previous}")
        if row["count"] != 3:
            failures.append(f"重放后 evidence_count 变成了 {row['count']}，应仍为 3")
        if len(row["evidence"]) != 3:
            failures.append("重放后 evidence 长度变了")
        if row["confidence"] != previous:
            failures.append("重放后 confidence 变了（累加不幂等）")
    finally:
        with driver.session() as session:
            session.run(
                "MATCH (n {namespace: $ns}) DETACH DELETE n", ns=namespace
            ).consume()
        driver.close()
        print(f"\n已清理临时 namespace: {namespace}")

    if failures:
        print("\n❌ 验证失败：")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("\n✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
