#!/usr/bin/env python3
"""验证 spec 067：锚定原文 + 显式改摘要（真库）。

## 两条断言

1. **锚定**：同原文、不同摘要重报 → 同一个 id、不裂成两条
2. **可改**：显式调 `update_summary` → 摘要真的变了，且 BM25 能搜到新词

## 为什么分两步

「重报」不做覆盖是**有意保护**（防意外改写历史）。
「改摘要」必须走显式接口 —— 那是意图，不是副作用。
"""

from __future__ import annotations

import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from datetime import datetime, timezone  # noqa: E402

from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import RawQuoteStore, db_path_from_settings  # noqa: E402
from memory.services.remember import remember_event  # noqa: E402
from memory.services.weaviate_store import COLLECTION, WeaviateStore  # noqa: E402

NS = "verify067"
QID = "msg_anchor_test_001"
S1 = "张三说他要换工作"
S2 = "张三说要换工作，原因是薪资不满且想去杭州"


def cards(ws) -> list[dict]:
    where = '{path: ["namespace"], operator: Equal, valueText: "' + NS + '"}'
    q = ("query { Get { " + COLLECTION + f"(limit: 10, where: {where}) "
         "{ event_id summary summary_tokens } } }")
    data = ws._graphql(q)
    return (data.get("Get") or {}).get(COLLECTION) or []


def main() -> int:
    s = load_settings_from_project()
    RawQuoteStore(db_path_from_settings(s)).put(
        namespace=NS, quote_id=QID, text="张三：我要换工作了，薪资太低",
        role="user", source="verify067", ts="2026-11-30T10:00:00+08:00",
    )

    print("=== 1) 锚定：同原文写两次，摘要不同 ===")
    r1 = remember_event(namespace=NS, summary=S1, raw_quote_ids=[QID], settings=s,
                        msg_time=datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc))
    r2 = remember_event(namespace=NS, summary=S2, raw_quote_ids=[QID], settings=s,
                        msg_time=datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc))
    print(f"  第一次 id={r1.event_id} created={r1.created}")
    print(f"  第二次 id={r2.event_id} created={r2.created}")
    ok_anchor = r1.event_id == r2.event_id
    print(f"  {'✓' if ok_anchor else '✗'} id 相同（锚定生效）")

    ws = WeaviateStore(s)
    try:
        rows = cards(ws)
        print(f"  库里卡数：{len(rows)}  {'✓' if len(rows) == 1 else '✗'}")
        print(f"  当前摘要：{(rows[0].get('summary') or '')[:44] if rows else '—'}")

        print("\n=== 2) 显式改摘要 ===")
        changed = ws.update_summary(NS, r1.event_id, S2)
        print(f"  update_summary → {changed}")

        rows2 = cards(ws)
        cur = str(rows2[0].get("summary") or "") if rows2 else ""
        print(f"  改后摘要：{cur[:50]}")
        ok_update = cur == S2
        print(f"  {'✓' if ok_update else '✗'} 摘要已更新")

        # 3) BM25 能搜到新词吗（「薪资」只在 S2 里）
        print("\n=== 3) BM25 索引是否同步（搜「薪资」）===")
        toks = str(rows2[0].get("summary_tokens") or "")
        hit = "薪资" in toks
        print(f"  summary_tokens 含「薪资」：{'✓' if hit else '✗'}")
        if not hit:
            print(f"  tokens 片段：{toks[:80]}")
    finally:
        ws.close()

    print(f"\n{'验收':<22}{'结果'}")
    print("-" * 36)
    print(f"{'锚定（id 稳定）':<22}{'✓' if ok_anchor else '✗'}")
    print(f"{'不重复建卡':<22}{'✓' if len(rows) == 1 else '✗'}")
    print(f"{'摘要可改':<22}{'✓' if ok_update else '✗'}")
    print(f"{'BM25 同步':<22}{'✓' if hit else '✗'}")

    if ok_anchor and ok_update and hit and len(rows) == 1:
        print("\n✓ 全部通过：原文锚定 + 摘要可改 + 索引同步")
    print(f"\n清理：python3 harness/purge_namespace.py --namespace {NS} "
          f"--confirm 'purge {NS}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
