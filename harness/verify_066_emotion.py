#!/usr/bin/env python3
"""验证 spec 066：ingest 时情绪打标生效，importance 不再全是 0.5。

## 要证明

1. 打标能产出非零 emotion_intensity
2. importance 随之变化（0.5 → 0.5+0.15×emo）
3. 平静内容仍然接近 0.5（不该全都涨）

## 设计

用一段**情绪激烈**的对话（脏话/感叹/抱怨）+ 一段**平静**的对话，
分别 ingest，对比 importance 分布。同源差异应该可见。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8799"

# 情绪激烈：脏话、感叹、极端词
HOT = [
    ("2026-11-30T15:01:00+08:00", "我操这也太离谱了吧！！！明明说好了今天给，结果又拖！"),
    ("2026-11-30T15:02:00+08:00", "真的烦死了，每次都是这样，我快被他气炸了"),
    ("2026-11-30T15:03:00+08:00", "太恶心了，这种人怎么能这么不要脸"),
    ("2026-11-30T15:04:00+08:00", "算了算了，我认了，反正也没人管"),
]
# 平静：陈述事实
CALM = [
    ("2026-11-30T16:01:00+08:00", "明天下午三点开会，会议室在三楼"),
    ("2026-11-30T16:02:00+08:00", "文档我放在共享盘了，路径是 docs/plan.md"),
    ("2026-11-30T16:03:00+08:00", "接口已经冻版，下周一上线"),
    ("2026-11-30T16:04:00+08:00", "测试用例补完了，等评审"),
]


def token() -> str:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("ADMIN_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("找不到 ADMIN_TOKEN")


TOKEN = token()


def req(path: str, *, method: str = "GET", body=None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(r, timeout=300) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def gql(q: str) -> dict:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("WEAVIATE_URL="):
            url = line.split("=", 1)[1].strip().rstrip("/")
            break
    else:
        url = "http://127.0.0.1:8081"
    r = urllib.request.Request(
        f"{url}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=300).read())


def ingest(ns: str, rows: list[tuple[str, str]]) -> list[dict]:
    turns = [{"role": "user", "text": t, "ts": ts} for ts, t in rows]
    job = req("/admin/ingest", method="POST", body={
        "namespace": ns, "dedupe_key": f"v066-{ns}-{int(time.time())}",
        "source": "verify066", "session_id": f"s066-{ns}", "turns": turns,
    })
    jid = job.get("job_id")
    for _ in range(50):
        time.sleep(3)
        st = req(f"/admin/ingest/{jid}")
        if st.get("status") in ("done", "failed"):
            break
    d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + ns + '"}, limit: 50) '
            '{ event_id summary importance emotion_intensity } } }')
    return ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []


def main() -> int:
    print("=== 情绪激烈的一段 ===")
    hot = ingest("verify066hot", HOT)
    print(f"  卡片 {len(hot)} 张")
    for c in hot:
        print(f"    imp={c.get('importance'):.3f}  emo={c.get('emotion_intensity')}  "
              f"{(c.get('summary') or '')[:34]}")
    hot_imp = [float(c.get("importance") or 0) for c in hot]
    hot_emo = [float(c.get("emotion_intensity") or 0) for c in hot]

    print("\n=== 平静的一段 ===")
    calm = ingest("verify066calm", CALM)
    print(f"  卡片 {len(calm)} 张")
    for c in calm:
        print(f"    imp={c.get('importance'):.3f}  emo={c.get('emotion_intensity')}  "
              f"{(c.get('summary') or '')[:34]}")
    calm_imp = [float(c.get("importance") or 0) for c in calm]
    calm_emo = [float(c.get("emotion_intensity") or 0) for c in calm]

    print(f"\n{'指标':<22}{'激烈':>10}{'平静':>10}")
    print("-" * 44)
    if hot_emo and calm_emo:
        print(f"{'emotion 平均':<22}{sum(hot_emo)/len(hot_emo):>10.3f}"
              f"{sum(calm_emo)/len(calm_emo):>10.3f}")
    if hot_imp and calm_imp:
        print(f"{'importance 平均':<22}{sum(hot_imp)/len(hot_imp):>10.3f}"
              f"{sum(calm_imp)/len(calm_imp):>10.3f}")
        print(f"{'importance 最大':<22}{max(hot_imp):>10.3f}{max(calm_imp):>10.3f}")

    print("\n判定：")
    if hot_imp and calm_imp:
        avg_h = sum(hot_imp) / len(hot_imp)
        avg_c = sum(calm_imp) / len(calm_imp)
        if avg_h > avg_c + 0.01:
            print(f"  ✓ 激烈的 importance 明显更高（{avg_h:.3f} vs {avg_c:.3f}）")
        else:
            print(f"  ✗ 两者差不多（{avg_h:.3f} vs {avg_c:.3f}）—— 打标没生效")
        if any(abs(x - 0.5) > 1e-6 for x in hot_imp + calm_imp):
            print("  ✓ importance 不再是零方差")
        else:
            print("  ✗ importance 仍然全是 0.5")

    print(f"\n清理：")
    for ns in ("verify066hot", "verify066calm"):
        print(f"  python3 harness/purge_namespace.py --namespace {ns} "
              f"--confirm 'purge {ns}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
