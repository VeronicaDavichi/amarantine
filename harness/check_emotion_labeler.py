"""情绪打标现在还工作吗？—— 区分「0.0」和「失败」。"""
import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary
from memory.services.llm_labeler import label_emotions_batch
from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
bootstrap_dictionary(s.MEMORY_NAMESPACE or "qq-10000000001-v2", s)

SAMPLES = [
    "棉棉询问要装点什么，便携式让她别急",
    "有人揉了揉对方的脸并亲了一口",
    "简简单单说了一句今天下雨了",
    "严禁刀、虐鱼（逮捕就啥吗）暴怒大骂",
]

got = label_emotions_batch(SAMPLES, s)
print(f"输入 {len(SAMPLES)} 条，返回 {len(got)} 条")
for text, v in zip(SAMPLES, got):
    print(f"  {v:<6}{text[:34]}")

print()
if len(got) == len(SAMPLES):
    print("✓ 打标可用（长度匹配）")
else:
    print(f"✗ 长度不匹配：{len(got)} != {len(SAMPLES)}")
    print("  → `raw_quote.ingest` 会因为 idx 越界统一写 0.0，")
    print("    那 848 张卡里可能既有真 0.0，也有打标失败的")
