#!/usr/bin/env python3
"""独立审查 commit 通道的三个保守取舍（走真实 HTTP，spec 068 复核）。

## 要验的

1. `trigger` 不在 context 里时，那条消息会不会丢
2. `conclusion` / `unresolved` 传了会不会落库
3. 兜底锚点用摘要 → 与 spec 067「summary 可改」的冲突范围
"""
from __future__ import annotations

import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project  # noqa: E402

NS = "verify068b"
TOKEN = "review-token"


def main() -> int:
    import sqlite3

    from fastapi.testclient import TestClient

    from memory.config import Settings
    from memory.entrypoints.admin_http import create_app
    from memory.services.raw_quote import db_path_from_settings
    from memory.services.weaviate_store import COLLECTION, WeaviateStore

    base = load_settings_from_project()
    settings = Settings()
    for f in settings.model_fields:
        if hasattr(base, f):
            try:
                setattr(settings, f, getattr(base, f))
            except Exception:  # noqa: BLE001
                pass
    settings.MEMORY_NAMESPACE = NS
    settings.ADMIN_TOKEN = TOKEN
    client = TestClient(create_app(settings))
    H = {"Authorization": f"Bearer {TOKEN}"}

    ws = WeaviateStore(base)

    def cards() -> list[dict]:
        where = '{path: ["namespace"], operator: Equal, valueText: "' + NS + '"}'
        q = ("query { Get { " + COLLECTION + f"(limit: 50, where: {where}) "
             "{ event_id summary raw_quote_ids conclusion unresolved } } }")
        data = ws._graphql(q)
        return (data.get("Get") or {}).get(COLLECTION) or []

    def raw_has(sub: str) -> int:
        con = sqlite3.connect(f"file:{db_path_from_settings(base)}?mode=ro",
                              uri=True)
        n = con.execute(
            "SELECT COUNT(*) FROM raw_quote WHERE namespace=? AND text LIKE ?",
            (NS, f"%{sub}%")).fetchone()[0]
        con.close()
        return n

    try:
        # ---------- 边界 1：trigger 不在 context 里 ----------
        print("=== 边界 1：trigger 不在 context 里 ===")
        r = client.post("/admin/memory/commit", headers=H, json={
            "namespace": NS, "source": "review", "session_id": "s1",
            "trigger": {"speaker": "鱼鱼子",
                        "text": "TRIGGER_ONLY_只在trigger里", "ts": None},
            "context": [
                {"speaker": "凉橙", "text": "CTX1_第一条"},
                {"speaker": "鱼鱼子", "text": "CTX2_第二条"},
            ],
            "events": [{"summary": "边界1测试", "source_indices": [1],
                        "entities": [{"name": "凉橙", "kind": "person"}]}],
        })
        print(f"  HTTP {r.status_code}")
        if r.status_code != 200:
            print(f"  响应：{r.text[:200]}")
        else:
            j = r.json()
            print(f"  quote_ids: {j['quote_ids']}（context 2 条）")
            n = raw_has("TRIGGER_ONLY")
            print(f"  原文表含 TRIGGER_ONLY: {n} 条")
            print("  ⚠ **trigger 未落库** —— 它不在 context 里就丢了"
                  if n == 0 else "  ✓ trigger 也落库")

        # ---------- 边界 2：conclusion / unresolved ----------
        print("\n=== 边界 2：conclusion / unresolved ===")
        r2 = client.post("/admin/memory/commit", headers=H, json={
            "namespace": NS, "source": "review", "session_id": "s2",
            "context": [{"speaker": "甲", "text": "CTX_边界2"}],
            "events": [{"summary": "边界2测试", "source_indices": [1],
                        "entities": [{"name": "甲", "kind": "person"}],
                        "conclusion": "结论应该是这句话",
                        "unresolved": ["待办A", "待办B"]}],
        })
        print(f"  HTTP {r2.status_code}")
        if r2.status_code == 200:
            tgt = [c for c in cards() if "边界2" in str(c.get("summary") or "")]
            if tgt:
                c = tgt[0]
                print(f"  conclusion: {c.get('conclusion')!r}")
                print(f"  unresolved: {c.get('unresolved')!r}")
                if not c.get("conclusion") and not c.get("unresolved"):
                    print("  ⚠ 传了但没落库（静默丢弃）")
                else:
                    print("  ✓ 落库了")

        # ---------- 边界 3：兜底锚点用摘要 ----------
        print("\n=== 边界 3：证据集完全相同的两张卡 ===")
        payload = {
            "namespace": NS, "source": "review", "session_id": "s3",
            "context": [{"speaker": "乙", "text": "CTX_边界3"}],
            "events": [
                {"summary": "同一证据的第一件事", "source_indices": [1],
                 "entities": [{"name": "乙", "kind": "person"}]},
                {"summary": "同一证据的第二件事", "source_indices": [1],
                 "entities": [{"name": "乙", "kind": "person"}]},
            ],
        }
        r3 = client.post("/admin/memory/commit", headers=H, json=payload)
        print(f"  HTTP {r3.status_code}")
        j3 = r3.json()
        print(f"  event_ids: {j3['event_ids']}")
        print(f"  created:   {j3['created']}")
        ok2 = len(set(j3["event_ids"])) == 2
        print(f"  {'✓' if ok2 else '✗'} 两张卡 id 不同（兜底生效）")

        # 改摘要后重报
        eid = j3["event_ids"][1]
        ws.update_summary(NS, eid, "第二件事（摘要被改过）")
        r4 = client.post("/admin/memory/commit", headers=H, json=payload)
        j4 = r4.json()
        same = j4["event_ids"] == j3["event_ids"]
        print(f"  改摘要后重报：{'✓ id 一致' if same else '⚠ id 变了'}")
        if not same:
            print(f"    新 ids: {j4['event_ids']}")
            print("    → 兜底锚点含摘要，改摘要后重报会算出新 id")

        # ---------- 边界 4：一般情况（单条原文）改摘要 ----------
        print("\n=== 边界 4：一般情况（单条原文）改摘要后重报 ===")
        p5 = {
            "namespace": NS, "source": "review", "session_id": "s5",
            "context": [{"speaker": "丙", "text": "CTX_边界4"}],
            "events": [{"summary": "原始摘要", "source_indices": [1],
                        "entities": [{"name": "丙", "kind": "person"}]}],
        }
        r5 = client.post("/admin/memory/commit", headers=H, json=p5)
        eid5 = r5.json()["event_ids"][0]
        ws.update_summary(NS, eid5, "改过的摘要")
        r6 = client.post("/admin/memory/commit", headers=H, json=p5)
        eid6 = r6.json()["event_ids"][0]
        print(f"  首次 {eid5}")
        print(f"  改摘要后重报 {eid6}")
        print(f"  {'✓ 一致 —— 锚点不受摘要影响' if eid5 == eid6 else '✗ 变了'}")

        print(f"\n共 {len(cards())} 张卡")
    finally:
        ws.close()

    print(f"\n清理：python3 harness/purge_namespace.py --namespace {NS} "
          f"--confirm 'purge {NS}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
