# 接点の契約（Dev Taskの`interface_contract`）の回帰テスト（AV-06）。
#
# - schema：任意の項目。種類（kind）は固定の語彙で、種類ごとの必須項目と出典（basis）を持つ。無い計画は今までどおり通る。
# - import-plan：契約の置き場所（module・function・ui_marker）が、そのDev Taskのallowed_scopeの中にあること。
#   契約はDev Taskだけが持つ。
# - 契約の照合（Test Taskのvalidateの4段め）：テストが取り込む製品コードのうち、対のDev Taskのallowed_scopeにある
#   ファイルへの参照は、契約にある要素だけを認める。画面の目印は、Featureの全Dev Taskの契約の和と突き合わせる。
#   契約が無い・道具の設定が無いときは飛ばし、飛ばしたことを記録する。道具の実行に失敗したときは不合格にする。
# - 単体テスト仕様書に、契約の表を出す（承認の場で人が見る）。
# 何も起きないのが正常な検査（拒否・照合）なので、拒否される側を先に確かめる。
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
from conftest import load_ledger, patch_ledger  # noqa: E402

ledger = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_contract")

LOANS = "src/backend/app/routers/loans.py"
FORM = "src/frontend/components/LoanForm.tsx"
CONTRACT = [
    {"kind": "module", "path": LOANS, "basis": "処理詳細設計 API-100"},
    {"kind": "function", "path": LOANS, "name": "create_loan", "signature": "(body: LoanIn) -> LoanOut",
     "basis": "処理詳細設計 API-100"},
    {"kind": "api_call", "method": "POST", "path": "/api/loans", "fields": ["item_id", "due_date"],
     "basis": "処理詳細設計 API-100"},
    {"kind": "ui_marker", "marker": "loan-submit", "path": FORM, "target": "貸出ボタン", "basis": "plan_decision"},
    {"kind": "message", "text": "貸出しました", "basis": "画面設計 SCR-003"},
]


def dev_task(**overrides) -> dict:
    task = {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"],
        "title": "貸出の登録", "objective": "貸出を登録できる", "status": "draft", "execution_mode": "headless",
        "depends_on": ["TST-100-01"], "allowed_scope": [LOANS, FORM],
        "checklist": [{"id": "DEV-100-01-C01", "description": "確認", "required": True, "verified_by": ["UT-100"]}],
        "completion_checks": [],
    }
    task.update(overrides)
    return task


def errors_for(task: dict) -> list[str]:
    return ledger.validate_against_schema(task, "task", "task DEV-100-01")


# ---------- schema ----------

def test_a_task_without_interface_contract_is_still_valid():
    assert errors_for(dev_task()) == []


def test_all_five_kinds_are_valid():
    assert errors_for(dev_task(interface_contract=CONTRACT)) == []


@pytest.mark.parametrize("bad", [
    {"kind": "module", "path": LOANS},                                               # basisなし
    {"kind": "endpoint", "path": LOANS, "basis": "x"},                               # 語彙外のkind
    {"kind": "function", "path": LOANS, "name": "f", "basis": "x"},                  # signatureなし
    {"kind": "ui_marker", "marker": "m", "path": FORM, "basis": "x"},                # targetなし
    {"kind": "api_call", "method": "POST", "path": "/api/x", "basis": "x"},          # fieldsなし
    {"kind": "message", "basis": "x"},                                               # textなし
    {"kind": "module", "path": LOANS, "basis": "x", "extra": 1},                     # 未知の項目
])
def test_a_bad_contract_element_is_rejected(bad):
    assert errors_for(dev_task(interface_contract=[bad])) != []


@pytest.mark.parametrize("bad, needle", [
    ({"kind": "module", "path": LOANS}, "basis"),
    ({"kind": "endpoint", "path": LOANS, "basis": "x"}, "endpoint"),
    ({"kind": "function", "path": LOANS, "name": "f", "basis": "x"}, "signature"),
    ({"kind": "ui_marker", "marker": "m", "path": FORM, "basis": "x"}, "target"),
    ({"kind": "module", "path": LOANS, "basis": "x", "extra": 1}, "extra"),
    ({"kind": "module", "path": LOANS, "basis": "x", "text": "y"}, "text"),    # 別の種類の項目
])
def test_the_error_names_what_is_wrong_so_the_planner_can_fix_it(bad, needle):
    text = " ".join(errors_for(dev_task(interface_contract=[bad])))
    assert needle in text and "any of the given schemas" not in text


def test_an_empty_interface_contract_is_rejected():
    # 空の配列は「契約を書いたつもり」と「書いていない」を区別できなくする。書かないときは項目ごと省く
    assert errors_for(dev_task(interface_contract=[])) != []


# ---------- test_references の共通の形 ----------

def test_references_result_schema():
    ok = {"files": [{"file": "src/backend/tests/test_loans.py",
                     "imports": [{"path": LOANS, "name": "create_loan", "kind": "function"}],
                     "markers": ["loan-submit"]}]}
    assert ledger.validate_against_schema(ok, "test_references_result", "r") == []
    assert ledger.validate_against_schema({"files": [{"imports": [], "markers": []}]}, "test_references_result", "r") != []
    assert ledger.validate_against_schema({"files": [{"file": "a", "imports": [{"name": "x"}], "markers": []}]},
                                          "test_references_result", "r") != []


# ---------- 照合（純粋な部分） ----------

def violations(refs, scope=(LOANS,), markers=frozenset({"loan-submit"}), contract=CONTRACT):
    return ledger._contract_reference_violations(contract, list(scope), set(markers), refs)


def ref(imports=(), markers=(), file="src/backend/tests/test_loans.py"):
    return [{"file": file, "imports": list(imports), "markers": list(markers)}]


def test_a_reference_to_a_contract_function_passes():
    assert violations(ref([{"path": LOANS, "name": "create_loan", "kind": "function"}])) == []


def test_a_reference_to_a_name_missing_from_the_contract_is_a_violation():
    found = violations(ref([{"path": LOANS, "name": "cancel_loan", "kind": "function"}]))
    assert len(found) == 1 and "cancel_loan" in found[0] and "test_loans.py" in found[0]


def test_importing_a_whole_module_needs_the_module_in_the_contract():
    assert violations(ref([{"path": LOANS, "kind": "module"}])) == []
    no_module = [c for c in CONTRACT if c["kind"] != "module"]
    # 関数の契約だけでも、そのファイルを取り込むこと自体は認める（関数の置き場所は契約にある）
    assert violations(ref([{"path": LOANS, "kind": "module"}]), contract=no_module) == []
    only_marker = [c for c in CONTRACT if c["kind"] == "ui_marker"]
    assert len(violations(ref([{"path": LOANS, "kind": "module"}]), contract=only_marker)) == 1


def test_a_reference_outside_the_dev_tasks_scope_is_not_checked():
    # テストは、共通部品・フィクスチャなど、実装対象でない既存コードも取り込む
    assert violations(ref([{"path": "src/backend/app/db.py", "name": "get_session", "kind": "function"}])) == []


def test_a_marker_in_the_features_contracts_passes_and_an_unknown_one_fails():
    assert violations(ref(markers=["loan-submit"])) == []
    found = violations(ref(markers=["loan-cancel"]))
    assert len(found) == 1 and "loan-cancel" in found[0]


def test_every_violation_is_reported():
    refs = ref([{"path": LOANS, "name": "a", "kind": "function"}, {"path": LOANS, "name": "b", "kind": "function"}],
               markers=["m1"])
    assert len(violations(refs)) == 3


# ---------- 契約の照合（Test Task単位。道具の設定・実行を含む） ----------

class Harness:
    """台帳・設定・作業ツリーを差し替えて、_contract_check(test_task)を動かす。"""

    def __init__(self, monkeypatch, tmp_path, *, contract=CONTRACT, command=None):
        self.tmp = tmp_path
        self.test_task = {"id": "TST-100-01", "feature_id": "FUNC-100", "component": "backend",
                          "allowed_scope": ["src/backend/tests/test_loans.py"]}
        (tmp_path / "src/backend/tests").mkdir(parents=True)
        (tmp_path / "src/backend/tests/test_loans.py").write_text("", encoding="utf-8")
        dev = dev_task(**({"interface_contract": contract} if contract else {}))
        self.tasks = {"TST-100-01": self.test_task, "DEV-100-01": dev}
        commands = {"test_references": command} if command else {}
        runner = {"default_component": "backend",
                  "components": {"backend": {"cwd": "src/backend", "commands": commands}}}
        patch_ledger(monkeypatch, ledger, "REPO_ROOT", tmp_path)
        patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: self.tasks.get(i))
        patch_ledger(monkeypatch, ledger, "_all_entities", lambda kind: list(self.tasks.values()))
        patch_ledger(monkeypatch, ledger, "load_test_runner", lambda: runner)

    def check(self):
        return ledger._contract_check(self.test_task)


def converter(tmp_path: Path, output: dict | None, *, exit_code: int = 0, raw: str | None = None) -> list[str]:
    """案件側の変換器の代役。受け取ったテストファイルを argv.txt に書き、共通の形のJSONを標準出力に出す。"""
    script = tmp_path / "converter.py"
    body = raw if raw is not None else json.dumps(output)
    script.write_text(textwrap.dedent(f"""
        import pathlib, sys
        pathlib.Path({str(tmp_path / 'argv.txt')!r}).write_text("\\n".join(sys.argv[1:]), encoding="utf-8")
        sys.stdout.write({body!r})
        sys.exit({exit_code})
    """), encoding="utf-8")
    return [sys.executable, str(script)]


GOOD = {"files": [{"file": "src/backend/tests/test_loans.py",
                   "imports": [{"path": LOANS, "name": "create_loan", "kind": "function"}], "markers": []}]}
BAD = {"files": [{"file": "src/backend/tests/test_loans.py",
                  "imports": [{"path": LOANS, "name": "cancel_loan", "kind": "function"}], "markers": []}]}


def test_check_passes_and_hands_the_test_files_to_the_converter(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, command=converter(tmp_path, GOOD))
    status, detail = h.check()
    assert status == "ok", detail
    assert (tmp_path / "argv.txt").read_text(encoding="utf-8").split("\n") == ["src/backend/tests/test_loans.py"]


def test_check_fails_on_a_reference_missing_from_the_contract(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, command=converter(tmp_path, BAD))
    status, detail = h.check()
    assert status == "ng" and "cancel_loan" in " ".join(detail)


def test_check_is_skipped_and_recorded_when_no_command_is_configured(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, command=None)
    status, detail = h.check()
    text = " ".join(detail)
    assert status == "skipped" and "test_references" in text and "確認できなかった" in text


def test_check_is_skipped_when_the_paired_dev_task_has_no_contract(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, contract=None, command=converter(tmp_path, BAD))
    status, detail = h.check()
    assert status == "skipped" and "interface_contract" in " ".join(detail)
    assert not (tmp_path / "argv.txt").exists()   # 契約が無ければ道具も動かさない


@pytest.mark.parametrize("kwargs", [{"output": None, "exit_code": 3},
                                    {"output": None, "raw": "これはJSONではない"},
                                    {"output": {"files": [{"imports": [], "markers": []}]}}])
def test_a_failing_or_malformed_converter_is_a_failure_not_a_silent_pass(monkeypatch, tmp_path, kwargs):
    h = Harness(monkeypatch, tmp_path, command=converter(tmp_path, **kwargs))
    status, detail = h.check()
    assert status == "ng" and "test_references" in " ".join(detail)


def test_a_dev_task_pairs_with_a_test_task_through_depends_on_only(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, command=converter(tmp_path, BAD))
    h.tasks["DEV-100-01"]["depends_on"] = []          # 対応が無いなら、契約があっても対のDev Taskではない
    status, _ = h.check()
    assert status == "skipped"


def test_a_marker_of_another_dev_task_in_the_feature_is_accepted(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path, contract=[CONTRACT[0]],
                command=converter(tmp_path, {"files": [{"file": "src/backend/tests/test_loans.py",
                                                        "imports": [], "markers": ["loan-submit"]}]}))
    h.tasks["DEV-100-02"] = dev_task(id="DEV-100-02", depends_on=[], interface_contract=[CONTRACT[3]])
    status, detail = h.check()
    assert status == "ok", detail


# ---------- validate への組み込み（Test Taskだけの4段め。結果はTaskに残す） ----------

def test_a_task_with_a_recorded_contract_check_is_valid():
    task = dev_task(contract_check={"status": "skipped", "detail": ["確認できなかった：設定が無い"],
                                    "checked_at": "2026-10-08T00:00:00+09:00"})
    assert errors_for(task) == []
    assert errors_for(dev_task(contract_check={"status": "maybe", "detail": [], "checked_at": "x"})) != []


def test_the_recorded_check_is_not_part_of_the_plan_fingerprint():
    # 台帳が書く結果は計画の中身ではない。入れると、実行後の取り込み直しで、計画が変わっていないTest Taskが「変わった」と出る
    task = dev_task(interface_contract=CONTRACT)
    before = ledger._entity_fingerprint(task)
    assert ledger._entity_fingerprint({**task, "contract_check": {"status": "ok", "detail": [], "checked_at": "x"}}) == before
    # 契約そのものを変えれば、指紋は変わる（差分の再実行の対象になる）
    assert ledger._entity_fingerprint(dev_task(interface_contract=CONTRACT[:2])) != before


class ValidateHarness:
    """validateの他の3段を合格に固定して、4段め（契約の照合）の組み込みだけを確かめる。"""

    def __init__(self, monkeypatch, tmp_path, task_id, check_result, fragile_result=("ok", [])):
        self.task = {"id": task_id, "feature_id": "FUNC-100", "status": "verification"}   # run の後（validate が受け付ける状態）
        self.saved: list[dict] = []
        self.statuses: list[str] = []
        self.calls: list[str] = []
        report = tmp_path / "report.yaml"
        report.write_text("task_id: " + task_id + "\n", encoding="utf-8")
        self.report = report
        patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: self.task if i == task_id else None)
        patch_ledger(monkeypatch, ledger, "load_report_yaml", lambda path, label: ({"task_id": task_id}, True))
        real = ledger.validate_against_schema
        patch_ledger(monkeypatch, ledger, "validate_against_schema",
                     lambda inst, name, label: [] if name == "report" else real(inst, name, label))
        patch_ledger(monkeypatch, ledger, "_resolve_validate_base", lambda t, b: (None, "テスト"))
        patch_ledger(monkeypatch, ledger, "_check_git_scope", lambda t, b: (True, []))
        patch_ledger(monkeypatch, ledger, "_rerun_completion_checks", lambda t, cwd: (True, [], {}))
        patch_ledger(monkeypatch, ledger, "_check_checklist", lambda *a, **k: (True, [], {}))
        patch_ledger(monkeypatch, ledger, "_register_evidence", lambda *a: None)
        patch_ledger(monkeypatch, ledger, "_update_test_case_execution_results", lambda *a: None)
        patch_ledger(monkeypatch, ledger, "_pending_gates", lambda t: [])
        patch_ledger(monkeypatch, ledger, "_complete_task", lambda t: self.statuses.append("completed"))
        patch_ledger(monkeypatch, ledger, "_set_task_status", lambda t, s: self.statuses.append(s))
        patch_ledger(monkeypatch, ledger, "entity_path", lambda kind, i: Path(f"{kind}-{i}"))
        patch_ledger(monkeypatch, ledger, "save_yaml", lambda path, data: self.saved.append(dict(data)))

        def fake_check(task, base_revision=None):
            self.calls.append(task["id"])
            return check_result
        patch_ledger(monkeypatch, ledger, "_contract_check", fake_check)

        def fake_fragile(task):
            self.calls.append(f"fragile:{task['id']}")
            return fragile_result
        patch_ledger(monkeypatch, ledger, "_fragile_import_check", fake_fragile)

    def validate(self):
        import argparse
        args = argparse.Namespace(task_id=self.task["id"], report_file=str(self.report), accept_error=None,
                                  by=None, base_revision=None, cwd=None)
        return ledger.cmd_validate(args)


def test_validate_fails_a_test_task_whose_contract_check_fails(monkeypatch, tmp_path, capsys):
    h = ValidateHarness(monkeypatch, tmp_path, "TST-100-01", ("ng", ["tests/test_loans.py: cancel_loan が契約に無い"]))
    assert h.validate() == 1
    assert h.statuses == ["failed"]
    assert "[4/5]" in capsys.readouterr().out
    assert h.task["contract_check"]["status"] == "ng" and h.saved


def test_validate_passes_and_records_a_skipped_contract_check(monkeypatch, tmp_path):
    h = ValidateHarness(monkeypatch, tmp_path, "TST-100-01", ("skipped", ["確認できなかった：test_references が無い"]))
    assert h.validate() == 0
    assert h.statuses == ["completed"]
    recorded = h.task["contract_check"]
    assert recorded["status"] == "skipped" and "確認できなかった" in recorded["detail"][0] and recorded["checked_at"]


def test_validate_does_not_run_the_contract_check_for_a_dev_task(monkeypatch, tmp_path, capsys):
    h = ValidateHarness(monkeypatch, tmp_path, "DEV-100-01", ("ng", ["x"]), ("ng", ["x"]))
    assert h.validate() == 0
    assert h.calls == [] and "contract_check" not in h.task
    assert "[3/3]" in capsys.readouterr().out


def test_validate_fails_a_test_task_whose_fragile_import_check_fails(monkeypatch, tmp_path, capsys):
    # 契約の照合が通っても、書き方の脆さの検査（5段め）が NG なら failed
    h = ValidateHarness(monkeypatch, tmp_path, "TST-100-01", ("ok", []), ("ng", ["tests/test_a.py: Boom を名前で取り込み"]))
    assert h.validate() == 1
    out = capsys.readouterr().out
    assert h.statuses == ["failed"] and "[5/5] 書き方の脆さの検査: NG" in out and "Boom を名前で取り込み" in out


def test_validate_passes_a_test_task_whose_fragile_import_check_was_skipped(monkeypatch, tmp_path, capsys):
    h = ValidateHarness(monkeypatch, tmp_path, "TST-100-01", ("ok", []), ("skipped", ["確認できなかった範囲：変換器が reloads を出さない"]))
    assert h.validate() == 0
    out = capsys.readouterr().out
    assert h.statuses == ["completed"] and "[5/5] 書き方の脆さの検査: 飛ばした" in out and "reloads" in out


# ---------- import-plan と 単体テスト仕様書（台帳を一時ディレクトリに作って通しで確かめる） ----------

@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools, set_process_version, write_empty_decision_register

    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
    # このテストは、手順の版2の動き（契約なしの計画を受け付ける）を見る。版3の必須は、別のテストが版を切り替えて見る。実物の版が上がっても、変わらないように固定する
    set_process_version(tmp_path, 2)
    run(tmp_path, "init")
    write_yaml(tmp_path / "ledger" / "features" / "FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "既存Feature", "status": "planning",
        "plan_version": 1, "source_requirements": [], "functional_units": ["FU-100-01"]})
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def write_plan(root: Path, contract=None, *, scope=("dummy.py",), test_task_contract=None) -> Path:
    dev = {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"],
        "title": "テスト用Task", "objective": "テスト用", "status": "draft", "execution_mode": "headless",
        "component": "backend", "depends_on": ["TST-100-01"], "allowed_scope": list(scope),
        "checklist": [{"id": "DEV-100-01-C01", "description": "確認", "required": True, "verified_by": ["UT-100"]}],
        "completion_checks": [],
    }
    if contract:
        dev["interface_contract"] = contract
    tst = {
        "id": "TST-100-01", "feature_id": "FUNC-100", "functional_units": ["FU-100-01"],
        "title": "テスト用Test Task", "objective": "テスト用", "status": "draft", "execution_mode": "headless",
        "test_mode": "test_first", "component": "backend", "depends_on": [], "allowed_scope": ["dummy_test.py"],
        "checklist": [{"id": "TST-100-01-C01", "description": "確認", "required": True, "verified_by": ["UT-100"]}],
        "completion_checks": ["test_collection"],
    }
    if test_task_contract:
        tst["interface_contract"] = test_task_contract
    plan = {
        "feature_id": "FUNC-100",
        "functional_units": [{
            "id": "FU-100-01", "feature_id": "FUNC-100", "name": "貸出", "objective": "テスト用", "inputs": [],
            "preconditions": [], "behaviors": ["b"], "outputs": [], "conditions": [], "errors": [],
            "side_effects": [], "security_notes": [], "depends_on": [], "source_requirements": ["REQ-001"],
            "acceptance_criteria": []}],
        "test_cases": [{
            "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable",
            "risk_level": "medium", "generation_reason": "テスト用", "test_level": "unit",
            "condition": "条件", "expected_result": "期待結果"}],
        "dev_tasks": [dev], "test_tasks": [tst], "open_questions": [],
    }
    path = root / "plan.yaml"
    write_yaml(path, plan)
    return path


def import_plan(root: Path, **kw) -> subprocess.CompletedProcess:
    return run(root, "import-plan", str(write_plan(root, **kw)))


def test_import_plan_accepts_a_plan_without_a_contract(repo):
    assert import_plan(repo).returncode == 0


def test_import_plan_accepts_a_contract_inside_the_allowed_scope(repo):
    contract = [{"kind": "module", "path": "dummy.py", "basis": "処理詳細設計 API-100"},
                {"kind": "function", "path": "dummy.py", "name": "f", "signature": "() -> None", "basis": "plan_decision"},
                {"kind": "api_call", "method": "GET", "path": "/api/x", "fields": [], "basis": "処理詳細設計 API-100"}]
    result = import_plan(repo, contract=contract)
    assert result.returncode == 0, result.stdout + result.stderr
    task = yaml.safe_load((repo / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))
    assert task["interface_contract"] == contract


def test_import_plan_rejects_a_contract_outside_the_allowed_scope(repo):
    contract = [{"kind": "function", "path": "other.py", "name": "f", "signature": "() -> None", "basis": "x"}]
    result = import_plan(repo, contract=contract)
    assert result.returncode == 1
    out = result.stdout + result.stderr
    assert "interface_contract" in out and "other.py" in out and "allowed_scope" in out
    assert not (repo / "ledger" / "tasks" / "DEV-100-01.yaml").exists()


def test_import_plan_rejects_a_contract_on_a_test_task(repo):
    contract = [{"kind": "module", "path": "dummy_test.py", "basis": "x"}]
    result = import_plan(repo, test_task_contract=contract)
    assert result.returncode == 1
    assert "interface_contract" in result.stdout + result.stderr and "TST-100-01" in result.stdout + result.stderr


def test_render_section_is_empty_without_contracts_and_lists_every_element_with_them():
    assert ledger._render_interface_contract_section([dev_task()]) == []
    text = "\n".join(ledger._render_interface_contract_section([dev_task(interface_contract=CONTRACT)]))
    assert "接点の契約" in text and "DEV-100-01" in text
    for needle in ("create_loan", "(body: LoanIn) -> LoanOut", "loan-submit", "貸出ボタン", "POST", "/api/loans",
                   "貸出しました", "plan_decision", "処理詳細設計 API-100"):
        assert needle in text


def render_rows(*elements) -> str:
    return "\n".join(ledger._render_interface_contract_section([dev_task(interface_contract=list(elements))]))


def test_a_plan_decision_with_a_note_is_still_marked_for_the_approver():
    # dev-plannerの実出力：「plan_decision（理由）」「設計の出どころ。関数名はplan_decision」のように補足が付く
    for basis in ("plan_decision", "plan_decision（prop名は設計に無い）", "画面設計 SCR-003。関数名・署名はplan_decision"):
        text = render_rows({"kind": "module", "path": LOANS, "basis": basis})
        assert "**plan_decision**" in text and basis.replace("plan_decision", "") in text.replace("**plan_decision**", "")
    rows = [r for r in render_rows({"kind": "module", "path": LOANS, "basis": "処理詳細設計 API-100"}).splitlines()
            if r.startswith("| DEV-100-01")]
    assert len(rows) == 1 and "plan_decision" not in rows[0]


def test_a_signature_that_already_contains_the_name_is_not_repeated():
    # dev-plannerの実出力：signatureに関数名まで書く。名前なし（引数と戻り値だけ）の書き方も同じ見た目にする
    full = render_rows({"kind": "function", "path": LOANS, "name": "extend", "signature": "extend(a: int) -> int", "basis": "x"})
    bare = render_rows({"kind": "function", "path": LOANS, "name": "extend", "signature": "(a: int) -> int", "basis": "x"})
    assert full.count("extend(a: int)") == 1 and "extendextend" not in full
    assert bare.count("extend(a: int)") == 1


def test_the_unit_spec_shows_the_contract_table(repo):
    assert import_plan(repo, contract=[{"kind": "function", "path": "dummy.py", "name": "create_loan",
                                        "signature": "() -> None", "basis": "plan_decision"}]).returncode == 0
    assert run(repo, "unit-spec", "FUNC-100").returncode == 0
    text = next((repo / "docs" / "06_Testing" / "01_Unit").glob("*FUNC-100*.md")).read_text(encoding="utf-8")
    assert "接点の契約" in text and "create_loan" in text and "plan_decision" in text


def test_the_unit_spec_has_no_contract_section_without_contracts(repo):
    assert import_plan(repo).returncode == 0
    assert run(repo, "unit-spec", "FUNC-100").returncode == 0
    text = next((repo / "docs" / "06_Testing" / "01_Unit").glob("*FUNC-100*.md")).read_text(encoding="utf-8")
    assert "接点の契約" not in text
