# テストの差し替えが、差し替えたい関数に届いているかの静的な検査。
#
# `ledger.py` の関数を `ledgerlib` へ移した後は、テストが読み込んだ `ledger` の名前を差し替えても、
# `ledgerlib` の中の関数は自分のモジュールの名前を見るため、差し替えが届かない（テストが通ったまま、何も確かめなくなる）。
# 差し替えた名前が `ledgerlib` にあり、`ledgerlib` の中で使われているときは、`ledger` だけへの差し替えを禁じる。
# そのような名前は、conftest.py の `patch_ledger` で差し替える（`ledger` と `ledgerlib` の両方を差し替える）。
import ast
import pathlib
import warnings

TOOLS = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "ledgerlib"
MIN_LEDGER_ATTRS = 3  # この数以上の `ledger.py` の名前を属性として使う変数を、`ledger` のモジュールとみなす
# 差し替えの仕組み自体を確かめるテスト（届かない差し替えを、わざと行う）
MECHANISM_TESTS = {"test_conftest_helpers.py", "test_patch_targets.py"}


def _top_names(tree: ast.Module) -> set[str]:
    names = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                names |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
        elif isinstance(n, ast.ImportFrom):  # 再エクスポート（from ledgerlib.store import load_entity）
            names |= {a.asname or a.name for a in n.names}
    return names


def names_defined_in_package(tools: pathlib.Path) -> set[str]:
    """`ledgerlib` のモジュールが定義する名前（テストが読み込んだ `ledger` は、これらを `ledger.<名前>` で持つ）。"""
    return names_used_inside_package(tools, defined_only=True)


def names_used_inside_package(tools: pathlib.Path, defined_only: bool = False) -> set[str]:
    """`ledgerlib` で定義され、`ledgerlib` の中のコードから参照される名前。"""
    pkg = tools / PACKAGE
    if not pkg.is_dir():
        return set()
    defined, used = set(), set()
    for path in pkg.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(n.name)
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    defined |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
        for node in tree.body:
            # 関数・クラスの中の参照だけを数える。モジュールの読み込み時に1回だけ計算する定数（LEDGER_DIR = REPO_ROOT / …）は、
            # 後で差し替えても変わらないため、差し替えの届く・届かないに関係しない
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            body_owner = node.name
            for x in ast.walk(node):
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id != body_owner:
                    used.add(x.id)
                elif isinstance(x, ast.Attribute) and isinstance(x.ctx, ast.Load):
                    used.add(x.attr)  # store.load_entity のような参照
    return defined if defined_only else defined & used


def _var_key(node: ast.AST) -> str | None:
    """`ledger` を指しうる式の呼び名。変数はその名前、属性（self.mod・h.mod）は最後の名前（mod）。"""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def direct_patches(test_file: pathlib.Path, ledger_names: set[str]) -> list[tuple[int, str]]:
    """`ledger` のモジュールの名前を、`patch_ledger` を通さずに差し替えている箇所（行、名前）。"""
    with warnings.catch_warnings():  # テストの中の文字列のエスケープの警告は、この検査に関係しない
        warnings.simplefilter("ignore", DeprecationWarning)
        tree = ast.parse(test_file.read_text(encoding="utf-8"))
    attrs_by_var: dict[str, set[str]] = {}
    for x in ast.walk(tree):
        if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.attr in ledger_names:
            attrs_by_var.setdefault(x.value.id, set()).add(x.attr)
    ledger_vars = {v for v, a in attrs_by_var.items() if len(a) >= MIN_LEDGER_ATTRS}
    # 読み込む関数（load_ledger・load・_load など、名前に load を含む）の戻り値を受けた変数・属性も、ledger とみなす
    for x in ast.walk(tree):
        if isinstance(x, ast.Assign) and isinstance(x.value, ast.Call):
            fn = x.value.func
            fname = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if "load" in fname and fname not in {"safe_load", "load_yaml", "loads", "load_entity"}:
                ledger_vars |= {k for t in x.targets if (k := _var_key(t))}
    found = []
    for x in ast.walk(tree):
        if isinstance(x, ast.Call):
            fn = x.func
            is_setattr = (isinstance(fn, ast.Name) and fn.id == "setattr") or (
                isinstance(fn, ast.Attribute) and fn.attr == "setattr")
            if (is_setattr and len(x.args) >= 2 and _var_key(x.args[0]) in ledger_vars
                    and isinstance(x.args[1], ast.Constant) and isinstance(x.args[1].value, str)):
                found.append((x.lineno, x.args[1].value))
        elif isinstance(x, ast.Assign):
            for t in x.targets:
                if isinstance(t, ast.Attribute) and _var_key(t.value) in ledger_vars:
                    found.append((x.lineno, t.attr))
    return found


def patch_problems(tools: pathlib.Path) -> list[str]:
    at_risk = names_used_inside_package(tools)
    if not at_risk:
        return []
    # 入口（ledger.py）は名前を再エクスポートしない。テストの ledger は、ledgerlib の名前を持つ（conftest.py の add_package_names）
    ledger_names = _top_names(ast.parse((tools / "ledger.py").read_text(encoding="utf-8"))) | names_defined_in_package(tools)
    problems = []
    for f in sorted((tools / "tests").glob("test_*.py")):
        if f.name in MECHANISM_TESTS:
            continue
        for line, name in direct_patches(f, ledger_names):
            if name in at_risk:
                problems.append(f"{f.name}:{line}: `{name}` は ledgerlib の中で使われるため、"
                                "ledger だけの差し替えは届かない（conftest.py の patch_ledger を使う）")
    return problems


def _write(root: pathlib.Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


LEDGER_PY = "from ledgerlib.store import entity_path, load_entity, now_iso\n\ndef cmd_show():\n    return load_entity('t', 'x')\n"
STORE_PY = ("def entity_path(kind, i):\n    return i\n\n"
            "def load_entity(kind, i):\n    return entity_path(kind, i)\n\n"
            "def now_iso():\n    return ''\n")


def test_a_ledger_without_reexports_is_still_recognized(tmp_path):
    # 入口（ledger.py）が main だけを読み込み、名前を持たない構成。テストは ledgerlib の名前を ledger.<名前> で使う
    _write(tmp_path, "ledger.py", "from ledgerlib.cli import main\n")
    _write(tmp_path, "ledgerlib/__init__.py", "")
    _write(tmp_path, "ledgerlib/cli.py", "def main():\n    pass\n")
    _write(tmp_path, "ledgerlib/store.py", STORE_PY)
    _write(tmp_path, "tests/test_x.py",
           "def test_a(monkeypatch, mod):\n"
           "    mod.load_entity; mod.now_iso; mod.entity_path\n"
           "    monkeypatch.setattr(mod, 'entity_path', lambda k, i: 'tmp')\n")   # 届かない（load_entityが使う）
    assert len(patch_problems(tmp_path)) == 1


def test_detects_a_patch_that_does_not_reach_the_package(tmp_path):
    _write(tmp_path, "ledger.py", LEDGER_PY)
    _write(tmp_path, "ledgerlib/__init__.py", "")
    _write(tmp_path, "ledgerlib/store.py", STORE_PY)
    _write(tmp_path, "tests/test_x.py",
           "def test_a(monkeypatch, mod):\n"
           "    mod.cmd_show(); mod.load_entity; mod.now_iso\n"
           "    monkeypatch.setattr(mod, 'entity_path', lambda k, i: 'tmp')\n"   # 届かない（load_entityが使う）
           "    monkeypatch.setattr(mod, 'now_iso', lambda: 'x')\n"               # ledgerlibの中で使われない
           "    mod.load_entity = None\n"                                           # ledger の cmd_show だけが使う（届く）
           "    mod.entity_path = None\n")                                          # 届かない
    problems = patch_problems(tmp_path)
    assert len(problems) == 2
    assert any("test_x.py:3: `entity_path`" in p for p in problems)
    assert any("test_x.py:6: `entity_path`" in p for p in problems)


def test_a_variable_from_a_loader_is_treated_as_ledger(tmp_path):
    _write(tmp_path, "ledger.py", LEDGER_PY)
    _write(tmp_path, "ledgerlib/__init__.py", "")
    _write(tmp_path, "ledgerlib/store.py", STORE_PY)
    _write(tmp_path, "tests/test_x.py",
           "def test_a(monkeypatch):\n"
           "    mod = load_ledger('x')\n"
           "    monkeypatch.setattr(mod, 'entity_path', 1)\n")  # 属性の数は少ないが、読み込んだ戻り値
    assert len(patch_problems(tmp_path)) == 1


def test_a_ledger_held_in_an_attribute_is_treated_as_ledger(tmp_path):
    # 読み込んだ ledger を、ハーネスの属性（self.mod・h.mod）に持って差し替える形
    _write(tmp_path, "ledger.py", LEDGER_PY)
    _write(tmp_path, "ledgerlib/__init__.py", "")
    _write(tmp_path, "ledgerlib/store.py", STORE_PY)
    _write(tmp_path, "tests/test_x.py",
           "class H:\n"
           "    def __init__(self, monkeypatch):\n"
           "        self.mod = load_ledger('x')\n"
           "        monkeypatch.setattr(self.mod, 'entity_path', 1)\n"   # 届かない
           "def test_a(monkeypatch):\n"
           "    h = H(monkeypatch)\n"
           "    h.mod.entity_path = None\n")                             # 届かない
    problems = patch_problems(tmp_path)
    assert len(problems) == 2
    assert any("test_x.py:4: `entity_path`" in p for p in problems)
    assert any("test_x.py:7: `entity_path`" in p for p in problems)


def test_patch_ledger_is_not_reported(tmp_path):
    _write(tmp_path, "ledger.py", LEDGER_PY)
    _write(tmp_path, "ledgerlib/__init__.py", "")
    _write(tmp_path, "ledgerlib/store.py", STORE_PY)
    _write(tmp_path, "tests/test_x.py",
           "from conftest import patch_ledger\n"
           "def test_a(monkeypatch, mod):\n"
           "    mod.cmd_show(); mod.load_entity; mod.now_iso\n"
           "    patch_ledger(monkeypatch, mod, 'entity_path', lambda k, i: 'tmp')\n")
    assert patch_problems(tmp_path) == []


def test_no_package_means_nothing_to_check(tmp_path):
    _write(tmp_path, "ledger.py", "def entity_path():\n    pass\n")
    _write(tmp_path, "tests/test_x.py", "def test_a(monkeypatch, mod):\n    monkeypatch.setattr(mod, 'entity_path', 1)\n")
    assert patch_problems(tmp_path) == []


def test_tests_patch_names_where_they_are_used():
    assert patch_problems(TOOLS) == []
