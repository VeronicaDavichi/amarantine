#!/usr/bin/env python3
"""把 Weaviate 卡片的 `session_id` 也迁到新格式（补齐半成品迁移）。

## 我的疏漏

spec 079 只迁了 `raw_quote.session_id`，**卡片没迁**：
3016 张卡全是旧格式（`qq-485490399#w1` 等）。

## 为什么必须修

```python
_recent_cards(namespace, session_id, settings)   # 按 session 查「已有关卡」
```

迁移后调用方传的是 `qq-g-485490399`，而卡片上还是 `qq-485490399#w1`
→ **查不到已有关卡** → `merge_into` 判断退化 → 跨窗口的同一件事仍会被
拆成两张卡。**这正是用户要求改命名时想解决的问题之一，不修就等于没做。**

## 做法

1. 读权威群列表，算出每个旧 session 的新身份
2. 逐卡 PATCH `session_id`（只改这一个属性）
3. 复核：全部新格式 + 卡片数不变
"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/harness")
sys.stdout.reconfigure(encoding="utf-8")

from classify_session_kind import authoritative_group_codes  # noqa: E402
from memory.core.session_identity import (  # noqa: E402
    parse_session_identity,
    session_identity,
    strip_window,
)
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.weaviate_store import (  # noqa: E402
    COLLECTION,
    deterministic_uuid,
)

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
base = str(s.WEAVIATE_URL).rstrip("/")
codes = authoritative_group_codes()
print(f"权威群号 {len(codes)} 个")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


cards: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not rows:
        break
    cards.extend(rows)
    if len(rows) < 500:
        break
    offset += 500
print(f"卡片 {len(cards)} 张")

# 旧 session → 新身份
import re  # noqa: E402

plan: dict[str, str] = {}
for c in cards:
    sid = str(c.get("session_id") or "")
    if parse_session_identity(sid) is not None:
        continue                    # 已是新格式
    base_sid = strip_window(sid)
    m = re.search(r"(\d+)$", base_sid)
    if not m:
        continue                    # probe-test 之类，跳过
    num = m.group(1)
    kind = "g" if num in codes else "p"
    plan[sid] = session_identity("qq", kind, num)

print(f"需要迁移的 session 值 {len(plan)} 种：")
for old, new in list(plan.items())[:15]:
    n = sum(1 for c in cards if str(c.get("session_id")) == old)
    print(f"  {old:<26}→ {new:<24}{n:>5} 张")

# 逐卡 PATCH
done = failed = 0
for c in cards:
    sid = str(c.get("session_id") or "")
    new = plan.get(sid)
    if not new:
        continue
    eid = str(c["event_id"])
    uid = deterministic_uuid(NS, eid)
    body = json.dumps({"properties": {"session_id": new}}).encode()
    req = urllib.request.Request(
        f"{base}/v1/objects/{COLLECTION}/{uid}", data=body,
        headers={"Content-Type": "application/json"}, method="PATCH")
    try:
        r = urllib.request.urlopen(req, timeout=60)
        if r.status in (200, 204):
            done += 1
        else:
            failed += 1
    except Exception:  # noqa: BLE001
        failed += 1
print(f"\n更新 {done} 张，失败 {failed}")

# 复核
after: Counter = Counter()
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not rows:
        break
    for r in rows:
        after[str(r.get("session_id"))] += 1
    if len(rows) < 500:
        break
    offset += 500

print("\n=== 迁移后 ===")
allnew = 0
for sid, n in after.most_common():
    is_new = parse_session_identity(sid) is not None
    allnew += n if is_new else 0
    print(f"  {sid:<26}{n:>6}  {'✓' if is_new else '← 仍旧格式'}")
print(f"\n新格式 {allnew}/{sum(after.values())}")
