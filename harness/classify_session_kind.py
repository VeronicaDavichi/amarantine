#!/usr/bin/env python3
"""会话类型判定：**优先用 QQ 的权威群列表，不再猜**（spec 079 修正）。

## 用户的指正

> 我有问题，mcp-qq 上没有群和人的区别么？snowluma 是有的

**有，而且我该用它。** 三层权威来源：
1. 能力层：`query_messages(chat="group" | "c2c")`
2. 消息层：群消息带 `groupQq`，单聊没有
3. **库层：`group_info.db` 的 `group_list`** ← 本脚本用这个（离线可读）

我原来用「发言人数 ≥3 或群特征词」推断 —— 实测**错了一个**
（`758463179`：1 个发言人、无群特征，但确实在群列表里）。

## 为什么不早点用

导出管线 `toCorpus()` 只写 `cid/title/messages/_roster`，
**把 chat 类型丢了**。所以语料文件里看不到答案，我才去猜。
"""
import glob
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.session_identity import (  # noqa: E402
    KIND_GROUP,
    KIND_PRIVATE,
)

#: `group_info.db` 的 plain 副本目录（`.env` 的 `QQ_MCP_PLAIN_DIR`）
DEFAULT_PLAIN = "/mnt/c/Users/EDY/.qq-mcp/plain"
#: NTQQ 原始 schema 里群号的列名（数字列名，查询时必须加引号）
GROUP_CODE_COLUMN = "60001"


def authoritative_group_codes(plain_dir: str | None = None) -> set[str]:
    """从 `group_info.db` 读**权威群号**。

    Returns:
        群号集合。读不到时返回空集合 —— 调用方必须**自己决定**
        是回退启发式还是直接报错，不能静默当成「没有群」。
    """
    root = plain_dir or os.environ.get("QQ_MCP_PLAIN_DIR") or DEFAULT_PLAIN
    cands = sorted(glob.glob(f"{root}/group_info.db.*.plain.db"))
    if not cands:
        return set()
    try:
        con = sqlite3.connect(f"file:{cands[-1]}?mode=ro", uri=True)
        try:
            # **列名必须加双引号**：`SELECT 60001` 会被当成数值字面量，
            # 返回的是一列 60001，而不是群号（踩过）。
            rows = con.execute(
                f'SELECT "{GROUP_CODE_COLUMN}" FROM group_list').fetchall()
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - 读不到就当没有权威来源
        return set()
    return {str(r[0]) for r in rows if r[0]}


def kind_of(
    raw_id: str,
    *,
    group_codes: set[str],
    speakers: int = 0,
    has_group_marker: bool = False,
) -> tuple[str, str]:
    """判定一个号是群聊还是单聊，返回 `(kind, 依据)`。

    **权威优先**：在 `group_codes` 里就是群。
    不在时不能直接判「单聊」（群列表可能不全），所以：
    - 有启发式支持 → `p`，依据标 `heuristic`
    - 也没有 → 仍然 `p`，但依据标 `assumed`，调用方可以据此告警
    """
    if raw_id in group_codes:
        return KIND_GROUP, "权威群列表"
    if speakers >= 3 or has_group_marker:
        return KIND_GROUP, "启发式（不在群列表但像群）"
    return KIND_PRIVATE, "启发式（不在群列表且无群特征）"


def main() -> int:
    """打印当前库里每个会话的判据（诊断用）。"""
    from memory.core.session_identity import parse_session_identity
    from memory.services.local_paths import load_settings_from_project
    from memory.services.raw_quote import db_path_from_settings
    from memory.core.speaker import parse_speaker

    ns = "qq-10000000001-v2"
    codes = authoritative_group_codes()
    print(f"权威群号：{len(codes)} 个"
          f"{'（读不到，将全部回退启发式）' if not codes else ''}")

    s = load_settings_from_project()
    con = sqlite3.connect(
        f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT session_id, text FROM raw_quote WHERE namespace=?",
        (ns,)).fetchall()
    con.close()

    agg: dict[str, dict] = {}
    for sid, text in rows:
        d = agg.setdefault(str(sid), {"sp": set(), "marker": False})
        sp = parse_speaker(text or "")
        if sp:
            d["sp"].add(sp)
        if any(m in (text or "") for m in
               ("@全体成员", "群公告", "邀请你加入", "群主", "管理员")):
            d["marker"] = True

    print()
    print(f"{'会话':<26}{'我判':<6}{'权威/依据':<34}")
    print("-" * 68)
    for sid in sorted(agg):
        ident = parse_session_identity(sid)
        if ident is None:
            continue
        d = agg[sid]
        kind, why = kind_of(ident.raw_id, group_codes=codes,
                            speakers=len(d["sp"]),
                            has_group_marker=d["marker"])
        flag = "" if kind == ident.kind else "  ← 应修正"
        print(f"{sid:<26}{ident.kind:<6}{why:<34}{flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
