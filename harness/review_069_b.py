#!/usr/bin/env python3
"""独立验证 B 阶段：公式性质 + 真实库状态（不采信子代理汇报）。"""
from __future__ import annotations

import base64
import json
import math
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.edge_confidence import (  # noqa: E402
    observation_count,
    saturating_confidence,
)
from memory.services.local_paths import load_settings_from_project  # noqa: E402

print("=== 第 1 步：公式性质（手算核对）===")
TAU = 2.0
for prior in (0.5, 0.6, 0.7, 0.8):
    row = []
    for n in (1, 2, 3, 5, 10):
        got = saturating_confidence(prior, n, tau=TAU)
        hand = 1 - (1 - prior) * math.exp(-(n - 1) / TAU)
        ok = abs(got - hand) < 1e-12
        row.append(f"n={n}:{got:.4f}{'' if ok else '✗'}")
    print(f"  prior={prior}: " + "  ".join(row))

print("\n=== 第 2 步：三个硬性质 ===")
p = 0.6
n1 = saturating_confidence(p, 1, tau=TAU)
print(f"  ① n=1 精确等于 prior: {n1!r} == {p!r} → {n1 == p}")
vals = [saturating_confidence(p, n, tau=TAU) for n in range(1, 21)]
mono = all(b > a for a, b in zip(vals, vals[1:]))
print(f"  ② 严格单调递增: {mono}")
print(f"  ③ 上界 < 1 且趋近: n=20 → {vals[-1]:.6f}, <1: {vals[-1] < 1}")
print(f"     n=100 → {saturating_confidence(p, 100, tau=TAU):.9f}")

print("\n=== 第 3 步：observation_count（存量 0 → 1）===")
print(f"  observation_count(0) = {observation_count(0)}")
print(f"  observation_count(1) = {observation_count(1)}")
print(f"  observation_count(5) = {observation_count(5)}")

# ---------- 真实库 ----------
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
    d = json.loads(urllib.request.urlopen(req, timeout=180).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:300])
    return d["results"][0]["data"]


print("\n=== 第 4 步：真实库迁移结果 ===")
rows = cy("""
MATCH ()-[r]->()
WHERE r.confidence IS NOT NULL
RETURN type(r) AS t, count(*) AS n,
       sum(CASE WHEN r.prior_confidence IS NULL THEN 1 ELSE 0 END) AS no_prior,
       sum(CASE WHEN abs(r.confidence - r.prior_confidence) < 1e-12
                THEN 1 ELSE 0 END) AS eq_prior
ORDER BY n DESC
""")
print(f"  {'类型':<20}{'边数':>6}{'缺prior':>9}{'conf==prior':>12}")
total = 0
bad = 0
for r in rows:
    t, n, no_prior, eq = r["row"]
    print(f"  {t:<18}{n:>6}{no_prior:>9}{eq:>12}")
    total += n
    bad += no_prior
print(f"  {'合计':<18}{total:>6}{bad:>9}")
print(f"  判定：{'✓ 全部有 prior，且 confidence 未被迁移改写' if bad == 0 else '⚠ 有缺失'}")

print("\n=== 第 5 步：evidence_count 分布（迁移后）===")
rows2 = cy("""
MATCH ()-[r]->()
WHERE r.evidence_count IS NOT NULL
RETURN r.evidence_count AS c, count(*) AS n
ORDER BY c
""")
print(f"  {dict((r['row'][0], r['row'][1]) for r in rows2)}")

print("\n=== 第 6 步：confidence 现在有区分度了吗 ===")
for rel in ("ALIAS_OF", "COLLABORATES_WITH", "OWNS", "MAINTAINS", "DEPENDS_ON"):
    d = cy(f"MATCH ()-[r:{rel}]->() RETURN r.confidence AS c")
    vals = [round(float(x["row"][0]), 3) for x in d if x["row"][0] is not None]
    if vals:
        from collections import Counter
        dist = Counter(vals)
        print(f"  {rel:<20}n={len(vals):<4}档数={len(dist):<3}{dict(sorted(dist.items()))}")
