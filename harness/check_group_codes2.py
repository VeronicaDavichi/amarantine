import glob
import sqlite3

PLAIN = "/mnt/c/Users/EDY/.qq-mcp/plain"
src = sorted(glob.glob(f"{PLAIN}/group_info.db.*.plain.db"))[-1]
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)

# 列名是数字，**必须加双引号** —— 不加会被当成数值字面量（踩过）
groups = {str(r[0]) for r in con.execute('SELECT "60001" FROM group_list')}
print(f"权威群号 {len(groups)} 个")
print(f"样例：{sorted(groups)[:6]}")

ours = {
    "1029509055": "g", "293472159": "g", "321287174": "g",
    "485490399": "g", "633794925": "g", "637743526": "g",
    "718681618": "g", "753778521": "g", "758463179": "p",
    "851929283": "g", "860617936": "g", "876081394": "g",
}
print()
print(f"{'号':<14}{'权威':<10}{'我判':<6}结论")
print("-" * 44)
wrong = []
for n, mine in sorted(ours.items()):
    truth = "g" if n in groups else "不在列表"
    ok = (mine == "g") == (n in groups)
    if not ok:
        wrong.append(n)
    print(f"{n:<14}{truth:<10}{mine:<6}{'✓' if ok else '✗ 不一致'}")

print()
if wrong:
    print(f"⚠ 不一致 {len(wrong)} 个：{wrong}")
else:
    print("✓ 我的判定与权威群列表完全一致")
con.close()
