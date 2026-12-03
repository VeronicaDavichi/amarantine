#!/usr/bin/env python3
"""从「A 用称呼点人 → B 引用回应」推断别名，输出候选报告（spec 080）。

## 用法

    # 只看报告（默认，不写库）
    python harness/infer_alias_from_reply.py --corpus /tmp/c485.json

    # 真写进图（走 append_alias_edges，与用户声明的边同构）
    python harness/infer_alias_from_reply.py --corpus ... --apply

## 只读不改

默认只打印：

- **够格的声明**（≥2 次触发）—— 会写成 `ALIAS_OF` 边
- **未够格的候选**（1 次）—— 只列出来，不建边

要看「为什么某条没建边」，看候选区的 `reason`。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.alias_from_reply import (  # noqa: E402
    build_claims,
    collect_evidence,
    confidence_for,
)


def load_messages(path: str) -> list[dict]:
    """读语料文件（导出脚本会先打几行日志，从第一个 `{` 开始才是 JSON）。"""
    raw = open(path, encoding="utf-8").read()
    start = raw.index("{")
    data = json.loads(raw[start:])
    msgs = data.get("messages") or []
    # corpus 格式用 `msg_id`/`reply_to`；兼容 raw 格式的 `msgId`
    for m in msgs:
        if "msg_id" not in m and "msgId" in m:
            m["msg_id"] = m.get("msgId")
    return msgs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True, help="导出的语料 JSON")
    ap.add_argument("--min-evidence", type=int, default=2)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--namespace", default="")
    args = ap.parse_args()

    msgs = load_messages(args.corpus)
    with_reply = sum(1 for m in msgs if m.get("reply_to"))
    print(f"消息 {len(msgs)} 条，其中带引用 {with_reply} 条"
          f"（{with_reply / max(1, len(msgs)):.1%}）")
    if not with_reply:
        print("\n✗ 没有引用数据 —— 这份语料是用旧版导出脚本生成的。")
        print("  需要先带上 msg_id/reply_to 重导（本 spec 已修 export_qq.mjs）。")
        return 1

    evidence = collect_evidence(msgs)
    print(f"提取到证据 {len(evidence)} 条")

    claims, candidates = build_claims(evidence, min_evidence=args.min_evidence)

    print()
    print("=" * 76)
    print(f"够格的别名声明（≥{args.min_evidence} 次触发，{len(claims)} 条）")
    print("=" * 76)
    if not claims:
        print("  （无）")
    for c in claims:
        n = sum(1 for e in evidence
                if e.alias == c.alias and e.canonical == c.canonical)
        print(f"  {c.alias!r:<14}→ {c.canonical!r:<22}"
              f"{n} 次  conf={confidence_for(n):.3f}  {c.label}")

    print()
    print("=" * 76)
    print(f"未够格的候选（{len(candidates)} 条，不建边）")
    print("=" * 76)
    for cand in candidates[:20]:
        print(f"  {cand['alias']!r:<14}→ {cand['canonical']!r:<22}"
              f"{cand['evidence_count']} 次  "
              f"conf={cand['confidence']:.3f}  {cand['reason']}")
        for smp in cand["samples"][:2]:
            print(f"        {smp['ts'][:16]}  {smp['caller'][:10]}："
                  f"{str(smp['quoted'])[:44]}")

    if not args.apply:
        print("\n（预演；加 --apply 才写进图）")
        return 0

    # ---- 写库 ----
    if not args.namespace:
        print("✗ --apply 需要 --namespace")
        return 1
    from datetime import datetime, timezone  # noqa: E402

    from memory.services.graph_outbox import append_alias_edges  # noqa: E402
    from memory.services.local_paths import load_settings_from_project  # noqa: E402

    settings = load_settings_from_project()
    moment = datetime.now(timezone.utc).isoformat()
    written = failed = 0
    for c in claims:
        try:
            append_alias_edges(
                event_id=f"aliasreply-{c.alias}-{c.canonical}",
                namespace=args.namespace,
                claims=[c],
                settings=settings,
                created_at=moment,
            )
            written += 1
        except Exception as exc:  # noqa: BLE001 - 增强项不拖垮主流程
            failed += 1
            print(f"  ✗ {c.alias}→{c.canonical}: {type(exc).__name__}: {exc}")
    print(f"\n写入 {written} 条，失败 {failed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
