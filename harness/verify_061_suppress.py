#!/usr/bin/env python3
"""验证 entity_suppress 是否真的起作用（spec 061 诊断）。

## 要查的

1. 屏蔽一个名字后，**新卡**的 `entity_names` 里还有没有他
2. 图上的 `(:Entity)` / `(:Person)` 节点会不会再建
3. 抽取阶段有没有过滤（代码看是只在写图时过滤 —— 需要实证）

## 为什么怀疑

`grep` 显示 `labeler.py`（抽取）**没有**调用 `entity_suppress`，
只有 `graph_outbox.py`（写图）调用。如果真是这样，那：
- Weaviate 卡的 `entity_names` 里仍有被屏蔽的名字
- 按实体召回仍能命中他
- 只是图上没节点

那就是**屏蔽不彻底**。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8799"
NS = "verify061"
TARGET = "乌角鲨"   # 要屏蔽的名字


def token() -> str:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("ADMIN_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("找不到 ADMIN_TOKEN")


TOKEN = token()


def _req(path: str, *, method: str = "GET", body=None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def gql(q: str) -> dict:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("WEAVIATE_URL="):
            url = line.split("=", 1)[1].strip().rstrip("/")
            break
    else:
        url = "http://127.0.0.1:8081"
    req = urllib.request.Request(
        f"{url}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


DIALOG = [
    ("2026-11-30T13:01:00+08:00", "乌角鲨：今天加班到很晚，累死了"),
    ("2026-11-30T13:02:00+08:00", "我：早点休息"),
]


def main() -> int:
    # 1) 先屏蔽
    print(f"=== 1) 屏蔽「{TARGET}」 ===")
    try:
        r = _req(f"/admin/entities/suppress?name={TARGET}&namespace={NS}",
                 method="POST",
                 body={"reason": "测试屏蔽", "detail": "spec 061 诊断"})
        print(f"  结果: {json.dumps(r, ensure_ascii=False)[:160]}")
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ 屏蔽接口失败: {type(exc).__name__}: {exc}")
        print("  （可能需要不同路径/方法，先看接口列表）")
        try:
            got = _req(f"/admin/entities/suppress?namespace={NS}")
            print(f"  列表: {json.dumps(got, ensure_ascii=False)[:200]}")
        except Exception as exc2:  # noqa: BLE001
            print(f"  列表也失败: {exc2}")

    # 2) ingest 含该名字的对话
    print(f"\n=== 2) ingest 含「{TARGET}」的对话 ===")
    turns = [{"role": "user", "text": t, "ts": ts} for ts, t in DIALOG]
    job = _req("/admin/ingest", method="POST", body={
        "namespace": NS, "dedupe_key": f"v061-{int(time.time())}",
        "source": "verify061", "session_id": "s061", "turns": turns,
    })
    jid = job.get("job_id")
    for _ in range(40):
        time.sleep(3)
        st = _req(f"/admin/ingest/{jid}")
        if st.get("status") in ("done", "failed"):
            print(f"  status={st.get('status')} events={st.get('events_created')}")
            break

    # 3) 检查卡的 entity_names
    print(f"\n=== 3) 新卡的 entity_names 里还有没有「{TARGET}」 ===")
    d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + NS + '"}, limit: 50) '
            '{ event_id summary entity_names } } }')
    cards = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    print(f"  卡片 {len(cards)} 张")
    leak = [c for c in cards if TARGET in (c.get("entity_names") or [])]
    for c in cards[:5]:
        print(f"    {c['event_id']}  entity_names={c.get('entity_names')}")
    if leak:
        print(f"\n  ✗ **{len(leak)} 张卡的 entity_names 里有「{TARGET}」** "
              f"—— 抽取阶段没过滤，屏蔽不彻底")
    else:
        print(f"\n  ✓ entity_names 里没有「{TARGET}」")

    # 4) 检查图
    print(f"\n=== 4) 图上有没有「{TARGET}」 ===")
    import base64

    NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
    auth = "Basic " + base64.b64encode(b"neo4j:password").decode()

    def cy(q, params=None):
        stmt = {"statement": q}
        if params:
            stmt["parameters"] = params
        req = urllib.request.Request(
            NEO, data=json.dumps({"statements": [stmt]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": auth})
        return json.loads(urllib.request.urlopen(req, timeout=120).read())[
            "results"][0]["data"]

    nodes = cy("MATCH (n) WHERE n.name = $nm AND n.namespace = $ns "
               "RETURN labels(n) AS labs", {"nm": TARGET, "ns": NS})
    if nodes:
        print(f"  ✗ 图上仍有节点: {[r['row'] for r in nodes]}")
    else:
        print(f"  ✓ 图上没有「{TARGET}」的节点")

    print(f"\n清理：python3 harness/purge_namespace.py --namespace {NS} "
          f"--confirm 'purge {NS}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
