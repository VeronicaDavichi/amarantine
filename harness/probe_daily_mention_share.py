#!/usr/bin/env python3
"""验证「当日提及占比」这个信号有没有区分度（spec 065 选项 5）。

## 用户的思路

> 短时间内反复提及，用一天吧，一天内提及数量超过当日抽取实体总数，
> 按比例算强度加进去

即：

```
intensity(E, D) = E 在 D 日的提及次数 / D 日抽取到的实体总数
```

## 要验什么

1. 有没有数据可算（卡片上有 `entity_names` + `date_start`）
2. 占比的**分布有没有区分度** —— 如果所有实体占比都差不多，
   这个信号就是噪声，加进 importance 也没用
3. 极端值：会不会被刷屏词霸占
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

print(f"卡片 {len(rows)} 张")

# 按自然日聚合：日 → {实体: 提及次数}
per_day: dict[str, Counter] = defaultdict(Counter)
cards_with_ents = 0
for r in rows:
    # entity_names 是 text[]，GraphQL 直接返回 list
    names = [str(x) for x in (r.get("entity_names") or []) if x]
    if not names:
        continue
    cards_with_ents += 1
    day = str(r.get("date_start") or "")[:10]
    if not day:
        continue
    for n in names:
        per_day[day][str(n)] += 1

print(f"有实体的卡 {cards_with_ents}（{cards_with_ents/max(1,len(rows)):.0%}）")
print(f"覆盖天数 {len(per_day)}")

if not per_day:
    print("✗ 没有可算的数据")
    sys.exit(0)

print()
print("=" * 74)
print("每日：实体数 / 提及总数 / 最强实体的占比")
print("=" * 74)
print(f"{'日期':<12}{'实体数':>7}{'提及数':>8}  最强实体（占比）")
shares_all: list[float] = []
for day, c in sorted(per_day.items())[-14:]:
    total = sum(c.values())
    distinct = len(c)
    top, topn = c.most_common(1)[0]
    share = topn / total
    shares_all.append(share)
    print(f"{day:<12}{distinct:>7}{total:>8}  {top[:16]}（{share:.1%}）")

# 全库分布：每个 (日, 实体) 的占比
allp: list[float] = []
for day, c in per_day.items():
    total = sum(c.values())
    if total < 10:
        continue
    for name, n in c.items():
        allp.append(n / total)

allp.sort()
if allp:
    def pct(x: float) -> float:
        return allp[min(len(allp) - 1, int(len(allp) * x))]

    print()
    print("=" * 74)
    print(f"全部（日, 实体）占比分布：n={len(allp)}")
    print("=" * 74)
    print(f"  P10  {pct(0.10):.3%}")
    print(f"  P50  {pct(0.50):.3%}")
    print(f"  P90  {pct(0.90):.3%}")
    print(f"  P99  {pct(0.99):.3%}")
    print(f"  max  {allp[-1]:.3%}")
    print(f"  均值 {sum(allp)/len(allp):.3%}")

    # 区分度：P90 / P50
    print()
    print("=== 判定 ===")
    p50, p90 = pct(0.5), pct(0.9)
    if p90 >= p50 * 3:
        print(f"  ✓ 有区分度：P90 是 P50 的 {p90/max(p50,1e-9):.1f} 倍")
    else:
        print(f"  ⚠ 区分度弱：P90 仅为 P50 的 {p90/max(p50,1e-9):.1f} 倍 —— "
              f"大部分实体占比接近，信号可能偏噪声")
