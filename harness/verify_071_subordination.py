#!/usr/bin/env python3
"""spec 071 真库验证：边的**从属矢量**（`subordination`）写入与合并。

用法（仓库根目录）：

    back_end/.venv-linux/bin/python3 harness/verify_071_subordination.py

全程**真读真写** Neo4j，并且走**生产写入路径**
（`build_relations.write_cypher()` → `graph_outbox.edge_accumulate_cypher()`），
不用手写 Cypher —— 手写的那种「验证通过」证明不了线上那条语句对不对。
临时 namespace 在 `finally` 里整个删掉（spec 027 的教训）。

验证四件事：

1. 写 `(Person)-[:OWNS {subordination=0.8}]->(Entity)`，读回属性；
2. 同一方向再写 0.6 → 值仍是 **0.8**（取较大，不是累加、不是覆盖）；
3. 再写 0.9 → 变 0.9（max 语义两个方向都要验，否则「只保第一次」也能过）；
4. 写反向 `(Entity)-[:OWNS]->(Person)` 0.2 → **两条边各自独立存在**
   （"矢量"的技术含义：双向不同值 = 两条有向边，各自带值）。

另外把越界值 1.5 过一遍 `split_by_subordination()`，确认**被拒且不抛**
（图是增强项，ADR D2）。

## 为什么反向边也复用 `OWNS`

`PREDICATE_SPECS` 里 `OWNS` 只有 `Person → Entity` 一个方向。这里刻意写反向，
只为验证**写入层不按谓词方向拦截**、两条有向边互不覆盖 —— 从属语义是
按两端类型查的（`Entity → Person` = 所有者/组成人员），不是按谓词查的。
"""

from __future__ import annotations

import pathlib
import sys
import uuid
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "back_end" / "src"))
sys.path.insert(0, str(ROOT / "harness"))
sys.stdout.reconfigure(encoding="utf-8")

from memory.config import load_settings  # noqa: E402
from memory.core.edge_confidence import DEFAULT_TAU  # noqa: E402
from memory.services import graph_outbox as GO  # noqa: E402

import build_relations as br  # noqa: E402

PERSON_KEY = "per_071_verify"
ENTITY_KEY = "ent_071_verify"
PERSON_NAME = "测试人071"
ENTITY_NAME = "测试项目071"
PREDICATE = "OWNS"

ENSURE_NODES = """
MERGE (p:Person {namespace: $ns, key: $person_key})
ON CREATE SET p.name = $person_name
MERGE (e:Entity {namespace: $ns, key: $entity_key})
ON CREATE SET e.name = $entity_name, e.kind = 'topic'
"""

READ_EDGES = """
MATCH (h)-[r:OWNS]->(t)
WHERE h.namespace = $ns AND t.namespace = $ns
RETURN h.name AS head, labels(h) AS head_labels,
       t.name AS tail, labels(t) AS tail_labels,
       r.subordination AS sub, r.prior_subordination AS prior,
       r.confidence AS confidence, r.evidence_count AS evidence_count
ORDER BY h.name, t.name
"""


def _item(*, head: str, tail: str, head_kind: str, head_key: str,
          tail_kind: str, tail_key: str, value: float,
          event_id: str) -> dict:
    """一条待写边（字段与 `build_relations` 的 payload 完全一致）。"""
    return {
        "head": head, "tail": tail,
        "label": "probable", "confidence": 0.8,
        "evidence": [event_id], "source": "llm",
        "head_kind": head_kind, "head_key": head_key,
        "tail_kind": tail_kind, "tail_key": tail_key,
        "subordination": value,
    }


def _write(session, namespace: str, item: dict, *, created_at: str) -> int:
    record = session.run(
        br.write_cypher(PREDICATE),
        namespace=namespace, items=[item], created_at=created_at, tau=DEFAULT_TAU,
    ).single()
    return int(record["n"]) if record else 0


def _read(session, namespace: str) -> list[dict]:
    return [dict(r) for r in session.run(READ_EDGES, ns=namespace)]


def _show(rows: list[dict], title: str) -> None:
    print(f"\n  {title}")
    if not rows:
        print("    （无边）")
        return
    print(f"    {'起始方':<14}{'→':^4}{'结束方':<14}"
          f"{'sub':>6}{'prior':>7}{'conf':>7}{'n':>4}")
    for row in rows:
        print(f"    {row['head']:<14}{'→':^4}{row['tail']:<14}"
              f"{_fmt(row['sub']):>6}{_fmt(row['prior']):>7}"
              f"{_fmt(row['confidence']):>7}{row['evidence_count']:>4}")
    for row in rows:
        print(f"      · {row['head_labels']}{row['head']} -> "
              f"{row['tail']}{row['tail_labels']}")


def _fmt(value: object) -> str:
    return "None" if value is None else f"{float(value):.3f}"


def main() -> int:
    settings = load_settings()
    neo4j = __import__("neo4j")
    driver = neo4j.GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
        connection_timeout=5.0,
    )
    namespace = f"subord071_{uuid.uuid4().hex[:8]}"
    failures: list[str] = []
    try:
        driver.verify_connectivity()
        print(f"Neo4j {settings.NEO4J_URI} | 临时 namespace = {namespace}")
        forward = _item(
            head=PERSON_NAME, tail=ENTITY_NAME,
            head_kind="Person", head_key=PERSON_KEY,
            tail_kind="Entity", tail_key=ENTITY_KEY,
            value=0.8, event_id="evt_0710000000000001",
        )
        with driver.session() as session:
            session.run(ENSURE_NODES, ns=namespace, person_key=PERSON_KEY,
                        person_name=PERSON_NAME, entity_key=ENTITY_KEY,
                        entity_name=ENTITY_NAME).consume()

            print("\n=== 1) 写 Person→Entity，subordination=0.8 ===")
            print(f"  写入 {_write(session, namespace, forward, created_at=_ts(1))} 条边")
            rows = _read(session, namespace)
            _show(rows, "读回属性：")
            got = _find(rows, PERSON_NAME, ENTITY_NAME)
            _expect(failures, got is not None, "Person→Entity 边没建出来")
            if got:
                _expect(failures, abs((got["sub"] or 0) - 0.8) < 1e-9,
                        f"subordination 应为 0.8，实得 {got['sub']}")
                _expect(failures, abs((got["prior"] or -1) - 0.8) < 1e-9,
                        f"prior_subordination 应为 0.8，实得 {got['prior']}")

            print("\n=== 2) 同方向再写 0.6 → 必须仍是 0.8（取较大）===")
            again = dict(forward, subordination=0.6,
                         evidence=["evt_0710000000000002"])
            _write(session, namespace, again, created_at=_ts(2))
            rows = _read(session, namespace)
            _show(rows, "读回属性：")
            got = _find(rows, PERSON_NAME, ENTITY_NAME)
            if got:
                _expect(failures, abs((got["sub"] or 0) - 0.8) < 1e-9,
                        f"0.8 写了 0.6 之后应仍是 0.8，实得 {got['sub']}")
                _expect(failures, got["evidence_count"] == 2,
                        f"证据应累加到 2，实得 {got['evidence_count']}")
                print(f"    → confidence {_fmt(got['confidence'])} "
                      f"(prior {_fmt(got['prior'])}) 上升，"
                      f"subordination 不动 —— 两个维度正交")

            print("\n=== 3) 再写 0.9 → 必须变 0.9（max 的另一侧）===")
            higher = dict(forward, subordination=0.9,
                          evidence=["evt_0710000000000003"])
            _write(session, namespace, higher, created_at=_ts(3))
            rows = _read(session, namespace)
            _show(rows, "读回属性：")
            got = _find(rows, PERSON_NAME, ENTITY_NAME)
            if got:
                _expect(failures, abs((got["sub"] or 0) - 0.9) < 1e-9,
                        f"更高的 0.9 应抬上去，实得 {got['sub']}")
                _expect(failures, abs((got["prior"] or -1) - 0.8) < 1e-9,
                        f"prior 只在创建时写，应仍是 0.8，实得 {got['prior']}")

            print("\n=== 4) 写反向 Entity→Person 0.2 → 两条边独立存在 ===")
            reverse = _item(
                head=ENTITY_NAME, tail=PERSON_NAME,
                head_kind="Entity", head_key=ENTITY_KEY,
                tail_kind="Person", tail_key=PERSON_KEY,
                value=0.2, event_id="evt_0710000000000004",
            )
            _write(session, namespace, reverse, created_at=_ts(4))
            rows = _read(session, namespace)
            _show(rows, "读回属性：")
            fwd = _find(rows, PERSON_NAME, ENTITY_NAME)
            rev = _find(rows, ENTITY_NAME, PERSON_NAME)
            _expect(failures, len(rows) == 2, f"应有 2 条有向边，实得 {len(rows)}")
            _expect(failures, fwd is not None and rev is not None,
                    "某一方向的边缺失")
            if fwd and rev:
                _expect(failures, abs(fwd["sub"] - 0.9) < 1e-9,
                        f"正向应保持 0.9，实得 {fwd['sub']}")
                _expect(failures, abs(rev["sub"] - 0.2) < 1e-9,
                        f"反向应为独立的 0.2，实得 {rev['sub']}")
                print(f"    → A -0.90-> B 与 B -0.20-> A 各自独立："
                      f"矢量（有向边 + 各自的值）成立")

            print("\n=== 5) 越界值 1.5：被拒，且不抛（图是增强项）===")
            before = len(rows)
            kept, skipped = GO.split_by_subordination(
                [dict(forward, subordination=1.5)])
            print(f"    被剔除 {len(skipped)} 条，理由：{skipped[0]['reason'] if skipped else '—'}")
            _expect(failures, not kept and len(skipped) == 1,
                    "越界值必须被 split_by_subordination 剔掉")
            _expect(failures, len(_read(session, namespace)) == before,
                    "校验本身不该改动图")
    finally:
        try:
            with driver.session() as session:
                session.run(
                    "MATCH (n {namespace: $ns}) DETACH DELETE n", ns=namespace
                ).consume()
            print(f"\n已清理临时 namespace {namespace}")
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响结论
            print(f"⚠ 清理失败：{exc}（数据留在 {namespace}）")
        driver.close()

    if failures:
        print("\n❌ 失败：")
        for problem in failures:
            print(f"  - {problem}")
        return 1
    print("\n✅ spec 071 写入与合并全部通过")
    return 0


def _ts(offset: int) -> str:
    return datetime(2026, 12, 1, offset, 0, tzinfo=timezone.utc).isoformat()


def _find(rows: list[dict], head: str, tail: str) -> dict | None:
    for row in rows:
        if row["head"] == head and row["tail"] == tail:
            return row
    return None


def _expect(failures: list[str], condition: object, message: str) -> None:
    if not condition:
        failures.append(message)
        print(f"    ✗ {message}")


if __name__ == "__main__":
    sys.exit(main())
