# テストコードの敵対レビュー（段5a。`test-code-adversary`・`run-test-code-review`・`import-test-code-review`・ゲート）の回帰テスト。
#
# - 報告のSchema：指摘の種類・重大度は固定の語彙。破られる設計の記述とテストコードの箇所を挙げられない指摘は出せない。
# - run-test-code-review：失敗確認の後（verification）の、テスト先行のTest Taskだけ。依頼文は台帳から固定で作る（過去の指摘は入れない）。
# - import-test-code-review：指摘を共通の置き場所に登録し、Test Task単位で周回を数える（上限は設定のとおり・--override）。
# - ゲート（record-gate）：レビューが取り込まれていない・未解決の致命的・重要・確認されていない「採らない」があると、passedにできない。
#   failedにすると、その実行を「試行に数えない」にする（Workerに原因が無い再実行で、max_attemptsを使い切らないため）。
# - import-plan：手順の版3以上では、テスト先行のTest Taskにゲート項目が必須。版2では動かない。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。claudeコマンドは起動しない（driverで差し替える）。
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from conftest import FAKE_POPEN, patch_ledger, seed_fact_check, set_process_version, with_pattern_choice

REAL_ROOT = Path(__file__).resolve().parents[2]

TASK = "TST-100-01"
POINT = f"test_code_adversary:{TASK}"
RULES = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
# 周回の上限は設定から読む（値そのものを確かめるのは test_review_rounds_and_since.py の1本だけ）
LIMIT = RULES["headless_execution"]["max_review_rounds"]
GATE = RULES["test_code_review"]["gate_phrase"] if "test_code_review" in RULES else "（ledger_rules.yamlにtest_code_reviewが無い）"

DRIVER = FAKE_POPEN + textwrap.dedent('''
    import importlib.util, json, os, subprocess, sys
    from pathlib import Path
    root = Path(sys.argv[1])
    spec = importlib.util.spec_from_file_location("ledger_driver", root / "tools" / "ledger.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if cmd and cmd[0] == "claude":
            with open(os.environ["FAKE_PROMPT_LOG"], "a", encoding="utf-8") as f:
                f.write("AGENT=" + cmd[cmd.index("--agent") + 1] + "\\n" + kw.get("input", "") + "\\n=====\\n")
            result = {"is_error": False, "result": "```yaml\\n" + os.environ["FAKE_REPORT"] + "\\n```", "total_cost_usd": 0.1, "num_turns": 3}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result), stderr="")
        return real_run(cmd, **kw)

    subprocess.run = fake_run
    install_fake_popen(fake_run)
    sys.argv = ["ledger.py"] + sys.argv[2:]
    mod.main()
''')

REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 一覧の既定の並びは締切日の昇順とする | 選択 | 2026-10-01 | STK-004 | 個別承認 | 承認済み（2026-10-01・STK-004） | API-999 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 設計の決定待ちの食い違い | STK-004 | 次の工程 | Open（2026-10-07） | FUNC-100 |
"""
DESIGN_PATH = Path("docs/04_Design/02_Detail/処理詳細設計.md")
DESIGN = "# 処理詳細設計\n\n## API-100\n\n当日は日本時間で判定する。空の入力は422とする。\n"
QUOTE = "当日は日本時間で判定する"


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *with_pattern_choice(args)],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def run_fake(root: Path, *args: str, report: str = "") -> subprocess.CompletedProcess:
    env = dict(os.environ, FAKE_REPORT=report, FAKE_PROMPT_LOG=str(root / "prompts.log"))
    return subprocess.run([sys.executable, str(root / "driver.py"), str(root), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace", env=env)


def prompts(root: Path) -> list[str]:
    log = root / "prompts.log"
    return log.read_text(encoding="utf-8").split("\n=====\n")[:-1] if log.exists() else []


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def finding(**overrides) -> dict:
    base = {"kind": "weak_assertion", "severity": "major", "targets": ["UT-100"],
            "summary": "期待結果より緩い断言（日付が出ることしか確かめない）",
            "counterexample": "UTCの日付を返す実装でも、日付が出るので通る",
            "test_refs": [{"file": "tests/test_a.py", "line": 12}],
            "spec_refs": [{"ref": "docs/04_Design/02_Detail/処理詳細設計.md API-100", "quote": QUOTE}]}
    base.update(overrides)
    return base


def report(*findings: dict, task_id: str = TASK) -> dict:
    return {"task_id": task_id, "findings": list(findings) if findings else [finding()]}


def errors(rep: dict) -> list[str]:
    from conftest import load_ledger

    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_tcr")
    return mod.validate_against_schema(rep, "test_code_review_report", "tcr")


# ---------- 報告のSchema ----------

def test_the_rules_define_the_gate_phrase():
    assert "test_code_review" in RULES and RULES["test_code_review"]["gate_phrase"].startswith("テストコードの敵対レビュー")


def test_schema_accepts_a_valid_report_and_an_empty_one():
    assert errors(report()) == []
    assert errors({"task_id": TASK, "findings": []}) == []


@pytest.mark.parametrize("bad", [
    {"kind": "risk"},                                   # 語彙外の種類
    {"severity": "high"},                               # 旧い4段階の語彙
    {"extra": 1},                                       # 未知の項目
    {"test_refs": []},                                  # テストコードの箇所を挙げられない指摘は出せない
    {"spec_refs": []},                                  # 破られる設計の記述を挙げられない指摘は出せない
    {"test_refs": [{"file": "tests/test_a.py"}]},       # 行が無い
    {"targets": []},                                    # 対象のTest Caseが無い
    {"severity": "minor"},                              # 設計との食い違いは致命的か重要になる
])
def test_schema_rejects_a_bad_finding(bad):
    assert errors(report(finding(**bad))) != []


def test_weak_assertion_needs_a_counterexample():
    f = finding()
    del f["counterexample"]
    assert errors(report(f)) != []


@pytest.mark.parametrize("kind", ["weak_assertion", "missing_precondition", "mock_hides_contract", "off_contract",
                                  "diverges_from_case"])
def test_every_kind_in_the_vocabulary_is_accepted(kind):
    assert errors(report(finding(kind=kind))) == []


def test_unverified_needs_only_a_summary_and_may_be_minor():
    assert errors(report({"kind": "unverified", "severity": "minor", "summary": "契約の定義を読めなかった"})) == []


def test_schema_requires_a_test_task_id():
    assert errors(report(task_id="DEV-100-01")) != []


# ---------- 台帳の準備 ----------

@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    # このテストは、手順の版2の動きを見る（版3は、set_process_version で切り替えて見る）。実物の版が上がっても、変わらないように固定する
    set_process_version(tmp_path, 2)
    (tmp_path / "driver.py").write_text(DRIVER, encoding="utf-8")
    run(tmp_path, "init")
    for path, text in ((REGISTER_PATH, REGISTER), (DESIGN_PATH, DESIGN)):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_x_UT_100():\n    assert True\n", encoding="utf-8")
    seed(tmp_path)
    return tmp_path


def seed(root: Path, status: str = "verification") -> None:
    write_yaml(root / "ledger" / "features" / "FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": "executing", "plan_version": 1,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"]})
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", {
        "id": "FU-100-01", "feature_id": "FUNC-100", "name": "当日の判定", "conditions": ["当日は日本時間で判定する"]})
    write_yaml(root / "ledger" / "test_cases" / "UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "時間", "applicability": "applicable",
        "risk_level": "high", "condition": "システム日時を日付の境目（0時台）に固定する", "expected_result": "当日の日付（日本時間）が出る",
        "test_level": "unit"})
    write_yaml(root / "ledger" / "tasks" / f"{TASK}.yaml", {
        "id": TASK, "feature_id": "FUNC-100", "title": "テスト", "objective": "テスト", "status": status,
        "execution_mode": "headless", "test_mode": "test_first", "component": "backend", "functional_units": ["FU-100-01"],
        "allowed_scope": ["tests/test_a.py"], "depends_on": [],
        "checklist": [{"id": f"{TASK}-C01", "description": "テストが実装前に失敗する", "required": True, "verified_by": ["UT-100"]},
                      {"id": f"{TASK}-C02", "description": GATE, "required": True, "verified_by": ["gate"]}]})
    write_yaml(root / "ledger" / "tasks" / "DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "実装", "objective": "当日の判定", "status": "blocked",
        "execution_mode": "headless", "functional_units": ["FU-100-01"], "allowed_scope": ["app/a.py"], "depends_on": [TASK],
        "interface_contract": [{"kind": "function", "path": "app/a.py", "name": "today_in_japan",
                                "signature": "() -> date", "basis": "処理詳細設計 API-100"}],
        "checklist": [{"id": "DEV-100-01-C01", "description": "実装", "required": True, "verified_by": ["UT-100"]}]})
    write_yaml(root / "ledger" / "executions" / f"EXEC-{TASK}-01.yaml", {
        "execution_id": f"EXEC-{TASK}-01", "task_id": TASK, "attempt": 1, "plan_version": 1, "status": "succeeded",
        "started_at": "2026-10-08T00:00:00+09:00"})


def feature(root: Path) -> dict:
    return read_yaml(root / "ledger" / "features" / "FUNC-100.yaml")


def task(root: Path) -> dict:
    return read_yaml(root / "ledger" / "tasks" / f"{TASK}.yaml")


def import_report(root: Path, rep: dict | None = None) -> subprocess.CompletedProcess:
    path = root / "runs" / "reports" / f"test-code-review-{TASK}.yaml"
    write_yaml(path, rep or report())
    return run(root, "import-test-code-review", str(path))


def ids(root: Path, point: str = "test_code_adversary") -> list[str]:
    return sorted(p.stem for p in (root / "ledger" / "review_findings").glob("RVF-*.yaml")
                  if read_yaml(p).get("review_point") == point)


def gate(root: Path, result: str = "passed", *extra: str) -> subprocess.CompletedProcess:
    return run(root, "record-gate", f"{TASK}-C02", "--method", "manual_review", "--source", "メインセッション", "--result", result, *extra)


def evidences(root: Path) -> list[Path]:
    return list((root / "ledger" / "evidence").glob("EVD-*.yaml"))


# ---------- run-test-code-review ----------

def test_run_refuses_a_task_that_has_not_passed_the_failure_check(repo):
    seed(repo, status="ready")
    result = run_fake(repo, "run-test-code-review", TASK)
    assert result.returncode == 1 and "verification" in result.stderr + result.stdout
    assert prompts(repo) == []


@pytest.mark.parametrize("task_id", ["DEV-100-01", "TST-INT-001-01", "TST-999-01"])
def test_run_refuses_what_is_not_a_unit_test_task(repo, task_id):
    result = run_fake(repo, "run-test-code-review", task_id)
    assert result.returncode == 1 and prompts(repo) == []


def test_run_refuses_a_retrofit_test_task(repo):
    t = task(repo)
    t["test_mode"] = "retrofit"
    write_yaml(repo / "ledger" / "tasks" / f"{TASK}.yaml", t)
    assert run_fake(repo, "run-test-code-review", TASK).returncode == 1 and prompts(repo) == []


def test_run_gives_the_agent_the_approved_cases_the_contract_and_the_test_files_only(repo):
    result = run_fake(repo, "run-test-code-review", TASK, report=yaml.safe_dump(report(), allow_unicode=True))
    assert result.returncode == 0, result.stdout + result.stderr
    [prompt] = prompts(repo)
    assert prompt.startswith("AGENT=test-code-adversary")
    for needle in ("UT-100", "システム日時を日付の境目（0時台）に固定する", "当日の日付（日本時間）が出る",   # 承認したTest Case
                   "today_in_japan", "app/a.py",                                                          # 対のDev Taskの契約
                   "tests/test_a.py",                                                                       # 対象のテストファイル
                   "当日は日本時間で判定する"):                                                             # FUの条件・決定の本文
        assert needle in prompt, needle
    assert "RVF-" not in prompt   # 過去の指摘・他のレビューの報告は渡さない
    assert (repo / "runs" / "reports" / f"test-code-review-{TASK}.yaml").exists()


def test_run_gives_the_agent_the_test_code_rules_and_says_how_to_report_a_violation(repo):
    # 実験（FUNC-019）：テストの書き方の規則（.claude/rules/tests.md）が、レビュアーに渡っておらず、規則に反する書き方が実装の後まで見つからなかった
    rules = repo / ".claude" / "rules" / "tests.md"
    rules.parent.mkdir(parents=True)
    rules.write_text("---\npaths:\n  - \"**/tests/**/*.py\"\n---\n\n# テストコードの規則（土台）\n\n- 例外は、モジュールから引く（目印：RULE-MARKER-7）\n",
                     encoding="utf-8")

    assert run_fake(repo, "run-test-code-review", TASK, report=yaml.safe_dump(report(), allow_unicode=True)).returncode == 0
    [prompt] = prompts(repo)

    section = prompt.split("## テストコードの規則")[1].split("\n## ")[0]
    assert "RULE-MARKER-7" in section and ".claude/rules/tests.md" in section
    assert "paths:" not in section                                                # 先頭の設定（どのファイルに読み込むか）は渡さない
    assert "off_contract" in section and "spec_refs" in section                  # 反する箇所の挙げ方
    assert prompt.index("## テストコードの規則") < prompt.index("## 出力")


def test_run_says_so_when_the_rules_file_cannot_be_read_instead_of_leaving_it_out_silently(repo):
    assert not (repo / ".claude" / "rules" / "tests.md").exists()

    assert run_fake(repo, "run-test-code-review", TASK, report=yaml.safe_dump(report(), allow_unicode=True)).returncode == 0
    [prompt] = prompts(repo)

    section = prompt.split("## テストコードの規則")[1].split("\n## ")[0]
    assert "読めませんでした" in section and "unverified" in section


def test_run_rejects_a_report_for_another_task(repo):
    result = run_fake(repo, "run-test-code-review", TASK, report=yaml.safe_dump(report(task_id="TST-100-02"), allow_unicode=True))
    assert result.returncode == 1


# ---------- 実データで見つかった不具合：角括弧のパス・notesの扱い ----------

def load_ledger(root: Path):
    from conftest import load_ledger as _load

    return _load(REAL_ROOT / "tools" / "ledger.py", f"ledger_tcr_{abs(hash(str(root)))}")


def test_test_files_with_square_brackets_in_the_path_are_found(tmp_path, monkeypatch):
    # Next.jsの動的ルート（[loan_id]）は、globで文字クラスと解釈されて何にも一致しなかった（TST-007-06の答え合わせで発見）
    mod = load_ledger(tmp_path)
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)
    for rel in ("src/tests/loans/[loan_id]/detail.test.tsx", "src/tests/a/one.test.tsx", "src/tests/a/two.test.tsx"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("", encoding="utf-8")
    found = mod._task_test_files({"allowed_scope": ["src/tests/loans/[loan_id]/detail.test.tsx", "src/tests/a/*.test.tsx", "src/none/x.ts"]})
    assert found == ["src/tests/a/one.test.tsx", "src/tests/a/two.test.tsx", "src/tests/loans/[loan_id]/detail.test.tsx"]


def test_the_contract_check_also_finds_test_files_with_square_brackets(tmp_path, monkeypatch):
    # 契約の照合（Test Taskのvalidate）も、同じ展開を使う。見つからないと「テストファイルが無い」として飛ばしてしまう
    mod = load_ledger(tmp_path)
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)
    rel = "src/tests/loans/[loan_id]/detail.test.tsx"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text("", encoding="utf-8")
    test_task = {"id": "TST-100-01", "feature_id": "FUNC-100", "allowed_scope": [rel]}
    dev = {"id": "DEV-100-01", "feature_id": "FUNC-100", "depends_on": ["TST-100-01"], "allowed_scope": ["app/a.py"],
           "interface_contract": [{"kind": "module", "path": "app/a.py", "basis": "x"}]}
    patch_ledger(monkeypatch, mod, "_all_entities", lambda kind: [test_task, dev])
    patch_ledger(monkeypatch, mod, "load_test_runner", lambda: {"default_component": "c", "components": {"c": {"cwd": ".", "commands": {
        "test_references": [sys.executable, "-c", "import json; print(json.dumps({'files': []}))"]}}}})
    status, detail = mod._contract_check(test_task)
    assert status == "ok", detail


def test_import_shows_the_notes_so_a_weakness_of_the_test_case_is_not_lost(repo):
    # テストコードより前のTest Case自体の弱さは、notesに書く定義（段3aの扱い）。取り込みで捨てず、メインセッションに見せる
    rep = report()
    rep["notes"] = ["UT-100の固定時刻は、日本時間でもUTCでも同じ日付になる。Test Case自体の弱さのため、段3aの扱いに戻すこと"]
    result = import_report(repo, rep)
    assert result.returncode == 0
    assert "段3aの扱いに戻すこと" in result.stdout and "notes" in result.stdout
    assert feature(repo)["test_code_review_notes"][TASK][0]["notes"] == rep["notes"]


def test_the_agent_definition_tells_it_to_check_every_mock_against_the_design():
    text = (REAL_ROOT / ".claude" / "agents" / "test-code-adversary.md").read_text(encoding="utf-8")
    # 観点の1つとして書くだけでは、実測（#88）で見逃した。観点とは別に、最初にやる手順として書く
    assert "## 最初にやること" in text
    steps = text.split("## 最初にやること")[1].split("\n## ")[0]
    assert "モック・偽物を全部挙げ" in steps and "1つずつ突き合わせ" in steps and "設計の定義" in steps


# ---------- import-test-code-review ----------

def test_import_registers_findings_in_the_common_place_and_counts_the_round(repo):
    result = import_report(repo, report(finding(), {"kind": "unverified", "severity": "minor", "summary": "契約の定義を読めなかった"}))
    assert result.returncode == 0, result.stdout + result.stderr
    registered = [read_yaml(repo / "ledger" / "review_findings" / f"{i}.yaml") for i in ids(repo)]
    assert len(registered) == 2
    first = next(r for r in registered if r["type"] == "weak_assertion")
    assert first["review_point"] == "test_code_adversary" and first["task_id"] == TASK and first["feature_id"] == "FUNC-100"
    assert first["status"] == "open" and first["severity"] == "major"
    assert feature(repo)["review_rounds"][POINT] == 1


@pytest.mark.parametrize("findings", [[], [finding()]])
def test_import_records_which_revision_was_reviewed_even_for_an_empty_report(repo, findings):
    # cycle が、同じ版のテストコードを二度レビューしないための記録（6d の順7b の B2）。指摘0件の報告は imported_reports に残らないので、
    # Task の側に、取り込んだ時点の枝の先頭を残す。git の作業ツリーでないときは、枝の先頭が分からないので null（cycle はレビュー済みと見なさない）
    result = import_report(repo, {"task_id": TASK, "findings": findings})   # report() は、指摘を渡さないと1件足すので使わない
    assert result.returncode == 0, result.stdout + result.stderr
    record = task(repo)["test_code_review"]
    assert record["reviewed_revision"] is None and record["findings"] == len(findings) and record["reviewed_at"]


def test_import_records_the_head_of_the_task_branch(repo):
    for args in (["init", "-q", "-b", "master"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"],
                 ["branch", f"feature/{TASK}"]):
        assert subprocess.run(["git", *args], cwd=repo, capture_output=True).returncode == 0
    head = subprocess.run(["git", "rev-parse", f"feature/{TASK}"], cwd=repo, capture_output=True, encoding="utf-8").stdout.strip()
    assert import_report(repo, report()).returncode == 0
    assert task(repo)["test_code_review"]["reviewed_revision"] == head


def test_import_marks_a_quote_that_is_not_in_the_source(repo):
    bad = finding(spec_refs=[{"ref": "docs/04_Design/02_Detail/処理詳細設計.md API-100", "quote": "存在しない文言"}])
    assert import_report(repo, report(bad)).returncode == 0
    rf = read_yaml(repo / "ledger" / "review_findings" / f"{ids(repo)[0]}.yaml")
    assert rf.get("quote_not_found") is True


def test_import_refuses_a_task_that_is_not_waiting_in_verification(repo):
    seed(repo, status="running")
    result = import_report(repo)
    assert result.returncode == 1 and ids(repo) == []


def test_import_refuses_a_report_that_does_not_match_the_schema(repo):
    result = import_report(repo, report(finding(severity="high")))
    assert result.returncode == 1 and ids(repo) == []


def test_the_round_after_the_limit_is_stopped_unless_a_person_overrides(repo):
    for n in range(LIMIT):   # 周ごとに別の指摘（同じ中身の報告の2回目は、取り込み済みとして周回を数えない）
        assert import_report(repo, report(finding(summary=f"{n + 1}周目の指摘：日付が出ることしか確かめない"))).returncode == 0
    stopped = run_fake(repo, "run-test-code-review", TASK, report=yaml.safe_dump(report(), allow_unicode=True))
    assert stopped.returncode == 1 and "周回の上限" in stopped.stderr + stopped.stdout and prompts(repo) == []
    assert run_fake(repo, "run-test-code-review", TASK, "--override").returncode == 1        # --by・--reasonが無い
    ok = run_fake(repo, "run-test-code-review", TASK, "--override", "--by", "STK-004", "--reason", "テストの前提を直したため",
                  report=yaml.safe_dump(report(), allow_unicode=True))
    assert ok.returncode == 0 and len(prompts(repo)) == 1
    assert any(o["point"] == POINT for o in feature(repo)["review_overrides"])


def test_the_last_round_below_the_limit_is_not_stopped(repo):
    for n in range(LIMIT - 1):
        assert import_report(repo, report(finding(summary=f"{n + 1}周目の指摘：日付が出ることしか確かめない"))).returncode == 0
    run_ok = run_fake(repo, "run-test-code-review", TASK, report=yaml.safe_dump(report(), allow_unicode=True))
    assert "周回の上限" not in run_ok.stderr + run_ok.stdout and len(prompts(repo)) == 1


def test_rounds_are_counted_per_test_task(repo):
    import_report(repo)
    assert list(feature(repo)["review_rounds"]) == [POINT]


# ---------- 仕分け ----------

def test_triage_accepts_fix_test_code_for_these_findings_only(repo):
    import_report(repo)
    rid = ids(repo)[0]
    seed_fact_check(repo, rid)
    assert run(repo, "triage-adversary", rid, "--action", "fix_test_code", "--reason", "断言を期待結果どおりに直す").returncode == 0
    assert read_yaml(repo / "ledger" / "review_findings" / f"{rid}.yaml")["triage"]["action"] == "fix_test_code"
    # 計画の敵対検証の指摘には使えない（テスト設計を直す場合は fix_test_design）
    write_yaml(repo / "ledger" / "review_findings" / "RVF-900.yaml", {
        "id": "RVF-900", "feature_id": "FUNC-100", "review_point": "plan_adversary", "status": "open", "type": "spec_gap",
        "severity": "major", "description": "x"})
    seed_fact_check(repo, "RVF-900")                                   # 事実確認が無いことで拒まれたのではないことを確かめるため
    refused = run(repo, "triage-adversary", "RVF-900", "--action", "fix_test_code", "--reason", "x")
    assert refused.returncode == 1 and "fix_test_code" in refused.stderr


def test_a_rejected_major_finding_waits_for_the_check_like_the_plan_adversary(repo):
    import_report(repo)
    rid = ids(repo)[0]
    reason = "手順1：該当箇所を読んだ。引用「" + QUOTE + "」は断言に反映されている"
    seed_fact_check(repo, rid, "holds")   # 事実確認と逆の向きの reject：仕分けの後の確認が残る
    assert run(repo, "triage-adversary", rid, "--action", "reject", "--reason", reason).returncode == 0
    assert read_yaml(repo / "ledger" / "review_findings" / f"{rid}.yaml")["reject_check"] == "pending"
    checked = run_fake(repo, "verify-rejects", "FUNC-100", report=yaml.safe_dump(
        {"feature_id": "FUNC-100", "results": [{"finding_id": rid, "verdict": "finding_is_wrong", "evidence": "断言は期待結果と一致する"}]},
        allow_unicode=True))
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert read_yaml(repo / "ledger" / "review_findings" / f"{rid}.yaml")["reject_check"] == "confirmed"


# ---------- ゲート（record-gate） ----------

def test_the_gate_cannot_pass_before_the_review_was_imported(repo):
    result = gate(repo)
    assert result.returncode == 1 and "取り込" in result.stdout + result.stderr
    assert evidences(repo) == [] and task(repo)["status"] == "verification"


def test_the_gate_cannot_pass_with_an_unresolved_critical_or_major_finding(repo):
    import_report(repo)
    rid = ids(repo)[0]
    result = gate(repo)
    assert result.returncode == 1 and rid in result.stdout + result.stderr
    assert evidences(repo) == [] and task(repo)["status"] == "verification"


def test_the_gate_cannot_pass_while_a_rejection_is_unchecked(repo):
    import_report(repo)
    rid = ids(repo)[0]
    seed_fact_check(repo, rid, "cannot_tell")
    assert run(repo, "triage-adversary", rid, "--action", "reject", "--reason", "手順1：読んだ。引用は断言に反映されている").returncode == 0
    result = gate(repo)
    assert result.returncode == 1 and rid in result.stdout + result.stderr and evidences(repo) == []


def test_the_gate_passes_when_the_findings_are_resolved(repo):
    import_report(repo)
    rid = ids(repo)[0]
    assert run(repo, "resolve-finding", rid, "--resolution", "断言を期待結果どおりに直した（TST-100-01の再実行）").returncode == 0
    result = gate(repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(evidences(repo)) == 1


def test_a_minor_or_unverified_finding_does_not_stop_the_gate(repo):
    assert import_report(repo, report({"kind": "unverified", "severity": "minor", "summary": "契約の定義を読めなかった"})).returncode == 0
    assert gate(repo).returncode == 0


def test_a_major_finding_can_be_accepted_only_with_a_registered_tbd(repo):
    import_report(repo)
    rid = ids(repo)[0]
    by = ("--by", "STK-004")
    assert gate(repo, "passed", "--accept-major", rid, *by).returncode == 1                       # 受け入れの根拠が無い
    assert gate(repo, "passed", "--accept-major", rid, "--accept-major-ref", "TBD-999", *by).returncode == 1   # 未登録
    assert gate(repo, "passed", "--accept-major", rid, "--accept-major-ref", "TBD-001").returncode == 1        # 判断者が無い
    assert evidences(repo) == []
    result = gate(repo, "passed", "--accept-major", rid, "--accept-major-ref", "TBD-001", *by)
    assert result.returncode == 0, result.stdout + result.stderr
    accepted = read_yaml(repo / "ledger" / "review_findings" / f"{rid}.yaml")
    assert accepted["status"] == "accepted" and accepted["accepted_by"] == "STK-004" and accepted["accepted_ref"] == "TBD-001"


def test_failing_the_gate_fails_the_task_and_does_not_count_the_run_as_an_attempt(repo):
    import_report(repo)
    result = gate(repo, "failed")
    assert result.returncode == 1
    assert task(repo)["status"] == "failed"
    execution = read_yaml(repo / "ledger" / "executions" / f"EXEC-{TASK}-01.yaml")
    assert execution["excluded_from_attempts"] is True


def test_failing_another_gate_still_counts_the_run(repo):
    t = task(repo)
    t["checklist"][1]["description"] = "`code-review`（medium）で指摘が解消されている"
    write_yaml(repo / "ledger" / "tasks" / f"{TASK}.yaml", t)
    assert gate(repo, "failed").returncode == 1
    assert "excluded_from_attempts" not in read_yaml(repo / "ledger" / "executions" / f"EXEC-{TASK}-01.yaml")


def test_the_excluded_run_is_not_counted_but_others_are():
    from conftest import load_ledger

    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_tcr2")
    runs = [{"status": "failed", "excluded_from_attempts": True}, {"status": "failed"}, {"status": "cancelled"}]
    assert mod._count_attempts(runs) == 1
    assert mod.validate_against_schema(
        {"execution_id": "EXEC-TST-100-01-01", "task_id": TASK, "attempt": 1, "plan_version": 1, "status": "failed",
         "started_at": "2026-10-08T00:00:00+09:00", "excluded_from_attempts": True}, "execution", "e") == []


# ---------- import-plan：手順の版3から、ゲート項目が必須 ----------

def plan(root: Path, *, gate_item: bool, test_mode: str = "test_first", tst_id: str = "TST-200-01") -> Path:
    checklist = [{"id": f"{tst_id}-C01", "description": "確認", "required": True, "verified_by": ["UT-200"]}]
    if gate_item:
        checklist.append({"id": f"{tst_id}-C02", "description": GATE, "required": True, "verified_by": ["gate"]})
    data = {
        "feature_id": "FUNC-200",
        "functional_units": [{"id": "FU-200-01", "feature_id": "FUNC-200", "name": "貸出", "objective": "テスト用", "inputs": [],
                              "preconditions": [], "behaviors": ["b"], "outputs": [], "conditions": [], "errors": [],
                              "side_effects": [], "security_notes": [], "depends_on": [], "source_requirements": ["REQ-001"],
                              "acceptance_criteria": []}],
        "test_cases": [{"id": "UT-200", "functional_unit_id": "FU-200-01", "viewpoint": "正常系", "applicability": "applicable",
                        "risk_level": "medium", "generation_reason": "テスト用", "test_level": "unit",
                        "condition": "条件", "expected_result": "期待結果"}],
        "dev_tasks": [{"id": "DEV-200-01", "feature_id": "FUNC-200", "functional_units": ["FU-200-01"], "title": "実装",
                       "objective": "テスト用", "status": "draft", "execution_mode": "headless", "component": "backend",
                       "depends_on": [tst_id], "allowed_scope": ["dummy.py"],
                       "checklist": [{"id": "DEV-200-01-C01", "description": "確認", "required": True, "verified_by": ["UT-200"]}],
                       "completion_checks": []}],
        "test_tasks": [{"id": tst_id, "feature_id": "FUNC-200", "functional_units": ["FU-200-01"], "title": "テスト",
                        "objective": "テスト用", "status": "draft", "execution_mode": "headless", "test_mode": test_mode,
                        "component": "backend", "depends_on": [], "allowed_scope": ["dummy_test.py"],
                        "checklist": checklist, "completion_checks": ["test_collection"]}],
        "open_questions": [],
    }
    path = root / "plan200.yaml"
    write_yaml(path, data)
    return path


@pytest.fixture()
def plan_repo(repo):
    write_yaml(repo / "ledger" / "features" / "FUNC-200.yaml", {
        "feature_id": "FUNC-200", "title": "計画", "status": "planning", "plan_version": 1,
        "source_requirements": [], "functional_units": []})
    return repo


def test_version_two_does_not_require_the_gate_item(plan_repo):
    assert run(plan_repo, "import-plan", str(plan(plan_repo, gate_item=False))).returncode == 0


def test_version_three_requires_the_gate_item_and_shows_the_exact_phrase(plan_repo):
    set_process_version(plan_repo, 3)
    result = run(plan_repo, "import-plan", str(plan(plan_repo, gate_item=False)))
    assert result.returncode == 1
    assert "TST-200-01" in result.stdout + result.stderr and GATE in result.stdout + result.stderr
    assert not (plan_repo / "ledger" / "tasks" / "TST-200-01.yaml").exists()


def test_version_three_accepts_a_plan_with_the_gate_item(plan_repo):
    set_process_version(plan_repo, 3)
    result = run(plan_repo, "import-plan", str(plan(plan_repo, gate_item=True)))
    assert result.returncode == 0, result.stdout + result.stderr


def test_version_three_does_not_require_it_for_a_retrofit_test_task(plan_repo):
    set_process_version(plan_repo, 3)
    assert run(plan_repo, "import-plan", str(plan(plan_repo, gate_item=False, test_mode="retrofit"))).returncode == 0


# ---------- テストコードの敵対レビューの指摘を、再実行のtesterに渡す ----------
# 実験（FUNC-016）：不合格のあと、testerを再実行しても、依頼文に指摘が入らず、何を直すのか分からなかった。

def _pack(repo, agent="tester"):
    from conftest import load_ledger

    mod = load_ledger(repo / "tools" / "ledger.py", f"ledger_pack_{abs(hash(str(repo)))}")
    t = mod.load_entity("task", TASK)
    fus = [mod.load_entity("functional_unit", i) for i in t["functional_units"]]
    cases = [mod.load_entity("test_case", "UT-100")]
    return mod._build_context_pack(t, fus, agent, cases)


def _triaged_finding(repo, action: str, status: str = "open") -> str:
    assert import_report(repo).returncode == 0
    rvf = ids(repo)[-1]
    path = repo / "ledger" / "review_findings" / f"{rvf}.yaml"
    d = read_yaml(path)
    d["triage"] = {"action": action, "reason": "確認済み"}
    d["status"] = status
    write_yaml(path, d)
    return rvf


def test_the_retry_prompt_gives_the_tester_the_open_findings_to_fix(repo):
    rvf = _triaged_finding(repo, "fix_test_code")
    prompt = _pack(repo)
    section = prompt.split("## テストコードの敵対レビューの指摘（直す）")[1].split("\n## ")[0]
    assert rvf in section
    assert "UTCの日付を返す実装でも、日付が出るので通る" in section      # 反例
    assert "期待結果より緩い断言" in section                          # 要約
    assert "tests/test_a.py" in section                                # 場所


def test_no_findings_section_when_there_is_nothing_to_fix(repo):
    assert "## テストコードの敵対レビューの指摘" not in _pack(repo)
    _triaged_finding(repo, "reject")                                    # 採らない指摘は渡さない
    assert "## テストコードの敵対レビューの指摘" not in _pack(repo)


def test_resolved_findings_are_not_given_again(repo):
    _triaged_finding(repo, "fix_test_code", status="resolved")
    assert "## テストコードの敵対レビューの指摘" not in _pack(repo)


def test_the_dev_worker_never_gets_the_test_findings(repo):
    _triaged_finding(repo, "fix_test_code")
    assert "## テストコードの敵対レビューの指摘" not in _pack(repo, agent="dev-worker")


def test_the_tester_prompt_names_the_status_for_gate_items(repo):
    # 実験（FUNC-016）：testerが、ゲート項目に not_verified という語彙にない状態を書き、報告が検査で拒否された
    prompt = _pack(repo)
    assert "verified_by: [gate]" in prompt and "not_applicable" in prompt.split("verified_by: [gate]")[1][:200]
