#!/usr/bin/env python3
"""用可控数据验证层级查询逻辑（spec 071 T5/T6）。

## 为什么不能只在 v2 上测

v2 的 13 条边里只有 1 条正从属值（且实体是抽取错误的碎片）。
「没数据」不能证明「代码对」，所以造一个临时 namespace：
- 人 A（上级） -0.9-> 人 B（下级）
- 人 A 有两张卡：一张只涉及 A，一张同时涉及 A 和 B
- 层级查询应该只返回「只涉及 A」的那张（另一张别的通道能找到）

## 验什么

1. `down` 从 A 能找到 B（返回只涉及 A 的卡）
2. `up` 从 B 能找到 A
3. 平级（sub=0）的边不返回
4. 低于阈值的边不返回
"""
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()
NS = "verify071h"


def cy(q, params=None):
    stmt = {"statement": q}
    if params:
        stmt["parameters"] = params
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": [stmt]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=180).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


def cleanup() -> None:
    cy("MATCH (n {namespace: $ns}) DETACH DELETE n", {"ns": NS})


def main() -> int:
    cleanup()
    from memory.core.hierarchy import detect_direction, find_hierarchy

    print(f"=== 造数据（namespace {NS}）===")
    # 两个 Person，一条上下级边
    cy("""
    MERGE (a:Person {namespace: $ns, name: '上级甲'})
    MERGE (b:Person {namespace: $ns, name: '下级乙'})
    MERGE (c:Person {namespace: $ns, name: '平级丙'})
    MERGE (a)-[r:COLLABORATES_WITH]->(b)
    SET r.subordination = 0.9, r.confidence = 0.9
    MERGE (a)-[r2:COLLABORATES_WITH]->(c)
    SET r2.subordination = 0.0, r2.confidence = 0.9
    """, {"ns": NS})
    # 三张卡：e1 只涉及甲；e2 同时涉及甲乙；e3 只涉及丙
    cy("""
    MERGE (e1:Event {namespace: $ns, event_id: 'evt_a000000000000001'})
    SET e1.summary = '上级甲单独的一件事'
    MERGE (e2:Event {namespace: $ns, event_id: 'evt_a000000000000002'})
    SET e2.summary = '甲乙一起的事'
    MERGE (e3:Event {namespace: $ns, event_id: 'evt_a000000000000003'})
    SET e3.summary = '平级丙的事'
    MERGE (e4:Event {namespace: $ns, event_id: 'evt_a000000000000004'})
    SET e4.summary = '下级乙单独的一件事'
    WITH e1, e2, e3, e4
    MATCH (a:Person {namespace: $ns, name: '上级甲'})
    MATCH (b:Person {namespace: $ns, name: '下级乙'})
    MATCH (c:Person {namespace: $ns, name: '平级丙'})
    MERGE (e1)-[:INVOLVES]->(a)
    MERGE (e2)-[:INVOLVES]->(a)
    MERGE (e2)-[:INVOLVES]->(b)
    MERGE (e3)-[:INVOLVES]->(c)
    MERGE (e4)-[:INVOLVES]->(b)
    """, {"ns": NS})
    print("  上级甲 -0.9-> 下级乙（正从属）")
    print("  上级甲 -0.0-> 平级丙（平级）")
    print("  evt_...0001 只涉及甲 / 0002 同时涉及甲乙 / 0003 只涉及丙 / 0004 只涉及乙")

    print("\n=== 1) down：从「上级甲」找下级 ===")
    got = find_hierarchy(["上级甲"], NS, direction="down", settings=s)
    ids = got.event_ids
    print(f"  hits={len(ids)}  {ids}")
    ok1 = "evt_a000000000000001" in ids
    print(f"  {'✓' if ok1 else '✗'} 找到「只涉及甲」的卡")
    ok2 = "evt_a000000000000002" not in ids
    print(f"  {'✓' if ok2 else '✗'} 排除了「同时涉及甲乙」的卡（别的通道能找）")
    ok3 = "evt_a000000000000003" not in ids
    print(f"  {'✓' if ok3 else '✗'} 排除了平级丙的卡（sub=0 不走）")

    print("\n=== 2) up：从「下级乙」找上级 ===")
    got2 = find_hierarchy(["下级乙"], NS, direction="up", settings=s)
    print(f"  hits={len(got2.hits)}  {got2.event_ids}")
    ok5 = "evt_a000000000000004" in got2.event_ids
    print(f"  {'✓' if ok5 else '✗'} 找到「只涉及乙」的卡（乙的上级是甲）")

    print("\n=== 3) 阈值：sub=0 的边不走 ===")
    got3 = find_hierarchy(["上级甲"], NS, direction="down",
                          settings=s, min_subordination=0.95)
    print(f"  min_sub=0.95 → hits={len(got3.hits)}（0.9 的边被挡掉）")
    ok4 = len(got3.hits) == 0
    print(f"  {'✓' if ok4 else '✗'} 低于阈值被挡")

    print("\n=== 4) 意图识别串起来 ===")
    for q in ("上级甲的下级是谁", "下级乙的上级是谁", "猫猫糕"):
        d = detect_direction(q)
        if d is None:
            print(f"  {q:<20}→ 不走层级")
            continue
        names = ["上级甲"] if "上级甲" in q else (
            ["下级乙"] if "下级乙" in q else [])
        r = find_hierarchy(names, NS, direction=d.direction, settings=s)
        print(f"  {q:<20}→ {d.direction}（「{d.trigger}」）hits={len(r.hits)}")

    print("\n=== 结论 ===")
    all_ok = ok1 and ok2 and ok3 and ok4 and ok5
    print(f"  {'✓ 层级查询逻辑正确' if all_ok else '⚠ 有项目未通过'}")
    print("  （v2 当前没有真实上下级数据，所以只在可控数据上验证逻辑）")

    cleanup()
    print(f"\n已清理 {NS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
