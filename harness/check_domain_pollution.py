#!/usr/bin/env python3
"""查：`qq-10000000001-v2` 里为什么有 100b-app 这类**开发会话**的卡？

## 疑点

重测模糊 query 时，「上次说的那个怎么样了」返回的头几条是：

```
2026-12-02 修 100b-app 的加载失败 bug：抓首页报 "Software...
2026-12-02 主人反馈 100b-app 的已知 bug...
```

这是**开发会话**的内容，不该出现在 QQ 群域里。要么是域写错，要么是这个域
混了多个来源。
"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


# 1) 全量拉，按 session 统计 + 找非 QQ 来源
rows: list[dict] = []
offset = 0
while True:
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id date_start summary ingested_at } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

print(f"总数 {len(rows)}")
print("\n=== 按 session_id ===")
from collections import Counter  # noqa: E402

for sid, n in Counter(str(r.get("session_id")) for r in rows).most_common(12):
    print(f"  {sid:<26}{n}")

print("\n=== 可疑（含开发/会话关键词）===")
KEYS = ("100b", "100bcards", "adb", "红魔", "WebView", "截图", "skill",
        "spec", "pytest", "commit")
sus = [r for r in rows
       if any(k.lower() in str(r.get("summary") or "").lower() for k in KEYS)]
print(f"  命中 {len(sus)} 张")
for r in sus[:8]:
    print(f"    session={r.get('session_id')!r} date={r.get('date_start')}")
    print(f"      {str(r.get('summary'))[:70]}")
