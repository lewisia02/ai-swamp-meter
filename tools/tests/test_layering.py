# ledgerlib の層の向きの検査。下の層から上の層を import しない。同じ層では、一方向の参照は認め、循環を禁じる。
#
# 層：paths・vocab・text（0）→ store・gitops・scope（1）→ domain（2）→ reporting/render（2.5）
#     → checks・agents・integration・reporting・scope_init（3）→ cli（4）
import ast
import pathlib

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
PKG = "ledgerlib"

LAYERS = {"paths": 0, "vocab": 0, "text": 0, "store": 1, "gitops": 1, "scope": 1, "domain": 2,
          "checks": 3, "agents": 3, "integration": 3, "reporting": 3, "scope_init": 3, "cli": 4}   # scope_init：ledger.py init-scope（コマンド）


def layer_of(module: str) -> float:
    """`ledgerlib.domain.feature` → 2。`ledgerlib.reporting.render.graph` → 2.5。"""
    parts = module.split(".")[1:]
    if not parts or parts[0] == "__init__":
        return -1  # パッケージ自体
    if parts[:2] == ["reporting", "render"]:
        return 2.5
    if parts[0] not in LAYERS:
        raise AssertionError(f"層が決まっていないモジュール：{module}（test_layering.py の LAYERS に足す）")
    return LAYERS[parts[0]]


def module_name(path: pathlib.Path, root: pathlib.Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imports_of(path: pathlib.Path, module: str) -> set[str]:
    """`ledgerlib` の中の import 先（モジュール名）。相対 import も解く。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name.split(".")[0] == PKG}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[:len(base) - (node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target.split(".")[0] != PKG:
                continue
            found.add(target)
            for a in node.names:  # from ledgerlib.domain import feature
                found.add(f"{target}.{a.name}")
    return found


def layering_problems(root: pathlib.Path) -> list[str]:
    pkg_dir = root / PKG
    modules = {module_name(p, root): p for p in pkg_dir.rglob("*.py") if "__pycache__" not in p.parts}
    edges: dict[str, set[str]] = {}
    problems = []
    for mod, path in modules.items():
        targets = {t for t in imports_of(path, mod) if t in modules and t != mod}
        edges[mod] = targets
        for t in targets:
            lm, lt = layer_of(mod), layer_of(t)
            if lm >= 0 and lt > lm:
                problems.append(f"上の層を import：{mod}（層{lm}）→ {t}（層{lt}）")
    # 循環（同じ層の中を含む）
    for start in edges:
        stack, seen = [start], set()
        while stack:
            x = stack.pop()
            for y in edges.get(x, ()):
                if y == start:
                    problems.append(f"循環：{start} を起点に戻ってくる")
                    stack = []
                    break
                if y not in seen:
                    seen.add(y)
                    stack.append(y)
    return sorted(set(problems))


def function_level_imports(root: pathlib.Path) -> list[str]:
    """`ledger.py`・`ledgerlib` の中で、関数の中から `ledgerlib` を import している箇所。

    テストの `load_ledger` は、読み込みの間だけ専用の `ledgerlib` を使わせ、その後は元に戻す。関数の中の import は
    呼ばれたときに共有の `ledgerlib` を拾い、別の場所（本物の台帳）を指してしまう。
    """
    files = [root / "ledger.py"] + [p for p in (root / PKG).rglob("*.py") if "__pycache__" not in p.parts] \
        if (root / PKG).is_dir() else [root / "ledger.py"]
    found = []
    for path in files:
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    names = [node.module or ""]
                elif isinstance(node, ast.ImportFrom) and node.level:
                    names = [PKG]  # 相対 import は ledgerlib の中だけ
                if any(n.split(".")[0] == PKG for n in names):
                    found.append(f"{path.relative_to(root).as_posix()}:{node.lineno}（{fn.name} の中）")
    return found


def test_detects_function_level_import(tmp_path):
    _write(tmp_path, "__init__.py")
    _write(tmp_path, "store.py", "def f():\n    from ledgerlib import paths\n    return paths\n")
    (tmp_path / "ledger.py").write_text("def g():\n    import ledgerlib.store\n", encoding="utf-8")
    assert len(function_level_imports(tmp_path)) == 2


def test_ledger_imports_the_package_only_at_module_level():
    assert function_level_imports(TOOLS) == []


def _write(root: pathlib.Path, rel: str, text: str = "") -> None:
    p = root / PKG / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_detects_import_from_upper_layer(tmp_path):
    _write(tmp_path, "__init__.py")
    _write(tmp_path, "store.py", "from ledgerlib.domain import feature\n")
    _write(tmp_path, "domain/__init__.py")
    _write(tmp_path, "domain/feature.py", "from ledgerlib import store\n")
    problems = layering_problems(tmp_path)
    assert any("上の層を import：ledgerlib.store" in p for p in problems)
    assert any("循環" in p for p in problems)


def test_detects_relative_import_and_same_layer_cycle(tmp_path):
    _write(tmp_path, "__init__.py")
    _write(tmp_path, "checks/__init__.py")
    _write(tmp_path, "checks/a.py", "from .b import x\n")
    _write(tmp_path, "checks/b.py", "from ledgerlib.checks.a import y\n")
    problems = layering_problems(tmp_path)
    assert problems and all("循環" in p for p in problems)


def test_allows_one_way_reference_in_the_same_layer(tmp_path):
    _write(tmp_path, "__init__.py")
    _write(tmp_path, "agents/__init__.py")
    _write(tmp_path, "agents/runner.py", "from ledgerlib.checks import hide\n")
    _write(tmp_path, "checks/__init__.py")
    _write(tmp_path, "checks/hide.py", "from ledgerlib import store\n")
    _write(tmp_path, "store.py", "from ledgerlib import paths\n")
    _write(tmp_path, "paths.py")
    assert layering_problems(tmp_path) == []


def test_unknown_module_is_reported(tmp_path):
    _write(tmp_path, "__init__.py")
    _write(tmp_path, "misc.py", "from ledgerlib import store\n")
    _write(tmp_path, "store.py")
    with pytest.raises(AssertionError, match="層が決まっていない"):
        layering_problems(tmp_path)


def test_ledgerlib_follows_the_layers():
    if not (TOOLS / PKG).is_dir():
        pytest.skip("ledgerlib がまだ無い")
    assert layering_problems(TOOLS) == []
