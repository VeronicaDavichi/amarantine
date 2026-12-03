#!/usr/bin/env python3
"""删 Weaviate 里的非目标内容（备份后删）。

## 现状

`qq-10000000001-v2` 里 1799 张卡：
- 1793 张来自 `qq-485490399#w*`（目标群）
- **6 张 `session_id=None`** —— 开发会话（100b-app）误写进来的

其余 11 个群**在 Weaviate 里本来就没有卡**（之前误删后未重建），
所以「删其他群内容」实际只需要处理这 6 张。

## 只删 Weaviate

不动 SQLite `raw_quote` —— 那是源数据，后面重灌要用。
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")
BACKUPS = Path("/mnt/e/PycharmProjects/amarantine/backups")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


# 1) 找出 session_id 为空的卡
rows: list[dict] = []
offset = 0
while True:
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id summary date_start } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

targets = [r for r in rows if r.get("session_id") is None]
print(f"session_id 为空的卡：{len(targets)} 张")
for r in targets:
    print(f"  {str(r.get('date_start'))[:10]} {str(r.get('summary'))[:56]}")

if not targets:
    print("无需删除")
    sys.exit(0)

# 2) 备份
BACKUPS.mkdir(parents=True, exist_ok=True)
f = BACKUPS / f"cards-null-session-{time.strftime('%Y%m%d-%H%M%S')}.json"
f.write_text(json.dumps(targets, ensure_ascii=False, indent=1),
             encoding="utf-8")
print(f"\n已备份 → {f}（{f.stat().st_size} 字节）")

# 3) 逐条删（不用 batch delete 的 where，避免上次那种「匹配全表」事故）
from memory.services.weaviate_store import deterministic_uuid  # noqa: E402

deleted = 0
for r in targets:
    uid = deterministic_uuid(NS, str(r["event_id"]))
    req = urllib.request.Request(
        f"{base}/v1/objects/{COLLECTION}/{uid}", method="DELETE")
    try:
        resp = urllib.request.urlopen(req, timeout=60)
        if resp.status in (200, 204):
            deleted += 1
    except Exception as exc:  # noqa: BLE001
        print(f"  删除失败 {r['event_id']}: {type(exc).__name__}")

print(f"删除 {deleted}/{len(targets)} 张")

# 4) 核对总数
d = gql('{ Aggregate { MemoryEvent'
        + f'(where: {{path:["namespace"], operator: Equal, '
          f'valueText: "{NS}"}}) {{ meta {{ count }} }} }} }}')
n = (((d.get("data") or {}).get("Aggregate") or {})
     .get("MemoryEvent") or [{}])[0].get("meta", {}).get("count")
print(f"删除后域内卡片：{n}")
