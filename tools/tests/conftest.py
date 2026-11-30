"""テストの速い層と遅い層を分ける。

全件は約4〜5分かかる。遅さの大半は、隔離した台帳（tools一式の複製）を用意し、`ledger.py`をサブプロセスで
繰り返し起動するテストによる。それらは共通の名前のfixtureを使うため、fixture名で自動的に`slow`を付ける。
変更のたびには `python -m pytest tests -m "not slow"` を回し、変更の区切りで全件（`python -m pytest tests`）を回す。


隔離した台帳へ `tools/` を複製するときは、`copy_tools` を使う（`from conftest import copy_tools`）。
ファイルを選んで複製すると、`ledger.py` が読み込むファイル（モジュール）を足したときに、複製から漏れる。

`ledger.py` を同じプロセスの中で読み込むときは、`load_ledger` を使う（`from conftest import load_ledger`）。
`ledger.py` が読み込むパッケージ（`ledgerlib`）は、Pythonが1回しか読み込まないため、そのまま読み込むと、
一時フォルダの複製を読み込んでも、最初に読み込まれた（本物の `tools/` の）`ledgerlib` を使い、本物の台帳を読み書きする。
`load_ledger` は、読み込むたびに、その `ledger.py` の隣の `ledgerlib` を専用に読み込む。
`ledger.py` は入口だけで名前を持たないため、`load_ledger` が `ledgerlib` のすべての名前を持たせる（`add_package_names`）。
`import ledger` で読み込んだとき（サブプロセスで式を評価するテスト）は、`add_package_names(ledger)` を呼ぶ。

読み込んだ `ledger` の名前を差し替えるときは、`patch_ledger` を使う。`ledgerlib` に移した名前は、`ledger` だけを
差し替えても、`ledgerlib` の中の関数からは見えない（`test_patch_targets.py` が検出する）。

テストの全件の前後で、本物の `ledger/`（台帳）が変わっていないことを確かめる（`_real_ledger_unchanged`）。
"""
import ast
import functools
import hashlib
import importlib
import importlib.util
import itertools
import os
import pkgutil
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

# 隔離した台帳を作るfixtureの名前（テストファイルごとに同じ名前で定義されている）
ISOLATED_LEDGER_FIXTURES = {"repo", "fake_repo", "ready_repo"}

TOOLS_DIR = Path(__file__).resolve().parents[1]
REAL_LEDGER_DIR = TOOLS_DIR.parent / "ledger"
# 複製しないもの：テスト自身と、その設定・キャッシュ
_NOT_COPIED = shutil.ignore_patterns("tests", "__pycache__", ".pytest_cache", "pytest.ini")
PACKAGE = "ledgerlib"
_counter = itertools.count()

# ヘッドレスの印（LEDGER_HEADLESS）は、子のプロセスへ引き継がれ、ledger.py が書き換えるコマンドを拒む。このテストをヘッドレスの子が
# 流しても、書き換えるコマンドを試験する全テストが拒否されないよう、テスト全体の環境から外す。印が要るテストは、環境を明示して渡す
os.environ.pop("LEDGER_HEADLESS", None)


def with_pattern_choice(args: tuple[str, ...]) -> tuple[str, ...]:
    """修正・指摘の入口の引数に、型の判断（--no-pattern）を足す。型の指定を試さないテスト（入口の別の振る舞いが関心）の呼び出しの補助。
    必須の範囲そのものは test_pattern_entries.py が、この補助を通さずに確かめる。既に型の判断があるときは足さない。"""
    if "--pattern" in args or "--no-pattern" in args or not args:
        return args
    needs_choice = (args[0] in ("record-failure", "resolve-finding") or (args[0] == "triage-adversary" and "reject" not in args)
                    or (args[0] == "import-plan" and "--reason-ref" in args))
    return (*args, "--no-pattern", "テストの関心の外") if needs_choice else args


def node_or_skip() -> str:
    """フォーム（tools/project-definition-form.html）の JS を動かす node のパス。無いとき：仕組みのリポジトリ（コピー単位の外の、
    企画の置き場 vision がある）では失敗にする。案件では skip にする（tools/tests は案件にもコピーされ、node の無い案件がある）。"""
    node = shutil.which("node")
    if node:
        return node
    if (TOOLS_DIR.parent / "vision").is_dir():
        pytest.fail("node が無い。仕組みのリポジトリでは、フォームの JS を node で確かめる（node を入れる）")
    pytest.skip("node が無い（フォームの JS の確かめは、node のある環境で流す）")


def copy_tools(dst: Path) -> Path:
    """`tools/` 一式（テストを除く）を `dst`（隔離した台帳の `tools/`）へ複製する。"""
    shutil.copytree(TOOLS_DIR, dst, ignore=_NOT_COPIED, dirs_exist_ok=True)
    return dst


@functools.lru_cache(maxsize=1)
def _real_ledger() -> ModuleType:
    """本物の `tools/ledger.py`（読むだけの関数を借りる。読み込みは1回）。"""
    return load_ledger(TOOLS_DIR / "ledger.py", "ledger_conftest_real")


def copy_agents(root: Path, *names: str) -> None:
    """エージェント定義（`.claude/agents/<名前>.md`）を、隔離した台帳の `root` へ複製する。定義の `skills:` の Skill も一緒に複製する
    （ヘッドレスの起動は、`skills:` の Skill が読めないと起動しない。`test_headless_skills.py`）。"""
    _agent_skills = _real_ledger()._agent_skills   # 起動の側と同じ読み方で `skills:` を読む
    real = TOOLS_DIR.parent / ".claude"
    (root / ".claude" / "agents").mkdir(parents=True, exist_ok=True)
    for name in names:
        src = real / "agents" / f"{name}.md"
        shutil.copy(src, root / ".claude" / "agents" / src.name)
        for skill in _agent_skills(src):
            shutil.copytree(real / "skills" / skill, root / ".claude" / "skills" / skill, dirs_exist_ok=True)


_SEED_FACT_CHECK = """
import sys
sys.path.insert(0, "tools")
from ledgerlib.domain.fact_check import fact_check_fingerprint, next_fact_check_id
from ledgerlib.store import entity_path, load_entity, save_yaml, validate_against_schema
rf = load_entity("review_finding", sys.argv[1])
record = {"id": next_fact_check_id(), "finding_id": rf["id"], "feature_id": rf["feature_id"], "fingerprint": fact_check_fingerprint(rf),
          "counterexample_holds": sys.argv[2], "evidence": "テストの根拠", "side_facts": [], "alternative_views": "なし",
          "checked_at": "2026-11-08T00:00:00+09:00", "attempts": 1}
assert not validate_against_schema(record, "fact_check", "fact_check")
save_yaml(entity_path("fact_check", record["id"]), record)
print(record["id"])
"""


def seed_fact_check(root: Path, finding_id: str, holds: str = "holds") -> str:
    """隔離した台帳（`root`）に、指摘の今の中身に対する事実確認の記録（FCK-*）を置き、IDを返す。指紋は複製の `tools/` で計算する
    （run-fact-check を起動せずに、仕分けの前提を満たすため）。致命的・重要の指摘は、この記録が無いと triage-adversary が受け付けない。"""
    r = subprocess.run([sys.executable, "-c", _SEED_FACT_CHECK, finding_id, holds], cwd=root, capture_output=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def set_process_version(root: Path, version: int) -> None:
    """隔離した台帳（`root`）の手順の版（`process.current_version`）を切り替える。YAML を読んで書く。
    文字の置換（`replace("current_version: 3", …)`）は、実物の版が変わると何もしないまま通り、別の版で動くため使わない。"""
    import yaml

    path = root / "tools" / "ledger_rules.yaml"
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    rules["process"]["current_version"] = version
    rules["process"].setdefault("history", {})[version] = "テスト用"
    path.write_text(yaml.safe_dump(rules, allow_unicode=True, sort_keys=False), encoding="utf-8")


# 決定がまだ無い意思決定管理表（DEC-*の表の見出しだけ）。承認の前提（plan-gate・human-gate・run-review）と
# 単体テスト仕様書は、管理表が無いと止まるため、決定を扱わないテストの隔離した台帳にも置く
EMPTY_DECISION_REGISTER = (
    "# 未決事項・意思決定管理表\n\n## 意思決定\n\n"
    "| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |\n"
    "|---|---|---|---|---|---|---|---|\n"
)


def decision_register_path(root: Path) -> Path:
    """隔離した台帳（`root`）の、意思決定管理表の置き場所。正本は `tools/decisions.py` の LEDGER（テストに直書きしない）。"""
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        import decisions
    finally:
        sys.path.remove(str(TOOLS_DIR))
    return root / decisions.LEDGER


def write_empty_decision_register(root: Path) -> Path:
    """隔離した台帳（`root`）に、決定がまだ無い意思決定管理表を置く。"""
    path = decision_register_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(EMPTY_DECISION_REGISTER, encoding="utf-8", newline="\n")
    return path


# claude を起動せずに ledger.py を動かすドライバ（子プロセスで動くスクリプト）の部品。ドライバの先頭に連結し、
# `subprocess.run` を差し替える関数（fake_run）を作った後で `install_fake_popen(fake_run)` を呼ぶ。
# ledger.py は claude を subprocess.Popen で起動する（時間切れ・中断のときに子のプロセスまで止めるため）。
# この部品は、claude の起動だけを fake_run へ回し、それ以外（git 等）は本物の Popen に任せる。
# 環境変数 FAKE_CLAUDE_HANG（ファイルのパス）があるときは、claude の代わりに、子のプロセスを起動して固まる本物の
# プロセスを起動する。子のpidをそのファイルに書く（時間の上限で、子まで止まったかを確かめるため）。
FAKE_POPEN = '''
import os as _os, subprocess as _subprocess, sys as _sys, threading as _threading

_HANG = ("import subprocess, sys, time, pathlib\\n"
         "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\\n"
         "pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8')\\n"
         "time.sleep(600)\\n")


class _FakeStdin:
    """ledger.py が依頼文を書き込む標準入力（別のスレッドから書いて閉じる）。閉じられたら、書かれた全体を渡す"""
    def __init__(self):
        self.parts, self.closed = [], _threading.Event()

    def write(self, text):
        self.parts.append(text)

    def close(self):
        self.closed.set()

    def text(self):
        self.closed.wait(60)
        return "".join(self.parts)


def install_fake_popen(fake_run):
    real_popen = _subprocess.Popen

    class _FakePopen:
        def __new__(cls, cmd, *args, **kw):
            if not (cmd and cmd[0] == "claude"):
                return real_popen(cmd, *args, **kw)
            if _os.environ.get("FAKE_CLAUDE_HANG"):
                return real_popen([_sys.executable, "-c", _HANG, _os.environ["FAKE_CLAUDE_HANG"]], *args, **kw)
            obj = object.__new__(cls)
            obj.cmd, obj.kw, obj.pid, obj.returncode, obj.done = cmd, kw, -1, None, False
            # ledger.py は stdin を取り出して別のスレッドで書き、Popen の側からは外す。書かれたものは手元に残す
            obj.stdin = obj.fake_stdin = _FakeStdin() if kw.get("stdin") == _subprocess.PIPE else None
            return obj

        def communicate(self, input=None, timeout=None):
            if self.done:            # 止めた後の読み取り（_kill_tree）では、もう一度 fake_run を呼ばない
                return "", ""
            self.done = True
            if input is None and self.fake_stdin is not None:
                input = self.fake_stdin.text()
            kw = {k: v for k, v in self.kw.items() if k in ("cwd", "env", "encoding", "errors")}
            result = fake_run(self.cmd, input=input, capture_output=True, **kw)
            self.returncode = result.returncode
            return result.stdout, result.stderr

        def poll(self):
            return self.returncode

        def kill(self):
            pass

    _subprocess.Popen = _FakePopen
'''


def _package_modules() -> dict[str, ModuleType]:
    return {k: v for k, v in sys.modules.items() if k == PACKAGE or k.startswith(PACKAGE + ".")}


def _defined_names(file: str) -> set[str]:
    """モジュールが自分で定義する名前（関数・クラス・代入）。import した名前は含めない。"""
    names = set()
    for n in ast.parse(Path(file).read_text(encoding="utf-8")).body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                names |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    return names


def add_package_names(mod: ModuleType, modules: dict[str, ModuleType] | None = None) -> None:
    """読み込んだ `ledger` に、`ledgerlib` の各モジュールが定義する名前を持たせる（テストが `ledger.<名前>` で使う）。

    `ledger.py` は入口だけで、名前を再エクスポートしない。名前は元の1つの `ledger.py` から来ているため、
    同じ名前を2つのモジュールが定義していたら止める（どちらを指すか決まらず、`patch_ledger` も両方を差し替える）。
    `modules` を渡さないときは、`ledgerlib` を全部読み込み、読み込み済みのものを使う（`import ledger` で読み込んだもの）。
    """
    if modules is None:
        package = importlib.import_module(PACKAGE)
        for info in pkgutil.walk_packages(package.__path__, PACKAGE + "."):
            importlib.import_module(info.name)
        modules = _package_modules()
    owner: dict[str, str] = {}
    for module_name, m in sorted(modules.items()):
        if not getattr(m, "__file__", None):
            continue
        for n in _defined_names(m.__file__):
            if n in owner:
                raise ImportError(f"`{n}` を {owner[n]} と {module_name} の両方が定義しています"
                                  "（テストは ledger.<名前> で使うため、名前は1か所で定義する）")
            owner[n] = module_name
            if not hasattr(mod, n):
                setattr(mod, n, getattr(m, n))


def load_ledger(path: Path, name: str | None = None) -> ModuleType:
    """`path`（`…/tools/ledger.py`）を、専用の `ledgerlib` と一緒に読み込む。

    読み込みの間だけ、読み込み済みの `ledgerlib` を外し、`path` のフォルダを `sys.path` の先頭に置く。
    読み込んだ後は元に戻す（読み込んだ `ledger` は、自分の `ledgerlib` を持ち続ける）。
    読み込んだ `ledger` は、`ledgerlib` のすべての名前を持つ（`add_package_names`）。
    """
    path = Path(path).resolve()
    tools_dir = str(path.parent)
    name = name or f"ledger_under_test_{next(_counter)}"
    saved = _package_modules()
    for k in saved:
        del sys.modules[k]
    sys.path.insert(0, tools_dir)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        add_package_names(mod)
        mod._ledgerlib_modules = _package_modules()  # patch_ledger が使う
    finally:
        sys.path.remove(tools_dir)
        for k in _package_modules():
            del sys.modules[k]
        sys.modules.update(saved)
    return mod


def patch_ledger(monkeypatch, mod: ModuleType, name: str, value) -> None:
    """読み込んだ `ledger` の名前 `name` を差し替える。`ledgerlib` の中で同じ名前を持つモジュールも、一緒に差し替える。

    名前はすべて元の1つの `ledger.py` から来ているため、同じ名前が別の意味で使われることはない。
    （同じものを指すかで選ぶと、先に `ledger` だけを差し替えたテストで、`ledgerlib` が漏れる）
    """
    modules = getattr(mod, "_ledgerlib_modules", None)
    if modules is None:  # `import ledger` で読み込んだもの
        modules = _package_modules()
    for m in modules.values():
        if hasattr(m, name):
            monkeypatch.setattr(m, name, value)
    monkeypatch.setattr(mod, name, value)


def _ledger_digest() -> str:
    h = hashlib.sha256()
    if REAL_LEDGER_DIR.is_dir():
        for p in sorted(REAL_LEDGER_DIR.rglob("*")):
            if p.is_file():
                h.update(p.relative_to(REAL_LEDGER_DIR).as_posix().encode("utf-8"))
                h.update(p.read_bytes())
    return h.hexdigest()


@pytest.fixture(scope="session", autouse=True)
def _real_ledger_unchanged():
    """テストが本物の台帳（`ledger/`）を書き換えていないことを、全件の前後で確かめる。"""
    before = _ledger_digest()
    yield
    if _ledger_digest() != before:
        pytest.fail(f"テストの実行中に、本物の台帳（{REAL_LEDGER_DIR}）が変わりました。"
                    "テストが隔離した台帳ではなく本物を読み書きしています（`git status ledger/` で確かめる。"
                    "同じ作業ツリーで、別の作業が同時に台帳を変えた場合にも出る）")


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch):
    """テストのプロセスの中から、本物の claude を起動させない（費用がかかり、本物の作業ツリーで動く）。
    起動の差し替えが、起動の仕方の変更（subprocess.run → Popen）に追いつかず、本物が起動したことがあった。
    差し替えるテストは、起動の入口（_run_tree）を patch_ledger で差し替える。子プロセスのドライバは FAKE_POPEN を使う。"""
    real_popen = subprocess.Popen

    def guarded(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and Path(str(cmd[0])).stem.lower() == "claude":
            raise AssertionError(f"テストが本物の claude を起動しようとしました: {cmd[:4]}")
        return real_popen(cmd, *args, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", guarded)


@pytest.fixture(autouse=True)
def _no_real_telemetry(monkeypatch):
    """テストの間は、本物の Application Insights へ何も送らない（接続文字列を登録した端末でテストを流しても）。

    接続文字列の環境変数を、削除でなく**空文字で設定**する。空でも「設定されている」扱いなので、設定ファイルの値（ホーム直下の
    `.env.telemetry` など）で上書きされない。子のプロセス（`ledger.py` を起動するテスト）にも引き継がれる。
    空の接続文字列は「未設定」と同じで、何も送らない（`test_run_end_telemetry.py` が確かめる）。"""
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if ISOLATED_LEDGER_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.slow)
