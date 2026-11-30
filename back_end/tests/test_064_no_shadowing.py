"""通用守卫：`recall()` 里不许有遮蔽模块级符号的 import。

## 为什么需要「通用」而不是「针对 WeaviateStore」

同一类 bug 踩了**两次**：

- spec 062：`from memory.services.weaviate_store import WeaviateStore`
  → `WeaviateStore` 变局部变量 → 第 212 行 UnboundLocalError → 召回全挂
- spec 064：`from memory.services.labeler import extract_entities`
  → 同样的问题 → 第 367 行 UnboundLocalError → 召回全挂

第二次我明明在 spec 里刚记录过第一条教训。所以不能只针对某一个名字，
要**机械地检查所有函数内 import**：只要导入的名字在模块级已存在，
就是遮蔽，一律报错。

## 为什么这类 bug 特别危险

单测全绿（测试都 monkeypatch 掉 store / extract_entities，不走那条路径），
只有真实调用才炸 —— 而且是**所有召回**一起炸，不是某些 query。
"""

from __future__ import annotations

import ast
import inspect


def _module_level_names(tree: ast.Module) -> set[str]:
    """模块顶层定义的符号：import、def、class、赋值。"""
    names: set[str] = set()
    for node in tree.body:          # 只看顶层 body，不进函数
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    names.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_recall_has_no_shadowing_imports() -> None:
    """`recall()` 内部的任何 `from X import Y`，Y 都不能是模块级已有符号。

    函数内 import 会让 Y 变成**局部变量**，遮蔽模块级同名符号 ——
    函数内任何早于该 import 的 `Y` 引用都会 UnboundLocalError。
    """
    from memory.services import recall as mod

    tree = ast.parse(inspect.getsource(mod))
    module_names = _module_level_names(tree)

    # 找到 recall 函数节点
    fn = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == "recall":
            fn = node
            break
    assert fn is not None, "找不到 recall 函数"

    offenders: list[str] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                name = a.asname or a.name
                if name in module_names:
                    offenders.append(f"{node.lineno}: {name}")
        elif isinstance(node, ast.Import):
            for a in node.names:
                name = a.asname or a.name.split(".")[0]
                if name in module_names:
                    offenders.append(f"{node.lineno}: {name}")

    assert not offenders, (
        "recall() 里有会遮蔽模块级符号的 import（会导致 UnboundLocalError，"
        f"所有召回全挂）：{offenders}\n"
        "改成用模块级导入（文件头部已有的直接用）。"
    )


def test_recall_module_level_imports_present() -> None:
    """确认那几个关键符号在模块级 —— 上面那条的替代路径存在。"""
    from memory.services import recall as mod

    for name in ("WeaviateStore", "extract_entities", "EmbeddingError"):
        assert hasattr(mod, name), f"模块级缺 {name}"


def test_list_mode_branch_exists() -> None:
    """列表模式分支要在 embedding 之前（它不需要 query 向量）。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    pos_list = src.find("# 1.9) 列表模式")
    # 用代码行做锚点，不用「query 向量」—— 那几个字在 docstring 里也出现，
    # find() 会命中更早的位置（实测踩过）。
    pos_encode = src.find("query_vec = encode(query, settings)")
    assert pos_list > 0, "找不到列表模式分支（锚点 `# 1.9) 列表模式`）"
    assert pos_encode > 0, "找不到 embedding 调用点"
    assert pos_list < pos_encode, "列表模式必须在 embedding 之前"
