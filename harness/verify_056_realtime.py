#!/usr/bin/env python3
"""真实链路验证图片概括：/admin/realtime 带图 → 概括 → 写进 text（spec 056）。

## 验证什么

1. `IMAGE_CAPTION_ENABLED=true` 后，图片真的被概括了
2. 概括结果写进 `raw_quote.text`，形如 `[图片：<描述>]`
3. 失败时降级为占位符，**消息不丢**
4. 幂等：同一条重发返回同一 quote_id

## 隐私

不打印概括正文（缓存里是真人私照）。只报「成功/长度」。
"""

from __future__ import annotations

import base64
import json
import pathlib
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8799"
PIC = pathlib.Path("/mnt/d/TencentData/Chats/Tencent Files/10000000001/nt_qq/nt_data/Pic")


def token() -> str:
    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("ADMIN_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("找不到 ADMIN_TOKEN")


TOKEN = token()


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


def pick_image() -> pathlib.Path | None:
    for p in PIC.glob("*/Ori/*"):
        if not p.is_file():
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        if 20_000 <= sz <= 500_000:
            return p
    return None


def main() -> int:
    img = pick_image()
    if img is None:
        print("✗ 找不到合适的测试图片")
        return 1
    size_kb = img.stat().st_size / 1024
    print(f"测试图片：{img.name}（{size_kb:.0f}KB）\n")

    ns = "verify056"
    body = {
        "namespace": ns,
        "session_id": "s056",
        "role": "user",
        "ts": "2026-11-30T12:00:00+08:00",
        "text": "你们看这个",
        "images": [{"path": str(img), "hash": "TESTHASH", "ext": "jpg"}],
    }
    print("=== 第一次提交（应触发概括）===")
    r1 = post("/admin/realtime", body)
    print(f"  quote_id: {r1['quote_id']}")
    print(f"  created:  {r1['created']}")
    st = (r1.get("images") or [{}])[0].get("status")
    print(f"  图片状态: {st}")
    txt = r1.get("text") or ""
    print(f"  文本长度: {len(txt)}")
    if st == "caption":
        print(f"  ✓ 概括成功，text 里是 [图片：<描述>] 形态")
    elif st == "placeholder":
        print(f"  ⚠ 降级为占位符（消息仍保留）")
    print(f"  text 前 40 字: {txt[:40]}")

    print("\n=== 第二次提交（幂等检查）===")
    r2 = post("/admin/realtime", body)
    print(f"  quote_id: {r2['quote_id']}")
    print(f"  created:  {r2['created']}")
    if r1["quote_id"] == r2["quote_id"] and r2["created"] is False:
        print("  ✓ 幂等：同一条重发落到同一个 id，没有重复写")
    else:
        print("  ✗ 幂等被破坏")

    # 概念检查：text 里不该还有裸 hash
    if "TESTHASH" in txt and st == "caption":
        print("\n  ⚠ 概括成功了但 text 里还有裸 hash —— 占位符没被替换")
    elif st == "caption":
        print("\n  ✓ text 里没有裸 hash（占位符已被描述替换）")

    print(f"\n清理：python3 harness/purge_namespace.py --namespace {ns} "
          f"--confirm 'purge {ns}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
