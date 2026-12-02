"""去重审查报告的**分类器**测试（spec 078 收尾，报告工具）。

## 为什么单独测分类器

`review_satellite_dedup.py` 读真库生成报告，是只读工具，
但它对「两组 state 是不是一回事」下判断 —— 判断错了会误导人合并数据。
所以把 `classify()` 抽成纯函数单测，不依赖真库。

## 实测数据教给我们的三件事

1. `OWNS` 下 `扇子`/`这张画`/`盆` 是**三件东西**，不是重复（即使缺 state）
2. `MEMBER_OF` 下「长期潜水蹲群」（行为）vs「非群主、无管理权限」（权限）
   —— 字面相似度很低，确实是不同侧面
3. `OWNER` 下「没有主人，自己跑出来的」vs「无，野生无主」
   —— 字符相似度只有 0.12，但语义相同。**纯相似度会漏判**
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# 报告工具在 harness/ 下，不在 back_end/src 里，手工加路径
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "harness"))

from review_satellite_dedup import classify, sim  # noqa: E402


def _g(target: str, state: str | None, reli: float = 0.5) -> dict:
    return {"target": target, "state": state, "reliability": reli,
            "relation": "", "subject": "a", "predicate": "", "created_at": ""}


# ---------------------------------------------------------------- 同目标


def test_same_target_is_true_duplicate() -> None:
    kind, why = classify([_g("母亲", "已死亡"), _g("母亲", "已死亡")], "FAMILY")
    assert kind == "same_target"
    assert "母亲" in why


# ---------------------------------------------------------------- 独立个体


def test_owns_distinct_targets_are_not_duplicates() -> None:
    """**实测**：扇子/这张画/盆 是三件东西，不是重复。

    即使 `盆` 没有 state，也不能因为「缺字段」就标成未知 ——
    OWNS 的不同目标天然是不同事物。
    """
    kind, why = classify(
        [_g("扇子", "扇子上写着自己"), _g("这张画", "画的是本人"),
         _g("盆", None)],
        "OWNS",
    )
    assert kind == "distinct"
    assert "不同事物" in why


def test_owns_same_target_still_duplicate() -> None:
    """但 OWNS 下**同名目标**仍算重复。"""
    kind, _ = classify([_g("扇子", "x"), _g("扇子", "y")], "OWNS")
    assert kind == "same_target"


# ---------------------------------------------------------------- 不同侧面


def test_different_aspects_are_distinct() -> None:
    """实测：行为描述 vs 权限描述，相似度低 → 不同侧面。"""
    kind, _ = classify(
        [_g("群成员", "长期潜水蹲群"),
         _g("群", "非群主、无管理权限（普通成员）")],
        "MEMBER_OF",
    )
    assert kind == "distinct"


# ---------------------------------------------------------------- 否定式同义


def test_negation_synonym_caught_despite_low_similarity() -> None:
    """**核心**：字符相似度只有 0.12，但两边都含否定 → 疑似同义。

    如果不做这条启发式，会被判成 distinct —— 那是漏判。
    """
    a = "没有主人，自己跑出来的"
    b = "无，野生无主"
    assert sim(a, b) < 0.3, "前提：字符相似度确实很低"
    kind, why = classify([_g("主人", a), _g("家庭／主人", b)], "OWNER")
    assert kind == "likely_synonym"
    assert "否定" in why


def test_negation_rule_needs_all_states() -> None:
    """只有一边含否定时不算 —— 避免把「有」和「没有」混为一谈。"""
    kind, _ = classify(
        [_g("主人", "没有主人"), _g("另一个", "主人是张三")], "OWNER")
    assert kind == "distinct"


# ---------------------------------------------------------------- 缺字段


def test_missing_state_unknown_for_non_individual_predicate() -> None:
    """非独立个体谓词下缺 state → 无法判断（不猜）。"""
    kind, why = classify([_g("甲", None), _g("乙", "有值")], "FAMILY")
    assert kind == "unknown"
    assert "state" in why


# ---------------------------------------------------------------- 相似度


def test_sim_bounds() -> None:
    assert sim("abc", "abc") == pytest.approx(1.0)
    assert sim("", "abc") == 0.0
    assert sim("abc", "") == 0.0
    assert 0.0 <= sim("没有主人", "无，野生无主") <= 1.0


def test_classify_never_raises_on_garbage() -> None:
    for group in ([], [_g("", "")], [_g("x", None), _g("", "y")]):
        kind, why = classify(group, "")
        assert isinstance(kind, str) and isinstance(why, str)
