#!/usr/bin/env python3
"""为什么乌角鲨/kk/海嗣 是 0 发言？查原文里有没有它们。"""
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.speaker import parse_speaker
from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)

for name in ("乌角鲨", "kk", "海嗣", "往汐", "凉橙", "图片"):
    rows = con.execute(
        "SELECT text FROM raw_quote WHERE namespace=? AND text LIKE ? LIMIT 3",
        (NS, f"%{name}%")).fetchall()
    total = con.execute(
        "SELECT count(*) FROM raw_quote WHERE namespace=? AND text LIKE ?",
        (NS, f"%{name}%")).fetchone()[0]
    print(f"\n{name!r}：原文里出现 {total} 条")
    for (t,) in rows:
        sp = parse_speaker(t)
        print(f"  前缀说话人={sp!r} | {t[:60]}")

con.close()
