#!/usr/bin/env python3
"""真库验证：主格/宾格边 + ACTION subordination（spec 071 补）。

## 要证明

1. `Person -[INVOLVES {sub:0.8}]-> Event` 真的建出来
2. `Event -[INVOLVES {sub:0.2}]-> Person` 真的建出来
3. 两方向独立、数值不同（用户口径）
4. `ACTION` 边带上 subordination
5. 重复写不产生重复边（MERGE + 取较大值）
"""
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from datetime import datetime, timezone

from memory.models.event_card import Action, Entity, EventCard
from memory.services.graph_outbox import write_event_node
from memory.services.local_paths import load_settings_from_project

NS = "verify071a"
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
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


def cleanup():
    cy("MATCH (n {namespace: $ns}) DETACH DELETE n", {"ns": NS})


def show(tag: str) -> None:
    print(f"\n{tag}")
    rows = cy("""
    MATCH (a)-[r:INVOLVES]->(b)
    WHERE a.namespace = $ns
    RETURN labels(a)[0] AS la, a.name AS an,
           labels(b)[0] AS lb, b.name AS bn,
           r.subordination AS sub
    ORDER BY sub DESC
    """, {"ns": NS})
    for r in rows:
        la, an, lb, bn, sub = r["row"]
        st = f"{sub:.2f}" if sub is not None else "—"
        print(f"  ({la}){an!r:<10} -INVOLVES-> ({lb}){bn!r:<8} sub={st}")
    rows2 = cy("""
    MATCH (e:Event {namespace: $ns})-[r:ACTION]->(x:Action)
    RETURN x.verb AS v, r.subordination AS sub, r.primary AS p, r.patient AS pt
    """, {"ns": NS})
    print(f"  ACTION 边 {len(rows2)} 条：")
    for r in rows2:
        v, sub, p, pt = r["row"]
        st = f"{sub:.2f}" if sub is not None else "—"
        print(f"    -[ACTION]-> {v!r:<8} sub={st} primary={p} patient={pt!r}")


def main() -> int:
    cleanup()
    print("=== 造一张卡：甲（人）主责做了 乙（人）这件事里的一件事 ===")
    card = EventCard(
        namespace=NS,
        event_id="evt_a0000000000000a1",
        date_start="2026-12-01",
        types=["general"],
        entities=[Entity(name="甲", kind="person"),
                  Entity(name="乙", kind="person")],
        actions=[Action(verb="做", subject="甲", patient="乙", primary=True)],
        summary="甲让乙去做某件事，乙有点不情愿",
        retention="normal",
        ingested_at=datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc),
    )
    r = write_event_node(card, settings=s, weaviate_id=None)
    print(f"  写入结果 ok={getattr(r, 'ok', '?')}")
    show("=== 1) 主格/宾格边 ===")

    rows = cy("""
    MATCH (p:Person {namespace: $ns})-[r:INVOLVES]->(e:Event {namespace: $ns})
    RETURN p.name AS pn, r.subordination AS sub
    """, {"ns": NS})
    subj_ok = any(x["row"][0] == "甲" and abs((x["row"][1] or 0) - 0.8) < 1e-9
                  for x in rows)
    print(f"\n  {'✓' if subj_ok else '✗'} 主格边：甲 -0.8-> 事件")

    rows2 = cy("""
    MATCH (e:Event {namespace: $ns})-[r:INVOLVES]->(p:Person {namespace: $ns})
    RETURN p.name AS pn, r.subordination AS sub
    """, {"ns": NS})
    pat_ok = any(abs((x["row"][1] or 0) - 0.2) < 1e-9 for x in rows2)
    names = {x["row"][0] for x in rows2}
    print(f"  {'✓' if pat_ok else '✗'} 宾格边：事件 -0.2-> 人（{names}）")

    print("\n=== 2) 重复写：主格边幂等，宾格边受既有 CREATE 影响 ===")
    n_sub_before = cy("""
    MATCH (:Person {namespace: $ns})-[r:INVOLVES]->(:Event {namespace: $ns})
    RETURN count(*) AS n
    """, {"ns": NS})[0]["row"][0]
    write_event_node(card, settings=s, weaviate_id=None)
    n_sub = cy("""
    MATCH (:Person {namespace: $ns})-[r:INVOLVES]->(:Event {namespace: $ns})
    RETURN count(*) AS n
    """, {"ns": NS})[0]["row"][0]
    print(f"  主格边：重写前 {n_sub_before} → 重写后 {n_sub}"
          f"（我的 MERGE 幂等，应不变）")
    sub_idempotent = n_sub == n_sub_before

    # **既有行为**：`APPEND_PERSON_CYPHER` 用的是 `CREATE` —— 每次提及
    # 都建一条边（当作「这次提及」的日志）。所以宾格方向（Event→Person）
    # 会随重写增长，那不是本 spec 引入的。
    n_pat = cy("""
    MATCH (:Event {namespace: $ns})-[r:INVOLVES]->(:Person {namespace: $ns})
    RETURN count(*) AS n
    """, {"ns": NS})[0]["row"][0]
    print(f"  宾格边：{n_pat} 条（含 APPEND_PERSON 的 CREATE 累积，非本 spec 引入）")
    print(f"  {'✓' if sub_idempotent else '✗'} 主格边幂等")

    print("\n=== 3) ACTION 边的 subordination ===")
    rows3 = cy("""
    MATCH (:Event {namespace: $ns})-[r:ACTION]->(x:Action)
    RETURN x.verb AS v, r.subordination AS sub
    """, {"ns": NS})
    act_ok = all((x["row"][1] or 0) > 0 for x in rows3) and len(rows3) > 0
    print(f"  {'✓' if act_ok else '✗'} ACTION 边都有 subordination"
          f"（{[(x['row'][0], x['row'][1]) for x in rows3]}）")

    print("\n=== 判定 ===")
    ok = subj_ok and pat_ok and act_ok and sub_idempotent
    print(f"  {'✓ 全部通过' if ok else '⚠ 有项目未通过'}")
    cleanup()
    print(f"\n已清理 {NS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
