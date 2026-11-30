# 言語に依存する検査の変換器（`test_references`・`symbol_index`）まわりの回帰テスト。
#
# 仕組み側は、言語・道具を持たない。変換器（案件側のコマンド）が出す共通の形のJSONだけを読む：
# - symbol_index_result（公開要素：置き場所・名前・種類・引数と戻り値・1行の説明）のSchema
# - ledger.py symbols：設定のコマンドを、ワークスペース直下で実行し、一覧を作る（種類・パスで絞る。変換器が無いコンポーネントは冒頭に書く）
# - ledger.py check-adapters：プロジェクトのはじめに、コンポーネントごとの変換器の有無を確かめる（用意しない場合は理由つきで認める）
# - ledger.py start：手順の版が2のうちは警告、版3以上は着手を止める
# - ledger.py adapter-test：案件の正解データ（入力と期待する出力）で、変換器が規約を満たすかを機械で確かめる
# - SessionStartのHook：未設定で理由も無いコンポーネントを知らせる
# 何も起きないのが正常な検査（確認・拒否）なので、拒否される側を先に確かめる。変換器は、テストの中で作る架空のスクリプトで代用する。
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from conftest import patch_ledger, set_process_version

REAL_ROOT = Path(__file__).resolve().parents[2]
HOOK = REAL_ROOT / ".claude" / "hooks" / "check_environment.py"


def load_ledger():
    from conftest import load_ledger as _load

    return _load(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_adapters")


# ---------- 架空の変換器 ----------
# 使い方: python adapter.py <symbols|refs> <ファイル>...  （ワークスペース直下で実行される）
ADAPTER = textwrap.dedent('''
    import json, os, re, sys
    from pathlib import Path
    MODE = {mode!r}
    kind, files = sys.argv[1], sys.argv[2:]
    Path(os.environ.get("ADAPTER_LOG", "adapter.log")).write_text(json.dumps({{"cwd": os.getcwd(), "argv": sys.argv[1:]}}), encoding="utf-8")
    if MODE == "fail":
        sys.stderr.write("変換器が壊れています"); sys.exit(3)
    if MODE == "badjson":
        print("これはJSONではない"); sys.exit(0)
    symbols, refs = [], []
    for f in files:
        p = Path(f)
        if not p.exists():
            if MODE == "silent":
                continue
            sys.stderr.write("読めないファイル: " + f); sys.exit(2)
        if p.suffix != ".py":
            continue
        text = p.read_text(encoding="utf-8")
        shown = str(p.resolve()) if MODE == "abs" else f
        for m in re.finditer(r"^(async )?def (\\w+)\\((.*?)\\):\\n(?:    \\"\\"\\"(.*?)\\"\\"\\")?", text, re.M):
            symbols.append({{"path": shown, "name": m.group(2), "kind": "function", "signature": (m.group(1) or "") + "(" + m.group(3) + ")", "summary": m.group(4) or ""}})
        for m in re.finditer(r"^([A-Z][A-Z0-9_]*) = ", text, re.M):
            symbols.append({{"path": shown, "name": m.group(1), "kind": "constant"}})
        imports = []
        for m in re.finditer(r"^from (\\S+) import (\\w+)", text, re.M):
            target = "src/backend/" + m.group(1).replace(".", "/") + ".py"
            if Path(target).exists():
                imports.append({{"path": target, "name": m.group(2), "kind": "function"}})
        refs.append({{"file": shown, "imports": imports, "markers": re.findall(r'data-testid="([\\w-]+)"', text)}})
    print(json.dumps({{"symbols": symbols}} if kind == "symbols" else {{"files": refs}}, ensure_ascii=False))
''')

SRC = {
    "src/backend/app/a.py": 'def alpha(x):\n    """アルファの1行目。"""\n    return x\n\nLIMIT = 3\n',
    "src/backend/app/b.py": "from app.a import alpha\n\ndef beta():\n    return alpha(1)\n\nasync def gamma(y):\n    return y\n",
    "src/backend/tests/test_b.py": 'from app.b import beta\n\ndef test_x():\n    assert beta() == 1  # data-testid="x-1"\n',
    "src/web/lib/x.ts": "export function gamma() {}\n",
}


def adapter_command(root: Path, kind: str, mode: str = "ok") -> list[str]:
    script = root / "scripts" / f"adapter_{mode}.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(ADAPTER.format(mode=mode), encoding="utf-8")
    return [sys.executable, str(script), kind]


def write_scope(root: Path, *, backend=("test_references", "symbol_index"), web=(), waiver=None, mode="ok", components=True) -> None:
    def commands(names):
        return {n: adapter_command(root, "symbols" if n == "symbol_index" else "refs", mode) for n in names}
    comps = {"backend": {"cwd": "src/backend", "commands": commands(backend)},
             "web": {"cwd": "src/web", "commands": commands(web)}}
    if waiver is not None:
        comps["web"]["code_checks_waiver"] = waiver
    scope = {"product_code_paths": ["src/backend/app/**", "src/web/lib/**"], "test_code_paths": ["src/backend/tests/**"],
             "test_runner": {"default_component": "backend", "components": comps if components else {}}}
    (root / "project_scope.yaml").write_text(yaml.safe_dump(scope, allow_unicode=True, sort_keys=False), encoding="utf-8")


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    # このテストは、手順の版2の動きを見る（版3は、set_process_version で切り替えて見る）。実物の版が上がっても、変わらないように固定する
    set_process_version(tmp_path, 2)
    run(tmp_path, "init")
    for rel, text in SRC.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    write_scope(tmp_path)
    return tmp_path


def run(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace", env={**os.environ, **(env or {})})


def out(proc: subprocess.CompletedProcess) -> str:
    return proc.stdout + proc.stderr


def log(root: Path) -> dict:
    return json.loads((root / "adapter.log").read_text(encoding="utf-8"))


# ---------- symbol_index の共通の形 ----------

def schema_errors(data) -> list[str]:
    return load_ledger().validate_against_schema(data, "symbol_index_result", "s")


def test_schema_accepts_symbols_with_optional_signature_and_summary():
    assert schema_errors({"symbols": [{"path": "src/a.py", "name": "f", "kind": "function"},
                                      {"path": "src/a.py", "name": "g", "kind": "component", "signature": "()", "summary": "説明"}]}) == []


@pytest.mark.parametrize("bad", [
    {"path": "src/a.py", "name": "f", "kind": "method"},       # 語彙外の種類
    {"path": "src/a.py", "kind": "function"},                  # 名前が無い
    {"name": "f", "kind": "function"},                         # 置き場所が無い
    {"path": "src/a.py", "name": "f", "kind": "function", "extra": 1},
])
def test_schema_rejects_a_bad_symbol(bad):
    assert schema_errors({"symbols": [bad]}) != []


def test_every_kind_in_the_vocabulary_is_accepted():
    for kind in ("function", "class", "type", "constant", "component"):
        assert schema_errors({"symbols": [{"path": "a", "name": "f", "kind": kind}]}) == [], kind


# ---------- ledger.py symbols ----------

def test_symbols_lists_the_public_functions_of_the_configured_component(repo):
    result = run(repo, "symbols", env={"ADAPTER_LOG": str(repo / "adapter.log")})
    assert result.returncode == 0, out(result)
    text = result.stdout
    assert "src/backend/app/a.py" in text and "alpha(x)" in text and "アルファの1行目。" in text
    assert "beta()" in text
    assert "LIMIT" not in text                       # 既定は、関数・コンポーネント・クラスだけ（大きくなりすぎないように）
    assert (repo / "runs" / "reports" / "symbols.md").read_text(encoding="utf-8") == text


def test_symbols_shows_the_async_mark_before_the_name(repo):
    # 規約：非同期の関数は、署名の先頭に「async 」が付く。一覧では、名前の前に出す（計画役が同期・非同期を見分けるため）
    lines = run(repo, "symbols", env={"ADAPTER_LOG": str(repo / "adapter.log")}).stdout.splitlines()
    assert "src/backend/app/b.py: async gamma(y)" in lines
    assert "src/backend/app/b.py: beta()" in lines                          # 同期の関数には付かない
    assert not any("gamma async" in line for line in lines)


def test_symbols_runs_the_command_at_the_workspace_root_with_product_files_only(repo):
    run(repo, "symbols", env={"ADAPTER_LOG": str(repo / "adapter.log")})
    info = log(repo)
    assert Path(info["cwd"]).resolve() == repo.resolve()            # ワークスペース直下（引数のパスが、そこからの相対パスのため）
    assert info["argv"][0] == "symbols"
    assert sorted(info["argv"][1:]) == ["src/backend/app/a.py", "src/backend/app/b.py"]   # 製品コードだけ（テストコードは渡さない）


def test_symbols_kinds_option_adds_constants(repo):
    result = run(repo, "symbols", "--kinds", "function,constant", env={"ADAPTER_LOG": str(repo / "adapter.log")})
    assert "LIMIT" in result.stdout and "alpha(x)" in result.stdout


def test_symbols_path_option_narrows_the_files(repo):
    run(repo, "symbols", "--path", "src/backend/app/a.py", env={"ADAPTER_LOG": str(repo / "adapter.log")})
    assert log(repo)["argv"][1:] == ["src/backend/app/a.py"]


def test_symbols_names_the_components_that_are_not_in_the_list(repo):
    write_scope(repo, web=(), waiver="Webは今回、公開関数の一覧を使わない")
    text = run(repo, "symbols", env={"ADAPTER_LOG": str(repo / "adapter.log")}).stdout
    head = text.split("\n\n")[0]
    assert "web" in head and "用意しない" in head and "Webは今回、公開関数の一覧を使わない" in head
    write_scope(repo, web=())
    head = run(repo, "symbols", env={"ADAPTER_LOG": str(repo / "adapter.log")}).stdout.split("\n\n")[0]
    assert "web" in head and "symbol_index" in head and "未設定" in head


@pytest.mark.parametrize("mode", ["fail", "badjson"])
def test_symbols_fails_loudly_when_the_adapter_fails_or_prints_garbage(repo, mode):
    write_scope(repo, mode=mode)
    result = run(repo, "symbols", env={"ADAPTER_LOG": str(repo / "adapter.log")})
    assert result.returncode == 1 and "backend" in out(result)
    assert not (repo / "runs" / "reports" / "symbols.md").exists()


def test_symbols_needs_a_project_scope(repo):
    (repo / "project_scope.yaml").unlink()
    assert run(repo, "symbols").returncode == 1


# ---------- ledger.py check-adapters ----------

def test_check_adapters_passes_when_every_component_has_both_commands(repo):
    write_scope(repo, web=("test_references", "symbol_index"))
    result = run(repo, "check-adapters")
    assert result.returncode == 0, out(result)
    assert "backend" in result.stdout and "web" in result.stdout and "設定済み" in result.stdout


def test_check_adapters_fails_and_names_what_is_missing(repo):
    write_scope(repo, backend=("test_references",), web=())
    result = run(repo, "check-adapters")
    assert result.returncode == 1
    text = out(result)
    assert "backend" in text and "symbol_index" in text and "未設定" in text
    assert "web" in text and "test_references" in text


def test_check_adapters_shows_the_source_extensions_of_each_component(repo):
    text = run(repo, "check-adapters").stdout
    assert ".py" in text and ".ts" in text


def test_hidden_directories_are_not_counted_as_the_components_source(repo):
    # `.venv`以外の名前の仮想環境（.venv.old等）・キャッシュ（.mypy_cache等）を数えると、内訳が実態と大きくずれる（実測：5000件超）
    for hidden in (".venv.old/Lib/site-packages", ".mypy_cache/3.12", ".venv-x-old/Lib"):
        for i in range(5):
            f = repo / "src/backend" / hidden / f"m{i}.py"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x = 1\n", encoding="utf-8")
    line = next(ln for ln in run(repo, "check-adapters").stdout.splitlines() if ln.startswith("backend"))
    assert ".py 3" in line, line                                    # app/a.py・app/b.py・tests/test_b.py の3件だけ


def test_a_waiver_with_a_reason_is_accepted_and_shown(repo):
    write_scope(repo, waiver="Webは対象外（理由つき）")
    result = run(repo, "check-adapters")
    assert result.returncode == 0, out(result)
    assert "用意しない" in result.stdout and "Webは対象外（理由つき）" in result.stdout


@pytest.mark.parametrize("waiver", ["", "   "])
def test_a_waiver_without_a_reason_does_not_count(repo, waiver):
    write_scope(repo, waiver=waiver)
    assert run(repo, "check-adapters").returncode == 1


def test_check_adapters_says_when_no_component_is_defined(repo):
    write_scope(repo, components=False)
    result = run(repo, "check-adapters")
    assert result.returncode == 1 and "コンポーネント" in out(result)


def test_check_adapters_brief_prints_nothing_when_everything_is_fine(repo):
    write_scope(repo, web=("test_references", "symbol_index"))
    result = run(repo, "check-adapters", "--brief")
    assert result.returncode == 0 and result.stdout.strip() == ""
    write_scope(repo, web=())
    bad = run(repo, "check-adapters", "--brief")
    assert bad.returncode == 1 and "web" in bad.stdout


def test_check_adapters_without_a_project_scope_says_so(repo):
    (repo / "project_scope.yaml").unlink()
    result = run(repo, "check-adapters")
    assert result.returncode == 1 and "project_scope.yaml" in out(result)


# ---------- ledger.py start：版2は警告、版3以上は止める ----------

CATALOG = {
    "design_elements": [{"id": "TBL-001", "title": "表A", "scope": "in_scope"}],
    "features": [{"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1, "order_reason": "最初",
                  "source_requirements": ["REQ-001"], "implements": ["TBL-001"], "uses": []}],
}


def import_catalog(root: Path) -> None:
    (root / "catalog.yaml").write_text(yaml.safe_dump(CATALOG, allow_unicode=True), encoding="utf-8")
    assert run(root, "import-catalog", str(root / "catalog.yaml"), "--by", "STK-001").returncode == 0


def test_start_warns_but_proceeds_in_version_two_when_an_adapter_is_missing(repo):
    write_scope(repo, web=())
    import_catalog(repo)
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 0, out(result)
    assert "変換器" in out(result) and "web" in out(result)


def test_start_is_stopped_from_version_three_when_an_adapter_is_missing(repo):
    write_scope(repo, web=())
    import_catalog(repo)
    set_process_version(repo, 3)
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 1 and "変換器" in out(result) and "check-adapters" in out(result)
    assert not (repo / "ledger" / "features" / "FUNC-101.yaml").exists()


def test_start_proceeds_in_version_three_when_adapters_are_set_or_waived(repo):
    write_scope(repo, waiver="Webは対象外")
    import_catalog(repo)
    set_process_version(repo, 3)
    assert run(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0


def test_start_says_nothing_about_adapters_when_everything_is_set(repo):
    write_scope(repo, web=("test_references", "symbol_index"))
    import_catalog(repo)
    result = run(repo, "start", "FUNC-101", "--by", "STK-001")
    assert result.returncode == 0 and "変換器" not in out(result)


def test_start_without_a_project_scope_does_not_check(repo):
    (repo / "project_scope.yaml").unlink()
    import_catalog(repo)
    assert run(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0


# ---------- ledger.py adapter-test（変換器の適合テスト） ----------

def write_fixture(root: Path, name: str, data: dict) -> Path:
    d = root / "fixtures"
    d.mkdir(exist_ok=True)
    (d / f"{name}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return d


SYMBOL_FIXTURE = {"inputs": ["src/backend/app/a.py"],
                  "expected": {"symbols": [{"path": "src/backend/app/a.py", "name": "alpha", "kind": "function"},
                                           {"path": "src/backend/app/a.py", "name": "LIMIT", "kind": "constant"}]}}
REFS_FIXTURE = {"inputs": ["src/backend/tests/test_b.py"],
                "expected": {"files": [{"file": "src/backend/tests/test_b.py",
                                        "imports": [{"path": "src/backend/app/b.py", "name": "beta"}], "markers": ["x-1"]}]}}


def adapter_test(root: Path, kind: str, fixtures: Path, component: str = "backend") -> subprocess.CompletedProcess:
    return run(root, "adapter-test", "--kind", kind, "--component", component, "--fixtures", str(fixtures),
               env={"ADAPTER_LOG": str(root / "adapter.log")})


def test_adapter_test_passes_when_the_output_matches_the_fixtures(repo):
    fixtures = write_fixture(repo, "a", SYMBOL_FIXTURE)
    result = adapter_test(repo, "symbol_index", fixtures)
    assert result.returncode == 0, out(result)
    assert "合格" in result.stdout


def test_adapter_test_passes_for_references_too(repo):
    result = adapter_test(repo, "test_references", write_fixture(repo, "r", REFS_FIXTURE))
    assert result.returncode == 0, out(result)


def test_adapter_test_fails_and_shows_what_is_missing_or_extra(repo):
    wrong = {"inputs": SYMBOL_FIXTURE["inputs"], "expected": {"symbols": [
        {"path": "src/backend/app/a.py", "name": "alpha", "kind": "function"},
        {"path": "src/backend/app/a.py", "name": "missing_one", "kind": "function"}]}}
    result = adapter_test(repo, "symbol_index", write_fixture(repo, "w", wrong))
    assert result.returncode == 1
    assert "missing_one" in out(result) and "LIMIT" in out(result)        # 漏れと、余分


def test_adapter_test_rejects_an_absolute_path_in_the_output(repo):
    write_scope(repo, mode="abs")
    result = adapter_test(repo, "symbol_index", write_fixture(repo, "a", SYMBOL_FIXTURE))
    assert result.returncode == 1 and "相対パス" in out(result)


def test_adapter_test_rejects_an_adapter_that_hides_an_unreadable_file(repo):
    # 読めないファイルを黙って飛ばすと、「問題なし」と区別できない。非0で終わるのが規約
    write_scope(repo, mode="silent")
    result = adapter_test(repo, "symbol_index", write_fixture(repo, "a", SYMBOL_FIXTURE))
    assert result.returncode == 1 and "読めないファイル" in out(result)


@pytest.mark.parametrize("mode", ["fail", "badjson"])
def test_adapter_test_fails_for_a_broken_adapter(repo, mode):
    write_scope(repo, mode=mode)
    assert adapter_test(repo, "symbol_index", write_fixture(repo, "a", SYMBOL_FIXTURE)).returncode == 1


def test_adapter_test_runs_at_the_workspace_root(repo):
    adapter_test(repo, "symbol_index", write_fixture(repo, "a", SYMBOL_FIXTURE))
    assert Path(log(repo)["cwd"]).resolve() == repo.resolve()


def test_adapter_test_needs_fixtures_and_a_configured_command(repo):
    assert adapter_test(repo, "symbol_index", repo / "no-such-dir").returncode == 1
    empty = repo / "empty"
    empty.mkdir()
    assert adapter_test(repo, "symbol_index", empty).returncode == 1
    write_scope(repo, backend=())
    result = adapter_test(repo, "symbol_index", write_fixture(repo, "a", SYMBOL_FIXTURE))
    assert result.returncode == 1 and "未設定" in out(result)


# ---------- 計画の敵対検証の依頼文に、公開関数の一覧を入れる ----------

def test_the_adversary_prompt_includes_the_symbol_list_when_given():
    mod = load_ledger()
    feature = {"feature_id": "FUNC-100", "title": "t", "plan_version": 1, "functional_units": ["FU-100-01"]}
    base = mod._adversary_prompt(feature, [], [])
    assert "既存の公開関数の一覧" not in base
    with_list = mod._adversary_prompt(feature, [], [], symbols_text="src/backend/app/a.py: alpha(x)  # アルファ")
    assert "既存の公開関数の一覧" in with_list and "alpha(x)" in with_list


def test_the_symbol_text_for_a_prompt_is_empty_without_commands(repo, monkeypatch):
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "REPO_ROOT", repo)
    write_scope(repo, backend=(), web=())
    assert mod._symbols_text_for_prompt() == ""


# ---------- SessionStart Hook ----------

def run_hook(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / ".claude" / "hooks" / "check_environment.py")], capture_output=True,
                          encoding="utf-8", errors="replace", env={**os.environ, "CLAUDE_PROJECT_DIR": str(root)}, timeout=120)


def test_the_hook_reports_a_component_without_adapters_and_stays_quiet_otherwise(repo):
    shutil.copytree(REAL_ROOT / ".claude" / "hooks", repo / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    write_scope(repo, web=())
    proc = run_hook(repo)
    assert proc.returncode == 0
    report = json.loads(proc.stdout)["systemMessage"]
    assert "web" in report and "変換器" in report and "check-adapters" in report
    # 理由つきで用意しないと決めたもの・用意したものは、変換器については知らせない
    # （この準備のコンポーネントは他の commands を持たないため、使う道具の確認（check-env）が別に「未定義」と知らせることはある）
    def message() -> str:
        out = run_hook(repo).stdout.strip()
        return json.loads(out)["systemMessage"] if out else ""

    write_scope(repo, waiver="Webは対象外")
    assert "変換器" not in message()
    write_scope(repo, web=("test_references", "symbol_index"))
    assert "変換器" not in message()


def test_the_hook_does_not_fail_without_tools(tmp_path):
    shutil.copytree(REAL_ROOT / ".claude" / "hooks", tmp_path / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    (tmp_path / "project_scope.yaml").write_text(yaml.safe_dump({"test_runner": {"components": {"a": {"cwd": "."}}}}), encoding="utf-8")
    proc = run_hook(tmp_path)
    assert proc.returncode == 0                              # tools/が無い環境でも、セッションの開始を妨げない


# ---------- 契約の照合（validateの4段め）も、ワークスペース直下で変換器を動かす ----------

def test_the_contract_check_runs_the_adapter_at_the_workspace_root(repo, monkeypatch):
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "REPO_ROOT", repo)
    patch_ledger(monkeypatch, mod, "PROJECT_SCOPE_FILE", repo / "project_scope.yaml")
    test_task = {"id": "TST-100-01", "feature_id": "FUNC-100", "component": "backend", "allowed_scope": ["src/backend/tests/test_b.py"]}
    dev = {"id": "DEV-100-01", "feature_id": "FUNC-100", "depends_on": ["TST-100-01"], "allowed_scope": ["src/backend/app/b.py"],
           "interface_contract": [{"kind": "function", "path": "src/backend/app/b.py", "name": "beta", "signature": "()", "basis": "x"}]}
    patch_ledger(monkeypatch, mod, "_all_entities", lambda kind: [test_task, dev])
    monkeypatch.setenv("ADAPTER_LOG", str(repo / "adapter.log"))
    # テストコードが使う目印（x-1）が契約に無い間は、不合格になる（変換器が実際に動いて、契約と突き合わされている）
    status, detail = mod._contract_check(test_task)
    assert status == "ng" and "x-1" in " ".join(detail)
    dev["interface_contract"].append({"kind": "ui_marker", "marker": "x-1", "path": "src/backend/app/b.py", "target": "t", "basis": "x"})
    status, detail = mod._contract_check(test_task)
    assert status == "ok", detail
    assert Path(log(repo)["cwd"]).resolve() == repo.resolve()
    assert log(repo)["argv"][1:] == ["src/backend/tests/test_b.py"]
