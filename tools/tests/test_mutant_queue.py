# 変異の待ち行列（MT-02 手順3）：仕分け queue_mutation、計画の承認の扱い、run-mutants（書き手の実行と取り込み）。
#
# - queue_mutation は、計画の敵対検証の passing_mutant にだけ使える。関係する Dev Task のコンポーネントが、
#   project_scope.yaml で変異の実行に対応している（mutation: true）ことも要る（対応していない構成は、今までの受け入れの道）。
# - 待ち行列に入れた指摘は、計画の承認を止めない（status は open のまま。--accept-major の対象にもならない）。
# - run-mutants は、全Taskの完了後に、待ち行列の指摘ごとに入力のパックを作り、書き手を headless で動かし、報告を Schema で検査し、
#   会話記録を監査してから、変異（mutant）として取り込む。監査が ok でない・報告が合わないときは取り込まない。
# - 書き手に、仕分け（理由）・過去の変異の結果を渡さない。やり直し（壊れていた・当てられなかった）は、上限の回数まで。
# 何も起きないのが正常な検査があるので、拒否される側を先に確かめる。
import argparse
import json
import re
import types
from pathlib import Path

import pytest
import yaml
from conftest import load_ledger, patch_ledger, seed_fact_check

FEATURE = "FUNC-100"
SID = "eeee5555-0000-0000-0000-000000000005"


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "tools").mkdir(parents=True)
    from conftest import copy_tools

    copy_tools(root / "tools")
    import shutil
    real = Path(__file__).resolve().parents[2]
    shutil.copytree(real / ".claude" / "hooks", root / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    write_scope(root, mutation=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    from conftest import write_empty_decision_register

    write_empty_decision_register(root)
    seed(root)
    return root


def write_scope(root: Path, mutation: bool) -> None:
    backend = {"cwd": "src/backend", "commands": {}}
    if mutation:
        backend["mutation"] = True
    write_yaml(root / "project_scope.yaml", {
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"default_component": "backend", "components": {"backend": backend, "frontend": {"cwd": "src/frontend", "commands": {}}}}})


def seed(root: Path) -> None:
    L = root / "ledger"
    write_yaml(L / "features" / f"{FEATURE}.yaml", {
        "feature_id": FEATURE, "title": "テスト機能", "status": "executing", "plan_version": 3,
        "functional_units": ["FU-100-01"], "unit_spec": {"path": "docs/06_Testing/01_Unit/x.md", "plan_version": 3},
        "adversary": {"checked_version": 3}})
    write_yaml(L / "functional_units" / "FU-100-01.yaml", {"id": "FU-100-01", "feature_id": FEATURE, "name": "当日の判定"})
    for tid, comp in (("DEV-100-01", "backend"), ("DEV-100-02", "frontend"), ("TST-100-01", "backend")):
        write_yaml(L / "tasks" / f"{tid}.yaml", {"id": tid, "feature_id": FEATURE, "title": tid, "status": "completed",
                                                "component": comp, "functional_units": ["FU-100-01"]})
    write_yaml(L / "test_cases" / "UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "applicability": "applicable",
        "condition": "システム日時を正午に固定する", "expected_result": "当日の日付が出る"})
    finding("RVF-010", targets=["FU-100-01", "DEV-100-01", "UT-100"], root=root)            # backend：待ち行列に入れられる
    finding("RVF-011", targets=["FU-100-01", "DEV-100-02", "UT-100"], root=root)             # frontend：mutation が無い
    # 種類・地点の検査だけで拒否されることを確かめるため、コンポーネントは対応している Dev Task（backend）を対象にする
    finding("RVF-012", kind="spec_gap", targets=["FU-100-01", "DEV-100-01"], root=root)
    write_yaml(L / "review_findings" / "RVF-013.yaml", {
        "id": "RVF-013", "feature_id": FEATURE, "review_point": "test_code_review", "task_id": "TST-100-01",
        "type": "passing_mutant", "severity": "major", "status": "open", "description": "x", "counterexample": "x",
        "targets": ["DEV-100-01"]})


_ROOT_FOR_FINDING: list[Path] = []


def finding(fid: str, kind: str = "passing_mutant", severity: str = "major", targets=None, root: Path | None = None,
            **extra) -> None:
    root = root or _ROOT_FOR_FINDING[-1]
    data = {"id": fid, "feature_id": FEATURE, "review_point": "plan_adversary", "plan_version": 3, "type": kind,
            "severity": severity, "status": "open", "description": "当日をUTCで求めても通る",
            "counterexample": "当日をUTCの日付で求める実装", "why_passes": "正午に固定している",
            "spec_refs": [{"ref": "docs/04_Design/02_Detail/処理詳細設計.md API-100", "quote": "当日は日本時間で判定する"}],
            "passing_cases": ["UT-100"], "targets": targets or ["FU-100-01"]}
    data.update(extra)
    write_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml", data)


@pytest.fixture(autouse=True)
def _remember_root(request):
    _ROOT_FOR_FINDING.clear()
    if "repo" in request.fixturenames:
        _ROOT_FOR_FINDING.append(request.getfixturevalue("repo"))


def load(root: Path):
    return load_ledger(root / "tools" / "ledger.py", f"ledger_mutq_{abs(hash(str(root)))}")


def triage(mod, fid: str, action: str, reason: str = "事実を確認した。実装の後に実行で確かめる", ref: str | None = None) -> int:
    # 致命的・重要の指摘は、事実確認（FCK-*）の記録が仕分けの前提。ここでは仕分けの種類・地点の検査を確かめるので、記録を先に置く
    seed_fact_check(_ROOT_FOR_FINDING[-1], fid)
    no_pattern = None if action == "reject" else "テストの関心の外"
    return mod.cmd_triage_adversary(argparse.Namespace(finding_id=fid, action=action, reason=reason, ref=ref, no_pattern=no_pattern))


def rvf(root: Path, fid: str) -> dict:
    return read_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml")


def mutants(root: Path) -> list[dict]:
    return [read_yaml(p) for p in sorted((root / "ledger" / "mutants").glob("MUT-*.yaml"))]


# ---------- 仕分け queue_mutation ----------

def test_queue_mutation_is_refused_for_a_finding_that_is_not_a_passing_mutant(repo):
    mod = load(repo)
    assert triage(mod, "RVF-012", "queue_mutation") == 1
    assert "triage" not in rvf(repo, "RVF-012")


def test_queue_mutation_is_refused_for_a_test_code_review_finding(repo):
    mod = load(repo)
    assert triage(mod, "RVF-013", "queue_mutation") == 1
    assert "triage" not in rvf(repo, "RVF-013")


def test_queue_mutation_is_refused_when_the_component_does_not_run_mutants(repo):
    mod = load(repo)
    assert triage(mod, "RVF-011", "queue_mutation") == 1     # frontend：mutation: true が無い
    write_scope(repo, mutation=False)
    assert triage(mod, "RVF-010", "queue_mutation") == 1     # backend も外した
    assert "triage" not in rvf(repo, "RVF-010")


def test_queue_mutation_uses_the_features_dev_tasks_when_the_finding_names_none(repo):
    # 対象に Dev Task が無い指摘は、Feature の Dev Task 全部のコンポーネントで判定する（frontend を含むので拒否）
    finding("RVF-020", targets=["FU-100-01", "UT-100"])
    mod = load(repo)
    assert triage(mod, "RVF-020", "queue_mutation") == 1
    # Feature の Dev Task がすべて対応しているコンポーネントなら、受け付ける
    t = read_yaml(repo / "ledger" / "tasks" / "DEV-100-02.yaml")
    t["component"] = "backend"
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-02.yaml", t)
    assert triage(mod, "RVF-020", "queue_mutation") == 0


def test_queue_mutation_is_recorded_and_the_finding_stays_open(repo):
    mod = load(repo)
    assert triage(mod, "RVF-010", "queue_mutation") == 0
    rf = rvf(repo, "RVF-010")
    assert rf["triage"]["action"] == "queue_mutation" and rf["status"] == "open"


# ---------- 計画の承認 ----------

def test_a_queued_finding_does_not_block_the_plan_approval(repo):
    mod = load(repo)
    for fid in ("RVF-011", "RVF-012", "RVF-020"):
        (repo / "ledger" / "review_findings" / f"{fid}.yaml").unlink(missing_ok=True)
    feature = read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")
    assert any("RVF-010" in p for p in mod._adversary_gate_problems(FEATURE, feature, set()))   # 仕分け前は止める
    triage(mod, "RVF-010", "queue_mutation")
    assert not any("RVF-010" in p for p in mod._adversary_gate_problems(FEATURE, feature, set()))


def test_other_open_majors_still_block_the_plan_approval(repo):
    mod = load(repo)
    triage(mod, "RVF-010", "queue_mutation")
    finding("RVF-021", targets=["FU-100-01", "DEV-100-01"])
    triage(mod, "RVF-021", "fix_test_design")
    feature = read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")
    problems = " ".join(mod._adversary_gate_problems(FEATURE, feature, set()))
    assert "RVF-021" in problems and "RVF-010" not in problems


def test_a_queued_finding_cannot_be_accepted_with_accept_major(repo):
    # 待ち行列の指摘は、受け入れではなく変異の結果で閉じる。--accept-major に指定すると「対象でない」で止まる
    mod = load(repo)
    triage(mod, "RVF-010", "queue_mutation")
    feature = read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")
    args = argparse.Namespace(accept_major="RVF-010", accept_major_ref="TBD-001")
    problems, _, _, blocking = mod._plan_gate_problems(FEATURE, feature, args, None)
    assert "RVF-010" not in blocking
    assert any("--accept-major" in p and "RVF-010" in p for p in problems)


# ---------- run-mutants ----------

def report(**over) -> dict:
    base = {"mutant_id": "RVF-010-M1", "summary": "当日をUTCで求める", "scope_check": "一致",
            "edits": [{"file": "src/backend/app/today.py", "old_string": "    return now_jst()\n", "new_string": "    return now_utc()\n"}],
            "not_applicable_reason": None, "equivalent_reason": None}
    base.update(over)
    return base


def transcript(root: Path, calls: list[tuple[str, dict]], sid: str = SID) -> None:
    project = Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    project.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": n, "input": inp}]}}
             for i, (n, inp) in enumerate(calls)]
    (project / f"{sid}.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")


CLEAN_CALLS = [("Read", {"file_path": f"runs/mutant-pack/{FEATURE}/RVF-010.md"}), ("Read", {"file_path": "src/backend/app/today.py"})]


def fake_writer(monkeypatch, mod, reports: list, calls=CLEAN_CALLS, root: Path | None = None, sid: str = SID):
    """書き手の応答を順に返す。起動のコマンドと、渡された依頼文を記録する。会話記録も書く（監査が読む）。"""
    seen = []

    def run_tree(cmd, **kw):
        seen.append({"cmd": cmd, "input": kw.get("input_text")})
        if root is not None and calls is not None:
            transcript(root, calls, sid)
        text = "編集案です。\n```yaml\n" + json.dumps(reports[len(seen) - 1], ensure_ascii=False) + "\n```\n"
        payload = json.dumps({"is_error": False, "result": text, "session_id": sid, "num_turns": 4, "total_cost_usd": 0.2})
        return types.SimpleNamespace(stdout=payload, stderr="", returncode=0)
    patch_ledger(monkeypatch, mod, "_run_tree", run_tree)
    return seen


def run_mutants(mod) -> int:
    return mod.cmd_run_mutants(argparse.Namespace(feature_id=FEATURE))


def queued(repo):
    mod = load(repo)
    assert triage(mod, "RVF-010", "queue_mutation") == 0
    return mod


def test_run_mutants_is_refused_while_a_task_is_not_completed(repo, monkeypatch):
    mod = queued(repo)
    t = read_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml")
    t["status"] = "running"
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", t)
    seen = fake_writer(monkeypatch, mod, [report()], root=repo)
    assert run_mutants(mod) == 1
    assert seen == [] and mutants(repo) == []


def test_a_report_with_an_audit_violation_is_not_imported(repo, monkeypatch):
    mod = queued(repo)
    fake_writer(monkeypatch, mod, [report()], root=repo,
                calls=CLEAN_CALLS + [("Read", {"file_path": "ledger/review_findings/RVF-010.yaml"})])
    assert run_mutants(mod) == 1
    assert mutants(repo) == []


def test_a_report_without_a_transcript_is_not_imported(repo, monkeypatch):
    mod = queued(repo)
    fake_writer(monkeypatch, mod, [report()], root=repo, calls=None)      # 会話記録を書かない
    assert run_mutants(mod) == 1
    assert mutants(repo) == []


@pytest.mark.parametrize("bad", [
    {"mutant_id": "RVF-999-M1"},                                     # 別の指摘の報告（取り違え）
    {"edits": [], "not_applicable_reason": None},                    # 編集も理由も無い（Schema）
    {"edits": [{"file": "src/backend/app/today.py", "old_string": "", "new_string": "x"}]},
])
def test_a_report_that_does_not_fit_is_not_imported(repo, monkeypatch, bad):
    mod = queued(repo)
    fake_writer(monkeypatch, mod, [report(**bad)], root=repo)
    assert run_mutants(mod) == 1
    assert mutants(repo) == []


def test_a_valid_report_becomes_a_queued_mutant(repo, monkeypatch):
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report()], root=repo)
    assert run_mutants(mod) == 0
    [m] = mutants(repo)
    assert (m["id"], m["finding_id"], m["feature_id"], m["attempt"], m["plan_version"], m["status"]) == \
           ("MUT-001", "RVF-010", FEATURE, 1, 3, "queued")
    assert m["edits"] == report()["edits"] and m["scope_check"] == "一致"
    assert (repo / m["writer_execution"]).is_file()
    assert mod.validate_against_schema(m, "mutant", "mutant") == []
    # 書き手の費用の上限は、mutation の値（headless_execution の既定ではない）
    cmd = seen[0]["cmd"]
    assert cmd[cmd.index("--agent") + 1] == "mutant-writer"
    assert cmd[cmd.index("--max-budget-usd") + 1] == "1.0"


def test_the_pack_has_the_counterexample_but_not_the_triage(repo, monkeypatch):
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report()], root=repo)
    run_mutants(mod)
    pack = (repo / "runs" / "mutant-pack" / FEATURE / "RVF-010.md").read_text(encoding="utf-8")
    for needle in ("RVF-010-M1", "当日をUTCの日付で求める実装", "正午に固定している", "当日は日本時間で判定する",
                   "UT-100", "システム日時を正午に固定する", "当日の日付が出る"):
        assert needle in pack, needle
    assert "実装の後に実行で確かめる" not in pack            # 仕分けの理由
    assert "queue_mutation" not in pack
    assert f"runs/mutant-pack/{FEATURE}/RVF-010.md" in seen[0]["input"]


def test_a_not_applicable_report_becomes_a_not_applicable_mutant(repo, monkeypatch):
    mod = queued(repo)
    fake_writer(monkeypatch, mod, [report(edits=[], not_applicable_reason="設計だけの問題")], root=repo)
    assert run_mutants(mod) == 0
    [m] = mutants(repo)
    assert m["status"] == "not_applicable" and m["not_applicable_reason"] == "設計だけの問題"


def test_a_second_run_does_not_ask_again_while_a_mutant_is_live(repo, monkeypatch):
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report(), report()], root=repo)
    assert run_mutants(mod) == 0
    assert run_mutants(mod) == 0
    assert len(seen) == 1 and len(mutants(repo)) == 1


def test_a_broken_mutant_is_retried_up_to_the_limit(repo, monkeypatch):
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report(), report(mutant_id="RVF-010-M2"), report(mutant_id="RVF-010-M3")], root=repo)
    run_mutants(mod)
    first = read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")
    first["status"] = "broken"
    first["result"] = {"base_revision": "abc1234", "tests": [], "failed": [], "ran_at": "2026-10-17T12:00:00+09:00",
                       "note": "構文エラーで収集できなかった"}
    write_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml", first)
    assert run_mutants(mod) == 0
    second = read_yaml(repo / "ledger" / "mutants" / "MUT-002.yaml")
    assert (second["attempt"], second["status"]) == (2, "queued")
    pack = seen[1]["input"] + (repo / "runs" / "mutant-pack" / FEATURE / "RVF-010.md").read_text(encoding="utf-8")
    assert "RVF-010-M2" in pack and "構文エラーで収集できなかった" in pack     # 前の案が壊れていた理由は渡す
    second["status"] = "apply_failed"
    write_yaml(repo / "ledger" / "mutants" / "MUT-002.yaml", second)
    assert run_mutants(mod) == 0                     # 上限（2回）に達したので、書き手は動かさない
    assert len(seen) == 2 and len(mutants(repo)) == 2


def _first_killed(repo, mod, scope_check: str, finding_status: str = "open") -> None:
    """1回目の変異を、テストが落ちた（killed）結果にする。指摘の状態も決める。"""
    run_mutants(mod)
    first = read_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml")
    first.update(status="killed", scope_check=scope_check,
                 result={"base_revision": "abc1234", "tests": ["component:backend"], "failed": [{"name": "test_x", "message": "assert"}],
                         "ran_at": "2026-10-17T12:00:00+09:00", "note": "テストが落ちた"})
    write_yaml(repo / "ledger" / "mutants" / "MUT-001.yaml", first)
    rf = read_yaml(repo / "ledger" / "review_findings" / "RVF-010.yaml")
    rf["status"] = finding_status
    write_yaml(repo / "ledger" / "review_findings" / "RVF-010.yaml", rf)


def test_a_killed_mutant_wider_than_the_counterexample_is_rebuilt(repo, monkeypatch):
    """反例より広く壊した変異の killed は、指摘を確かめていない（案A）。人が解消していなければ、書き手に作り直させる。"""
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report(), report(mutant_id="RVF-010-M2"), report(mutant_id="RVF-010-M3")], root=repo)
    _first_killed(repo, mod, "反例より広い：両方の分岐で日付を誤る")
    assert run_mutants(mod) == 0
    second = read_yaml(repo / "ledger" / "mutants" / "MUT-002.yaml")
    assert (second["attempt"], second["status"]) == (2, "queued")
    pack = (repo / "runs" / "mutant-pack" / FEATURE / "RVF-010.md").read_text(encoding="utf-8")
    assert "反例より広い：両方の分岐で日付を誤る" in pack and "now_utc()" in pack     # 広かったことと前の案は渡す
    for word in ("killed", "落ちた", "捕まえ", "test_x"):                               # テストが捕まえたかは渡さない
        assert word not in pack, word
    second["status"] = "killed"
    write_yaml(repo / "ledger" / "mutants" / "MUT-002.yaml", second)
    assert run_mutants(mod) == 0                     # 上限（2回）に達したので、書き手は動かさない
    assert len(seen) == 2 and len(mutants(repo)) == 2


def test_a_killed_mutant_is_not_rebuilt_once_a_person_resolved_the_finding(repo, monkeypatch):
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report(), report(mutant_id="RVF-010-M2")], root=repo)
    _first_killed(repo, mod, "反例より広い：両方の分岐で日付を誤る", finding_status="resolved")
    assert run_mutants(mod) == 0
    assert len(seen) == 1 and len(mutants(repo)) == 1


def test_a_faithful_killed_mutant_is_not_rebuilt(repo, monkeypatch):
    mod = queued(repo)
    seen = fake_writer(monkeypatch, mod, [report(), report(mutant_id="RVF-010-M2")], root=repo)
    _first_killed(repo, mod, "一致")
    assert run_mutants(mod) == 0
    assert len(seen) == 1 and len(mutants(repo)) == 1


def test_nothing_to_do_when_no_finding_is_queued(repo, monkeypatch):
    mod = load(repo)
    seen = fake_writer(monkeypatch, mod, [], root=repo)
    assert run_mutants(mod) == 0
    assert seen == []
