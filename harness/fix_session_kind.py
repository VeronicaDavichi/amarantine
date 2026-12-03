#!/usr/bin/env python3
"""修正判错的会话类型：`qq-p-758463179` → `qq-g-758463179`。

## 为什么

权威 `group_list`（106 个群）里有 `758463179`，我原来按启发式判成了单聊
（1 个发言人、无群特征词）。用户指出的「mcp-qq 本来就有群/人区别」
正是这个意思 —— 不该猜。
"""
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/harness")
sys.stdout.reconfigure(encoding="utf-8")

from classify_session_kind import authoritative_group_codes  # noqa: E402
from memory.core.session_identity import parse_session_identity  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402
from memory.core.session_identity import session_identity  # noqa: E402

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
codes = authoritative_group_codes()
print(f"权威群号 {len(codes)} 个")

s = load_settings_from_project()
con = sqlite3.connect(db_path_from_settings(s))
sess = [r[0] for r in con.execute(
    "SELECT DISTINCT session_id FROM raw_quote WHERE namespace=?", (NS,))]

fixes = 0
for sid in sess:
    ident = parse_session_identity(sid)
    if ident is None:
        continue
    kind = "g" if ident.raw_id in codes else "p"
    if kind == ident.kind:
        continue
    new = session_identity(ident.platform, kind, ident.raw_id)
    cur = con.execute(
        "UPDATE raw_quote SET session_id=? WHERE namespace=? AND session_id=?",
        (new, NS, sid))
    print(f"  {sid} → {new}  更新 {cur.rowcount} 行")
    fixes += cur.rowcount
con.commit()
print(f"\n共修正 {fixes} 行")

print("\n=== 修正后 ===")
for r in con.execute("SELECT session_id, count(*) AS n FROM raw_quote "
                     "WHERE namespace=? GROUP BY session_id ORDER BY n DESC",
                     (NS,)):
    print(f"  {str(r[0]):<26}{r[1]}")
con.close()
