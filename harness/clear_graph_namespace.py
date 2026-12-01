#!/usr/bin/env python3
"""清空指定 namespace 的图（不可逆，前置条件是已有备份）。

## 安全措施

1. **必须显式传 `--confirm <namespace>`**（防止手滑）
2. **清空前自动检查备份文件存在**（`backups/graph-<ns>-*.json`）
3. 只删 `namespace` 匹配的节点（`DETACH DELETE` 会连带删边）
4. 无 namespace 的节点**不动**
5. 清完复核：该域节点数应为 0，其它域不受影响
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project


def main() -> int:
    ap = argparse.ArgumentParser(description="清空一个 namespace 的图")
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--confirm", default="",
                    help="必须等于 namespace 才执行（防手滑）")
    ap.add_argument("--force", action="store_true",
                    help="跳过备份检查（危险，仅在确认无需回滚时用）")
    args = ap.parse_args()

    ns = args.namespace
    if args.confirm != ns:
        print(f"✗ 拒绝执行：--confirm 必须是 {ns!r}，实际是 {args.confirm!r}")
        return 2

    if not args.force:
        pat = f"/mnt/e/PycharmProjects/amarantine/backups/graph-{ns}-*.json"
        found = sorted(glob.glob(pat))
        if not found:
            print(f"✗ 拒绝执行：找不到备份 {pat}")
            print("  先跑：python3 harness/export_graph_backup.py " + ns)
            return 3
        print(f"备份已存在：{found[-1]}")

    s = load_settings_from_project()
    NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
    auth = "Basic " + base64.b64encode(
        f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()

    def cy(q, params=None):
        stmt = {"statement": q}
        if params:
            stmt["parameters"] = params
        req = urllib.request.Request(
            NEO, data=json.dumps({"statements": [stmt]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": auth})
        d = json.loads(urllib.request.urlopen(req, timeout=600).read())
        if d.get("errors"):
            raise SystemExit(str(d["errors"])[:500])
        return d["results"][0]["data"]

    before = cy("MATCH (n) WHERE n.namespace = $ns RETURN count(n) AS n",
                {"ns": ns})[0]["row"][0]
    print(f"清空前：{ns} 有 {before} 个节点")

    # 其它域的快照（用于事后复核没误伤）
    others_before = {
        r["row"][0]: r["row"][1]
        for r in cy("MATCH (n) WHERE n.namespace IS NOT NULL AND n.namespace <> $ns "
                    "RETURN n.namespace AS ns, count(n) AS n", {"ns": ns})
    }

    print("执行 DETACH DELETE ...")
    cy("MATCH (n) WHERE n.namespace = $ns DETACH DELETE n", {"ns": ns})

    after = cy("MATCH (n) WHERE n.namespace = $ns RETURN count(n) AS n",
               {"ns": ns})[0]["row"][0]
    print(f"清空后：{after} 个节点")

    others_after = {
        r["row"][0]: r["row"][1]
        for r in cy("MATCH (n) WHERE n.namespace IS NOT NULL AND n.namespace <> $ns "
                    "RETURN n.namespace AS ns, count(n) AS n", {"ns": ns})
    }
    print("\n其它域复核（应与清空前一致）：")
    ok = True
    for k in sorted(set(others_before) | set(others_after)):
        b, a = others_before.get(k, 0), others_after.get(k, 0)
        mark = "✓" if b == a else "✗ 变了！"
        if b != a:
            ok = False
        print(f"  {k:<24}{b:>7} → {a:>7}  {mark}")

    orphan = cy("MATCH (n) WHERE n.namespace IS NULL RETURN count(n) AS n")
    print(f"\n无 namespace 节点（不动）：{orphan[0]['row'][0]}")

    print(f"\n{'✓ 清空完成，其它域未受影响' if ok and after == 0 else '⚠ 有异常'}")
    return 0 if (ok and after == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
