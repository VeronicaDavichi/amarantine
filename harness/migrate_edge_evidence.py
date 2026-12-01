#!/usr/bin/env python3
"""spec 069 B 阶段：给存量语义边补上 `prior_confidence`（迁移脚本）。

## 为什么要迁移

`confidence` 改成饱和公式之后，重算需要三个量：`prior_confidence`、`n`
（累计证据条数）、`tau`。存量边上只有第一个缺 —— 而它正是**不能现算**的：
拿现在的 `confidence` 当 prior 再算一遍，等于把「上一次的结果」当「初判」，
重放不幂等，而且越算越高（自我强化）。

所以迁移只做一件事：**把现在的 `confidence` 固化成 `prior_confidence`**。
因为存量边的 `evidence_count` 都是 0（= 从来没累加过，等价于「只观测到 1 次」），
`n = 1`，公式退化成

    confidence = 1 - (1 - prior) * exp(-(1-1)/τ) = prior

即**迁移后 confidence 与迁移前逐位相等**。脚本会把这条不变式逐条核对并打印，
不是靠嘴说。

## 用法

    # 只看会改什么（默认）
    python harness/migrate_edge_evidence.py

    # 真写
    python harness/migrate_edge_evidence.py --apply

    # 只迁一个 namespace（按边两端的节点过滤）
    python harness/migrate_edge_evidence.py --namespace njzq-dingtalk --apply

    # 覆盖 τ（默认读 settings.EDGE_EVIDENCE_TAU）
    python harness/migrate_edge_evidence.py --tau 3

## 只迁「带 confidence 的边」

`HAS_SENSE` / `OPERATED_BY` / `RELATES_TO` / `SUPPORTS` 这些结构性边
**从来没有 `confidence`** —— 它们不是「强度可算的语义关系」，而是
「这两样东西属于同一件事」的事实边。给它们编一个初判才是真的污染数据，
所以脚本只迁 `r.confidence IS NOT NULL` 的边，并把跳过的类型和条数打印出来。

`evidence_count` 会顺手把 0 归一到 1：一条边存在就意味着它至少被观测到过
一次，0 是「从来没累加过」的历史包袱 —— 留着它，下一次写入算出来的 `n`
会退化成 1（新证据白加）。`evidence` 保持原样（空数组），原始 event_id
已经不可重建，脚本不伪造。
"""

from __future__ import annotations

import argparse
import collections
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "back_end" / "src"))

from memory.core.edge_confidence import (  # noqa: E402
    observation_count,
    saturating_confidence,
)

#: 迁移用的 Cypher：与 `graph_outbox.edge_accumulate_cypher` 的收尾段同构。
#:
#: 关系类型不能参数化，所以按类型拼。`n` 的口径也照抄写入路径：
#: `n = evidence_count`（创建那次已含在 1 里），存量 0 先归一到 1。
MIGRATE_CYPHER = """
MATCH (a)-[r:{rel}]->(b)
WHERE r.confidence IS NOT NULL
  AND ($namespace IS NULL OR (a.namespace = $namespace AND b.namespace = $namespace))
SET r.prior_confidence = coalesce(r.prior_confidence, r.confidence),
    r.evidence = coalesce(r.evidence, [])
SET r.evidence_count = CASE WHEN coalesce(r.evidence_count, 0) < 1 THEN 1
                            ELSE r.evidence_count END
WITH r, r.prior_confidence AS prior, toFloat(r.evidence_count) AS obs
WITH r, prior, obs, 1.0 - (1.0 - prior) * exp(-(obs - 1.0) / $tau) AS raw
SET r.confidence = CASE WHEN obs <= 1.0 THEN prior
                        WHEN prior >= 1.0 THEN 1.0
                        WHEN raw >= 1.0 THEN 0.999999999999
                        ELSE raw END
RETURN count(r) AS written
"""

#: 读现状：每个类型有多少条带 confidence 的边、初判和计数长什么样。
READ_CYPHER = """
MATCH (a)-[r:{rel}]->(b)
WHERE r.confidence IS NOT NULL
  AND ($namespace IS NULL OR (a.namespace = $namespace AND b.namespace = $namespace))
RETURN r.confidence AS confidence,
       r.prior_confidence AS prior,
       coalesce(r.evidence_count, 0) AS evidence_count,
       size(coalesce(r.evidence, [])) AS evidence_size
"""

#: 没有 confidence 的边（不迁，只报告条数）。
COUNT_ALL_CYPHER = """
MATCH (a)-[r:{rel}]->(b)
WHERE $namespace IS NULL OR (a.namespace = $namespace AND b.namespace = $namespace)
RETURN count(r) AS n,
       sum(CASE WHEN r.confidence IS NULL THEN 1 ELSE 0 END) AS without_confidence
"""


def _relationship_types(session) -> list[str]:
    rows = session.run("MATCH ()-[r]->() RETURN DISTINCT type(r) AS t ORDER BY t")
    return [r["t"] for r in rows]


def _fmt_dist(values: collections.Counter, limit: int = 6) -> str:
    parts = [f"{v:g}×{n}" for v, n in sorted(values.items())]
    if len(parts) > limit:
        parts = parts[:limit] + [f"…共 {len(values)} 档"]
    return " ".join(parts)


def _plan_type(session, rel: str, namespace: str | None, tau: float) -> dict:
    """算出一个类型迁移前后的对比（只读，不改库）。"""
    rows = [
        dict(r)
        for r in session.run(READ_CYPHER.format(rel=rel), namespace=namespace)
    ]
    before = collections.Counter(round(r["confidence"], 6) for r in rows)
    after = collections.Counter()
    changed = 0
    for row in rows:
        prior = row["prior"] if row["prior"] is not None else row["confidence"]
        expected = saturating_confidence(
            prior, observation_count(row["evidence_count"]), tau
        )
        after[round(expected, 6)] += 1
        if abs(expected - row["confidence"]) > 1e-12:
            changed += 1
    all_rows = session.run(
        COUNT_ALL_CYPHER.format(rel=rel), namespace=namespace
    ).single()
    return {
        "rel": rel,
        "total": int(all_rows["n"] or 0),
        "with_confidence": len(rows),
        "without_confidence": int(all_rows["without_confidence"] or 0),
        "missing_prior": sum(1 for r in rows if r["prior"] is None),
        "changed": changed,
        "before": before,
        "after": after,
    }


def _print_plan(plans: list[dict], tau: float, dry_run: bool) -> None:
    header = "类型".ljust(20) + "边数".rjust(6) + "有初判".rjust(8) \
        + "缺 prior".rjust(10) + "迁移后变化".rjust(12)
    print(header)
    print("-" * len(header))
    total = total_conf = total_missing = total_changed = 0
    for p in plans:
        if not p["with_confidence"]:
            continue
        total += p["total"]
        total_conf += p["with_confidence"]
        total_missing += p["missing_prior"]
        total_changed += p["changed"]
        print(
            p["rel"].ljust(20)
            + str(p["total"]).rjust(6)
            + str(p["with_confidence"]).rjust(8)
            + str(p["missing_prior"]).rjust(10)
            + str(p["changed"]).rjust(12)
        )
    print("-" * len(header))
    print(
        "合计".ljust(20) + str(total).rjust(6) + str(total_conf).rjust(8)
        + str(total_missing).rjust(10) + str(total_changed).rjust(12)
    )

    skipped = [p for p in plans if not p["with_confidence"] and p["total"]]
    if skipped:
        print("\n不迁移（没有 confidence，不是强度可算的语义边）：")
        for p in skipped:
            print(f"  {p['rel']}: {p['total']} 条")

    print("\nconfidence 分布（前 6 档）：")
    for p in plans:
        if not p["with_confidence"]:
            continue
        print(f"  {p['rel']}")
        print(f"    迁移前: {_fmt_dist(p['before'])}")
        print(f"    迁移后: {_fmt_dist(p['after'])}")

    print(f"\nτ = {tau:g}；公式 confidence = 1 - (1-prior)*exp(-(n-1)/τ)")
    if total_changed:
        print(
            f"⚠ 有 {total_changed} 条边的 confidence 会**变化** —— "
            "按「存量 evidence_count 都是 0」的前提，这里应该是 0。"
        )
        print("  先查清那几条为什么变了再 --apply（可能是已经累加过证据的边）。")
    else:
        print("✓ confidence 逐条不变（存量 n=1，公式退化成 prior）")

    print()
    if dry_run:
        print("（dry-run；加 --apply 才写库）")
    else:
        print("已写库。")


def main() -> int:
    ap = argparse.ArgumentParser(description="spec 069 B：语义边 prior_confidence 迁移")
    ap.add_argument("--apply", action="store_true", help="真写（默认 dry-run）")
    ap.add_argument("--namespace", default=None, help="只迁该 namespace 的边")
    ap.add_argument("--tau", type=float, default=None, help="覆盖 τ（默认读配置）")
    args = ap.parse_args()

    from neo4j import GraphDatabase

    from memory.config import load_settings

    settings = load_settings()
    tau = args.tau if args.tau is not None else float(settings.EDGE_EVIDENCE_TAU)
    if tau <= 0:
        print(f"τ 必须 > 0: {tau}")
        return 2

    driver = GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
    )
    try:
        with driver.session() as session:
            types = _relationship_types(session)
            print(f"图上的关系类型 {len(types)} 个：{', '.join(types)}\n")
            plans = [_plan_type(session, rel, args.namespace, tau) for rel in types]

        _print_plan(plans, tau, dry_run=not args.apply)
        if not args.apply:
            return 0

        written = 0
        with driver.session() as session:
            for plan in plans:
                if not plan["with_confidence"]:
                    continue
                record = session.run(
                    MIGRATE_CYPHER.format(rel=plan["rel"]),
                    namespace=args.namespace,
                    tau=tau,
                ).single()
                n = int(record["written"]) if record else 0
                written += n
                print(f"  写入 {plan['rel']}: {n} 条")

            # 写后再核一遍不变式：prior 全有、confidence 与公式一致
            print("\n写后复核：")
            bad = 0
            for plan in plans:
                if not plan["with_confidence"]:
                    continue
                rows = [
                    dict(r)
                    for r in session.run(
                        READ_CYPHER.format(rel=plan["rel"]), namespace=args.namespace
                    )
                ]
                for row in rows:
                    expected = saturating_confidence(
                        row["prior"], observation_count(row["evidence_count"]), tau
                    )
                    if row["prior"] is None or abs(row["confidence"] - expected) > 1e-12:
                        bad += 1
                        print(
                            f"  ✗ {plan['rel']} prior={row['prior']} "
                            f"count={row['evidence_count']} "
                            f"conf={row['confidence']} 期望={expected}"
                        )
            print(f"  共写 {written} 条；不一致 {bad} 条")
            return 0 if bad == 0 else 1
    finally:
        driver.close()


if __name__ == "__main__":
    sys.exit(main())
