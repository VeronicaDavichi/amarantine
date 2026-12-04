#!/usr/bin/env python3
"""选项 5 的决定性检验：占比信号落到**卡片**还有区分度吗？

## 为什么必须验这一步

实体层占比有区分度（P90/P50 = 4.9），但**卡片**要的是
「这张卡提到的最强实体的占比」。

如果每张卡都提到「Veronica」（本人最活跃），那所有卡的强度都差不多 →
**等于没有区分度**，加进 importance 也只是整体平移。

## 怎么算

对每张卡：
    boost(card) = max over e in card.entity_names of share(e, card.date_start)

然后看 boost 的分布，以及与现有 importance 的相关性/重叠。
"""
import json
import os
import sys
import urllib.request
from collections import Counter, defaultdict

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION

s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")
#: 记忆域**只从环境/配置读**，不写号码字面量 ——
#: `harness/scrub_privacy.py --apply` 会把真实群号改写成占位符，
#: 写死会让守卫测试反复报警。
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


rows: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id entity_names date_start importance } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

per_day: dict[str, Counter] = defaultdict(Counter)
for r in rows:
    day = str(r.get("date_start") or "")[:10]
    if not day:
        continue
    for n in (r.get("entity_names") or []):
        per_day[day][str(n)] += 1

day_total = {d: sum(c.values()) for d, c in per_day.items()}

boosted: list[tuple[str, float, float]] = []   # (event_id, boost, importance)
skipped = 0
for r in rows:
    day = str(r.get("date_start") or "")[:10]
    names = [str(x) for x in (r.get("entity_names") or []) if x]
    if not day or not names or day_total.get(day, 0) < 10:
        skipped += 1
        continue
    tot = day_total[day]
    best = max(per_day[day][(n)] / tot for n in names)
    boosted.append((str(r.get("event_id")), best,
                    float(r.get("importance") or 0.0)))

print(f"可算的卡 {len(boosted)}，跳过 {skipped}")
if not boosted:
    sys.exit(0)

vals = sorted(b for _e, b, _i in boosted)


def pct(x: float) -> float:
    return vals[min(len(vals) - 1, int(len(vals) * x))]


print()
print("=" * 72)
print("卡片层 boost 分布")
print("=" * 72)
for label, q in (("P10", 0.10), ("P25", 0.25), ("P50", 0.50),
                 ("P75", 0.75), ("P90", 0.90), ("P99", 0.99)):
    print(f"  {label:<4}{pct(q):>8.3%}")
print(f"  max {vals[-1]:>8.3%}")
print(f"  min {vals[0]:>8.3%}")
print(f"  均值 {sum(vals)/len(vals):>7.3%}")

# 区分度
p50, p90 = pct(0.5), pct(0.9)
print()
print("=== 判定 ===")
if p90 >= p50 * 2 and (vals[-1] - vals[0]) > 0.02:
    print(f"  ✓ 卡片层有区分度：P90 {p90:.2%} 是 P50 {p50:.2%} 的 "
          f"{p90/max(p50,1e-9):.1f} 倍")
else:
    print(f"  ⚠ 卡片层区分度弱：P90 {p90:.2%} / P50 {p50:.2%}，"
          f"绝大部分卡挤在一起")

# 现有 importance 的区分度做对照
imp = sorted(i for _e, _b, i in boosted)
ip50 = imp[len(imp) // 2]
ip90 = imp[int(len(imp) * 0.9)]
print()
print("对照 —— 现有 importance：")
print(f"  P50 {ip50:.3f} / P90 {ip90:.3f} / max {imp[-1]:.3f}"
      f"  （跨度 {imp[-1]-imp[0]:.3f}）")
print(f"  跨度对比：boost 跨度 {vals[-1]-vals[0]:.3f} vs importance 跨度 "
      f"{imp[-1]-imp[0]:.3f}")

# 最常被卡引用的实体（看是否全是本人）
print()
print("=" * 72)
print("哪些实体贡献了最高的 boost（前 10 张卡）")
print("=" * 72)
top = sorted(boosted, key=lambda x: -x[1])[:10]
for eid, b, i in top:
    row = next((r for r in rows if str(r.get("event_id")) == eid), None)
    names = (row or {}).get("entity_names") or []
    day = str((row or {}).get("date_start") or "")[:10]
    print(f"  {day}  boost={b:.2%}  importance={i:.2f}  实体={names[:3]}")
