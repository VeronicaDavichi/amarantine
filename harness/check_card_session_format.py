#!/usr/bin/env python3
"""核对：Weaviate 卡片的 session_id 是否还是旧格式（我只迁了 raw_quote）。"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.session_identity import parse_session_identity  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.weaviate_store import COLLECTION  # noqa: E402

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


cnt: Counter = Counter()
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
        cnt[str(r.get("session_id"))] += 1
    if len(rows) < 500:
        break
    offset += 500

print(f"卡片 {sum(cnt.values())} 张，session 分布：")
old = new = 0
for sid, n in cnt.most_common():
    is_new = parse_session_identity(sid) is not None
    if is_new:
        new += n
    else:
        old += n
    print(f"  {sid:<26}{n:>6}  {'新格式' if is_new else '← 旧格式'}")
print(f"\n新格式 {new} 张，旧格式 {old} 张")
