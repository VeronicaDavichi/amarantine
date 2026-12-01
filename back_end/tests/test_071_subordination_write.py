"""spec 071 T2/T3/T4：从属矢量（`subordination`）的**写入与抽取**。

地基（语义表 + 校验 + 合并）在 `tests/test_071_subordination.py`；
这里只管三件事：

| 层 | 在哪 | 验什么 |
|---|---|---|
| 写 Cypher | `graph_outbox.edge_accumulate_cypher` | 带 `subordination`、取较大值、`prior` 只写一次 |
| 写入前校验 | `graph_outbox.split_by_subordination` | 越界 / 语义未定义 / 互为上级 → **整条边不写，不抛** |
| 抽取 | `llm_labeler.label_subordination_batch` | 批量、等长、失败给 0.5（**不是 0**） |
| 透传 | `build_relations.apply_subordination` | 陈述通道用 LLM，行为通道用保守默认 |

## 为什么「失败给 0.5 而不是 0」

`subordination=0` 是一条**断言**：对人人/物物/事事，它说「这两端平级」。
LLM 挂了却写个 0，等于替用户断言了一个它没判过的层级。
0.5 = 「不知道」，读侧能据此决定要不要采信。
"""

from __future__ import annotations

import importlib.util
import pathlib
import uuid

import pytest

from memory.core.edge_confidence import DEFAULT_TAU, saturating_confidence
from memory.core.subordination import SEMANTICS, check_edge
from memory.services import graph_outbox as GO
from memory.services import llm_labeler as LL
from memory.services.relations import PREDICATE_SPECS

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


# ============================================================ 夹具 / 工具


class _Settings:
    """假 settings：只需要从属打标开关（其余字段 `chat` 被 patch 掉）。"""

    SUBORDINATION_LABEL_ENABLED = True


class _SettingsOff(_Settings):
    SUBORDINATION_LABEL_ENABLED = False


def _item(*, start_kind: str = "Person", end_kind: str = "Entity",
          value: float | None = 0.7, head: str = "张三",
          tail: str = "服务器") -> dict:
    item = {
        "head": head, "tail": tail, "label": "probable", "confidence": 0.8,
        "evidence": ["evt_0710000000000001"], "source": "llm",
        "head_kind": start_kind, "head_key": f"{start_kind.lower()}_1",
        "tail_kind": end_kind, "tail_key": f"{end_kind.lower()}_1",
    }
    if value is not None:
        item["subordination"] = value
    return item


def _relation(*, start_kind: str = "Person", end_kind: str = "Entity",
              predicate: str = "OWNS") -> dict:
    return {"start": "张三", "end": "服务器", "start_kind": start_kind,
            "end_kind": end_kind, "predicate": predicate}


def _build_relations_module():
    """`harness/build_relations.py` 不是包，按路径加载（同 test_069）。"""
    path = REPO_ROOT / "harness" / "build_relations.py"
    spec = importlib.util.spec_from_file_location("br071", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_chat(monkeypatch, reply: str) -> dict:
    """把 `chat` 换掉并记录它收到的 system / prompt。"""
    seen: dict = {}

    def fake(messages, settings, *, system=None, **kwargs):
        seen["system"] = system
        seen["prompt"] = messages[0]["content"]
        seen["kwargs"] = kwargs
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(LL, "chat", fake)
    return seen


# ============================================================ 1. 写 Cypher


def test_cypher_writes_subordination_on_the_edge() -> None:
    """边上要真有 `subordination`，不是只存在 Python 侧的 payload 里。"""
    cypher = GO.APPEND_ALIAS_CYPHER
    assert "r.subordination = item.subordination" in cypher
    assert "r.prior_subordination = item.subordination" in cypher


def test_cypher_is_shared_by_every_semantic_predicate() -> None:
    """四个谓词走同一份累加逻辑 —— 漏一个就等于没加（spec 069 B 的教训）。"""
    br = _build_relations_module()
    for predicate in PREDICATE_SPECS:
        cypher = br.write_cypher(predicate)
        assert "r.subordination = item.subordination" in cypher, predicate
        assert "r.prior_subordination" in cypher, predicate


def test_subordination_merges_by_max_not_sum() -> None:
    """重复写同一方向取**较大值** —— 累加会把「谁在上」越写越深。"""
    cypher = GO.APPEND_ALIAS_CYPHER
    assert "WHEN item.subordination > r.subordination" in cypher
    assert "THEN item.subordination" in cypher
    # 从属那一段里不允许出现加法（累加）或 confidence 的字段
    segment = cypher.split("r.subordination = CASE", 1)[1].split("END", 1)[0]
    assert "+" not in segment, "从属值是取 max，不该有累加"
    assert "prior_confidence" not in segment, "两个维度不能互相串"


def test_prior_subordination_written_only_on_create() -> None:
    """`prior_subordination` 只在创建时写，重放不该改写历史。"""
    cypher = GO.APPEND_ALIAS_CYPHER
    assert cypher.count("r.prior_subordination") == 1
    assert cypher.index("r.prior_subordination") > cypher.index("ON CREATE SET")


def test_missing_subordination_keeps_existing_value() -> None:
    """本次没给值时必须**保留**已有值，否则重放一条不带该字段的边会擦掉层级。"""
    cypher = GO.APPEND_ALIAS_CYPHER
    assert "WHEN item.subordination IS NULL THEN r.subordination" in cypher
    assert "WHEN r.subordination IS NULL THEN item.subordination" in cypher


def test_confidence_and_subordination_stay_orthogonal() -> None:
    """两个维度各自一段 CASE：`confidence` 仍按饱和公式，`subordination` 取 max。"""
    cypher = GO.APPEND_ALIAS_CYPHER
    assert "exp(-(obs - 1.0) / $tau)" in cypher, "饱和公式被动了"
    assert "r.confidence = CASE" in cypher
    assert "r.subordination = CASE" in cypher
    for line in cypher.splitlines():
        if "r.confidence =" in line or "r.subordination =" in line:
            assert not (("confidence" in line) and ("subordination" in line)), line


# ============================================================ 2. 写入前校验


def test_valid_edge_is_kept() -> None:
    kept, skipped = GO.split_by_subordination([_item(value=0.8)])
    assert skipped == []
    assert kept[0]["subordination"] == 0.8


def test_out_of_range_rejected_without_raising() -> None:
    """越界值：**不写、不抛**（图是增强项，ADR D2）。"""
    for bad in (1.5, -0.2, 2):
        kept, skipped = GO.split_by_subordination([_item(value=bad)])
        assert kept == [], f"{bad} 不该被写"
        assert len(skipped) == 1
        assert "必须在" in skipped[0]["reason"]


def test_undefined_kind_pair_rejected() -> None:
    """两端类型组合没定义语义 → 不给值也不写这条边。"""
    kept, skipped = GO.split_by_subordination([_item(value=0.5)])
    assert kept[0]["subordination"] == 0.5  # Person→Entity 是已定义的

    weird = {
        "head": "三哥", "tail": "2026-12-01", "label": "probable",
        "confidence": 0.8, "evidence": [], "source": "llm",
        "head_kind": "Alias", "head_key": "al_1",
        "tail_kind": "Time", "tail_key": "t_1",
        "subordination": 0.5,
    }
    kept, skipped = GO.split_by_subordination([weird])
    assert kept == []
    assert "没有为" in skipped[0]["reason"]


def test_peer_relation_both_directions_positive_rejected() -> None:
    """人人双向都是正值 = 互为上级，矛盾数据两条都不写。"""
    forward = _item(start_kind="Person", end_kind="Person", value=0.8,
                    head="张三", tail="李四")
    forward["head_key"], forward["tail_key"] = "person_a", "person_b"
    backward = _item(start_kind="Person", end_kind="Person", value=0.7,
                     head="李四", tail="张三")
    backward["head_key"], backward["tail_key"] = "person_b", "person_a"
    kept, skipped = GO.split_by_subordination([forward, backward])
    assert kept == []
    assert len(skipped) == 2
    assert all("不允许双向" in s["reason"] for s in skipped)


def test_peer_relation_both_zero_kept() -> None:
    """协作双向都是 0（平级）→ 两条都要留。

    这是真实数据里的常见形态（`COLLABORATES_WITH` 实测有上百对双向冗余），
    不能因为「双向都存在」就拒 —— 只有**双向都是正值**才是矛盾。
    """
    forward = _item(start_kind="Person", end_kind="Person", value=0.0,
                    head="Davichi", tail="Veronica")
    forward["head_key"], forward["tail_key"] = "person_a", "person_b"
    backward = _item(start_kind="Person", end_kind="Person", value=0.0,
                     head="Veronica", tail="Davichi")
    backward["head_key"], backward["tail_key"] = "person_b", "person_a"
    kept, skipped = GO.split_by_subordination([forward, backward])
    assert skipped == []
    assert [item["subordination"] for item in kept] == [0.0, 0.0]


def test_asymmetric_both_directions_kept() -> None:
    """用户原话：`A -0.8-> B` + `B -0.2-> A` 两条都要留。"""
    forward = _item(start_kind="Person", end_kind="Entity", value=0.8,
                    head="张三", tail="项目A")
    backward = _item(start_kind="Entity", end_kind="Person", value=0.2,
                     head="项目A", tail="张三")
    backward["head_key"], backward["tail_key"] = "entity_1", "person_1"
    forward["head_key"], forward["tail_key"] = "person_1", "entity_1"
    kept, skipped = GO.split_by_subordination([forward, backward])
    assert skipped == []
    assert sorted(item["subordination"] for item in kept) == [0.2, 0.8]


def test_edge_without_value_passes_through() -> None:
    """不带走从属维度的边（`ALIAS_OF`）不该被这条校验拦下。"""
    alias_item = {"alias": "三哥", "canonical": "张三", "evidence": []}
    kept, skipped = GO.split_by_subordination([alias_item])
    assert skipped == []
    assert kept[0] == alias_item
    assert "subordination" not in kept[0], "别凭空加字段"


def test_zero_is_a_valid_value_not_a_missing_one() -> None:
    """0 是「平级」这个断言，不能被当成「没给值」。"""
    kept, skipped = GO.split_by_subordination(
        [_item(start_kind="Person", end_kind="Person", value=0.0,
               head="张三", tail="李四")]
    )
    assert skipped == []
    assert kept[0]["subordination"] == 0.0


def test_validation_does_not_mutate_input() -> None:
    items = [_item(value=0.8)]
    snapshot = dict(items[0])
    GO.split_by_subordination(items)
    assert items[0] == snapshot


# ============================================================ 3. build_relations 透传


def test_defaults_are_conservative_and_complete() -> None:
    """每个谓词都有保守默认；协作**必须 0**（平级）。"""
    br = _build_relations_module()
    defaults = br.DEFAULT_SUBORDINATION_BY_PREDICATE
    assert set(defaults) == set(PREDICATE_SPECS), "有谓词没默认值"
    assert defaults["COLLABORATES_WITH"] == 0.0, "协作是平级，不能有从属"
    for predicate in ("OWNS", "MAINTAINS", "DEPENDS_ON"):
        assert 0.0 < defaults[predicate] <= 0.7, f"{predicate} 默认值不保守"


def test_every_default_passes_check_edge() -> None:
    """默认值必须能被写入侧的 `check_edge()` 接受（沿 PREDICATE_SPECS 的方向）。"""
    br = _build_relations_module()
    for predicate, (start_kind, end_kind) in PREDICATE_SPECS.items():
        value, _sem = check_edge(start_kind, end_kind,
                                 br.default_subordination(predicate))
        assert value == br.DEFAULT_SUBORDINATION_BY_PREDICATE[predicate]


def test_behavior_channel_gets_default_values() -> None:
    """行为通道没有 LLM 参与 → 用保守默认（并写清这是先验不是抽取）。"""
    br = _build_relations_module()
    payloads = {
        "OWNS": [{**_item(value=None), "source": "behavior"}],
        "COLLABORATES_WITH": [{
            **_item(start_kind="Person", end_kind="Person", value=None,
                    head="张三", tail="李四"),
            "source": "behavior",
        }],
    }
    out, stats = br.apply_subordination(payloads, settings=_Settings(), use_llm=False)
    assert out["OWNS"][0]["subordination"] == 0.7
    assert out["COLLABORATES_WITH"][0]["subordination"] == 0.0
    assert stats == {"llm": 0, "default": 2, "none": 0}


def test_statement_channel_uses_llm_values(monkeypatch) -> None:
    """陈述通道有 LLM 参与 → 用 `label_subordination_batch` 的值。"""
    br = _build_relations_module()
    called: dict = {}

    def fake_batch(relations, settings, **kwargs):
        called["relations"] = relations
        return [0.9 for _ in relations]

    monkeypatch.setattr(br, "label_subordination_batch", fake_batch)
    payloads = {"OWNS": [{**_item(value=None),
                          "source": "statement", "head_kind": "Person",
                          "tail_kind": "Entity"}]}
    out, stats = br.apply_subordination(payloads, settings=_Settings(), use_llm=True)
    assert out["OWNS"][0]["subordination"] == 0.9
    assert stats["llm"] == 1 and stats["default"] == 0
    assert called["relations"][0]["start_kind"] == "Person"
    assert called["relations"][0]["end_kind"] == "Entity"
    assert called["relations"][0]["predicate"] == "OWNS"


def test_statement_channel_without_llm_falls_back_to_default() -> None:
    """没开 LLM 就不要假装抽过：退化到保守默认。"""
    br = _build_relations_module()
    payloads = {"MAINTAINS": [{**_item(value=None), "source": "statement"}]}
    out, stats = br.apply_subordination(payloads, settings=_Settings(), use_llm=False)
    assert out["MAINTAINS"][0]["subordination"] == 0.7
    assert stats["default"] == 1


def test_apply_subordination_does_not_mutate_items() -> None:
    br = _build_relations_module()
    original = {**_item(value=None), "source": "behavior"}
    snapshot = dict(original)
    br.apply_subordination({"OWNS": [original]}, settings=_Settings(),
                           use_llm=False)
    assert original == snapshot


def test_invalid_llm_value_never_reaches_the_graph(monkeypatch) -> None:
    """LLM 给了 1.5 → `apply_subordination` 放进去，`split_by_subordination`
    在写之前把它整条剔掉（校验只有一道门）。"""
    br = _build_relations_module()
    monkeypatch.setattr(br, "label_subordination_batch",
                        lambda relations, settings, **kw: [1.5] * len(relations))
    payloads = {"OWNS": [{**_item(value=None), "source": "llm"}]}
    out, _stats = br.apply_subordination(payloads, settings=_Settings(), use_llm=True)
    assert out["OWNS"][0]["subordination"] == 1.5

    kept, skipped = GO.split_by_subordination(out["OWNS"])
    assert kept == []
    assert len(skipped) == 1


# ============================================================ 4. LLM 批量抽取


def test_batch_parses_plain_array(monkeypatch) -> None:
    _fake_chat(monkeypatch, "[0.9, 0.1]")
    got = LL.label_subordination_batch(
        [_relation(), _relation(start_kind="Person", end_kind="Person")],
        _Settings(),
    )
    assert got == [0.9, 0.1]


def test_batch_parses_fenced_json(monkeypatch) -> None:
    """模型常把数组包在 ```json 里（`_parse_float_array` 的容错）。"""
    _fake_chat(monkeypatch, "```json\n[0.4, 0.6]\n```")
    got = LL.label_subordination_batch(
        [_relation(), _relation(start_kind="Person", end_kind="Person")],
        _Settings(),
    )
    assert got == [0.4, 0.6]


def test_batch_length_mismatch_is_neutral(monkeypatch) -> None:
    """条数不符 → 整批按中性值（不能瞎对应）。"""
    _fake_chat(monkeypatch, "[0.9]")
    got = LL.label_subordination_batch(
        [_relation(), _relation(start_kind="Person", end_kind="Person")],
        _Settings(),
    )
    assert got == [LL.NEUTRAL_SUBORDINATION] * 2


def test_batch_failure_is_half_not_zero(monkeypatch) -> None:
    """失败必须是 0.5 —— 0 表示「平级」，那是断言，不是缺省。"""
    _fake_chat(monkeypatch, RuntimeError("网络断了"))
    got = LL.label_subordination_batch([_relation()], _Settings())
    assert got == [NEUTRAL := 0.5]
    assert NEUTRAL != 0.0, "中性值不能碰巧等于「平级」"


def test_batch_llm_error_is_half(monkeypatch) -> None:
    """`LLMError` 那条分支（配置缺失/额度不够）同样给 0.5。"""
    _fake_chat(monkeypatch, LL.LLMError("没有文本"))
    got = LL.label_subordination_batch([_relation()], _Settings())
    assert got == [LL.NEUTRAL_SUBORDINATION]


def test_batch_empty_input_returns_empty() -> None:
    assert LL.label_subordination_batch([], None) == []


def test_batch_clamps_out_of_range(monkeypatch) -> None:
    """模型偶尔给出界的小数：夹到 [0, 1]，不要让写入侧把它当错值丢掉。"""
    _fake_chat(monkeypatch, "[1.7]")
    assert LL.label_subordination_batch([_relation()], _Settings()) == [1.0]

    _fake_chat(monkeypatch, "[-0.3]")
    assert LL.label_subordination_batch([_relation()], _Settings()) == [0.0]


def test_batch_skips_undefined_kind_pairs(monkeypatch) -> None:
    """语义未定义的组合不问模型（问也只能瞎猜），直接给中性值。"""
    seen = _fake_chat(monkeypatch, "[0.6]")
    got = LL.label_subordination_batch(
        [_relation(),
         {"start": "三哥", "end": "2026-12-01", "start_kind": "Alias",
          "end_kind": "Time", "predicate": "RELATED"}],
        _Settings(),
    )
    assert got == [0.6, LL.NEUTRAL_SUBORDINATION]
    assert "1. " in seen["prompt"] and "2. " not in seen["prompt"], (
        "未定义的组合不该出现在提示词的列表里"
    )


def test_batch_respects_disable_flag(monkeypatch) -> None:
    """开关关掉时一次模型都不调。"""
    def boom(*args, **kwargs):  # pragma: no cover - 调用即失败
        raise AssertionError("关掉的时候不该调 LLM")

    monkeypatch.setattr(LL, "chat", boom)
    got = LL.label_subordination_batch([_relation()], _SettingsOff())
    assert got == [LL.NEUTRAL_SUBORDINATION]


def test_prompt_carries_the_whole_semantics_table(monkeypatch) -> None:
    """提示词里的语义表**从 `SEMANTICS` 生成**，不然会与写入侧校验漂掉。"""
    seen = _fake_chat(monkeypatch, "[0.5]")
    LL.label_subordination_batch([_relation()], _Settings())
    system = seen["system"]
    for (start_kind, end_kind), (start_role, end_role) in SEMANTICS.items():
        assert f"{start_kind} → {end_kind}" in system, f"缺 {start_kind}→{end_kind}"
        assert start_role in system and end_role in system
    # 必须讲清「从属深度 ≠ 关系强度」
    assert "从属" in system and "强度" in system
    assert "0 = 平级" in system
    # 单条关系的语义也要写在输入行里，别让模型自己去查表
    assert "起始方是主格" in seen["prompt"]


def test_batch_sends_one_call_per_chunk(monkeypatch) -> None:
    """超过单批上限时按批切，而不是截断（返回长度必须等于输入）。"""
    calls: list[str] = []

    def fake(messages, settings, *, system=None, **kwargs):
        calls.append(messages[0]["content"])
        count = int(messages[0]["content"].split("条关系", 1)[0].split("下面 ")[-1])
        return "[" + ",".join("0.6" for _ in range(count)) + "]"

    monkeypatch.setattr(LL, "chat", fake)
    relations = [_relation() for _ in range(LL.MAX_SUBORDINATION_BATCH + 3)]
    got = LL.label_subordination_batch(relations, _Settings())
    assert len(got) == len(relations), "返回长度必须等于输入"
    assert len(calls) == 2, f"应切成 2 批，实得 {len(calls)}"


# ============================================================ 5. 真库验证


def _build_relations():
    return _build_relations_module()


def _neo4j_or_skip():
    neo4j = pytest.importorskip("neo4j", reason="没装 neo4j 驱动")
    from memory.config import load_settings

    settings = load_settings()
    try:
        driver = neo4j.GraphDatabase.driver(
            settings.NEO4J_URI,
            auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
            connection_timeout=3.0,
        )
        driver.verify_connectivity()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Neo4j 不可用: {exc}")
    return settings, driver


def _cleanup(driver, namespace: str) -> None:
    with driver.session() as session:
        session.run(
            "MATCH (n {namespace: $namespace}) DETACH DELETE n", namespace=namespace
        ).consume()


def _seed_nodes(session, namespace: str) -> None:
    session.run(
        "MERGE (p:Person {namespace: $ns, key: 'per_071'}) SET p.name = '测试人071'",
        ns=namespace,
    ).consume()
    session.run(
        "MERGE (e:Entity {namespace: $ns, key: 'ent_071'}) "
        "SET e.name = '测试项目071', e.kind = 'topic'",
        ns=namespace,
    ).consume()


def _payload(value: float, event_id: str, *, head_kind: str = "Person",
             head_key: str = "per_071", tail_kind: str = "Entity",
             tail_key: str = "ent_071") -> dict:
    return {
        "head": "测试人071", "tail": "测试项目071", "label": "probable",
        "confidence": 0.8, "evidence": [event_id], "source": "llm",
        "head_kind": head_kind, "head_key": head_key,
        "tail_kind": tail_kind, "tail_key": tail_key,
        "subordination": value,
    }


def _read_edges(session, namespace: str) -> list[dict]:
    return [dict(r) for r in session.run(
        "MATCH (h)-[r:OWNS]->(t) "
        "WHERE h.namespace = $namespace AND t.namespace = $namespace "
        "RETURN h.name AS head, t.name AS tail, "
        "       r.subordination AS sub, r.prior_subordination AS prior, "
        "       r.confidence AS confidence, r.evidence_count AS n",
        namespace=namespace,
    )]


def test_real_write_then_max_merge() -> None:
    """真图上：0.8 → 0.6 仍是 0.8 → 0.9 变 0.9（取 max 的两侧都验）。"""
    _settings, driver = _neo4j_or_skip()
    br = _build_relations()
    namespace = f"subord071_{uuid.uuid4().hex[:8]}"
    try:
        with driver.session() as session:
            _seed_nodes(session, namespace)
            row: dict = {}
            for idx, value in enumerate((0.8, 0.6, 0.9), start=1):
                session.run(
                    br.write_cypher("OWNS"), namespace=namespace,
                    items=[_payload(value, f"evt_071write{idx:010d}")],
                    created_at=f"2026-12-0{idx}T00:00:00+00:00", tau=DEFAULT_TAU,
                ).consume()
                row = _read_edges(session, namespace)[0]
                expected = max(0.8, value)
                assert row["sub"] == pytest.approx(expected), (
                    f"第 {idx} 次写完 subordination 应为 {expected}，实得 {row['sub']}"
                )
                assert row["prior"] == pytest.approx(0.8), (
                    "prior_subordination 只在创建时写"
                )
            assert row["n"] == 3
            assert row["confidence"] > 0.8, "证据累加要抬高 confidence"
    finally:
        _cleanup(driver, namespace)
        driver.close()


def test_real_bidirectional_edges_are_independent() -> None:
    """`A -0.9-> B` 与 `B -0.2-> A` 是两条边，各自带值。"""
    _settings, driver = _neo4j_or_skip()
    br = _build_relations()
    namespace = f"subord071_{uuid.uuid4().hex[:8]}"
    try:
        with driver.session() as session:
            _seed_nodes(session, namespace)
            session.run(
                br.write_cypher("OWNS"), namespace=namespace,
                items=[_payload(0.9, "evt_071fwd00000001")],
                created_at="2026-12-01T00:00:00+00:00", tau=DEFAULT_TAU,
            ).consume()
            reverse = _payload(
                0.2, "evt_071rev00000001",
                head_kind="Entity", head_key="ent_071",
                tail_kind="Person", tail_key="per_071",
            )
            session.run(
                br.write_cypher("OWNS"), namespace=namespace, items=[reverse],
                created_at="2026-12-01T00:00:00+00:00", tau=DEFAULT_TAU,
            ).consume()
            rows = _read_edges(session, namespace)
            assert len(rows) == 2, f"应有两条有向边，实得 {len(rows)}"
            by_head = {row["head"]: row for row in rows}
            assert by_head["测试人071"]["sub"] == pytest.approx(0.9)
            assert by_head["测试项目071"]["sub"] == pytest.approx(0.2)
    finally:
        _cleanup(driver, namespace)
        driver.close()


def test_real_subordination_does_not_move_with_confidence() -> None:
    """写第二条证据：`confidence` 涨、`subordination` 不动（两个维度正交）。"""
    _settings, driver = _neo4j_or_skip()
    br = _build_relations()
    namespace = f"subord071_{uuid.uuid4().hex[:8]}"
    try:
        with driver.session() as session:
            _seed_nodes(session, namespace)
            session.run(
                br.write_cypher("OWNS"), namespace=namespace,
                items=[_payload(0.4, "evt_071orth00000001")],
                created_at="2026-12-01T00:00:00+00:00", tau=DEFAULT_TAU,
            ).consume()
            first = _read_edges(session, namespace)[0]
            session.run(
                br.write_cypher("OWNS"), namespace=namespace,
                items=[_payload(0.4, "evt_071orth00000002")],
                created_at="2026-12-02T00:00:00+00:00", tau=DEFAULT_TAU,
            ).consume()
            second = _read_edges(session, namespace)[0]
            assert second["n"] == 2
            assert second["sub"] == pytest.approx(first["sub"]) == pytest.approx(0.4)
            assert second["confidence"] == pytest.approx(
                saturating_confidence(0.8, 2, DEFAULT_TAU), abs=1e-12
            )
            assert second["confidence"] > first["confidence"]
    finally:
        _cleanup(driver, namespace)
        driver.close()


def test_bad_value_is_rejected_before_it_reaches_neo4j() -> None:
    """`split_by_subordination` 挡在 `session.run` 之前：越界值连一次写都没有。"""
    _settings, driver = _neo4j_or_skip()
    namespace = f"subord071_{uuid.uuid4().hex[:8]}"
    try:
        kept, skipped = GO.split_by_subordination([_payload(1.5, "evt_bad")])
        assert skipped and not kept
        with driver.session() as session:
            _seed_nodes(session, namespace)
            assert _read_edges(session, namespace) == []
    finally:
        _cleanup(driver, namespace)
        driver.close()
