#!/usr/bin/env python3
"""会话身份迁移（spec 079）：`qq-485490399#w3` → `qq-g-485490399`。

## 只改 session_id，不动 quote_id / event_id

### 为什么可以只改 session_id

用户的核心诉求是「能看到前文导入/说的语句」——
那是 `recent_for_session` / `_recent_cards` 按 **session_id** 查上下文。
把 13 个窗口合并成一个会话，这个诉求就满足了。

而 `quote_id`（`sha256(namespace, source, session_id, ts, text)`）是
**不透明标识符**：卡片 `raw_quote_ids` 指向它、原文索引指向它。
**不改它，卡片与图都不受影响**。

### 代价（必须说清）

迁移后这批行的 `quote_id` **不再能由内容重现** ——
`quote_id_for(..., session_id="qq-g-485490399", ...)` 会算出不同的值。

后果：将来若用新会话名重灌同一批原文，会生成**新 id** → 重复行。
（这个项目本来就有这个问题：`source` 从 `qq` 变 `reingest` 也会变 id。）

想彻底一致需要重算 `quote_id` → 连带重算 `event_id`（anchor 就是它）
→ 重建 3016 张 Weaviate 对象。风险远大于收益，本次不做。

## 分类判据

`g`（群聊）当且仅当满足任一：
- 不同发言人数 ≥ 3
- 出现群专属特征：`@全体成员` / `群公告` / `邀请你加入` / `群主` / `管理员`

否则 `p`（单聊）。

**有歧义的会被列出来**，不静默决定。
"""
import os
import argparse
import re
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.session_identity import (  # noqa: E402
    KIND_GROUP,
    KIND_PRIVATE,
    session_identity,
    strip_window,
)
from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
GROUP_MARKERS = ("@全体成员", "群公告", "邀请你加入", "群主", "管理员")


def num_of(session: str) -> str:
    m = re.search(r"(\d+)$", strip_window(session))
    return m.group(1) if m else ""


def classify(speakers: set[str], texts: list[str]) -> tuple[str, str]:
    """返回 `(kind, 证据)`。"""
    hits = [mk for mk in GROUP_MARKERS if any(mk in t for t in texts)]
    if len(speakers) >= 3:
        return KIND_GROUP, f"发言人数 {len(speakers)}≥3"
    if hits:
        return KIND_GROUP, f"群特征 {hits}"
    return KIND_PRIVATE, f"发言人数 {len(speakers)}、无群特征"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--namespace", default=NS)
    args = ap.parse_args()
    ns = args.namespace

    s = load_settings_from_project()
    con = sqlite3.connect(db_path_from_settings(s))

    rows = con.execute(
        "SELECT quote_id, session_id, text FROM raw_quote WHERE namespace=?",
        (ns,)).fetchall()
    print(f"原文 {len(rows)} 行")

    # 按**去掉窗口后缀的 base** 聚合
    agg: dict[str, dict] = {}
    for _qid, sid, text in rows:
        b = strip_window(sid)
        d = agg.setdefault(b, {"speakers": set(), "texts": [], "rows": 0})
        sp = parse_speaker(text or "")
        if sp:
            d["speakers"].add(sp)
        if len(d["texts"]) < 200:      # 采样判群特征就够
            d["texts"].append(text or "")
        d["rows"] += 1

    print()
    print("=" * 78)
    print(f"{'会话（去窗口）':<22}{'行数':>6}{'人数':>5}  判定  证据")
    print("=" * 78)

    mapping: dict[str, str] = {}     # 旧 base → 新身份
    uncertain: list[str] = []
    for b, d in sorted(agg.items(), key=lambda kv: -kv[1]["rows"]):
        num = num_of(b)
        if not num:
            print(f"{b:<22}{d['rows']:>6}{'':>5}  跳过  非 QQ 会话")
            continue
        kind, why = classify(d["speakers"], d["texts"])
        new = session_identity("qq", kind, num)
        mapping[b] = new
        # 标出「人数少但靠群特征判成 g」的歧义项
        if kind == KIND_GROUP and len(d["speakers"]) < 3:
            uncertain.append(f"{b}（{why}）")
        print(f"{b:<22}{d['rows']:>6}{len(d['speakers']):>5}  {kind}    {why}")

    print()
    if uncertain:
        print("⚠ 这些人少但判成群聊（靠群特征），请扫一眼：")
        for x in uncertain:
            print(f"    {x}")
    else:
        print("没有歧义项（群靠人数、单聊靠人数，判据一致）")

    print()
    print("=" * 78)
    print("迁移映射")
    print("=" * 78)
    for old, new in sorted(mapping.items()):
        if old == new:
            continue
        print(f"  {old + '#w*':<26}→ {new}")

    # 统计影响面
    will_change = 0
    for _qid, sid, _t in rows:
        b = strip_window(sid)
        new = mapping.get(b)
        if new and new != sid:
            will_change += 1
    print(f"\n需要更新的行：{will_change} / {len(rows)}")

    if not args.apply:
        print("\n（预演；加 --apply 才写库）")
        con.close()
        return 0

    print("\n=== 执行 ===")
    done = 0
    for old, new in mapping.items():
        if old == new:
            continue
        # 匹配 base 本身与所有 `base#wN`
        cur = con.execute(
            "UPDATE raw_quote SET session_id=? "
            "WHERE namespace=? AND (session_id=? OR session_id LIKE ?)",
            (new, ns, old, f"{old}#%"))
        done += cur.rowcount
        print(f"  {old:<24}→ {new:<22}更新 {cur.rowcount} 行")
    con.commit()
    print(f"\n共更新 {done} 行")

    print("\n=== 迁移后 ===")
    for r in con.execute(
            "SELECT session_id, count(*) AS n FROM raw_quote "
            "WHERE namespace=? GROUP BY session_id ORDER BY n DESC", (ns,)):
        print(f"  {str(r[0]):<26}{r[1]}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
