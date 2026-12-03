import os
import json
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)

for sid in ("qq-633794925", "qq-637743526", "qq-758463179", "qq-293472159"):
    print("=" * 66)
    print(f"会话 {sid}")
    print("=" * 66)
    rows = con.execute(
        "SELECT text FROM raw_quote WHERE namespace=? AND session_id=? "
        "LIMIT 6", (NS, sid)).fetchall()
    for i, (t,) in enumerate(rows, 1):
        print(f"  {i}. {str(t)[:78]}")
    print()
con.close()
