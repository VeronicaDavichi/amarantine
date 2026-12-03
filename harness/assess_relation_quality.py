#!/usr/bin/env python3
"""评估 build_relations 产出的语义边质量 —— 决定 069/070 该补数据还是标空。

## 为什么要先评估

`OWNS`/`MAINTAINS`/`DEPENDS_ON`/`COLLABORATES_WITH` 现在全是 0，
069 C（语义扩展）和 070（交集/并集）因此**无数据可用**。

`build_relations.py` 能建出 47 条，但抽样看到明显噪声：
```
群相册新增加了2张《白丝萝莉》[图片][图片] -[OWNS]-> 丝萝
OCR -[COLLABORATES_WITH]-> Veronica Davichi
token -[COLLABORATES_WITH]-> Veronica Davichi
```

所以要先量化：**47 条里有几条主语/宾语是真人**。
"""
import base64
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.generic_terms import generic_terms  # noqa: E402
from memory.services.labeler import _judge_name  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.core.speaker import parse_speaker  # noqa: E402
import sqlite3  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()

# 真实发言人名（最可靠的「这是人」信号）
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
speakers = set()
for (text,) in con.execute(
        "SELECT text FROM raw_quote WHERE namespace=?", (NS,)):
    sp = parse_speaker(text or "")
    if sp:
        speakers.add(sp)
con.close()

# 图上的 Person 节点
def cy(q, params=None):
    st = {"statement": q}
    if params:
        st["parameters"] = params
    req = urllib.request.Request(
        "http://127.0.0.1:7474/db/neo4j/tx/commit",
        data=json.dumps({"statements": [st]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    return d["results"][0]["data"] if not d.get("errors") else []

persons = {r["row"][0] for r in cy(
    "MATCH (p:Person {namespace:$ns}) RETURN p.name AS n", {"ns": NS})}

GEN = generic_terms(s)
print(f"发言人口径 {len(speakers)} 人，图上 Person {len(persons)} 个，"
      f"泛词 {len(GEN)} 个")

# 复算 build_relations 的行为通道（不写库，只取候选）
rows = cy("""
MATCH (p:Person {namespace:$ns})<-[:INVOLVES]-(e:Event {namespace:$ns})
      -[:ACTION]->(a:Action)<-[:ACTION]-(e2:Event {namespace:$ns})
      -[:INVOLVES]->(p2:Person {namespace:$ns})
WHERE p.key <> p2.key
RETURN p.name AS subject, p2.name AS other, count(DISTINCT e2) AS n
""", {"ns": NS})
print(f"协作候选（行为通道口径）：{len(rows)} 组")


def is_speaker(name: str) -> bool:
    """前缀说话人里出现过 —— 最可靠的「是人」信号。"""
    n = str(name or "").strip()
    if not n:
        return False
    if n in speakers:
        return True
    return any(n in sp for sp in speakers)


print()
print("=" * 66)
print("抽样：行为通道的候选主语，有多少是真实发言人")
print("=" * 66)
good = bad = 0
bad_samples = []
for r in rows[:60]:
    subj = str(r["row"][0])
    if is_speaker(subj):
        good += 1
    else:
        bad += 1
        if len(bad_samples) < 8:
            bad_samples.append(subj)

total = good + bad
print(f"  检查 {total} 个主语：真实发言人 {good}，非发言人 {bad}"
      f"（{bad/max(1,total):.0%} 可疑）")
if bad_samples:
    print("  可疑样例：")
    for x in bad_samples:
        print(f"    {x!r}")
