#!/usr/bin/env python3
"""按「当日提及占比」回填 importance（spec 065 选项 5）。

公式（用户确认的参数）：

```
share(e, D) = mention_count(e, D) / mention_total(D)
boost(card) = min(0.5, max_share_of_card_entities)
importance  = min(1.0, 非提及部分 + 0.5 × boost)
```

## 幂等

卡片上存 `mention_boost`，重算时先减掉上次加成再加新的 —— 见
`core/mention_share.boosted_importance` 的推导。

## 用法

    python3 harness/apply_mention_boost.py --namespace <ns>            # 预演
    python3 harness/apply_mention_boost.py --namespace <ns> --apply    # 真写
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.mention_share import (  # noqa: E402
    MIN_DAY_TOTAL,
    RAW_CAP,
    W_REPEAT,
    plan_updates,
)
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.weaviate_store import (  # noqa: E402
    COLLECTION,
    deterministic_uuid,
)

#: 记忆域**只从环境/配置读**，不写号码字面量（scrub_privacy 会改写字面量，
#: 写死会让守卫测试反复报警）。
DEFAULT_NS = (os.environ.get("MEMORY_NAMESPACE")
              or str(getattr(load_settings_from_project(),
                             "MEMORY_NAMESPACE", ""))
              or "")


def fetch_cards(base: str, ns: str) -> list[dict]:
    rows: list[dict] = []
    offset = 0
    while True:
        q = ('{ Get { ' + COLLECTION
             + f'(where: {{path:["namespace"], operator: Equal, '
               f'valueText: "{ns}"}}, limit: 500, offset: {offset}) '
             + "{ event_id entity_names date_start importance mention_boost }"
             + " } }")
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=300).read())
        got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
        if not got:
            break
        rows.extend(got)
        if len(got) < 500:
            break
        offset += 500
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", default=DEFAULT_NS)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 张（调试）")
    args = ap.parse_args()
    ns = args.namespace
    if not ns:
        print("✗ 没有 namespace（用 --namespace 或设 MEMORY_NAMESPACE）")
        return 1

    s = load_settings_from_project()
    base = str(s.WEAVIATE_URL).rstrip("/")
    cards = fetch_cards(base, ns)
    print(f"域 {ns}：{len(cards)} 张卡")
    if args.limit:
        cards = cards[: args.limit]

    plan = plan_updates(cards)
    changed = [p for p in plan if p["changed"]]
    print(f"参数：W_REPEAT={W_REPEAT}  RAW_CAP={RAW_CAP}  "
          f"MIN_DAY_TOTAL={MIN_DAY_TOTAL}")
    print(f"需要更新 {len(changed)} / {len(plan)} 张")

    if changed:
        imps = sorted(p["new_importance"] for p in plan)
        print(f"新 importance：min={imps[0]:.3f} P50="
              f"{imps[len(imps)//2]:.3f} max={imps[-1]:.3f} "
              f"跨度={imps[-1]-imps[0]:.3f}")
        boosts = sorted(p["boost"] for p in plan)
        print(f"boost：P50={boosts[len(boosts)//2]:.3%} "
              f"max={boosts[-1]:.1%}")
        print("\n变动最大的 8 张：")
        for p in sorted(changed,
                        key=lambda x: -abs(x["new_importance"]
                                           - x["old_importance"]))[:8]:
            print(f"  {p['event_id']}  {p['old_importance']:.3f} → "
                  f"{p['new_importance']:.3f}  boost={p['boost']:.1%}")

    if not args.apply:
        print("\n（预演；加 --apply 才写库）")
        return 0

    done = failed = 0
    for p in changed:
        uid = deterministic_uuid(ns, p["event_id"])
        body = json.dumps({"properties": {
            "importance": float(p["new_importance"]),
            "mention_boost": float(p["boost"]),
        }}).encode()
        req = urllib.request.Request(
            f"{base}/v1/objects/{COLLECTION}/{uid}", data=body,
            headers={"Content-Type": "application/json"}, method="PATCH")
        try:
            r = urllib.request.urlopen(req, timeout=60)
            if r.status in (200, 204):
                done += 1
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            if failed <= 3:
                print(f"  ✗ {p['event_id']}: {type(exc).__name__}: {exc}")
    print(f"\n写入 {done} 张，失败 {failed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
