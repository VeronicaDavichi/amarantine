"""spec 069 B 阶段：语义边的证据累加 + `confidence` 饱和公式。

## 这组测试补的是哪个洞

`gen_graph_review.py` 生成的真实数据审查里，三条语义边的 `confidence`
是**硬编码常量**（`COLLABORATES_WITH` 全 0.6、`ALIAS_OF` 全 1.0），
`evidence_count` 全是 0、`evidence` 全是空数组 —— 同一个关系被重复提到
10 次，边上也不会有任何变化。原因不是「没写累加」，而是：

1. `MERGE` 命中时 `confidence` 被 `item.confidence` **覆盖**成常量；
2. `prior_confidence` 没落库，重算只能拿上次的结果当 prior（自我强化）；
3. 写边的 Cypher 在四个地方各有一份，改一处等于没改。

所以这里分三层验证：

| 层 | 怎么测 | 在哪 |
|---|---|---|
| 公式本身 | 纯函数，逐条验证四个数学性质 | `saturating_confidence` |
| Cypher 文本 | 断言累加子句真的拼进去了（fake driver 不执行 Cypher） | `APPEND_ALIAS_CYPHER` / `write_cypher` |
| Cypher 在真图上 | 造临时 namespace，写完 `finally` 删掉 | 文件末尾两条真库测试 |

**为什么必须有真库测试**：fake driver 只检查参数，不检查 Cypher 对不对 ——
`WITH` 丢变量、`size()` 读到旧值这类错，单测全绿而线上一条边都写不进去。
（`build_relations.py` 里就留过注释：「同一 SET 子句里 `size(r.evidence)`
读到的是旧值，实测写成 0」。）真库连不上时 skip，本地必须看到 passed。
"""

from __future__ import annotations

import importlib.util
import math
import pathlib
import uuid
from datetime import date, datetime, timezone

import pytest

from memory.core.edge_confidence import (
    DEFAULT_TAU,
    observation_count,
    saturating_confidence,
)
from memory.models.event_card import AliasClaim, Entity, EventCard
from memory.services import graph_outbox as GO

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


# ============================================================ 1. 纯函数


def test_n1_equals_prior_exactly() -> None:
    """n=1 必须**精确**等于 prior —— 创建时的初判不能被公式漂掉。

    这是迁移「confidence 不变」的唯一依据：存量边 `evidence_count` 是 0
    （= 从来没累加过，等价于 n=1），重算后必须逐位相等。

    **0.2 / 0.3 这两个值是实测抓出来的**：走浮点计算 `1-(1-0.3)`
    得到 0.30000000000000004，差 1 ulp，于是真库上 5 条 `SAME_SENSE`
    里有 3 条 `confidence <> prior_confidence`。所以两个方向都测：
    数值相等（`==`）还不够，要比 `float.hex()`。
    """
    for prior in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
        got = saturating_confidence(prior, 1)
        assert got == prior, f"prior={prior} 漂成了 {got}"
        assert got.hex() == prior.hex(), f"prior={prior} 差了 ulp: {got.hex()}"


def test_strictly_increasing() -> None:
    """n 增大 → 严格单调递增（每一档都必须**真的**变大）。"""
    prior = 0.6
    values = [saturating_confidence(prior, n) for n in range(1, 41)]
    for prev, cur in zip(values, values[1:]):
        assert cur > prev, f"不再单调递增: {prev} -> {cur}"


def test_monotone_from_zero_prior() -> None:
    """prior=0 也要能靠证据爬起来（不能永远停在 0）。"""
    values = [saturating_confidence(0.0, n) for n in (1, 2, 3, 10, 30)]
    assert values[0] == 0.0
    assert all(b > a for a, b in zip(values, values[1:]))
    assert values[3] > 0.98, "prior=0 靠 10 条证据应该已经接近 1"
    assert values[4] > 0.999


def test_never_reaches_one() -> None:
    """有上界：prior < 1 时永远 < 1，哪怕 n 大到 exp() 下溢。"""
    for prior in (0.5, 0.6, 0.8, 0.999999):
        for n in (2, 10, 100, 10_000, 10**9):
            value = saturating_confidence(prior, n)
            assert value < 1.0, f"prior={prior} n={n} 撞到了 1.0"
            assert value >= prior


def test_prior_one_stays_at_upper_bound() -> None:
    """prior=1 是「人说的确定」（`ALIAS_OF` exact），原样保持 1.0。

    这条不算破坏「永远 < 1」：上界约束的是**证据推出来的**可信度，
    人工确认的等价声明本来就是 1.0，而且它不会再被证据抬高。
    """
    for n in (1, 2, 5, 10**6):
        assert saturating_confidence(1.0, n) == 1.0


def test_converges_to_one() -> None:
    """n 很大时足够接近 1（「最终无限接近于 1」）。"""
    assert saturating_confidence(0.5, 200) > 0.999999
    assert saturating_confidence(0.5, 200) < 1.0


def test_tau_fills_63_percent_at_n_equals_tau_plus_one() -> None:
    """τ 的语义：`n = τ + 1` 时补足 `1 - 1/e ≈ 63.2%` 的剩余差距。"""
    prior, tau = 0.6, DEFAULT_TAU
    closed = (saturating_confidence(prior, tau + 1) - prior) / (1.0 - prior)
    assert closed == pytest.approx(1 - 1 / math.e, abs=1e-12)
    # spec 里写的「n=5 补 86%」也是同一个公式
    closed5 = (saturating_confidence(prior, 5) - prior) / (1.0 - prior)
    assert closed5 == pytest.approx(1 - math.exp(-2), abs=1e-12)


def test_smaller_tau_saturates_faster() -> None:
    """τ 越小越快饱和 —— 配置项必须真的改变曲线形状。"""
    fast = saturating_confidence(0.6, 3, tau=1.0)
    base = saturating_confidence(0.6, 3, tau=2.0)
    slow = saturating_confidence(0.6, 3, tau=4.0)
    assert fast > base > slow


def test_gap_decays_geometrically() -> None:
    """剩余差距按 `exp(-1/τ)` 的固定比例衰减 —— 这个公式的指纹。

    如果实现里混进了线性项或对 prior 的重复放大，这个比值会漂。
    """
    prior, tau = 0.7, 2.0
    expected = math.exp(-1.0 / tau)
    for n in range(1, 20):
        gap_now = 1.0 - saturating_confidence(prior, n)
        gap_next = 1.0 - saturating_confidence(prior, n + 1)
        assert gap_next / gap_now == pytest.approx(expected, rel=1e-12)


def test_matches_closed_form() -> None:
    """与手算的闭式解对齐（防止公式被"差不多"地改动）。"""
    prior, n, tau = 0.8, 4, 2.0
    assert saturating_confidence(prior, n, tau) == pytest.approx(
        1 - (1 - prior) * math.exp(-(n - 1) / tau), abs=1e-15
    )


@pytest.mark.parametrize(
    ("prior", "n", "tau"),
    [
        (1.5, 2, 2.0),
        (-0.1, 2, 2.0),
        (0.6, 0, 2.0),
        (0.6, -3, 2.0),
        (0.6, 3.5, 2.0),
        (0.6, True, 2.0),
        (0.6, 2, 0.0),
        (0.6, 2, -1.0),
    ],
)
def test_invalid_arguments_raise(prior, n, tau) -> None:
    """越界参数一律报错，不静默夹取 —— 夹取会掩盖调用方的口径错误。"""
    with pytest.raises(ValueError):
        saturating_confidence(prior, n, tau)


def test_nan_prior_raises() -> None:
    with pytest.raises(ValueError):
        saturating_confidence(float("nan"), 2)


def test_integer_valued_float_is_accepted() -> None:
    """`3.0` 是整值，等价于 3（避免调用方在 JSON 边界上被误伤）。"""
    assert saturating_confidence(0.6, 3.0) == saturating_confidence(0.6, 3)


def test_observation_count_maps_legacy_zero_to_one() -> None:
    """存量边 `evidence_count` 是 0 / 缺失 → 按 1 处理（至少发生过一次）。"""
    assert observation_count(0) == 1
    assert observation_count(None) == 1
    assert observation_count(-5) == 1
    assert observation_count(1) == 1
    assert observation_count(7) == 7


def test_observation_count_keeps_migration_confidence_unchanged() -> None:
    """迁移的核心不变式：存量 0 条 → n=1 → confidence 与迁移前逐位相等。"""
    for prior in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0):
        got = saturating_confidence(prior, observation_count(0))
        assert got.hex() == prior.hex(), f"prior={prior} 迁移后漂成 {got}"


# ============================================================ 2. Cypher 文本


def test_evidence_cap_is_fifty() -> None:
    assert GO.EDGE_EVIDENCE_MAX == 50


def test_alias_cypher_accumulates_evidence() -> None:
    """`APPEND_ALIAS_CYPHER` 必须真的累加：去重、封顶、计数、重算 confidence。"""
    cypher = GO.APPEND_ALIAS_CYPHER
    assert "prior_confidence" in cypher, "没存 prior，重算会自我强化"
    assert "r.evidence_count = coalesce(r.evidence_count, 0) + fresh" in cypher
    assert f"merged[-{GO.EDGE_EVIDENCE_MAX}..]" in cypher
    assert "CASE WHEN x IN acc THEN acc ELSE acc + x END" in cypher, "没去重"
    assert "exp(-(obs - 1.0) / $tau)" in cypher, "没用饱和公式"
    # n=1 必须直接取 prior：Cypher 侧 `1-(1-0.3)` 也会差 1 ulp
    assert "WHEN obs <= 1.0 THEN prior" in cypher
    assert "r.last_seen = $created_at" in cypher
    # first_seen 只能在创建时写，否则重放会改写历史
    assert cypher.index("r.first_seen") > cypher.index("ON CREATE SET")
    assert cypher.count("r.first_seen") == 1


def test_alias_cypher_no_longer_overwrites_confidence() -> None:
    """`ON MATCH SET r.confidence = item.confidence` 正是「全是 1.0」的来源。"""
    assert "r.confidence = item.confidence" not in GO.APPEND_ALIAS_CYPHER


def test_relation_writer_reuses_the_same_accumulation() -> None:
    """`build_relations.write_cypher` 必须复用同一份累加逻辑。

    各写一份的下场：线上按饱和公式算，重跑一次脚本又被打回常量 0.6。
    """
    br = _build_relations_module()
    for predicate in ("OWNS", "MAINTAINS", "COLLABORATES_WITH", "DEPENDS_ON"):
        cypher = br.write_cypher(predicate)
        assert "prior_confidence" in cypher
        assert "exp(-(obs - 1.0) / $tau)" in cypher
        assert f"MERGE (h)-[r:{predicate}]->(t)" in cypher
        assert "r.confidence = item.confidence" not in cypher


def test_predicate_is_validated() -> None:
    """关系类型是拼进 Cypher 的，必须挡掉非法标识符（注入面）。"""
    with pytest.raises(ValueError):
        GO.edge_accumulate_cypher("owns", "WITH 1 AS h, 2 AS t, {} AS item")
    with pytest.raises(ValueError):
        GO.edge_accumulate_cypher("OWNS` DETACH DELETE n //", "WITH 1 AS h")


# ============================================================ 3. 写入参数


class _FakeRecord:
    def __getitem__(self, idx):
        return 0


class _FakeResult:
    def consume(self):
        return self

    def single(self):
        return _FakeRecord()


class _FakeSession:
    def __init__(self) -> None:
        self.runs: list[tuple[str, dict]] = []
        self.fail = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, cypher: str, **params):
        if self.fail:
            raise RuntimeError("Neo4j 挂了")
        self.runs.append((cypher, params))
        return _FakeResult()


class _FakeDriver:
    def __init__(self) -> None:
        self.session_obj = _FakeSession()
        self.closed = False

    def session(self):
        return self.session_obj

    def close(self):
        self.closed = True


class _Settings:
    NEO4J_URI = "bolt://fake:7687"
    NEO4J_USER = "neo4j"
    NEO4J_PASSWORD = "pw"


class _SettingsTau5(_Settings):
    EDGE_EVIDENCE_TAU = 5.0


def _card_with_alias() -> EventCard:
    return EventCard(
        namespace="work",
        event_id="evt_0123456789abcdef",
        date_start=date(2026, 12, 1),
        types=["general"],
        entities=[Entity(name="张三", kind="person")],
        summary="三哥就是张三",
        retention="normal",
        ingested_at=NOW,
        alias_claims=[
            AliasClaim(alias="三哥", canonical="张三", label="probable",
                       source="user_declared")
        ],
    )


def test_alias_write_carries_event_evidence() -> None:
    """每条待写的别名边都要带 `evidence: [event_id]`（累加靠它）。"""
    driver = _FakeDriver()
    GO.write_event_node(_card_with_alias(), settings=_Settings(),  # type: ignore[arg-type]
                        weaviate_id=None, driver=driver)
    runs = [p for c, p in driver.session_obj.runs if c == GO.APPEND_ALIAS_CYPHER]
    assert runs, "应该跑了别名写入"
    items = runs[0]["aliases"]
    assert items[0]["evidence"] == ["evt_0123456789abcdef"]
    assert isinstance(items[0]["evidence"], list), "Cypher 侧要列表，标量会报类型错"


def test_default_tau_passed_when_settings_lacks_field() -> None:
    """假 settings 没有 τ 字段时退回默认值，不能让图写入整条失败。"""
    driver = _FakeDriver()
    result = GO.write_event_node(_card_with_alias(), settings=_Settings(),  # type: ignore[arg-type]
                                 weaviate_id=None, driver=driver)
    assert result.ok is True
    runs = [p for c, p in driver.session_obj.runs if c == GO.APPEND_ALIAS_CYPHER]
    assert runs[0]["tau"] == DEFAULT_TAU


def test_configured_tau_reaches_the_cypher() -> None:
    """`EDGE_EVIDENCE_TAU` 必须有真实消费点：改配置 → Cypher 拿到新值。"""
    driver = _FakeDriver()
    GO.write_event_node(_card_with_alias(), settings=_SettingsTau5(),  # type: ignore[arg-type]
                        weaviate_id=None, driver=driver)
    runs = [p for c, p in driver.session_obj.runs if c == GO.APPEND_ALIAS_CYPHER]
    assert runs[0]["tau"] == 5.0


def test_append_alias_edges_carries_evidence_and_tau() -> None:
    """LLM 推断那条路径（`append_alias_edges`）也不能漏证据。"""
    driver = _FakeDriver()
    GO.append_alias_edges(
        "evt_fedcba9876543210",
        "work",
        [AliasClaim(alias="糖包", canonical="豆包", label="probable",
                    source="llm_inferred")],
        settings=_Settings(),  # type: ignore[arg-type]
        created_at=NOW.isoformat(),
        driver=driver,
    )
    cypher, params = driver.session_obj.runs[-1]
    assert cypher == GO.APPEND_ALIAS_CYPHER
    assert params["aliases"][0]["evidence"] == ["evt_fedcba9876543210"]
    assert params["tau"] == DEFAULT_TAU


def test_graph_failure_does_not_raise() -> None:
    """图是增强项：写入失败只告警（ADR D2），不能带崩主链路。"""
    driver = _FakeDriver()
    driver.session_obj.fail = True
    result = GO.write_event_node(_card_with_alias(), settings=_Settings(),  # type: ignore[arg-type]
                                 weaviate_id=None, driver=driver)
    assert result.ok is False
    assert "Neo4j 挂了" in (result.error or "")


def test_with_evidence_does_not_mutate_input() -> None:
    items = [{"alias": "三哥"}]
    out = GO._with_evidence(items, "evt_0123456789abcdef")
    assert items == [{"alias": "三哥"}], "别就地改调用方的列表"
    assert out[0]["evidence"] == ["evt_0123456789abcdef"]
    # 没有 event_id 时给空列表而不是缺字段：边依然建得出来
    assert GO._with_evidence(items, "")[0]["evidence"] == []


# ============================================================ 4. 真库验证


def _build_relations_module():
    path = REPO_ROOT / "harness" / "build_relations.py"
    spec = importlib.util.spec_from_file_location("br069", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _neo4j_or_skip():
    """连不上就 skip（本机必须有，要看到 passed 不是 skipped）。"""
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


def _write_alias(driver, namespace: str, event_id: str, *, created_at: str,
                 tau: float = DEFAULT_TAU) -> None:
    item = {
        "alias": "测试别名069", "canonical": "测试主人069", "key": "acct_test069",
        "label": "uncertain", "confidence": 0.4, "source": "llm",
        "evidence": [event_id],
    }
    with driver.session() as session:
        session.run(
            GO.MERGE_EVENT_CYPHER, namespace=namespace, event_id=event_id,
            summary="x", date_start="2026-12-01", date_end=None,
        time_start=None,
        time_end=None,
            types=["general"], importance=0.5, pinned=False, retention="normal",
            weaviate_id=None, ingested_at=created_at,
        ).consume()
        session.run(
            GO.APPEND_ALIAS_CYPHER, namespace=namespace, event_id=event_id,
            created_at=created_at, aliases=[item], tau=tau,
        ).consume()


def _read_alias(driver, namespace: str) -> dict:
    with driver.session() as session:
        record = session.run(
            "MATCH ()-[r:ALIAS_OF]->(:Alias {namespace: $namespace}) "
            "RETURN r.evidence AS evidence, r.evidence_count AS count, "
            "       r.confidence AS confidence, r.prior_confidence AS prior",
            namespace=namespace,
        ).single()
    assert record is not None, "边没建出来"
    return dict(record)


def test_real_alias_edge_accumulates_three_writes() -> None:
    """真图上写三次：计数 3、三个 event_id、confidence 单调上升且等于公式。"""
    _settings, driver = _neo4j_or_skip()
    namespace = f"edge069_{uuid.uuid4().hex[:8]}"
    try:
        seen: list[float] = []
        for idx, event_id in enumerate(
            ("evt_0000000000000001", "evt_0000000000000002", "evt_0000000000000003"),
            start=1,
        ):
            _write_alias(
                driver, namespace, event_id,
                created_at=f"2026-12-0{idx}T00:00:00+00:00",
            )
            row = _read_alias(driver, namespace)
            assert row["count"] == idx, f"第 {idx} 次写入后计数应为 {idx}"
            assert len(row["evidence"]) == idx
            assert row["prior"] == pytest.approx(0.4), "prior 必须保持创建时的初判"
            expected = saturating_confidence(0.4, idx, DEFAULT_TAU)
            assert row["confidence"] == pytest.approx(expected, abs=1e-12), (
                "Cypher 算出来的值必须与 Python 的纯函数逐位一致"
            )
            seen.append(row["confidence"])

        assert seen[0] == pytest.approx(0.4), "创建那次的 confidence 就是 prior"
        assert seen[0] < seen[1] < seen[2], f"confidence 没单调上升: {seen}"
        assert len(set(row["evidence"])) == 3, "evidence 必须是一个 event 一条"
    finally:
        _cleanup(driver, namespace)
        driver.close()


def test_real_alias_edge_is_idempotent_on_replay() -> None:
    """同一个 event 重放两次：证据不重复加、计数不动（幂等）。"""
    _settings, driver = _neo4j_or_skip()
    namespace = f"edge069_{uuid.uuid4().hex[:8]}"
    try:
        _write_alias(driver, namespace, "evt_0000000000000001",
                     created_at="2026-12-01T00:00:00+00:00")
        _write_alias(driver, namespace, "evt_0000000000000002",
                     created_at="2026-12-02T00:00:00+00:00")
        before = _read_alias(driver, namespace)
        _write_alias(driver, namespace, "evt_0000000000000002",
                     created_at="2026-12-03T00:00:00+00:00")
        after = _read_alias(driver, namespace)
        assert after["evidence"] == before["evidence"]
        assert after["count"] == before["count"] == 2
        assert after["confidence"] == pytest.approx(before["confidence"])
    finally:
        _cleanup(driver, namespace)
        driver.close()


def test_real_relation_edge_uses_same_formula() -> None:
    """`build_relations` 那条路径（按 kind+key 匹配）也按同一公式累加。"""
    _settings, driver = _neo4j_or_skip()
    namespace = f"edge069_{uuid.uuid4().hex[:8]}"
    br = _build_relations_module()
    try:
        with driver.session() as session:
            session.run(
                "MERGE (p:Person {namespace: $ns, key: 'acct_t069'}) "
                "SET p.name = '测试人069'",
                ns=namespace,
            ).consume()
            session.run(
                "MERGE (e:Entity {namespace: $ns, key: 'ent_t069'}) "
                "SET e.name = '测试物069', e.kind = 'topic'",
                ns=namespace,
            ).consume()
            for idx, event_id in enumerate(
                ("evt_0000000000000011", "evt_0000000000000012"), start=1
            ):
                payload = [{
                    "head": "测试人069", "tail": "测试物069",
                    "label": "probable", "confidence": 0.8,
                    "evidence": [event_id], "source": "llm",
                    "head_kind": "Person", "head_key": "acct_t069",
                    "tail_kind": "Entity", "tail_key": "ent_t069",
                }]
                session.run(
                    br.write_cypher("OWNS"), namespace=namespace, items=payload,
                    created_at=f"2026-12-0{idx}T00:00:00+00:00",
                    tau=DEFAULT_TAU,
                ).consume()
            record = session.run(
                "MATCH (h {namespace: $namespace})-[r:OWNS]->(t {namespace: $namespace}) "
                "RETURN r.evidence_count AS count, r.confidence AS confidence, "
                "       r.prior_confidence AS prior", namespace=namespace,
            ).single()
        row = dict(record)
        assert row["count"] == 2
        assert row["prior"] == pytest.approx(0.8)
        assert row["confidence"] == pytest.approx(
            saturating_confidence(0.8, 2, DEFAULT_TAU), abs=1e-12
        )
    finally:
        _cleanup(driver, namespace)
        driver.close()
