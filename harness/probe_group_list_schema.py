import glob
import sqlite3

PLAIN = "/mnt/c/Users/EDY/.qq-mcp/plain"
src = sorted(glob.glob(f"{PLAIN}/group_info.db.*.plain.db"))[-1]
print(src.split("/")[-1])
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
cols = [r[1] for r in con.execute("PRAGMA table_info(group_list)")]
print(f"共 {len(cols)} 列：{cols}")
print("\n首行：")
row = con.execute("SELECT * FROM group_list LIMIT 1").fetchone()
for c, v in zip(cols, row):
    s = str(v)
    print(f"  {c:<8}{s[:60]}")
print("\n所有行的前 3 列：")
for r in con.execute("SELECT * FROM group_list LIMIT 6"):
    print("  ", [str(x)[:26] for x in r[:3]])
con.close()
