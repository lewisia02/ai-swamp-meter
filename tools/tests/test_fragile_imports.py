# テストコードの書き方の脆さ（tests.md「書き方の脆さ」）の機械検出の回帰テスト。
# 出典：FUNC-019 の UT-1454・UT-1479 が、例外・型（EmployeeApiError）を `from module import 名前` で取り込み、別のテストが
# `importlib.reload(module)` した後に、`raises`・`except`・`isinstance` が一致しなくなった。計画の敵対検証・段5a のレビュアーは気づかず、
# 実装の後（Dev Task の失敗、段7a）まで見つからなかった。
# - 変換器（test_references）が、名前つきの取り込みごとの使われ方（uses）と、ファイルごとの再読み込み（reloads）を出す（任意の項目）。
# - ledger.py は、Test Task の validate で、「再読み込みされるモジュールから名前で取り込み、例外の一致・型の検査に使うテスト」を NG にする。
#   再読み込みは、コンポーネントの全テストから集める（別のファイルが再読み込みすることが原因だったため）。
# - 変換器が reloads を出さないとき（言語が未対応・古い変換器）は、「問題なし」とせず、飛ばしたことを返す。
# 何も起きないのが正常な検査なので、検出する側・拒否する側を先に確かめる。
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, load_ledger, patch_ledger

ERRORS = "src/backend/app/errors.py"
MOD = "src/backend/app/mod.py"
T = "src/backend/tests"


def imp(path=ERRORS, name="Boom", uses=("exception_match",)):
    return {"path": path, "name": name, "kind": "class", **({"uses": list(uses)} if uses else {})}


def file_result(file, imports=(), reloads=None):
    return {"file": file, "imports": list(imports), "markers": [], **({"reloads": list(reloads)} if reloads is not None else {})}


# ---------- 判定（共通の形から、脆い取り込みを選ぶ） ----------

@pytest.fixture()
def mod(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    copy_tools(tools)
    m = load_ledger(tools / "ledger.py", f"ledger_fragile_{abs(hash(str(tmp_path)))}")
    patch_ledger(monkeypatch, m, "REPO_ROOT", tmp_path)
    return m


def test_a_name_import_used_in_exception_match_of_a_reloaded_module_is_found(mod):
    refs = [file_result(f"{T}/test_a.py", [imp()])]
    found = mod._fragile_import_findings(refs, {ERRORS})
    assert len(found) == 1 and f"{T}/test_a.py" in found[0] and "Boom" in found[0] and ERRORS in found[0] and "exception_match" in found[0]


def test_type_check_use_is_found_too(mod):
    refs = [file_result(f"{T}/test_a.py", [imp(uses=("type_check",))])]
    assert len(mod._fragile_import_findings(refs, {ERRORS})) == 1


def test_a_module_that_is_not_reloaded_is_not_found(mod):
    refs = [file_result(f"{T}/test_a.py", [imp()])]
    assert mod._fragile_import_findings(refs, {MOD}) == []


def test_an_import_without_uses_is_not_found_even_if_the_module_is_reloaded(mod):
    # 関数を名前で取り込むだけ（from app.calc import add）は、正当。例外・型の一致に使わないものは、再読み込みの後も壊れない
    refs = [file_result(f"{T}/test_a.py", [imp(name="helper", uses=())])]
    assert mod._fragile_import_findings(refs, {ERRORS}) == []


def test_a_whole_module_import_is_not_found(mod):
    refs = [file_result(f"{T}/test_a.py", [{"path": ERRORS, "kind": "module"}])]
    assert mod._fragile_import_findings(refs, {ERRORS}) == []


def test_each_name_is_reported_once_with_its_uses(mod):
    refs = [file_result(f"{T}/test_a.py", [imp(uses=("exception_match", "type_check")), imp(name="Other")])]
    found = mod._fragile_import_findings(refs, {ERRORS})
    assert len(found) == 2 and "exception_match" in found[0] and "type_check" in found[0]


# ---------- Test Task の検査（変換器の呼び出し・再読み込みの集め方） ----------

def _workspace(root: Path, *, command=True):
    comp = {"cwd": "src/backend", "commands": {"unit_test": ["x"]}}
    if command:
        comp["commands"]["test_references"] = ["adapter", "refs"]
    scope = {"product_code_paths": ["src/backend/app/**"], "test_code_paths": [f"{T}/**"],
             "test_runner": {"default_component": "backend", "components": {"backend": comp}}}
    (root / "project_scope.yaml").write_text(yaml.safe_dump(scope, allow_unicode=True), encoding="utf-8")
    for rel in (f"{T}/test_a.py", f"{T}/common/test_r.py", f"{T}/test_plain.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("# x\n", encoding="utf-8")


TASK = {"id": "TST-X-01", "feature_id": "FUNC-100", "status": "verification", "component": "backend", "allowed_scope": [f"{T}/test_a.py"]}


def _fake(monkeypatch, mod, results, calls=None, error=None):
    def run_adapter(name, component, kind, files, root=None):
        if calls is not None:
            calls.append((kind, list(files)))
        if error:
            return None, error
        return {"files": [results[f] for f in files if f in results]}, None
    patch_ledger(monkeypatch, mod, "_run_adapter", run_adapter)


def test_without_the_command_the_check_is_skipped_with_a_reason(mod, tmp_path):
    _workspace(tmp_path, command=False)
    status, detail = mod._fragile_import_check(TASK)
    assert status == "skipped" and "test_references" in " ".join(detail)


def test_an_adapter_failure_is_ng_not_ok(mod, tmp_path, monkeypatch):
    _workspace(tmp_path)
    _fake(monkeypatch, mod, {}, error="変換器が壊れています")
    status, detail = mod._fragile_import_check(TASK)
    assert status == "ng" and "変換器が壊れています" in " ".join(detail)


def test_a_reload_in_another_test_file_makes_the_tasks_name_import_ng(mod, tmp_path, monkeypatch):
    _workspace(tmp_path)
    results = {f"{T}/test_a.py": file_result(f"{T}/test_a.py", [imp()], reloads=[]),
               f"{T}/common/test_r.py": file_result(f"{T}/common/test_r.py", [], reloads=[ERRORS]),
               f"{T}/test_plain.py": file_result(f"{T}/test_plain.py", [], reloads=[])}
    calls = []
    _fake(monkeypatch, mod, results, calls)
    status, detail = mod._fragile_import_check(TASK)
    assert status == "ng" and any("Boom" in d for d in detail)
    assert f"{T}/common/test_r.py" in calls[0][1] and f"{T}/test_a.py" in calls[0][1]      # 再読み込みは、Task の外のテストからも集める


def test_only_the_tasks_own_files_are_reported(mod, tmp_path, monkeypatch):
    # 他のテストファイルの脆い取り込み（別の Test Task の担当）は、この Task の NG にしない
    _workspace(tmp_path)
    results = {f"{T}/test_a.py": file_result(f"{T}/test_a.py", [], reloads=[]),
               f"{T}/common/test_r.py": file_result(f"{T}/common/test_r.py", [imp()], reloads=[ERRORS])}
    _fake(monkeypatch, mod, results)
    assert mod._fragile_import_check(TASK)[0] == "ok"


def test_no_reload_anywhere_is_ok(mod, tmp_path, monkeypatch):
    _workspace(tmp_path)
    results = {f"{T}/test_a.py": file_result(f"{T}/test_a.py", [imp()], reloads=[])}
    _fake(monkeypatch, mod, results)
    assert mod._fragile_import_check(TASK)[0] == "ok"


def test_an_adapter_that_does_not_report_reloads_is_skipped_not_ok(mod, tmp_path, monkeypatch):
    # reloads を出さない変換器（未対応の言語・古い変換器）では、再読み込みが「無い」のか「分からない」のか区別できない
    _workspace(tmp_path)
    results = {f"{T}/test_a.py": file_result(f"{T}/test_a.py", [imp()])}
    _fake(monkeypatch, mod, results)
    status, detail = mod._fragile_import_check(TASK)
    assert status == "skipped" and "reloads" in " ".join(detail)


# ---------- 適合テスト（adapter-test）：uses・reloads は、正解データが書いたときだけ比べる ----------

FAKE = textwrap.dedent('''
    import json, sys
    from pathlib import Path
    for f in sys.argv[2:]:
        if not Path(f).exists():
            sys.stderr.write("読めないファイル: " + f); sys.exit(2)
    print(Path("canned.json").read_text(encoding="utf-8"))
''')


@pytest.fixture()
def adapter_repo(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    copy_tools(tools)
    (tmp_path / "fake.py").write_text(FAKE, encoding="utf-8")
    (tmp_path / "src" / "backend" / "app").mkdir(parents=True)
    (tmp_path / "src" / "backend" / "app" / "errors.py").write_text("class Boom(Exception):\n    pass\n", encoding="utf-8")
    (tmp_path / T).mkdir(parents=True)
    (tmp_path / T / "test_a.py").write_text("# x\n", encoding="utf-8")
    scope = {"product_code_paths": ["src/backend/app/**"], "test_code_paths": [f"{T}/**"],
             "test_runner": {"default_component": "backend", "components": {"backend": {
                 "cwd": "src/backend", "commands": {"test_references": [sys.executable, "fake.py", "refs"]}}}}}
    (tmp_path / "project_scope.yaml").write_text(yaml.safe_dump(scope, allow_unicode=True), encoding="utf-8")
    return tmp_path


def _adapter_test(root: Path, actual: dict, expected_import: dict, expected_file_extra: dict | None = None):
    (root / "canned.json").write_text(json.dumps({"files": [actual]}), encoding="utf-8")
    fixtures = root / "fixtures"
    fixtures.mkdir(exist_ok=True)
    expected_file = {"file": f"{T}/test_a.py", "imports": [expected_import], "markers": [], **(expected_file_extra or {})}
    (fixtures / "f.yaml").write_text(yaml.safe_dump({"inputs": [f"{T}/test_a.py"], "expected": {"files": [expected_file]}}, allow_unicode=True), encoding="utf-8")
    p = subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "adapter-test", "--kind", "test_references", "--component", "backend",
                        "--fixtures", str(fixtures)], cwd=root, capture_output=True, encoding="utf-8", errors="replace")
    return p.returncode, p.stdout + p.stderr


ACTUAL = {"file": f"{T}/test_a.py", "imports": [imp(uses=("exception_match", "type_check"))], "markers": [], "reloads": [ERRORS]}
BASE_IMPORT = {"path": ERRORS, "name": "Boom"}


def test_a_declared_uses_that_matches_passes(adapter_repo):
    rc, text = _adapter_test(adapter_repo, ACTUAL, {**BASE_IMPORT, "uses": ["exception_match", "type_check"]}, {"reloads": [ERRORS]})
    assert rc == 0, text


def test_a_use_the_fixture_does_not_expect_is_extra(adapter_repo):
    rc, text = _adapter_test(adapter_repo, ACTUAL, {**BASE_IMPORT, "uses": ["exception_match"]})
    assert rc == 1 and "type_check" in text


def test_a_use_the_adapter_misses_is_missing(adapter_repo):
    actual = {**ACTUAL, "imports": [imp(uses=("exception_match",))]}
    rc, text = _adapter_test(adapter_repo, actual, {**BASE_IMPORT, "uses": ["exception_match", "type_check"]})
    assert rc == 1 and "type_check" in text


def test_a_declared_reloads_that_differs_fails(adapter_repo):
    rc, text = _adapter_test(adapter_repo, ACTUAL, BASE_IMPORT, {"reloads": []})
    assert rc == 1 and ERRORS in text


def test_an_empty_declared_reloads_matches_an_empty_output(adapter_repo):
    actual = {**ACTUAL, "reloads": []}
    rc, text = _adapter_test(adapter_repo, actual, BASE_IMPORT, {"reloads": []})
    assert rc == 0, text


def test_undeclared_uses_and_reloads_are_not_compared(adapter_repo):
    # 既存の正解データ（uses・reloads を書いていない）は、そのまま合格する
    rc, text = _adapter_test(adapter_repo, ACTUAL, BASE_IMPORT)
    assert rc == 0, text


def test_the_schema_accepts_uses_and_reloads_and_rejects_an_unknown_use(mod):
    ok = {"files": [{"file": "a.py", "imports": [{"path": "b.py", "name": "N", "kind": "class", "uses": ["exception_match"]}], "markers": [], "reloads": ["b.py"]}]}
    assert mod.validate_against_schema(ok, "test_references_result", "t") == []
    bad = {"files": [{"file": "a.py", "imports": [{"path": "b.py", "name": "N", "kind": "class", "uses": ["whatever"]}], "markers": []}]}
    assert mod.validate_against_schema(bad, "test_references_result", "t")
