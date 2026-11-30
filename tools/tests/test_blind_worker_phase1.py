# Workerからテストを隠す作業の区切り①の回帰テスト：Workerの確認をlint・型だけにする（まだ隠さない）。版の仕組みを作る。
#
# - Featureごとに、着手（start）の時点の手順の版を記録し、その版の手順で最後まで進める。記録の無いFeatureは版2として扱う。
# - 版が`blind_worker.required_from_process_version`以上のFeatureのDev Taskでは：Workerはテストを実行しない。
#   テストで確かめる項目は、新しい状態`implemented`（設計どおりに実装した。根拠つき）で報告し、合否は`validate`がテスト結果で決める。
#   lint・型検査は、Workerの担当範囲（allowed_scope）だけ。対のテストファイルの静的検査は、別に行い、不合格でもTaskを`failed`にせず、
#   `verification`のまま「テスト側の直し待ち」で止める（結果はTaskの`test_side_check`に残す）。
# - 版2のFeature・Test Taskの動きは変えない。
# 何も起きないのが正常な検査は、拒否される側を先に確かめる。
import argparse
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import patch_ledger, set_process_version

REAL_ROOT = Path(__file__).resolve().parents[2]


def load_ledger():
    from conftest import load_ledger as _load

    return _load(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_blind1")


RULES = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))


# ---------- 設定・版 ----------

def test_the_rules_define_from_which_version_the_worker_is_blind():
    assert RULES["blind_worker"]["required_from_process_version"] == 3


def test_a_feature_without_a_recorded_version_counts_as_version_two():
    mod = load_ledger()
    assert mod._feature_process_version({}) == 2
    assert mod._feature_process_version({"process_version": 3}) == 3
    assert mod._feature_process_version({"process_version": "3"}) == 3


def test_closing_keeps_the_version_recorded_at_start_and_does_not_promote_an_unrecorded_feature():
    mod = load_ledger()
    assert mod._version_to_record_at_close({"process_version": 3}, "FUNC-001") == 3
    # 着手の記録が無いFeatureは、閉じるときの現在の版ではなく、版2（記録が無かった頃の手順）として閉じる
    assert mod._version_to_record_at_close({}, "FUNC-001") == 2
    # 結合テスト計画（INT-*）は、着手の記録を持たない別の流れ。閉じるときの現在の版
    assert mod._version_to_record_at_close({}, "INT-001") == mod._current_process_version()


def dev_task(**kw) -> dict:
    task = {"id": "DEV-100-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "running", "execution_mode": "headless",
            "allowed_scope": ["be/app/a.py"], "depends_on": ["TST-100-01"], "completion_checks": ["lint", "type_check", "unit_test"],
            "checklist": [{"id": "DEV-100-01-C01", "description": "d", "required": True, "verified_by": ["UT-100"]},
                          {"id": "DEV-100-01-C02", "description": "d", "required": True, "verified_by": ["review"]}]}
    task.update(kw)
    return task


def patch_feature_version(monkeypatch, mod, version, tasks=None):
    entities = {("feature", "FUNC-100"): {"feature_id": "FUNC-100", **({"process_version": version} if version else {})}}
    for t in tasks or []:
        entities[("task", t["id"])] = t
    patch_ledger(monkeypatch, mod, "load_entity", lambda kind, i: entities.get((kind, i)))


@pytest.mark.parametrize("version, expected", [(None, False), (2, False), (3, True), (4, True)])
def test_the_worker_is_blind_by_the_features_version(monkeypatch, version, expected):
    mod = load_ledger()
    patch_feature_version(monkeypatch, mod, version)
    assert mod._blind_worker(dev_task()) is expected


def test_the_test_task_and_the_tester_are_never_blind(monkeypatch):
    mod = load_ledger()
    patch_feature_version(monkeypatch, mod, 3)
    assert mod._blind_worker(dev_task(id="TST-100-01")) is False


# ---------- start：着手の時点の版を記録する ----------

CATALOG = {"design_elements": [{"id": "TBL-001", "title": "表A", "scope": "in_scope"}],
           "features": [{"feature_id": "FUNC-101", "title": "作る機能", "scope": "in_scope", "order": 1, "order_reason": "最初",
                         "source_requirements": ["REQ-001"], "implements": ["TBL-001"], "uses": []}]}


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    run(tmp_path, "init")
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace")


@pytest.mark.parametrize("version", [2, 3])
def test_start_records_the_process_version_in_force(repo, version):
    set_process_version(repo, version)
    (repo / "catalog.yaml").write_text(yaml.safe_dump(CATALOG, allow_unicode=True), encoding="utf-8")
    assert run(repo, "import-catalog", str(repo / "catalog.yaml"), "--by", "STK-001").returncode == 0
    assert run(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0
    feature = yaml.safe_load((repo / "ledger" / "features" / "FUNC-101.yaml").read_text(encoding="utf-8"))
    assert feature["process_version"] == version


# ---------- 報告の新しい状態 implemented ----------

def report_for(status: str, evidence: bool = True) -> dict:
    item = {"checklist_id": "DEV-100-01-C01", "status": status}
    if evidence:
        item["evidence"] = [{"type": "code_symbol", "path": "be/app/a.py", "symbol": "f"}]
    return {"task_id": "DEV-100-01", "status": "completed", "checklist_results": [
        item, {"checklist_id": "DEV-100-01-C02", "status": "satisfied", "evidence": [{"type": "git_diff", "description": "d"}]}]}


def test_the_report_schema_accepts_implemented():
    mod = load_ledger()
    assert mod.validate_against_schema(report_for("implemented"), "report", "r") == []
    assert mod.validate_against_schema(report_for("unknown"), "report", "r") != []


def check(monkeypatch, *, blind: bool, report: dict, node_statuses: dict):
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "_blind_worker", lambda task: blind)
    return mod._check_checklist(dev_task(), report, node_statuses)


PASSED = {"tests/test_a.py::test_x_UT_100": "PASSED"}
FAILED = {"tests/test_a.py::test_x_UT_100": "FAILED"}


def test_implemented_is_judged_by_the_test_result_when_the_worker_is_blind(monkeypatch):
    ok, detail, confirmed = check(monkeypatch, blind=True, report=report_for("implemented"), node_statuses=PASSED)
    assert ok, detail
    assert confirmed["UT-100"] == "passed"


def test_implemented_with_a_failing_test_is_not_accepted(monkeypatch):
    ok, detail, _ = check(monkeypatch, blind=True, report=report_for("implemented"), node_statuses=FAILED)
    assert not ok and "UT-100" in " ".join(detail)


def test_implemented_without_evidence_is_not_accepted(monkeypatch):
    # 設計どおりに実装した根拠（code_symbol・git_diff）が要る。テストを見ないWorkerの自己申告の唯一の裏づけ
    ok, detail, _ = check(monkeypatch, blind=True, report=report_for("implemented", evidence=False), node_statuses=PASSED)
    assert not ok and "根拠" in " ".join(detail)


def test_implemented_is_not_accepted_before_version_three(monkeypatch):
    ok, detail, _ = check(monkeypatch, blind=False, report=report_for("implemented"), node_statuses=PASSED)
    assert not ok and "satisfied" in " ".join(detail)


def test_satisfied_is_still_accepted_in_both_versions(monkeypatch):
    for blind in (False, True):
        ok, detail, _ = check(monkeypatch, blind=blind, report=report_for("satisfied"), node_statuses=PASSED)
        assert ok, detail


def test_implemented_is_only_for_items_checked_by_tests(monkeypatch):
    rep = report_for("satisfied")
    rep["checklist_results"][1]["status"] = "implemented"     # reviewの項目
    ok, detail, _ = check(monkeypatch, blind=True, report=rep, node_statuses=PASSED)
    assert not ok


def test_not_satisfied_is_never_overturned_by_a_passing_test(monkeypatch):
    ok, _, _ = check(monkeypatch, blind=True, report=report_for("not_satisfied"), node_statuses=PASSED)
    assert not ok


# ---------- lint・型検査の範囲 ----------

def make_tree(tmp_path):
    (tmp_path / "be" / "app").mkdir(parents=True, exist_ok=True)
    (tmp_path / "be" / "app" / "a.py").write_text("")
    (tmp_path / "be" / "tests").mkdir(exist_ok=True)
    (tmp_path / "be" / "tests" / "test_a.py").write_text("")


def scope(monkeypatch, tmp_path, part):
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)
    make_tree(tmp_path)
    paired = {"id": "TST-100-01", "allowed_scope": ["be/tests/test_a.py"]}
    patch_ledger(monkeypatch, mod, "load_entity", lambda kind, i: paired if i == "TST-100-01" else None)
    patch_ledger(monkeypatch, mod, "_all_entities", lambda kind: [paired])
    return mod._task_scope_paths(dev_task(), tmp_path / "be", None, part=part)


def test_the_scope_has_three_parts(monkeypatch, tmp_path):
    assert scope(monkeypatch, tmp_path, "all") == ["app/a.py", "tests/test_a.py"]
    assert scope(monkeypatch, tmp_path, "own") == ["app/a.py"]
    assert scope(monkeypatch, tmp_path, "paired") == ["tests/test_a.py"]


def run_checks(monkeypatch, tmp_path, blind):
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)
    make_tree(tmp_path)
    paired = {"id": "TST-100-01", "allowed_scope": ["be/tests/test_a.py"]}
    patch_ledger(monkeypatch, mod, "load_entity", lambda kind, i: paired if i == "TST-100-01" else None)
    patch_ledger(monkeypatch, mod, "_all_entities", lambda kind: [paired])
    patch_ledger(monkeypatch, mod, "_blind_worker", lambda task: blind)
    comp = {"cwd": "be", "task_scoped_checks": ["lint", "type_check"], "task_scoped_suffixes": [".py"], "commands": {}}
    patch_ledger(monkeypatch, mod, "_resolve_component", lambda task: ("backend", comp, None))
    calls = []
    patch_ledger(monkeypatch, mod, "_run_check", lambda cwd, component, check, extra=None: (calls.append((check, list(extra or []))) or (True, f"{check} OK", {})))
    mod._rerun_completion_checks(dev_task(completion_checks=["lint", "type_check"]), None)
    return calls


def test_the_workers_lint_and_types_cover_only_its_own_files_from_version_three(monkeypatch, tmp_path):
    assert run_checks(monkeypatch, tmp_path, blind=True) == [("lint", ["app/a.py"]), ("type_check", ["app/a.py"])]


def test_version_two_still_checks_the_paired_test_files_with_the_implementation(monkeypatch, tmp_path):
    calls = run_checks(monkeypatch, tmp_path, blind=False)
    assert calls[0] == ("lint", ["app/a.py", "tests/test_a.py"])


# ---------- テスト側の静的検査 ----------

def side_check(monkeypatch, tmp_path, results, checks=("lint", "type_check")):
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)
    make_tree(tmp_path)
    paired = {"id": "TST-100-01", "allowed_scope": ["be/tests/test_a.py"]}
    patch_ledger(monkeypatch, mod, "load_entity", lambda kind, i: paired if i == "TST-100-01" else None)
    patch_ledger(monkeypatch, mod, "_all_entities", lambda kind: [paired])
    comp = {"cwd": "be", "task_scoped_checks": ["lint", "type_check"], "task_scoped_suffixes": [".py"], "commands": {}}
    patch_ledger(monkeypatch, mod, "_resolve_component", lambda task: ("backend", comp, None))
    seen = []
    patch_ledger(monkeypatch, mod, "_run_check", lambda cwd, component, check, extra=None: (seen.append((check, list(extra or []))) or (results[check], f"{check}の結果", {})))
    status, detail = mod._test_side_static_check(dev_task(completion_checks=list(checks)), None)
    return status, detail, seen


def test_the_test_side_check_runs_lint_and_types_on_the_paired_test_files_only(monkeypatch, tmp_path):
    status, _, seen = side_check(monkeypatch, tmp_path, {"lint": True, "type_check": True})
    assert status == "ok" and seen == [("lint", ["tests/test_a.py"]), ("type_check", ["tests/test_a.py"])]


def test_the_test_side_check_fails_when_the_test_files_have_a_lint_or_type_error(monkeypatch, tmp_path):
    status, detail, _ = side_check(monkeypatch, tmp_path, {"lint": True, "type_check": False})
    assert status == "ng" and "type_check" in " ".join(detail)


def test_the_test_side_check_stops_instead_of_failing_when_a_check_cannot_run(monkeypatch, tmp_path):
    # 実行できない検査（コマンドが無い等）は、テスト側の不合格（直し待ち）にしない。合否が分からないので止める
    with pytest.raises(Exception) as caught:
        side_check(monkeypatch, tmp_path, {"lint": None, "type_check": True})
    assert type(caught.value).__name__ == "CheckUnavailable" and "lintの結果" in str(caught.value)


def test_the_test_side_check_is_skipped_when_there_is_nothing_to_check(monkeypatch, tmp_path):
    status, detail, seen = side_check(monkeypatch, tmp_path, {}, checks=("unit_test",))
    assert status == "skipped" and seen == []


# ---------- validate：テスト側が不合格でも、Taskを failed にせず、直し待ちで止める ----------

class ValidateHarness:
    def __init__(self, monkeypatch, tmp_path, *, blind, side):
        self.mod = load_ledger()
        mod = self.mod
        self.task = dev_task(status="verification")      # run の後（validate が受け付ける状態）
        self.statuses, self.saved, self.side_calls = [], [], []
        report = tmp_path / "report.yaml"
        report.write_text("task_id: DEV-100-01\n", encoding="utf-8")
        self.report = report
        patch_ledger(monkeypatch, mod, "load_entity", lambda kind, i: self.task if i == "DEV-100-01" else None)
        patch_ledger(monkeypatch, mod, "load_report_yaml", lambda path, label: ({"task_id": "DEV-100-01"}, True))
        real = mod.validate_against_schema
        patch_ledger(monkeypatch, mod, "validate_against_schema", lambda inst, name, label: [] if name == "report" else real(inst, name, label))
        patch_ledger(monkeypatch, mod, "_resolve_validate_base", lambda t, b: (None, "テスト"))
        patch_ledger(monkeypatch, mod, "_check_git_scope", lambda t, b: (True, []))
        patch_ledger(monkeypatch, mod, "_rerun_completion_checks", lambda t, cwd: (True, [], {}))
        patch_ledger(monkeypatch, mod, "_check_checklist", lambda *a, **k: (True, [], {}))
        patch_ledger(monkeypatch, mod, "_register_evidence", lambda *a: None)
        patch_ledger(monkeypatch, mod, "_update_test_case_execution_results", lambda *a: None)
        patch_ledger(monkeypatch, mod, "_pending_gates", lambda t: [])
        patch_ledger(monkeypatch, mod, "_complete_task", lambda t: self.statuses.append("completed"))
        patch_ledger(monkeypatch, mod, "_set_task_status", lambda t, s: self.statuses.append(s))
        patch_ledger(monkeypatch, mod, "entity_path", lambda kind, i: Path(f"{kind}-{i}"))
        patch_ledger(monkeypatch, mod, "save_yaml", lambda path, data: self.saved.append(dict(data)))
        patch_ledger(monkeypatch, mod, "_blind_worker", lambda t: blind)
        # 会話記録の監査は、区切り②の別のテストで確かめる。ここでは、問題なしにして、区切り①の判定の分割だけを確かめる
        patch_ledger(monkeypatch, mod, "_latest_execution", lambda task_id: {})
        patch_ledger(monkeypatch, mod, "_audit_blind_transcript", lambda execution: ("ok", []))

        def fake_side(task, cwd):
            self.side_calls.append(task["id"])
            return side
        patch_ledger(monkeypatch, mod, "_test_side_static_check", fake_side)

    def validate(self):
        args = argparse.Namespace(task_id="DEV-100-01", report_file=str(self.report), accept_error=None, by=None, base_revision=None, cwd=None)
        return self.mod.cmd_validate(args)


def test_a_failing_test_side_check_leaves_the_task_waiting_not_failed(monkeypatch, tmp_path, capsys):
    h = ValidateHarness(monkeypatch, tmp_path, blind=True, side=("ng", ["tests/test_a.py: lint E501"]))
    assert h.validate() == 0
    assert h.statuses == ["verification"]                      # failed にも completed にもしない
    assert h.task["test_side_check"]["status"] == "ng"
    assert "テスト側の直し待ち" in capsys.readouterr().out


def test_a_passing_test_side_check_completes_the_task(monkeypatch, tmp_path):
    h = ValidateHarness(monkeypatch, tmp_path, blind=True, side=("ok", ["ok"]))
    assert h.validate() == 0 and h.statuses == ["completed"]
    assert h.task["test_side_check"]["status"] == "ok"


def test_a_skipped_test_side_check_does_not_hold_the_task(monkeypatch, tmp_path):
    h = ValidateHarness(monkeypatch, tmp_path, blind=True, side=("skipped", ["確認する対象が無い"]))
    assert h.validate() == 0 and h.statuses == ["completed"]


def test_version_two_never_runs_the_test_side_check(monkeypatch, tmp_path):
    h = ValidateHarness(monkeypatch, tmp_path, blind=False, side=("ng", ["x"]))
    assert h.validate() == 0 and h.statuses == ["completed"]
    assert h.side_calls == [] and "test_side_check" not in h.task


def test_the_implementation_failing_still_fails_the_task_before_any_test_side_check(monkeypatch, tmp_path):
    h = ValidateHarness(monkeypatch, tmp_path, blind=True, side=("ok", []))
    patch_ledger(monkeypatch, h.mod, "_rerun_completion_checks", lambda t, cwd: (False, ["lint NG"], {}))
    assert h.validate() == 1 and h.statuses == ["failed"]
    assert h.side_calls == []


# ---------- record-gate：テスト側の直し待ちの間は、ゲートが揃っても完了にしない ----------

def seed_waiting_task(root: Path, side_status: str) -> None:
    (root / "ledger" / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "ledger" / "tasks" / "DEV-100-01.yaml").write_text(yaml.safe_dump({
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "verification",
        "execution_mode": "headless", "allowed_scope": ["a.py"],
        "checklist": [{"id": "DEV-100-01-C01", "description": "`code-review`で指摘が解消されている", "required": True, "verified_by": ["gate"]}],
        "test_side_check": {"status": side_status, "detail": ["x"], "checked_at": "2026-10-08T00:00:00+09:00"}}, allow_unicode=True), encoding="utf-8")


def gate(root: Path) -> subprocess.CompletedProcess:
    return run(root, "record-gate", "DEV-100-01-C01", "--method", "manual_review", "--source", "メインセッション", "--result", "passed")


def status_of(root: Path) -> str:
    return yaml.safe_load((root / "ledger" / "tasks" / "DEV-100-01.yaml").read_text(encoding="utf-8"))["status"]


def test_the_gate_does_not_complete_a_task_waiting_for_the_test_side(repo):
    seed_waiting_task(repo, "ng")
    result = gate(repo)
    assert result.returncode == 0 and status_of(repo) == "verification"
    assert "テスト側の直し待ち" in result.stdout


def test_the_gate_completes_the_task_when_the_test_side_is_fine(repo):
    seed_waiting_task(repo, "ok")
    assert gate(repo).returncode == 0 and status_of(repo) == "completed"


# ---------- 依頼文：版3のFeatureのWorkerだけに、進め方を伝える ----------

def pack(monkeypatch, blind: bool, agent: str = "dev-worker") -> str:
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "_blind_worker", lambda task: blind)
    patch_ledger(monkeypatch, mod, "_load_decisions", lambda: [])
    return mod._build_context_pack(dev_task(), [], agent, [])


def test_the_context_pack_tells_a_blind_worker_not_to_run_the_tests(monkeypatch):
    text = pack(monkeypatch, True)
    assert "進め方：版3" in text and "テストは実行しない" in text and "implemented" in text


def test_the_context_pack_is_unchanged_for_version_two(monkeypatch):
    assert "進め方：版3" not in pack(monkeypatch, False)


@pytest.mark.parametrize("agent", ["tester", "dev-worker"])
def test_a_past_check_result_is_shown_as_the_previous_result_not_a_fact_of_now(monkeypatch, agent):
    # 出典：FUNC-021 の TST-021-02。再実行の tester が、台帳の古い contract_check: ng（原因は仕組みの穴で、直した後）を今の事実と読み、
    # テストを確かめ直さずに blocked と報告して試行を使った。正当な NG の直しに要るので、中身は消さずに、前回の結果と分かる形にする
    mod = load_ledger()
    patch_ledger(monkeypatch, mod, "_blind_worker", lambda task: False)
    patch_ledger(monkeypatch, mod, "_load_decisions", lambda: [])
    check = {"status": "ng", "detail": ["古い照合の理由"], "checked_at": "2026-11-02T11:19:20+09:00"}
    text = mod._build_context_pack(dev_task(contract_check=check, test_side_check=check), [], agent, [])
    assert "古い照合の理由" in text                                    # 中身は残す
    assert text.count("前回の検査の結果") == 2                        # 2つの項目それぞれに添える
    assert "今回のvalidateが改めて行う" in text


# ---------- 台帳の項目 ----------

def test_the_task_schema_accepts_the_test_side_check_and_the_fingerprint_ignores_it():
    mod = load_ledger()
    task = {"id": "DEV-100-01", "feature_id": "FUNC-100", "title": "t", "objective": "o", "status": "draft", "execution_mode": "headless",
            "checklist": [{"id": "DEV-100-01-C01", "description": "d", "required": True, "verified_by": []}]}
    side = {"status": "ng", "detail": ["x"], "checked_at": "2026-10-08T00:00:00+09:00"}
    assert mod.validate_against_schema({**task, "test_side_check": side}, "task", "t") == []
    assert mod.validate_against_schema({**task, "test_side_check": {**side, "status": "maybe"}}, "task", "t") != []
    assert mod._entity_fingerprint({**task, "test_side_check": side}) == mod._entity_fingerprint(task)


# ---------- 合格した implemented の項目にも、Evidenceを登録する ----------
# 実験（FUNC-016）：版3のFeatureで、UTで確かめる項目（implemented）にEvidenceが登録されず、Human Gateの前提
# （validなEvidenceが無い必須項目が無いこと）を満たせなかった。

def _register(monkeypatch, tmp_path, report):
    mod = load_ledger()
    monkeypatch.setitem(mod.ENTITY_DIRS, "evidence", tmp_path)
    patch_ledger(monkeypatch, mod, "_current_head", lambda: "abc1234")
    mod._register_evidence(dev_task(), report, "base000")
    return {p.stem: yaml.safe_load(p.read_text(encoding="utf-8")) for p in tmp_path.glob("EVD-*.yaml")}


def test_a_passed_implemented_item_gets_valid_evidence(monkeypatch, tmp_path):
    made = _register(monkeypatch, tmp_path, report_for("implemented"))
    by_claim = {e["claim"]: e for e in made.values()}
    assert set(by_claim) == {"DEV-100-01-C01", "DEV-100-01-C02"}      # C02はsatisfied（これまでどおり）
    evd = by_claim["DEV-100-01-C01"]
    assert evd["related_checklist_id"] == "DEV-100-01-C01"
    assert evd["validity"] == "valid" and evd["result"] == "passed" and evd["subject_revision"] == "abc1234"
    assert evd["method"] == "automated_test" and evd["artifact_refs"] == ["be/app/a.py"]   # 根拠（code_symbol）のパス


def test_a_review_item_is_not_recorded_as_an_automated_test(monkeypatch, tmp_path):
    # verified_by: review の項目は、テストではなく、Workerの添えた根拠の有無で確かめただけ。
    # 人の確認（record-gate の manual_review）とも分ける
    made = _register(monkeypatch, tmp_path, report_for("implemented"))
    methods = {e["claim"]: e["method"] for e in made.values()}
    assert methods == {"DEV-100-01-C01": "automated_test", "DEV-100-01-C02": "code_inspection"}


def test_not_applicable_and_not_satisfied_still_get_no_evidence(monkeypatch, tmp_path):
    for status in ("not_applicable", "not_satisfied"):
        sub = tmp_path / status
        sub.mkdir()
        made = _register(monkeypatch, sub, report_for(status))
        assert {e["claim"] for e in made.values()} == {"DEV-100-01-C02"}
