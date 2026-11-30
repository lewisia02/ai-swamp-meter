# ledger.py run-plan（計画役のヘッドレス実行）の回帰テスト。claude は起動しない（起動の入口 _run_tree を差し替える）。
#
# - 費用がかかる前に止める条件（未着手・計画済み・対象外の Feature、資料や一覧を用意できない）では、計画役を起動しない。
# - 問い（open_questions）・監査の不合格は、差し戻さず止める。起動の失敗も差し戻さない。
# - 取り込めない計画は、理由と前回の計画を添えて1回だけ差し戻す。
# - runs/plans/<FUNC>-dev.yaml は、取り込めた計画だけが残る。
import argparse
import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml
from conftest import copy_tools, decision_register_path, load_ledger, patch_ledger, write_empty_decision_register

FEATURE = "FUNC-100"
SELECTED_AT = "2026-10-10T09:00:00+09:00"
READS = [("Read", {"file_path": "docs/03_Requirements/要件定義書.md"})]


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def seed_feature(root: Path, status: str = "ready", functional_units: tuple[str, ...] = (), plan_version: int = 0) -> None:
    write_yaml(root / "ledger" / "features" / f"{FEATURE}.yaml", {
        "feature_id": FEATURE, "title": "テスト機能", "status": status, "plan_version": plan_version, "process_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": list(functional_units), "scope": "in_scope",
        "selection": {"selected_by": "STK-004", "selected_at": SELECTED_AT, "catalog_version": 1},
    })


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "tools").mkdir(parents=True)
    copy_tools(root / "tools")
    real = Path(__file__).resolve().parents[2]
    shutil.copytree(real / ".claude" / "hooks", root / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    shutil.copytree(real / ".claude" / "reference", root / ".claude" / "reference")      # 修正の型の一覧（--pattern の検査）
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    write_yaml(root / "project_scope.yaml", {
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", "commands": {}}}}})
    (root / "docs" / "03_Requirements").mkdir(parents=True)
    (root / "docs" / "03_Requirements" / "要件定義書.md").write_text("# 要件\n", encoding="utf-8")
    (root / "src" / "backend" / "app").mkdir(parents=True)
    (root / "src" / "backend" / "app" / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (root / "src" / "backend" / "tests").mkdir(parents=True)
    (root / "src" / "backend" / "tests" / "test_a.py").write_text("def test_f():\n    pass\n", encoding="utf-8")
    write_empty_decision_register(root)
    write_yaml(root / "ledger" / "catalog.yaml", {"catalog_version": 1, "design_elements": [], "features": [{
        "feature_id": FEATURE, "title": "テスト機能", "scope": "in_scope", "order": 1, "implements": ["API-100"], "extends": ["SCR-100"],
        "uses": ["MOD-100"], "source_requirements": ["REQ-001"], "acceptance_criteria": ["AC-001"]}]})
    seed_feature(root)
    return root


@pytest.fixture()
def mod(repo):
    return load_ledger(repo / "tools" / "ledger.py", f"ledger_run_plan_{repo.parent.name}")


def plan(**overrides) -> dict:
    base = {
        "feature_id": FEATURE, "feature_title": "テスト機能", "source_requirements": ["REQ-001"], "design_elements": ["API-100"],
        "functional_units": [{"id": "FU-100-01", "feature_id": FEATURE, "name": "機能", "objective": "目的", "source_requirements": ["REQ-001"]}],
        "dev_tasks": [{
            "id": "DEV-100-01", "feature_id": FEATURE, "functional_units": ["FU-100-01"], "title": "実装", "objective": "目的", "status": "draft",
            "execution_mode": "headless", "depends_on": [], "allowed_scope": ["src/backend/app/a.py"],
            "interface_contract": [{"kind": "function", "path": "src/backend/app/a.py", "name": "f", "signature": "() -> int", "basis": "処理詳細設計"}],
            "checklist": [{"id": "DEV-100-01-C01", "description": "確認", "required": True, "verified_by": []}],
            "completion_checks": ["lint"]}],
        "assumptions": [], "open_questions": [],
    }
    base.update(overrides)
    return base


def transcript(root: Path, sid: str, calls: list[tuple[str, dict]]) -> None:
    project = Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    project.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": n, "input": inp}]}}
             for i, (n, inp) in enumerate(calls)]
    (project / f"{sid}.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")


def as_response(data) -> str:
    return data if isinstance(data, str) else "計画です。\n```yaml\n" + yaml.safe_dump(data, allow_unicode=True, sort_keys=False) + "```\n"


CODE_READS = [("Read", {"file_path": "src/backend/app/a.py"})]
CODE_EVIDENCE = {"file": "src/backend/app/a.py", "line": 1, "quote": "def f():"}


def fact_report(*facts, feature_id: str = FEATURE) -> dict:
    return {"feature_id": feature_id, "facts": list(facts) or [
        {"target": "SCR-100", "kind": "definition", "path": "src/backend/app/a.py", "name": "f", "signature": "() -> int", "design_element": "SCR-100", "evidence": CODE_EVIDENCE}]}


class Planner:
    """計画役と調査役の代わり。起動のたびに、役ごとの次の応答を返し、依頼文とコマンドを記録する（調査役は facts を使い切ると既定の報告を返す）。
    prompts・commands は計画役の分だけ。is_error・calls は計画役にだけ効く。"""

    def __init__(self, monkeypatch, mod, root: Path, responses: list, calls: list | None = READS, is_error: bool = False, facts: list | None = None,
                 fact_calls: list = CODE_READS, fact_is_error: bool = False):
        self.prompts: list[str] = []
        self.commands: list[list[str]] = []
        self.fact_prompts: list[str] = []
        self.fact_commands: list[list[str]] = []
        pending_facts = list(facts or [])

        def run_tree(cmd, **kw):
            if "fact-checker" in cmd:
                self.fact_prompts.append(kw.get("input_text"))
                self.fact_commands.append(list(cmd))
                sid = f"bbbb{len(self.fact_prompts):04d}-0000-0000-0000-000000000000"
                if fact_calls is not None:
                    transcript(root, sid, fact_calls)
                reply = pending_facts.pop(0) if pending_facts else fact_report()
                payload = json.dumps({"is_error": fact_is_error, "result": as_response(reply), "session_id": sid, "num_turns": 3, "total_cost_usd": 0.4})
                return types.SimpleNamespace(stdout=payload, stderr="", returncode=0)
            self.prompts.append(kw.get("input_text"))
            self.commands.append(list(cmd))
            sid = f"aaaa{len(self.prompts):04d}-0000-0000-0000-000000000000"
            if calls is not None:
                transcript(root, sid, calls)
            payload = json.dumps({"is_error": is_error, "result": as_response(responses[len(self.prompts) - 1]), "session_id": sid,
                                  "num_turns": 4, "total_cost_usd": 1.5})
            return types.SimpleNamespace(stdout=payload, stderr="", returncode=0)

        patch_ledger(monkeypatch, mod, "_run_tree", run_tree)


def run_plan(mod, replace: bool = False, feature_id: str = FEATURE, role: str = "dev", reason_ref: str | None = None,
             acknowledge_gap: str = "", pattern: list[str] | None = None, no_pattern: str | None = None) -> int:
    return mod.cmd_run_plan(argparse.Namespace(feature_id=feature_id, role=role, replace=replace, reason_ref=reason_ref, acknowledge_gap=acknowledge_gap,
                                               pattern=pattern, no_pattern=no_pattern))


def status(root: Path) -> str:
    return read_yaml(root / "ledger" / "features" / f"{FEATURE}.yaml")["status"]


def plan_file(root: Path) -> Path:
    return root / "runs" / "plans" / f"{FEATURE}-dev.yaml"


def invalid_file(root: Path) -> Path:
    return root / "runs" / "plans" / f"{FEATURE}-dev.invalid.yaml"


def imported(root: Path) -> bool:
    return (root / "ledger" / "functional_units" / "FU-100-01.yaml").exists()


def add_decision(root: Path, dec_id: str, date: str, related: str, body: str = "決定の本文") -> None:
    path = decision_register_path(root)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(f"| {dec_id} | {body} | 理由 | {date} | STK-004 | 最終判断 | 承認済 | {related} |\n")


# --- 起動の前に止める（費用がかかる前）。必ず反応する入力で、起動しないことを確かめる ----------

def assert_refused(mod, root, monkeypatch, capsys, expected: str, **kwargs) -> None:
    planner = Planner(monkeypatch, mod, root, [plan()])
    assert run_plan(mod, **kwargs) == 1
    assert planner.prompts == [] and planner.fact_prompts == []
    assert expected in capsys.readouterr().err
    assert not imported(root)


def test_a_feature_not_started_is_refused(repo, mod, monkeypatch, capsys):
    (repo / "ledger" / "features" / f"{FEATURE}.yaml").unlink()
    assert_refused(mod, repo, monkeypatch, capsys, "start FUNC-100")


def test_a_draft_feature_is_refused(repo, mod, monkeypatch, capsys):
    seed_feature(repo, status="draft")
    assert_refused(mod, repo, monkeypatch, capsys, "start FUNC-100")


def test_a_feature_past_planning_is_refused_even_with_replace(repo, mod, monkeypatch, capsys):
    seed_feature(repo, status="executing", functional_units=("FU-100-01",), plan_version=1)
    assert_refused(mod, repo, monkeypatch, capsys, "status=executing", replace=True)


def test_a_feature_with_a_plan_is_refused_without_replace(repo, mod, monkeypatch, capsys):
    seed_feature(repo, status="planning", functional_units=("FU-100-02",), plan_version=1)
    assert_refused(mod, repo, monkeypatch, capsys, "--replace")


def test_an_integration_plan_is_refused(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod, feature_id="INT-001") == 1
    assert planner.prompts == []
    assert "結合テスト計画" in capsys.readouterr().err


def test_a_feature_missing_from_the_catalog_is_refused(repo, mod, monkeypatch, capsys):
    write_yaml(repo / "ledger" / "catalog.yaml", {"catalog_version": 1, "design_elements": [], "features": []})
    assert_refused(mod, repo, monkeypatch, capsys, "機能一覧にありません")


def test_no_documents_is_refused(repo, mod, monkeypatch, capsys):
    shutil.rmtree(repo / "docs" / "03_Requirements")
    assert_refused(mod, repo, monkeypatch, capsys, "読む文書がありません")


def test_a_missing_decision_register_is_refused(repo, mod, monkeypatch, capsys):
    decision_register_path(repo).unlink()
    assert_refused(mod, repo, monkeypatch, capsys, "意思決定管理表がありません")


def test_a_failed_symbol_index_is_refused(repo, mod, monkeypatch, capsys):
    # 一覧は既存の部品を知る経路の1つ。作れないときに「一覧なし」で動かさない（敵対検証は、警告して続ける）
    patch_ledger(monkeypatch, mod, "_adapter_status", lambda component: {"symbol_index": "set"})
    patch_ledger(monkeypatch, mod, "_build_symbols", lambda scope, kinds, only: (None, "変換器が失敗しました"))
    assert_refused(mod, repo, monkeypatch, capsys, "変換器が失敗しました")


# --- 取り込み ----------

def test_a_valid_plan_is_imported_and_only_ids_and_counts_are_printed(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert status(repo) == "planning"
    assert imported(repo)
    assert read_yaml(plan_file(repo))["feature_id"] == FEATURE
    out = capsys.readouterr().out
    assert "Functional Unit 1件：FU-100-01" in out
    assert "Dev Task 1件：DEV-100-01" in out
    assert "を登録しました" not in out      # 1件ごとの行は出さない
    assert len(planner.prompts) == 1


def test_the_import_notices_reach_the_output(repo, mod, monkeypatch, capsys):
    # 1件ごとの登録の行は抑えるが、前提（人が確認すること）は残す
    Planner(monkeypatch, mod, repo, [plan(assumptions=["前提の一つ"])])
    assert run_plan(mod) == 0
    assert "前提の一つ" in capsys.readouterr().out


def test_the_prompt_and_exec_record_are_kept(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert (repo / "runs" / "plan-pack" / FEATURE / "dev.md").read_text(encoding="utf-8") == planner.prompts[0]
    record = read_yaml(repo / "runs" / "reports" / f"plan-{FEATURE}-dev-exec.yaml")
    assert (record["agent_type"], record["role"], record["attempt"]) == ("dev-planner", "dev", 1)
    assert record["total_cost_usd"] == 1.5


def test_the_planner_budget_is_passed(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    command = planner.commands[0]
    rules = read_yaml(repo / "tools" / "ledger_rules.yaml")["headless_execution"]
    assert rules["planner_max_budget_usd"] != rules["max_budget_usd"]     # 既定の上限が渡っていないことを見分けられる
    assert command[command.index("--max-budget-usd") + 1] == str(rules["planner_max_budget_usd"])


def test_the_decided_budget_value():
    rules = yaml.safe_load((Path(__file__).resolve().parents[1] / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert rules["headless_execution"]["planner_max_budget_usd"] == 6.0


def test_the_prompt_lists_elements_documents_and_symbols(repo, mod, monkeypatch):
    patch_ledger(monkeypatch, mod, "_symbols_for_prompt", lambda: ("src/backend/app/a.py: known_function()", None))
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    prompt = planner.prompts[0]
    assert "実装する設計要素：API-100" in prompt
    assert "手を加える既存の設計要素（extends）：SCR-100" in prompt
    assert "利用する設計要素：MOD-100" in prompt
    assert "`docs/03_Requirements/要件定義書.md`" in prompt
    register = decision_register_path(repo).relative_to(repo).as_posix()
    assert f"`{register}`" in prompt                               # Windows でも / 区切り（実データで \ になっていた）
    assert "known_function()" in prompt
    assert "AC-001" in prompt
    assert "リポジトリ全体を指定すると Hook が拒否します" in prompt     # 順0 で . への Glob・Grep が拒否された
    assert "Write ツールが無いため" in prompt


def test_the_prompt_takes_the_row_of_the_named_feature_from_the_catalog(repo, mod, monkeypatch):
    path = repo / "ledger" / "catalog.yaml"
    catalog = read_yaml(path)
    catalog["features"].insert(0, {**catalog["features"][0], "feature_id": "FUNC-998", "implements": ["API-998"]})
    write_yaml(path, catalog)
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    assert "実装する設計要素：API-100" in planner.prompts[0]
    assert "API-998" not in planner.prompts[0]


@pytest.mark.parametrize("related", ["API-100", "SCR-100", FEATURE])
def test_the_prompt_has_decisions_since_selection_on_owned_elements(repo, mod, monkeypatch, related):
    # 最初の計画の前は、台帳に設計要素が無い。機能一覧の担当の要素（implements・extends）と Feature ID で探す
    add_decision(repo, "DEC-500", "2026-10-11", related, body="あとで決めたこと")
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    assert "- DEC-500：あとで決めたこと" in planner.prompts[0]


def test_a_decision_on_the_selection_day_counts_as_since_selection(repo, mod, monkeypatch):
    add_decision(repo, "DEC-504", SELECTED_AT[:10], "API-100", body="着手の日の決定")
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    assert "- DEC-504：着手の日の決定" in planner.prompts[0]


def test_the_prompt_omits_decisions_before_selection_or_unrelated(repo, mod, monkeypatch):
    add_decision(repo, "DEC-501", "2026-10-09", "API-100")      # 着手より前
    add_decision(repo, "DEC-502", "2026-10-11", "API-999")      # 関係しない
    add_decision(repo, "DEC-503", "2026-10-11", "MOD-100")      # 利用するだけの要素（担当でない）
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    assert "DEC-501" not in planner.prompts[0]
    assert "DEC-502" not in planner.prompts[0]
    assert "DEC-503" not in planner.prompts[0]
    assert "（ありません）" in planner.prompts[0]


def test_replace_makes_a_new_version(repo, mod, monkeypatch):
    # 「--replace を付けてください」の案内どおりに打つと、計画が作り直される
    Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert run_plan(mod) == 1       # 計画があるので止まる
    changed = plan()
    changed["functional_units"][0]["objective"] = "直した目的"
    Planner(monkeypatch, mod, repo, [changed])
    assert run_plan(mod, replace=True) == 0
    feature = read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")
    assert feature["plan_version"] == 2
    assert read_yaml(repo / "ledger" / "functional_units" / "FU-100-01.yaml")["objective"] == "直した目的"


# --- 止める（差し戻さない） ----------

def test_open_questions_stop_without_import_or_retry(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [plan(open_questions=["定義しているファイルはどこか"]), plan()])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 1
    assert status(repo) == "ready"
    assert not imported(repo)
    assert "定義しているファイルはどこか" in capsys.readouterr().err
    assert not plan_file(repo).exists()
    assert invalid_file(repo).exists()


def test_after_open_questions_the_guided_rerun_imports_without_replace(repo, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, repo, [plan(open_questions=["問い"])])
    assert run_plan(mod) == 1
    assert "run-plan FUNC-100 --role dev" in capsys.readouterr().err
    Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert imported(repo)
    assert not invalid_file(repo).exists()


def test_a_forbidden_tool_in_the_transcript_stops_the_import(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [plan(), plan()], calls=[("Bash", {"command": "ls"})])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 1
    assert not imported(repo)
    assert "許されていない道具" in capsys.readouterr().err
    assert invalid_file(repo).exists()


def test_reading_product_code_stops_the_import(repo, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, repo, [plan()], calls=[("Read", {"file_path": str(repo / "src" / "backend" / "app" / "a.py")})])
    assert run_plan(mod) == 1
    assert not imported(repo)
    assert "禁止のパス" in capsys.readouterr().err


def test_a_missing_transcript_stops_the_import(repo, mod, monkeypatch, capsys):
    # 確かめられないことを「問題なし」にしない
    Planner(monkeypatch, mod, repo, [plan()], calls=None)
    assert run_plan(mod) == 1
    assert not imported(repo)
    assert "確かめられない" in capsys.readouterr().err


def test_an_execution_error_is_not_retried(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan(), plan()], is_error=True)
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 1
    assert not imported(repo)
    assert not plan_file(repo).exists()


# --- 差し戻し（1回だけ） ----------

def bad_plan() -> dict:
    data = plan()
    del data["functional_units"][0]["objective"]     # Schema の必須
    return data


def test_a_rejected_plan_is_retried_with_the_reason_and_the_previous_plan(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [bad_plan(), plan()])
    assert run_plan(mod) == 0
    assert len(planner.prompts) == 2
    assert "objective" in planner.prompts[1].split("## やり直し")[1]
    assert "## 前回の計画" in planner.prompts[1]
    assert "FU-100-01" in planner.prompts[1].split("## 前回の計画")[1]
    assert imported(repo)
    assert not invalid_file(repo).exists()
    assert plan_file(repo).exists()
    retry = read_yaml(repo / "runs" / "reports" / f"plan-{FEATURE}-dev-exec-retry1.yaml")
    assert retry["attempt"] == 2
    assert (repo / "runs" / "plan-pack" / FEATURE / "dev-retry1.md").read_text(encoding="utf-8") == planner.prompts[1]


def test_a_plan_rejected_twice_stops_after_one_retry(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [bad_plan(), bad_plan(), plan()])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 2
    assert status(repo) == "ready"
    assert not imported(repo)
    assert not plan_file(repo).exists()
    assert invalid_file(repo).exists()
    assert "差し戻しの後も取り込めませんでした" in capsys.readouterr().err


def test_a_response_without_yaml_is_retried_without_a_previous_plan(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, ["計画を作れませんでした", plan()])
    assert run_plan(mod) == 0
    assert len(planner.prompts) == 2
    assert "YAMLコードブロック" in planner.prompts[1]
    assert "## 前回の計画" not in planner.prompts[1]


def test_a_rejection_that_only_the_real_import_makes_is_retried_and_writes_nothing(repo, mod, monkeypatch):
    # 担当でない設計要素は --check では止まらず、取り込みが書き込みの前に止める
    planner = Planner(monkeypatch, mod, repo, [plan(design_elements=["API-999"]), plan()])
    assert run_plan(mod) == 0
    assert len(planner.prompts) == 2
    assert "API-999" in planner.prompts[1].split("## やり直し")[1]
    feature = read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")
    assert feature["plan_version"] == 1      # 拒否された1回目で版が上がっていない
    assert feature["design_elements"] == ["API-100"]


def test_a_foreign_element_twice_leaves_the_feature_unchanged(repo, mod, monkeypatch):
    Planner(monkeypatch, mod, repo, [plan(design_elements=["API-999"]), plan(design_elements=["API-999"])])
    assert run_plan(mod) == 1
    assert status(repo) == "ready"
    assert read_yaml(repo / "ledger" / "features" / f"{FEATURE}.yaml")["plan_version"] == 0


def test_a_plan_for_another_feature_is_not_imported_there(repo, mod, monkeypatch):
    # import-plan は計画の feature_id の Feature へ取り込む。着手済みの別の Feature の台帳を書き換えない
    other = repo / "ledger" / "features" / "FUNC-200.yaml"
    write_yaml(other, {"feature_id": "FUNC-200", "title": "別の機能", "status": "ready", "plan_version": 0, "process_version": 1,
                       "source_requirements": ["REQ-002"], "functional_units": [], "scope": "in_scope",
                       "selection": {"selected_by": "STK-004", "selected_at": SELECTED_AT, "catalog_version": 1}})
    before = other.read_text(encoding="utf-8")
    planner = Planner(monkeypatch, mod, repo, [plan(feature_id="FUNC-200"), plan(feature_id="FUNC-200")])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 2
    assert "FUNC-200" in planner.prompts[1].split("## やり直し")[1]
    assert other.read_text(encoding="utf-8") == before
    assert not imported(repo)


@pytest.mark.parametrize("broken", [{"dev_tasks": None}, {"dev_tasks": ["文字列"]}, {"functional_units": ["文字列"]}])
def test_a_malformed_plan_counts_as_a_rejection_not_a_crash(repo, mod, monkeypatch, capsys, broken):
    Planner(monkeypatch, mod, repo, [plan(**broken), plan(**broken)])
    assert run_plan(mod) == 1
    assert "計画の形が想定と違います" in capsys.readouterr().err
    assert not imported(repo)


def test_a_leftover_invalid_plan_is_cleared_when_the_next_run_stops_early_on_execution(repo, mod, monkeypatch):
    invalid_file(repo).parent.mkdir(parents=True)
    invalid_file(repo).write_text("古い", encoding="utf-8")
    plan_file(repo).write_text("古い", encoding="utf-8")
    Planner(monkeypatch, mod, repo, [plan()], is_error=True)
    assert run_plan(mod) == 1
    assert not invalid_file(repo).exists()
    assert not plan_file(repo).exists()     # 前の実行の計画を、今回の結果と読み違えない


def test_an_empty_plan_is_rejected_not_imported(repo, mod, monkeypatch):
    # 問いも gap も無いのに中身が空の計画は、import-plan を素通りして status だけが進む
    Planner(monkeypatch, mod, repo, [plan(functional_units=[]), plan(functional_units=[])])
    assert run_plan(mod) == 1
    assert status(repo) == "ready"


def test_open_questions_on_a_replace_guide_to_rerun_with_replace(repo, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    capsys.readouterr()
    Planner(monkeypatch, mod, repo, [plan(open_questions=["問い"])])
    assert run_plan(mod, replace=True) == 1
    assert "run-plan FUNC-100 --role dev --replace" in capsys.readouterr().err


# --- テスト計画（--role test） ----------

GATE_PHRASE = yaml.safe_load((Path(__file__).resolve().parents[1] / "ledger_rules.yaml").read_text(encoding="utf-8"))["test_code_review"]["gate_phrase"]


def qa_plan(**overrides) -> dict:
    dev = plan()["dev_tasks"][0]
    dev["depends_on"] = ["TST-100-01"]
    dev["checklist"][0]["verified_by"] = ["UT-900"]
    base = {
        "feature_id": FEATURE, "decomposition_findings": [{"type": "ambiguous", "description": "粗い"}], "dev_tasks": [dev],
        "test_cases": [{"id": "UT-900", "functional_unit_id": "FU-100-01", "viewpoint": "正常系", "applicability": "applicable", "risk_level": "high",
                        "generation_reason": "理由", "test_level": "unit", "condition": "条件", "expected_result": "結果"}],
        "test_tasks": [{
            "id": "TST-100-01", "feature_id": FEATURE, "functional_units": ["FU-100-01"], "title": "テスト", "objective": "目的", "status": "draft",
            "execution_mode": "headless", "test_mode": "test_first", "depends_on": [], "allowed_scope": ["src/backend/tests/test_a.py"],
            "checklist": [{"id": "TST-100-01-C01", "description": "テストを書く", "required": True, "verified_by": ["UT-900"]},
                          {"id": "TST-100-01-C02", "description": f"{GATE_PHRASE}こと", "required": True, "verified_by": ["gate"]}],
            "completion_checks": ["test_collection", "lint"]}],
        "open_questions": [],
    }
    base.update(overrides)
    return base


def gap(description: str = "取消の経路が計画に無い") -> dict:
    return {"type": "gap", "description": description, "related_candidate_behavior": "取消", "related_functional_unit_id": None, "source_design": "処理詳細設計 3.1"}


def analysis_file(root: Path) -> Path:
    return root / "runs" / "reports" / f"test-analysis-{FEATURE}.yaml"


@pytest.fixture()
def planned(repo, mod, monkeypatch):
    """開発計画を取り込み、独立分析の出力がある状態。"""
    Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    write_yaml(analysis_file(repo), {"feature_id": FEATURE, "candidate_behaviors": []})
    return repo


def qa_plan_file(root: Path) -> Path:
    return root / "runs" / "plans" / f"{FEATURE}-test.yaml"


def qa_plan_invalid(root: Path) -> Path:
    return root / "runs" / "plans" / f"{FEATURE}-test.invalid.yaml"


def test_test_role_needs_a_dev_plan(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [qa_plan()])
    assert run_plan(mod, role="test") == 1
    assert planner.prompts == []
    assert "--role dev" in capsys.readouterr().err


def test_test_role_needs_the_independent_analysis(planned, mod, monkeypatch, capsys):
    analysis_file(planned).unlink()
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 1
    assert planner.prompts == []
    assert "run-test-analysis FUNC-100" in capsys.readouterr().err


def test_test_role_imports_the_plan(planned, mod, monkeypatch, capsys):
    capsys.readouterr()
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert (planned / "ledger" / "test_cases" / "UT-900.yaml").exists()
    assert (planned / "ledger" / "tasks" / "TST-100-01.yaml").exists()
    assert read_yaml(planned / "ledger" / "tasks" / "DEV-100-01.yaml")["checklist"][0]["verified_by"] == ["UT-900"]
    assert qa_plan_file(planned).exists()
    assert "--agent" in planner.commands[0] and "test-planner" in planner.commands[0]
    out = capsys.readouterr().out
    assert "Test Task 1件：TST-100-01" in out and "Test Case 1件：UT-900" in out
    record = read_yaml(planned / "runs" / "reports" / f"plan-{FEATURE}-test-exec.yaml")
    assert (record["agent_type"], record["role"]) == ("test-planner", "test")


def test_a_second_test_plan_needs_replace_and_a_dev_replace_is_refused(planned, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    capsys.readouterr()
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 1
    assert "--replace" in capsys.readouterr().err
    assert run_plan(mod, role="dev", replace=True) == 1      # 作り直した開発計画は verified_by を失い、必ず拒否される
    assert "テスト計画があります" in capsys.readouterr().err
    assert planner.prompts == []
    changed = qa_plan()
    changed["test_cases"][0]["condition"] = "直した条件"
    Planner(monkeypatch, mod, planned, [changed])
    assert run_plan(mod, role="test", replace=True) == 0      # 案内どおりに打つと作り直される
    assert read_yaml(planned / "ledger" / "test_cases" / "UT-900.yaml")["condition"] == "直した条件"


@pytest.mark.parametrize("seeded", ["test_case", "test_task"])
def test_either_part_of_a_test_plan_counts_as_a_test_plan(planned, mod, monkeypatch, capsys, seeded):
    if seeded == "test_case":
        write_yaml(planned / "ledger" / "test_cases" / "UT-901.yaml", {"id": "UT-901", "functional_unit_id": "FU-100-01"})
    else:
        write_yaml(planned / "ledger" / "tasks" / "TST-100-09.yaml", {"id": "TST-100-09", "feature_id": FEATURE})
    capsys.readouterr()
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 1
    assert "--replace" in capsys.readouterr().err
    assert planner.prompts == []


def test_the_test_prompt_has_inputs_gate_and_numbers(planned, mod, monkeypatch):
    for test_case_id in ("UT-1200", "UT-300", "IT-050"):     # 名前の順の最後が最大とは限らない
        write_yaml(planned / "ledger" / "test_cases" / f"{test_case_id}.yaml", {"id": test_case_id, "functional_unit_id": "FU-999-01"})
    add_decision(planned, "DEC-510", "2026-10-11", "API-100", body="あとの決定")
    planner = Planner(monkeypatch, mod, planned, [qa_plan(), qa_plan()])   # 決定の対応が無い計画は拒否されるが、見るのは依頼文
    run_plan(mod, role="test")
    prompt = planner.prompts[0]
    assert f"`runs/reports/test-analysis-{FEATURE}.yaml`" in prompt
    assert "`ledger/functional_units/FU-100-01.yaml`" in prompt
    assert "`ledger/tasks/DEV-100-01.yaml`" in prompt
    assert "テストコードの敵対レビューのゲートを入れる（手順の版" in prompt      # 定義の指示の語（#264）
    assert GATE_PHRASE in prompt
    assert "UT-1201" in prompt and "IT-051" in prompt and "ST-001" in prompt
    assert "`viewpoint`：正常系／" in prompt and "`applicability_reason_type`：holds_without_implementation" in prompt
    assert "`preparation_status`" not in prompt       # 台帳が持つ項目は書かせない
    assert "- DEC-510：あとの決定" in prompt
    assert "holds_without_implementation" in prompt.split("## 否定型")[1]
    assert "decomposition_findings" in prompt.split("## 出力")[1]
    assert "Write ツールが無いため" in prompt


def test_the_test_prompt_has_no_gate_before_its_process_version(planned, mod, monkeypatch):
    rules_path = planned / "tools" / "ledger_rules.yaml"
    rules = read_yaml(rules_path)
    rules["test_code_review"]["required_from_process_version"] = 99
    write_yaml(rules_path, rules)
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert "ゲートを入れる" not in planner.prompts[0]


def test_the_test_prompt_lists_only_the_links_of_owned_elements(planned, mod, monkeypatch):
    write_yaml(planned / "ledger" / "connection_map.yaml", {"map_version": 1, "links": [
        {"id": "LNK-001", "kind": "screen_api", "from": ["SCR-100"], "to": ["API-500"], "description": "担当の画面から"},
        {"id": "LNK-002", "kind": "screen_api", "from": ["SCR-500"], "to": ["API-100"], "description": "担当のAPIへ"},
        {"id": "LNK-003", "kind": "screen_api", "from": ["SCR-500"], "to": ["MOD-100"], "description": "利用するだけ"},
        {"id": "LNK-004", "kind": "screen_api", "from": ["SCR-501"], "to": ["API-501"], "description": "関係なし"}]})
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    section = planner.prompts[0].split("## 連携の地図")[1].split("## 否定型")[0]
    assert "LNK-001" in section and "LNK-002" in section
    assert "LNK-003" not in section and "LNK-004" not in section


def test_a_gap_stops_without_import_or_retry(planned, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, planned, [qa_plan(decomposition_findings=[gap()], test_cases=[], test_tasks=[], dev_tasks=[]), qa_plan()])
    assert run_plan(mod, role="test") == 1
    assert len(planner.prompts) == 1
    assert "取消の経路が計画に無い" in capsys.readouterr().err
    assert not (planned / "ledger" / "tasks" / "TST-100-01.yaml").exists()
    assert not qa_plan_file(planned).exists()
    assert qa_plan_invalid(planned).exists()
    assert read_yaml(planned / "ledger" / "features" / f"{FEATURE}.yaml")["plan_version"] == 1


def test_a_gap_alongside_a_full_plan_still_stops(planned, mod, monkeypatch):
    # gap があるのに test_cases まで書いてきても、取り込まない
    planner = Planner(monkeypatch, mod, planned, [qa_plan(decomposition_findings=[{"type": "Gap ", "description": "表記の揺れ"}])])
    assert run_plan(mod, role="test") == 1
    assert len(planner.prompts) == 1
    assert not (planned / "ledger" / "test_cases" / "UT-900.yaml").exists()


def test_the_guided_steps_after_a_gap_carry_it_to_the_dev_planner_and_finish(planned, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, planned, [qa_plan(decomposition_findings=[gap()], test_cases=[], test_tasks=[], dev_tasks=[])])
    assert run_plan(mod, role="test") == 1
    err = capsys.readouterr().err
    assert "run-plan FUNC-100 --role dev --replace" in err and "run-plan FUNC-100 --role test" in err
    changed = plan()
    changed["functional_units"][0]["objective"] = "取消も扱う"
    planner = Planner(monkeypatch, mod, planned, [changed])
    assert run_plan(mod, replace=True) == 0
    section = planner.prompts[0].split("## テスト計画の照合で見つかった分解漏れ")[1].split("## 既存のコードの事実")[0]
    assert "取消の経路が計画に無い" in section and "処理詳細設計 3.1" in section
    Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert not qa_plan_invalid(planned).exists()


def test_the_first_dev_prompt_has_no_gap_section(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert "分解漏れ（gap）" not in planner.prompts[0].split("## 既存のコードの事実")[0]


def test_a_response_without_findings_is_retried(planned, mod, monkeypatch):
    # 照合の結果が無いと、gap が無いことを確かめられない
    without = qa_plan()
    del without["decomposition_findings"]
    planner = Planner(monkeypatch, mod, planned, [without, qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert len(planner.prompts) == 2
    assert "decomposition_findings" in planner.prompts[1].split("## やり直し")[1]


@pytest.mark.parametrize("broken", ["gap がある", [["gap"]], ["gap"], {"type": "gap"}, None, "", {}])     # 空の形も「照合の結果が空の一覧」とは読まない
def test_malformed_findings_are_never_read_as_no_gap(planned, mod, monkeypatch, broken):
    planner = Planner(monkeypatch, mod, planned, [qa_plan(decomposition_findings=broken), qa_plan(decomposition_findings=broken)])
    assert run_plan(mod, role="test") == 1
    assert len(planner.prompts) == 2
    assert not (planned / "ledger" / "test_cases" / "UT-900.yaml").exists()


def test_an_empty_test_plan_without_a_gap_is_rejected(planned, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, planned, [qa_plan(test_cases=[], test_tasks=[]), qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert "test_cases が空" in planner.prompts[1].split("## やり直し")[1]


def test_a_missing_review_gate_is_sent_back_with_the_reason(planned, mod, monkeypatch):
    without = qa_plan()
    del without["test_tasks"][0]["checklist"][1]
    planner = Planner(monkeypatch, mod, planned, [without, qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert GATE_PHRASE in planner.prompts[1].split("## やり直し")[1]


def test_the_test_role_is_audited_with_its_own_policy(planned, mod, monkeypatch, capsys):
    # test-planner はコードを読めるが、道具の外（Bash）は通さない
    Planner(monkeypatch, mod, planned, [qa_plan()], calls=[("Bash", {"command": "ls"})])
    assert run_plan(mod, role="test") == 1
    assert "許されていない道具" in capsys.readouterr().err
    assert not (planned / "ledger" / "test_cases" / "UT-900.yaml").exists()


# --- 計画を戻す（planning より先へ進んだ Feature）：修正分だけの計画 ----------

REASON = "DEC-600"
PATTERN = "interface-contract-gap"


def fix_plan(**overrides) -> dict:
    data = plan(
        functional_units=[{"id": "FU-100-02", "feature_id": FEATURE, "name": "修正", "objective": "直す", "source_requirements": ["REQ-001"]}],
        design_elements=[])
    task = data["dev_tasks"][0]
    task["id"], task["functional_units"] = "DEV-100-02", ["FU-100-02"]
    task["allowed_scope"], task["interface_contract"][0]["path"] = ["src/backend/app/b.py"], "src/backend/app/b.py"
    task["checklist"][0]["id"] = "DEV-100-02-C01"
    data.update(overrides)
    return data


@pytest.fixture()
def executed(planned, mod, monkeypatch):
    """テスト計画まで取り込み、実行が済んだ Feature（status=executing。Task は completed）。理由の決定を登録してある。"""
    Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    feature_path = planned / "ledger" / "features" / f"{FEATURE}.yaml"
    feature = read_yaml(feature_path)
    feature["status"] = "executing"
    write_yaml(feature_path, feature)
    for task_id in ("DEV-100-01", "TST-100-01"):
        path = planned / "ledger" / "tasks" / f"{task_id}.yaml"
        task = read_yaml(path)
        task["status"] = "completed"
        write_yaml(path, task)
    add_decision(planned, REASON, "2026-10-12", "API-999", body="計画を戻す理由")
    return planned


def assert_replan_refused(mod, root, monkeypatch, capsys, expected: str, **kwargs) -> None:
    capsys.readouterr()
    planner = Planner(monkeypatch, mod, root, [fix_plan()])
    assert run_plan(mod, **kwargs) == 1
    assert planner.prompts == []
    assert expected in capsys.readouterr().err
    assert status(root) == "executing"


def test_a_replan_needs_a_reason(executed, mod, monkeypatch, capsys):
    assert_replan_refused(mod, executed, monkeypatch, capsys, "--reason-ref")


def test_a_replan_needs_a_registered_reason(executed, mod, monkeypatch, capsys):
    assert_replan_refused(mod, executed, monkeypatch, capsys, "DEC-999 が未決事項", reason_ref="DEC-999", no_pattern="理由")


def test_a_replan_needs_a_pattern_choice(executed, mod, monkeypatch, capsys):
    assert_replan_refused(mod, executed, monkeypatch, capsys, "--pattern <型>", reason_ref=REASON)


def test_a_replan_refuses_an_unknown_pattern(executed, mod, monkeypatch, capsys):
    assert_replan_refused(mod, executed, monkeypatch, capsys, "型の一覧", reason_ref=REASON, pattern=["no-such-pattern"])


def test_a_replan_with_a_pattern_needs_the_sweep_and_the_guided_sweep_opens_it(executed, mod, monkeypatch, capsys):
    assert_replan_refused(mod, executed, monkeypatch, capsys, "record-sweep", reason_ref=REASON, pattern=[PATTERN])
    swept = subprocess.run([sys.executable, str(executed / "tools" / "ledger.py"), "record-sweep", PATTERN, "--occurrence", REASON, "--feature", FEATURE,
                            "--method", "同じ形の箇所を入口からたどって確かめた", "--none-found"],
                           cwd=executed, capture_output=True, encoding="utf-8", errors="replace")
    assert swept.returncode == 0, swept.stderr
    Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON, pattern=[PATTERN]) == 0
    assert status(executed) == "planning"
    record = read_yaml(executed / "ledger" / "patterns" / f"{PATTERN}.yaml")
    assert any(o["occurrence"] == REASON and o["feature_id"] == FEATURE for o in record["occurrences"])


def test_a_replan_with_no_pattern_is_recorded(executed, mod, monkeypatch):
    Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON.lower(), no_pattern="どの型にも当たらない") == 0     # import-plan と同じく大文字にそろえる
    feature = read_yaml(executed / "ledger" / "features" / f"{FEATURE}.yaml")
    assert feature["status"] == "planning"
    assert feature["replan_history"][-1]["reason_ref"] == REASON
    assert feature["replan_history"][-1]["no_pattern"] == "どの型にも当たらない"
    assert (executed / "ledger" / "tasks" / "DEV-100-02.yaml").exists()
    assert read_yaml(executed / "ledger" / "tasks" / "DEV-100-01.yaml")["status"] == "completed"


def test_the_fix_prompt_says_to_add_only_new_elements(executed, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 0
    section = planner.prompts[0].split("## これは修正の計画です")[1].split("## 対象の Feature")[0]
    assert REASON in section
    assert "DEV-100-01（status=completed）" in section and "TST-100-01（status=completed）" in section
    assert "FU-100-01" in section
    assert "FU-100-02・DEV-100-02・TST-100-02" in section


def test_a_plan_with_a_completed_task_is_sent_back_and_writes_nothing(executed, mod, monkeypatch):
    # 全体を作り直して実行済みの ID を含めた計画は、1回差し戻して、台帳を変えない
    planner = Planner(monkeypatch, mod, executed, [plan(), plan()])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 1
    assert len(planner.prompts) == 2
    assert "DEV-100-01" in planner.prompts[1].split("## やり直し")[1]
    assert status(executed) == "executing"


def test_a_fix_plan_may_only_add_a_task(executed, mod, monkeypatch):
    only_task = fix_plan(functional_units=[])
    only_task["dev_tasks"][0]["functional_units"] = ["FU-100-01"]
    Planner(monkeypatch, mod, executed, [only_task])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 0
    assert (executed / "ledger" / "tasks" / "DEV-100-02.yaml").exists()


def test_after_a_dev_fix_the_test_role_lists_only_the_fixed_tasks(executed, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 0
    capsys.readouterr()
    planner = Planner(monkeypatch, mod, executed, [qa_plan()])
    assert run_plan(mod, role="test") == 1     # status は planning。既にテスト計画があるので --replace が要る
    assert "--replace" in capsys.readouterr().err
    assert planner.prompts == []
    addition = fix_plan(functional_units=[], decomposition_findings=[])
    addition["test_cases"] = [{**qa_plan()["test_cases"][0], "id": "UT-901", "functional_unit_id": "FU-100-02"}]
    test_task = qa_plan()["test_tasks"][0]
    test_task.update(id="TST-100-02", functional_units=["FU-100-02"], allowed_scope=["src/backend/tests/test_b.py"])
    test_task["checklist"][0].update(id="TST-100-02-C01", verified_by=["UT-901"])
    test_task["checklist"][1]["id"] = "TST-100-02-C02"
    addition["test_tasks"] = [test_task]
    addition["dev_tasks"][0].update(depends_on=["TST-100-02"])
    addition["dev_tasks"][0]["checklist"][0]["verified_by"] = ["UT-901"]
    planner = Planner(monkeypatch, mod, executed, [addition])
    assert run_plan(mod, role="test", replace=True) == 0
    section = planner.prompts[0].split("## これは修正の計画です")[1].split("## 対象の Feature")[0]
    assert "DEV-100-01（status=completed）" in section
    assert "DEV-100-02（" not in section       # これから動く Task には verified_by を埋め戻す
    assert read_yaml(executed / "ledger" / "tasks" / "DEV-100-02.yaml")["checklist"][0]["verified_by"] == ["UT-901"]


def test_after_a_dev_fix_another_dev_fix_is_allowed_with_replace(executed, mod, monkeypatch):
    # 実行済みの Task があれば、テスト計画があっても修正の開発計画は作れる（新しい Task だけなので Test Case との対応は消えない）
    Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 0
    Planner(monkeypatch, mod, executed, [fix_plan(assumptions=["2回目"])])
    assert run_plan(mod, replace=True) == 0


def test_a_second_dev_fix_may_reissue_a_task_not_yet_tied_to_test_cases(executed, mod, monkeypatch):
    # gap のやり直しで、まだ動いていない修正 Task が別の ID で増えないように、DEV-100-02 は「含めない」に載せない
    Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 0
    planner = Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, replace=True) == 0
    section = planner.prompts[0].split("## これは修正の計画です")[1].split("## 対象の Feature")[0]
    assert "DEV-100-01（status=completed）" in section
    assert "DEV-100-02（" not in section


@pytest.mark.parametrize("role, listed", [("dev", True), ("test", False)])
def test_an_approved_feature_with_no_task_run_is_still_a_fix_plan(executed, mod, monkeypatch, role, listed):
    # 承認後、まだ何も実行していない Feature。開発計画は Test Case と結び付いた Task を作り直さず、テスト計画はそこへ埋め戻す
    for task_id in ("DEV-100-01", "TST-100-01"):
        path = executed / "ledger" / "tasks" / f"{task_id}.yaml"
        write_yaml(path, {**read_yaml(path), "status": "ready"})
    planner = Planner(monkeypatch, mod, executed, [fix_plan(decomposition_findings=[]), fix_plan(decomposition_findings=[])])
    run_plan(mod, role=role, reason_ref=REASON, no_pattern="理由")
    assert planner.prompts, "テスト計画があっても、修正の計画は起動の前に止めない"
    section = planner.prompts[0].split("## これは修正の計画です")[1].split("## 対象の Feature")[0]
    assert ("DEV-100-01（status=ready）" in section) is listed


def test_open_questions_on_a_replan_guide_to_the_same_arguments(executed, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, executed, [fix_plan(open_questions=["問い"])])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由の文") == 1
    assert f'run-plan FUNC-100 --role dev --reason-ref {REASON} --no-pattern "理由の文"' in capsys.readouterr().err
    assert status(executed) == "executing"


def test_a_gap_on_a_replan_guides_to_a_command_that_runs(executed, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, executed, [qa_plan(decomposition_findings=[gap()], test_cases=[], test_tasks=[], dev_tasks=[])])
    assert run_plan(mod, role="test", reason_ref=REASON, no_pattern="理由") == 1
    err = capsys.readouterr().err
    guided = re.search(r"--role dev( --reason-ref \S+ --no-pattern \"[^\"]+\")`", err)
    assert guided, err
    assert "--role test --replace`" in err
    planner = Planner(monkeypatch, mod, executed, [fix_plan()])
    assert run_plan(mod, reason_ref=REASON, no_pattern="理由") == 0
    assert "取消の経路が計画に無い" in planner.prompts[0]


@pytest.mark.parametrize("flags", [{"reason_ref": REASON}, {"pattern": [PATTERN]}, {"no_pattern": "理由"}])
def test_replan_flags_on_a_feature_not_past_planning_are_refused(repo, mod, monkeypatch, capsys, flags):
    # 黙って捨てない（import-plan は計画を戻すときにしか型を記録しない）
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod, **flags) == 1
    assert planner.prompts == []
    assert "計画を戻す操作ではありません" in capsys.readouterr().err


def test_a_malformed_acknowledge_gap_is_refused_before_launch(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod, acknowledge_gap="TBD-001") == 1
    assert planner.prompts == []
    assert "--acknowledge-gap" in capsys.readouterr().err


def test_acknowledge_gap_reaches_the_import(planned, mod, monkeypatch):
    add_decision(planned, "DEC-700", "2026-10-11", "API-100", body="計画に要素が無い決定")
    planner = Planner(monkeypatch, mod, planned, [qa_plan(), qa_plan()])
    assert run_plan(mod, role="test") == 1       # 対応が無い決定で拒否される
    assert len(planner.prompts) == 2
    Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test", acknowledge_gap="DEC-700") == 0
    feature = read_yaml(planned / "ledger" / "features" / f"{FEATURE}.yaml")
    assert feature["acknowledged_gaps"][-1]["decisions"] == ["DEC-700"]


def test_the_replan_flags_parse_through_the_entry_point(executed, mod, monkeypatch, capsys):
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["ledger.py", "run-plan", FEATURE, "--role", "dev", "--reason-ref", "DEC-999", "--no-pattern", "理由", "--acknowledge-gap", "DEC-001"])
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    assert stopped.value.code == 1
    assert "DEC-999 が未決事項" in capsys.readouterr().err


# --- 既存のコードの事実（順4） ----------

TAG = "[既存のコードの事実]"


def no_extends(root: Path) -> None:
    path = root / "ledger" / "catalog.yaml"
    catalog = read_yaml(path)
    catalog["features"][0]["extends"] = []
    write_yaml(path, catalog)


def test_a_feature_extending_existing_elements_is_surveyed_before_planning(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert len(planner.fact_prompts) == 1
    section = planner.prompts[0].split("## 既存のコードの事実")[1].split("## 既存の公開関数")[0]
    assert "- SCR-100：定義は `src/backend/app/a.py` の `f() -> int`（SCR-100）" in section
    assert TAG in section
    record = read_yaml(repo / "runs" / "reports" / f"plan-{FEATURE}-facts-exec.yaml")
    assert (record["agent_type"], record["role"], record["attempt"]) == ("fact-checker", "facts", 1)
    assert (repo / "runs" / "plan-pack" / FEATURE / "facts.yaml").exists()


def test_the_survey_uses_the_default_budget(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    rules = read_yaml(repo / "tools" / "ledger_rules.yaml")["headless_execution"]
    command = planner.fact_commands[0]
    assert command[command.index("--max-budget-usd") + 1] == str(rules["max_budget_usd"])


def test_a_feature_without_extends_is_not_surveyed(repo, mod, monkeypatch):
    no_extends(repo)
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert planner.fact_prompts == []
    assert "調べていません" in planner.prompts[0].split("## 既存のコードの事実")[1]


def test_the_test_role_is_not_surveyed(planned, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, planned, [qa_plan()])
    assert run_plan(mod, role="test") == 0
    assert planner.fact_prompts == []


def test_the_survey_prompt_has_the_targets_and_the_vocabulary(repo, mod, monkeypatch):
    path = repo / "ledger" / "catalog.yaml"
    catalog = read_yaml(path)
    catalog["features"][0]["note"] = "承認済みの記述"
    write_yaml(path, catalog)
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    prompt = planner.fact_prompts[0]
    assert "手を加える既存の設計要素：SCR-100" in prompt and "利用する設計要素：MOD-100" in prompt
    assert "承認済みの記述" in prompt
    assert "src/backend/app/**" in prompt
    assert "definition／caller／capability／absent" in prompt and "can／cannot／unknown" in prompt
    assert "`docs/03_Requirements/要件定義書.md`" in prompt


def test_each_kind_is_rendered_with_only_the_decided_items(repo, mod, monkeypatch):
    (repo / "src" / "backend" / "app" / "a.py").write_text("def f():\n    return SECRET_BODY_MARKER\n", encoding="utf-8")
    body = {"file": "src/backend/app/a.py", "line": 2, "quote": "return SECRET_BODY_MARKER"}
    report = fact_report(
        {"target": "SCR-100", "kind": "definition", "path": "src/backend/app/a.py", "name": "f", "evidence": body},
        {"target": "SCR-100", "kind": "caller", "path": "src/backend/app/a.py", "name": "f", "callers": [{"path": "src/backend/app/a.py", "name": "g", "design_element": "API-200"}], "evidence": body},
        {"target": "MOD-100", "kind": "capability", "question": "書式を作れるか", "answer": "cannot", "evidence": body},
        {"target": "API-100", "kind": "absent", "searched": "SEARCHED_WORD を app で探した"})
    planner = Planner(monkeypatch, mod, repo, [plan()], facts=[report])
    assert run_plan(mod) == 0
    prompt = planner.prompts[0]
    assert "の呼び出し元は `src/backend/app/a.py` の `g`（API-200）" in prompt
    assert "- MOD-100：書式を作れるか → できない" in prompt
    assert "- API-100：既存のコードにありません" in prompt
    assert "SECRET_BODY_MARKER" not in prompt      # 引用（関数の本文を含みうる）は渡さない
    assert "SEARCHED_WORD" not in prompt


def bad_fact(**overrides) -> dict:
    return fact_report({"target": "SCR-100", "kind": "definition", "path": "src/backend/app/a.py", "name": "f", "evidence": CODE_EVIDENCE, **overrides})


@pytest.mark.parametrize("bad, expected", [
    (bad_fact(path="src/backend/tests/test_a.py"), "製品コードの置き場所"),
    (bad_fact(path="src/backend/app/none.py"), "実在しません"),
    (bad_fact(path="../outside.py"), "リポジトリ直下から"),
    (bad_fact(path="C:/x/src/backend/app/a.py"), "リポジトリ直下から"),
    (bad_fact(evidence={"file": "src/backend/app/a.py", "line": 1, "quote": "存在しない行"}), "根拠の引用"),
    (bad_fact(evidence={"file": "src/backend/app/none.py", "line": 1, "quote": "x"}), "読めません"),
    (bad_fact(kind="definitions"), "Schema"),
    (bad_fact(body="def f(): return 1"), "Schema"),
    ({"feature_id": FEATURE, "facts": []}, "Schema"),
    (fact_report({"target": "SCR-100", "kind": "caller", "path": "src/backend/app/a.py", "name": "f", "callers": [{"path": "src/backend/tests/test_a.py", "name": "t"}], "evidence": CODE_EVIDENCE}), "製品コードの置き場所"),
    (fact_report(feature_id="FUNC-200"), "feature_id"),
])
def test_a_bad_report_is_retried_once_and_stops_before_the_planner(repo, mod, monkeypatch, capsys, bad, expected):
    planner = Planner(monkeypatch, mod, repo, [plan()], facts=[bad, bad])
    assert run_plan(mod) == 1
    assert len(planner.fact_prompts) == 2
    assert expected in planner.fact_prompts[1].split("## やり直し")[1]
    assert planner.prompts == []
    assert not imported(repo)
    assert "既存のコードの事実を調べられませんでした" in capsys.readouterr().err
    assert not (repo / "runs" / "plan-pack" / FEATURE / "facts.yaml").exists()      # 使えない報告を正しい置き場所に残さない


def test_a_leftover_report_is_cleared_when_the_survey_fails(repo, mod, monkeypatch):
    pack = repo / "runs" / "plan-pack" / FEATURE
    pack.mkdir(parents=True)
    for name in ("facts.yaml", "facts.invalid.yaml"):
        (pack / name).write_text("古い", encoding="utf-8")
    Planner(monkeypatch, mod, repo, [plan()], fact_is_error=True)
    assert run_plan(mod) == 1
    assert not (pack / "facts.yaml").exists() and not (pack / "facts.invalid.yaml").exists()


def test_a_question_plan_does_not_stay_as_the_plan_when_the_next_response_is_unreadable(repo, mod, monkeypatch):
    # runs/plans/<FUNC>-dev.yaml は、取り込めた計画だけが残る
    planner = Planner(monkeypatch, mod, repo, [plan(open_questions=[f"{TAG} 問い"]), "読めない応答", "読めない応答"])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 3
    assert not plan_file(repo).exists()


def test_a_schema_error_is_shown_once(repo, mod, monkeypatch, capsys):
    # メインの文脈に入る量を抑える（実データで、同じ誤りが2回ずつ出て84行になった）
    bad = bad_fact(kind="definitions")
    Planner(monkeypatch, mod, repo, [plan()], facts=[bad, fact_report()])
    assert run_plan(mod) == 0
    assert capsys.readouterr().err.count("is not one of") == 1


def test_a_descriptive_signature_is_separated_from_the_name(repo, mod, monkeypatch):
    report = fact_report({"target": "SCR-100", "kind": "definition", "path": "src/backend/app/a.py", "name": "f", "signature": "同期の関数。() -> int", "evidence": CODE_EVIDENCE})
    planner = Planner(monkeypatch, mod, repo, [plan()], facts=[report])
    assert run_plan(mod) == 0
    assert "`f 同期の関数。() -> int`" in planner.prompts[0]


def test_the_survey_prompt_says_which_ids_are_design_elements(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    assert "FU-*・Task の ID は書かない" in planner.fact_prompts[0]


def test_the_survey_prompt_takes_the_required_kinds_from_the_schema(repo, mod, monkeypatch):
    schema_path = repo / "tools" / "schemas" / "code_facts_report.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    fact = schema["$defs"]["fact"]
    caller_rule = next(rule for rule in fact["allOf"] if rule["if"]["properties"]["kind"]["const"] == "caller")
    caller_rule["then"]["required"].remove("evidence")
    schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    lines = planner.fact_prompts[0].splitlines()
    assert next(line for line in lines if line.strip().startswith("searched:")).strip().startswith("searched: <absent は必須。")
    assert next(line for line in lines if line.strip().startswith("evidence:")).endswith("# definition・capability は必須")
    assert next(line for line in lines if line.strip().startswith("callers:")).endswith("# caller は必須")


def test_the_survey_prompt_has_every_length_limit_of_the_schema(repo, mod, monkeypatch):
    schema_path = repo / "tools" / "schemas" / "code_facts_report.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    limited = [(name, field, props) for name in ("fact", "caller") for field, props in schema["$defs"][name]["properties"].items() if "maxLength" in props]
    assert limited and json.dumps(schema).count('"maxLength"') == len(limited)     # fact・caller の外（evidence など）に上限を足したら、ここで落ちる
    for number, (_, _, props) in enumerate(limited, 701):
        props["maxLength"] = number
    schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    planner = Planner(monkeypatch, mod, repo, [plan()])
    run_plan(mod)
    lines = planner.fact_prompts[0].splitlines()
    caller_line = next(line for line in lines if "呼び出し元のファイル" in line)
    for number, (name, field, _) in enumerate(limited, 701):
        if name == "caller":
            assert re.search(rf"{field}: <[^,]*{number}文字以内", caller_line), (name, field)
        else:
            assert f"{number}文字以内" in next(line for line in lines if re.match(rf"\s*(- )?{field}:", line)), (name, field)


@pytest.mark.parametrize("bad", [
    bad_fact(design_element="FU-100-01"),
    bad_fact(kind="caller", callers=[{"path": "src/backend/app/a.py", "name": "g", "design_element": "FU-100-01"}]),
], ids=["definition", "caller"])
def test_a_design_element_of_the_wrong_form_sends_the_report_back(repo, mod, monkeypatch, bad):
    planner = Planner(monkeypatch, mod, repo, [plan()], facts=[bad])
    assert run_plan(mod) == 0
    assert len(planner.fact_prompts) == 2
    assert "does not match" in planner.fact_prompts[1]


def test_the_task_planning_skill_writes_the_same_tag_as_the_code():
    text = (Path(__file__).resolve().parents[2] / ".claude" / "skills" / "task-planning" / "SKILL.md").read_text(encoding="utf-8")
    assert f"`{TAG}`" in text


def test_the_dev_prompt_names_the_facts_and_the_symbols_as_the_routes_to_existing_code(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert "下の「既存のコードの事実」と公開関数の一覧だけが経路です" in planner.prompts[0]
    assert "唯一の経路" not in planner.prompts[0]


def test_a_bad_report_can_be_corrected(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()], facts=[bad_fact(path="src/backend/app/none.py")])
    assert run_plan(mod) == 0
    assert len(planner.fact_prompts) == 2
    assert not (repo / "runs" / "plan-pack" / FEATURE / "facts.invalid.yaml").exists()


def test_the_survey_is_audited_and_an_execution_error_is_not_retried(repo, mod, monkeypatch, capsys):
    planner = Planner(monkeypatch, mod, repo, [plan()], fact_calls=[("Write", {"file_path": "x"})])
    assert run_plan(mod) == 1
    assert len(planner.fact_prompts) == 1 and planner.prompts == []
    assert "許されていない道具" in capsys.readouterr().err
    planner = Planner(monkeypatch, mod, repo, [plan()], fact_is_error=True)
    assert run_plan(mod) == 1
    assert len(planner.fact_prompts) == 1 and planner.prompts == []


def test_a_survey_without_a_transcript_is_not_used(repo, mod, monkeypatch, capsys):
    # 確かめられないことを「問題なし」にしない
    planner = Planner(monkeypatch, mod, repo, [plan()], fact_calls=None)
    assert run_plan(mod) == 1
    assert planner.prompts == []
    assert "確かめられない" in capsys.readouterr().err


def test_no_product_code_paths_stops_the_survey(repo, mod, monkeypatch, capsys):
    scope = read_yaml(repo / "project_scope.yaml")
    del scope["product_code_paths"]
    write_yaml(repo / "project_scope.yaml", scope)
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 1
    assert planner.fact_prompts == [] and planner.prompts == []
    assert "product_code_paths" in capsys.readouterr().err


def test_tagged_questions_are_answered_and_the_planner_runs_once_more(repo, mod, monkeypatch):
    first = plan(open_questions=[f"{TAG} g の呼び出し元はどこか"])
    answer = fact_report({"target": "g", "kind": "caller", "path": "src/backend/app/a.py", "name": "g", "callers": [{"path": "src/backend/app/a.py", "name": "h"}], "evidence": CODE_EVIDENCE})
    planner = Planner(monkeypatch, mod, repo, [first, plan()], facts=[fact_report(), answer])
    assert run_plan(mod) == 0
    assert len(planner.prompts) == 2 and len(planner.fact_prompts) == 2
    assert "g の呼び出し元はどこか" in planner.fact_prompts[1]
    second = planner.prompts[1]
    assert "の呼び出し元は `src/backend/app/a.py` の `h`" in second.split("## 前回の問いへの答え")[1]
    assert "FU-100-01" in second.split("## 前回の計画")[1]
    assert imported(repo)
    assert not invalid_file(repo).exists()
    assert (repo / "runs" / "reports" / f"plan-{FEATURE}-facts-questions-exec.yaml").exists()


def test_questions_are_routed_without_a_survey_too(repo, mod, monkeypatch):
    no_extends(repo)
    planner = Planner(monkeypatch, mod, repo, [plan(open_questions=[f"{TAG} 問い"]), plan()])
    assert run_plan(mod) == 0
    assert len(planner.fact_prompts) == 1 and len(planner.prompts) == 2


@pytest.mark.parametrize("questions", [["設計の不足の問い"], [f"{TAG} 事実", "設計の不足の問い"], [{"q": TAG}]])
def test_an_untagged_question_goes_back_to_the_main_session(repo, mod, monkeypatch, questions):
    planner = Planner(monkeypatch, mod, repo, [plan(open_questions=questions), plan()])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 1 and len(planner.fact_prompts) == 1     # 計画の前の調査の1回だけ
    assert invalid_file(repo).exists()
    assert not imported(repo)


def test_questions_after_the_answers_go_back_to_the_main_session(repo, mod, monkeypatch, capsys):
    tagged = plan(open_questions=[f"{TAG} 問い"])
    planner = Planner(monkeypatch, mod, repo, [tagged, tagged, plan()])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 2
    assert "問い" in capsys.readouterr().err
    assert not imported(repo)


def test_a_failed_answer_stops_and_keeps_the_plan_aside(repo, mod, monkeypatch):
    bad = bad_fact(path="src/backend/app/none.py")
    planner = Planner(monkeypatch, mod, repo, [plan(open_questions=[f"{TAG} 問い"]), plan()], facts=[fact_report(), bad, bad])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 1
    assert invalid_file(repo).exists() and not plan_file(repo).exists()


def test_the_test_role_does_not_route_questions(planned, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, planned, [qa_plan(open_questions=[f"{TAG} 問い"]), qa_plan()])
    assert run_plan(mod, role="test") == 1
    assert len(planner.prompts) == 1 and planner.fact_prompts == []


def test_the_planner_starts_at_most_three_times(repo, mod, monkeypatch):
    # 形の差し戻し1回＋問いの回し直し1回。どちらの順でも上限で止まる
    tagged = plan(open_questions=[f"{TAG} 問い"])
    planner = Planner(monkeypatch, mod, repo, [bad_plan(), tagged, bad_plan(), plan()])
    assert run_plan(mod) == 1
    assert len(planner.prompts) == 3
    assert not imported(repo)
    assert (repo / "runs" / "plan-pack" / FEATURE / "dev-retry2.md").exists()
    assert (repo / "runs" / "reports" / f"plan-{FEATURE}-dev-exec-retry2.yaml").exists()


def test_the_retry_after_answers_keeps_the_answers(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan(open_questions=[f"{TAG} 問い"]), bad_plan(), plan()])
    assert run_plan(mod) == 0
    assert len(planner.prompts) == 3
    assert "## 前回の問いへの答え" in planner.prompts[2]
    assert "## やり直し" in planner.prompts[2]


def test_the_dev_prompt_tells_how_to_tag_fact_questions(repo, mod, monkeypatch):
    planner = Planner(monkeypatch, mod, repo, [plan()])
    assert run_plan(mod) == 0
    assert f"先頭に {TAG} を付けた問い" in planner.prompts[0]


def test_the_fact_checker_definition_covers_state_surveys():
    text = (Path(__file__).resolve().parents[2] / ".claude" / "agents" / "fact-checker.md").read_text(encoding="utf-8")
    assert "## 状態を調べる依頼のとき" in text


# --- 案内（順5）：案内どおりのコマンドを打つと状態が進む ----------

def next_row(root: Path) -> dict:
    result = subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "next", FEATURE, "--json"],
                            cwd=root, capture_output=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    (row,) = json.loads(result.stdout)
    return row


def run_guided(root: Path, mod, monkeypatch, row: dict) -> None:
    """`next` が出したコマンドを、そのまま入口から打つ。"""
    argv = row["cmd"].split()
    assert argv[:2] == ["python", "tools/ledger.py"]
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv[2:]])
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    assert stopped.value.code in (0, None)


def test_following_next_builds_the_plan_step_by_step(repo, mod, monkeypatch):
    # 着手の直後 → 開発計画 → 独立分析 → テスト計画 → 計画の点検
    row = next_row(repo)
    assert "run-plan FUNC-100 --role dev" in row["cmd"]
    Planner(monkeypatch, mod, repo, [plan()])
    run_guided(repo, mod, monkeypatch, row)
    row = next_row(repo)
    assert row["cmd"].endswith("run-test-analysis FUNC-100")
    Planner(monkeypatch, mod, repo, [{"candidate_behaviors": []}])
    run_guided(repo, mod, monkeypatch, row)
    row = next_row(repo)
    assert "run-plan FUNC-100 --role test" in row["cmd"]
    Planner(monkeypatch, mod, repo, [qa_plan()])
    run_guided(repo, mod, monkeypatch, row)
    assert next_row(repo)["stage"] == "計画の点検（AI）"


def retrofit(root: Path) -> None:
    path = root / "ledger" / "features" / f"{FEATURE}.yaml"
    write_yaml(path, {**read_yaml(path), "status": "planning", "functional_units": ["FU-100-01"], "legacy": {"decision": "retrofit"}})
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", plan()["functional_units"][0])
    write_yaml(root / "ledger" / "tasks" / "DEV-100-01.yaml", {**plan()["dev_tasks"][0], "status": "completed"})


@pytest.mark.parametrize("role", ["dev", "test"])
def test_a_retrofit_feature_is_refused_and_next_gives_no_command(repo, mod, monkeypatch, capsys, role):
    # 依頼文は test_mode: retrofit を扱わないので、「修正の計画」として動かさない
    retrofit(repo)
    write_yaml(analysis_file(repo), {"feature_id": FEATURE, "candidate_behaviors": []})
    planner = Planner(monkeypatch, mod, repo, [qa_plan()])
    assert run_plan(mod, role=role, replace=True) == 1
    assert planner.prompts == [] and planner.fact_prompts == []
    assert "後付けの検証" in capsys.readouterr().err
    row = next_row(repo)
    assert row["cmd"] == "" and "後付けの検証" in row["todo"]


def test_start_guides_to_run_plan(repo, mod, monkeypatch, capsys):
    (repo / "ledger" / "features" / f"{FEATURE}.yaml").unlink()
    patch_ledger(monkeypatch, mod, "_adapter_start_gate", lambda: ("ok", []))
    assert mod.cmd_start(argparse.Namespace(feature_id=FEATURE, by="STK-004", reason=None)) == 0
    assert "run-plan FUNC-100 --role dev" in capsys.readouterr().out


def test_the_analysis_guides_to_the_test_role(repo, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, repo, [{"candidate_behaviors": []}])
    assert mod.cmd_run_test_analysis(argparse.Namespace(feature_id=FEATURE)) == 0
    assert "run-plan FUNC-100 --role test" in capsys.readouterr().out


# --- 周辺 ----------

def test_run_plan_sessions_are_not_counted_as_the_main_session(repo, mod):
    project = Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo))
    project.mkdir(parents=True, exist_ok=True)
    sessions = {"first": "m1", "retry": "m2", "main": "m3"}
    for sid, message_id in sessions.items():
        line = {"timestamp": "2026-10-11T00:00:00+00:00",
                "message": {"id": message_id, "model": "m", "usage": {"input_tokens": 1000 if sid == "main" else 7}}}
        (project / f"{sid}.jsonl").write_text(json.dumps(line), encoding="utf-8")
    write_yaml(repo / "runs" / "reports" / f"plan-{FEATURE}-dev-exec.yaml", {"session_id": "first"})
    write_yaml(repo / "runs" / "reports" / f"plan-{FEATURE}-dev-exec-retry1.yaml", {"session_id": "retry"})
    text = mod._render_cost(FEATURE, None, None)
    row = next(line for line in text.splitlines() if line.startswith("| メインセッション"))
    assert "1,000" in row
    assert "1,007" not in row and "1,014" not in row


def test_through_the_entry_point_the_board_follows_the_import(repo, mod, monkeypatch, capsys):
    Planner(monkeypatch, mod, repo, [plan()])
    monkeypatch.setattr(sys, "argv", ["ledger.py", "run-plan", FEATURE, "--role", "dev"])
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    assert stopped.value.code in (0, None)
    assert imported(repo)
    assert "ボードと進み具合の画面を更新しました" in capsys.readouterr().err


def test_the_command_is_registered_and_refuses_from_the_entry_point(repo):
    seed_feature(repo, status="draft")
    result = subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "run-plan", FEATURE, "--role", "dev"],
                            cwd=repo, capture_output=True, encoding="utf-8", errors="replace")
    assert result.returncode == 1
    assert "着手が記録されていません" in result.stderr


def test_the_entry_point_refuses_inside_a_headless_child(repo):
    # 書き換えるコマンドとして分類されている（計画役の子が、別の計画役を起動できない）
    env = dict(__import__("os").environ, LEDGER_HEADLESS="1")
    result = subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "run-plan", FEATURE, "--role", "dev"],
                            cwd=repo, capture_output=True, encoding="utf-8", errors="replace", env=env)
    assert result.returncode != 0
    assert "着手が記録されていません" not in result.stderr     # 中身の検査より前に止まる
