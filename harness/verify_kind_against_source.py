#!/usr/bin/env python3
"""用 QQ 的 `group_list` 表**验证** g/p 分类（用户指出源数据本来就有）。

## 用户的问题

> 我有问题，mcp-qq 上没有群和人的区别么？snowluma 是有的

**有，而且我该用它。** 三层权威来源：
1. 能力层：`query_messages(chat="group" | "c2c")`
2. 消息层：群消息带 `groupQq`，单聊没有
3. **库层：`group_info.db` 的 `group_list`（106 个群）** ← 本脚本用这个

而导出管线 `toCorpus()` 把类型丢了（只写 cid/title/messages/_roster），
所以我 spec 079 里用「发言人数≥3 或群特征词」去猜 —— **不必要的推断**。

## 本脚本

拿权威群列表，与我迁移时的判定逐一对照，列出**判错的**。
"""
import os
import glob
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.session_identity import parse_session_identity  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

PLAIN = "/mnt/c/Users/EDY/.qq-mcp/plain"
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
# 1) 权威群号列表
cands = sorted(glob.glob(f"{PLAIN}/group_info.db.*.plain.db"))
if not cands:
    print("✗ 没有 group_info plain 库")
    sys.exit(1)
src = cands[-1]
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
cols = [r[1] for r in con.execute("PRAGMA table_info(group_list)")]
print(f"group_info 库：{src.split('/')[-1]}")
print(f"group_list 列：{cols[:8]}")
qid_col = next((c for c in cols if c.lower() in
                ("group_code", "groupcode", "group_uin", "groupuin", "code")), None)
name_col = next((c for c in cols if c.lower() in
                 ("group_name", "groupname", "name")), None)
rows = con.execute(
    f"SELECT {qid_col}, {name_col} FROM group_list").fetchall() if qid_col else []
authoritative = {str(r[0]) for r in rows if r[0]}
print(f"权威群号 {len(authoritative)} 个")
con.close()

# 2) 我迁移后的分类
cur = sqlite3.connect(f"file:{db_path_from_settings(load_settings_from_project())}?mode=ro",
                      uri=True)
sess = [r[0] for r in cur.execute(
    "SELECT DISTINCT session_id FROM raw_quote WHERE namespace=?", (NS,))]
cur.close()

print()
print("=" * 74)
print(f"{'会话身份':<26}{'我判':<6}{'权威':<8}结果")
print("=" * 74)
wrong = []
for sid in sorted(sess):
    ident = parse_session_identity(sid)
    if ident is None:
        print(f"{str(sid):<26}{'—':<6}{'—':<8}（非规范身份，跳过）")
        continue
    mine = ident.kind
    if ident.raw_id in authoritative:
        truth = "g"
    else:
        # 不在 group_list 里 → 可能单聊，也可能群列表不全
        truth = "p（推定）"
    ok = (mine == "g" and ident.raw_id in authoritative) or \
         (mine != "g" and ident.raw_id not in authoritative)
    mark = "✓" if ok else "✗ 不一致"
    if not ok:
        wrong.append(sid)
    print(f"{sid:<26}{mine:<6}{truth:<8}{mark}")

print()
if wrong:
    print(f"⚠ 与我判定不一致 {len(wrong)} 个：{wrong}")
else:
    print("我的判定与权威群列表**完全一致**")
