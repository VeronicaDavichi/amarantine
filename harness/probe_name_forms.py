#!/usr/bin/env python3
"""`Davichi` 到底怎么出现的：三种形态分别多少条？

1. `Veronica Davichi：` —— 前缀里的完整昵称（同一个人）
2. 正文里单独出现 `Davichi` —— 可能是韩国组合，也可能是简称
3. `Veronica` 单独出现
"""
import os
import re
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute(
    "SELECT text FROM raw_quote WHERE namespace=?", (NS,)).fetchall()
con.close()

as_speaker_full = 0     # 前缀是 "Veronica Davichi"
as_speaker_veronica = 0  # 前缀是 "Veronica" 或 "Veronica..."
as_speaker_davichi = 0   # 前缀是 "Davichi..."
body_davichi_only = []   # 正文提到 Davichi（前缀不是）
body_veronica_only = []

for (text,) in rows:
    t = str(text or "")
    sp = parse_speaker(t) or ""
    if "Davichi" in sp:
        as_speaker_full += 1
    elif "Veronica" in sp:
        as_speaker_veronica += 1
    elif sp.strip() == "Davichi":
        as_speaker_davichi += 1

    body = t.split("：", 1)[1] if "：" in t else t
    if "Davichi" in body and "Davichi" not in sp:
        if len(body_davichi_only) < 8:
            body_davichi_only.append(body[:70])
    if re.search(r"(?<!Davichi )Veronica", body) and "Veronica" not in sp:
        if len(body_veronica_only) < 5:
            body_veronica_only.append(body[:70])

print(f"原文 {len(rows)} 条")
print("=" * 66)
print("说话人前缀")
print("=" * 66)
print(f"  含 'Davichi' 的前缀（= Veronica Davichi 等）：{as_speaker_full}")
print(f"  含 'Veronica' 但不含 Davichi 的前缀：{as_speaker_veronica}")
print(f"  前缀正好是 'Davichi'：{as_speaker_davichi}")

print()
print("=" * 66)
print("正文里单独提到 Davichi（前缀里没有）")
print("=" * 66)
print(f"  {len(body_davichi_only)} 条样例：")
for x in body_davichi_only:
    print(f"    {x}")

print()
print("=" * 66)
print("正文里单独提到 Veronica（前缀里没有）")
print("=" * 66)
for x in body_veronica_only:
    print(f"    {x}")
