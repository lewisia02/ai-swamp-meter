# conftest.py の load_ledger・patch_ledger の検査。
#
# 一時フォルダに複製した `ledger.py` を同じプロセスで読み込むと、共有の `ledgerlib`（最初に読み込まれたもの）を使い、
# 本物の台帳を読み書きするおそれがある。load_ledger が、読み込むたびに専用の `ledgerlib` を使うことを確かめる。
import sys

from conftest import PACKAGE, load_ledger, patch_ledger

LEDGER_PY = ("from ledgerlib import paths\n"
             "from ledgerlib.store import entity_path, load_entity\n"
             "ROOT = paths.ROOT\n")
PATHS_PY = "from pathlib import Path\nROOT = Path(__file__).resolve().parent.parent.parent\n"
STORE_PY = ("from ledgerlib.paths import ROOT\n\n"
            "def entity_path(kind, i):\n    return ROOT / kind / i\n\n"
            "def load_entity(kind, i):\n    return entity_path(kind, i)\n")


def make_tools(root):
    tools = root / "tools"
    (tools / PACKAGE).mkdir(parents=True)
    (tools / "ledger.py").write_text(LEDGER_PY, encoding="utf-8")
    (tools / PACKAGE / "__init__.py").write_text("", encoding="utf-8")
    (tools / PACKAGE / "paths.py").write_text(PATHS_PY, encoding="utf-8")
    (tools / PACKAGE / "store.py").write_text(STORE_PY, encoding="utf-8")
    return tools / "ledger.py"


def test_each_load_uses_its_own_package(tmp_path):
    a = load_ledger(make_tools(tmp_path / "a"))
    b = load_ledger(make_tools(tmp_path / "b"))
    assert a.ROOT == (tmp_path / "a").resolve() and b.ROOT == (tmp_path / "b").resolve()
    assert a.load_entity("task", "X") == (tmp_path / "a").resolve() / "task" / "X"
    assert b.load_entity("task", "X") == (tmp_path / "b").resolve() / "task" / "X"


def test_plain_loading_shares_the_first_package(tmp_path, monkeypatch):
    """load_ledger を使わない読み込みの危険の再現：2つ目の複製が、1つ目の `ledgerlib`（別の台帳の場所）を使う。"""
    import importlib.util

    saved = {k: v for k, v in sys.modules.items() if k.split(".")[0] == PACKAGE}
    for k in saved:
        monkeypatch.delitem(sys.modules, k)
    mods = []
    try:
        for name in ("a", "b"):
            path = make_tools(tmp_path / name)
            monkeypatch.syspath_prepend(str(path.parent))
            spec = importlib.util.spec_from_file_location(f"plain_{name}", path)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            mods.append(m)
    finally:
        for k in [k for k in sys.modules if k.split(".")[0] == PACKAGE]:
            del sys.modules[k]
    assert mods[1].ROOT == (tmp_path / "a").resolve()  # b を読み込んだのに、a の場所を指す


def test_ledger_refuses_a_package_from_another_place(tmp_path, monkeypatch):
    """ledger.py の先頭の止め：別の場所の ledgerlib が読み込まれていたら、別の台帳を使わずにエラーにする。"""
    import importlib.util

    import pytest
    from conftest import TOOLS_DIR, copy_tools

    other = copy_tools(tmp_path / "tools")
    for k in [k for k in sys.modules if k.split(".")[0] == PACKAGE]:
        monkeypatch.delitem(sys.modules, k)
    monkeypatch.syspath_prepend(str(other))
    import ledgerlib  # 一時の複製の ledgerlib を先に読み込む
    assert pathlib_parent(ledgerlib.__file__) == other.resolve()
    spec = importlib.util.spec_from_file_location("ledger_refuse", TOOLS_DIR / "ledger.py")
    mod = importlib.util.module_from_spec(spec)
    with pytest.raises(ImportError, match="別の場所の ledgerlib"):
        spec.loader.exec_module(mod)
    for k in [k for k in sys.modules if k.split(".")[0] == PACKAGE]:
        del sys.modules[k]


def pathlib_parent(file: str):
    from pathlib import Path

    return Path(file).resolve().parent.parent


def test_loading_leaves_the_shared_modules_as_they_were(tmp_path):
    before = {k: v for k, v in sys.modules.items() if k.split(".")[0] == PACKAGE}
    path_before = list(sys.path)
    load_ledger(make_tools(tmp_path))
    after = {k: v for k, v in sys.modules.items() if k.split(".")[0] == PACKAGE}
    assert after == before and sys.path == path_before


def test_patch_ledger_reaches_the_package(tmp_path, monkeypatch):
    mod = load_ledger(make_tools(tmp_path))
    monkeypatch.setattr(mod, "entity_path", lambda k, i: "ledger only")
    assert mod.load_entity("task", "X") != "ledger only"  # ledger だけを差し替えても、store の中には届かない
    patch_ledger(monkeypatch, mod, "entity_path", lambda k, i: "both")
    assert mod.load_entity("task", "X") == "both"


# ---------- ledger.py が名前を再エクスポートしなくても、テストは ledger.<名前> で使える ----------

ONLY_MAIN_PY = "from ledgerlib.cli import main\n"
CLI_PY = "def main():\n    return 'main'\n"
EXTRA_PY = "from ledgerlib.store import entity_path\n\ndef only_here():\n    return 'extra'\n"


def make_thin_tools(root, extra=EXTRA_PY):
    """入口が main だけを読み込む構成。extra は、入口からも cli からも読み込まれないモジュール。"""
    path = make_tools(root)
    path.write_text(ONLY_MAIN_PY, encoding="utf-8")
    (path.parent / PACKAGE / "cli.py").write_text(CLI_PY, encoding="utf-8")
    (path.parent / PACKAGE / "extra.py").write_text(extra, encoding="utf-8")
    return path


def test_every_name_of_the_package_is_reachable_through_the_loaded_ledger(tmp_path):
    mod = load_ledger(make_thin_tools(tmp_path))
    assert mod.main() == "main"
    assert mod.only_here() == "extra"                      # どこからも読み込まれないモジュールの名前も
    assert mod.load_entity("task", "X") == (tmp_path.resolve() / "task" / "X")


def test_patch_ledger_reaches_the_package_without_reexports(tmp_path, monkeypatch):
    mod = load_ledger(make_thin_tools(tmp_path))
    patch_ledger(monkeypatch, mod, "entity_path", lambda k, i: "both")
    assert mod.load_entity("task", "X") == "both"


def test_a_name_defined_in_two_modules_stops_the_loading(tmp_path):
    import pytest

    path = make_thin_tools(tmp_path, extra="def load_entity(kind, i):\n    return 'other'\n")  # store にもある
    with pytest.raises(ImportError, match="load_entity"):
        load_ledger(path)


def test_a_plain_import_gets_the_names_too(tmp_path):
    """サブプロセスで `import ledger` してから式を評価するテストの形。"""
    import subprocess

    from conftest import TOOLS_DIR

    path = make_thin_tools(tmp_path)
    script = (f"import sys\nsys.path.insert(0, {str(path.parent)!r})\nsys.path.insert(0, {str(TOOLS_DIR / 'tests')!r})\n"
              "import ledger\nfrom conftest import add_package_names\nadd_package_names(ledger)\nprint(ledger.only_here())\n")
    r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "extra"


def test_set_process_version_switches_to_any_version_and_changes_nothing_else(tmp_path):
    import yaml

    from conftest import TOOLS_DIR, copy_tools, set_process_version

    real_text = (TOOLS_DIR / "ledger_rules.yaml").read_text(encoding="utf-8")
    real = yaml.safe_load(real_text)
    copy_tools(tmp_path / "tools")
    for version in (2, 7):                                   # 実物の版と違う値（実物が3でも7でも、置換のように何もせずに通らない）
        set_process_version(tmp_path, version)
        rules = yaml.safe_load((tmp_path / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
        assert rules["process"]["current_version"] == version and version in rules["process"]["history"]
        assert {k: v for k, v in rules.items() if k != "process"} == {k: v for k, v in real.items() if k != "process"}
        assert {k: v for k, v in rules["process"].items() if k not in ("current_version", "history")} == \
            {k: v for k, v in real["process"].items() if k not in ("current_version", "history")}
        assert {k: v for k, v in rules["process"]["history"].items() if k not in (2, 7)} == \
            {k: v for k, v in real["process"]["history"].items() if k not in (2, 7)}
    assert (TOOLS_DIR / "ledger_rules.yaml").read_text(encoding="utf-8") == real_text         # 本物の設定は変えない
