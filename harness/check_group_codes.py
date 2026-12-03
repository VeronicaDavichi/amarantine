import glob
import sqlite3

PLAIN = "/mnt/c/Users/EDY/.qq-mcp/plain"
src = sorted(glob.glob(f"{PLAIN}/group_info.db.*.plain.db"))[-1]
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)

ours = ["1029509055", "293472159", "321287174", "485490399", "633794925",
        "637743526", "718681618", "753778521", "758463179", "851929283",
        "860617936", "876081394"]

groups = {str(r[0]) for r in con.execute("SELECT 60001 FROM group_list")}
print(f"group_list 共 {len(groups)} 个群号")
print(f"样例：{sorted(groups)[:6]}")

print()
print(f"{'号':<14}{'在群列表里':<12}结论")
print("-" * 40)
for n in ours:
    ing = n in groups
    print(f"{n:<14}{'✓ 是群' if ing else '✗ 不是':<12}"
          f"{'g' if ing else 'p（或群列表未含）'}")

# 反查：这些号出现在别的表吗（friends/最近会话）
print()
print("=== 库里其它表 ===")
tabs = [r[0] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
print("  ", tabs[:12])
con.close()
