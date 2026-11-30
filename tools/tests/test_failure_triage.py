# 手順の版3：単体テストの失敗の仕分け（AV-09 区切り③）。
#
# - `record-failure`を、単体のTest Case（UT-*）にも使う。分類は6つ（実装のずれ＝product_defect、テストのずれ＝test_defect、契約の不足＝contract_gap、
#   設計の不足・矛盾＝design_gap、環境問題＝environment、テスト側の静的検査＝test_static）。結合テストは、今までの3つのまま。
# - 試行（max_attempts）に数えるのは、実装のずれのときだけ。他の仕分けは、直前の実行を「試行に数えない」にする。
# - テストのずれ・契約の不足・設計の不足は、`run-failure-review`（fact-checkerがヘッドレスで、結論を伏せて仕分ける）で確認してから戻し先へ進む。
#   一致すれば確認済み、食い違えば人が決める（`record-failure --final`）。
# - 実装のずれの仕分けに、設計の記述と観察された振る舞いを付けると、次の実行の依頼文（版3）に、テストの中身を含めずに渡す。
import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from conftest import FAKE_POPEN, with_pattern_choice

REAL_ROOT = Path(__file__).resolve().parents[2]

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
            Path(os.environ["FAKE_LOG"]).write_text(json.dumps({"cmd": cmd, "prompt": kw.get("input", "")}, ensure_ascii=False), encoding="utf-8")
            result = {"is_error": False, "result": Path(os.environ["FAKE_RESULT"]).read_text(encoding="utf-8"),
                      "total_cost_usd": 0.1, "num_turns": 3, "session_id": "s-1"}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result), stderr="")
        return real_run(cmd, **kw)

    subprocess.run = fake_run
    install_fake_popen(fake_run)
    sys.argv = ["ledger.py"] + sys.argv[2:]
    mod.main()
''')

FAKE_TEST_RUN = textwrap.dedent('''
    import sys
    from pathlib import Path
    Path(sys.argv[1]).write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_today_UT_100"><failure message="x"/></testcase></testsuite>', encoding="utf-8")
    print("FAILED tests/test_a.py::test_today_UT_100 - AssertionError: assert None == date(2026, 1, 1)")
    sys.exit(1)
''')


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace")


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_yaml(root: Path, rel: str, data: dict) -> None:
    write(root, rel, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def read_yaml(root: Path, rel: str) -> dict:
    return yaml.safe_load((root / rel).read_text(encoding="utf-8"))


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path
    (root / "tools").mkdir()
    from conftest import copy_agents, copy_tools

    copy_tools(root / "tools")
    copy_agents(root, "dev-worker", "fact-checker")
    # run の前の環境の確認は、commands から導いた項目を、この判定で確かめる（無いと「判定が無い」で止まる。本物のコピーには必ずある）
    (root / ".claude" / "hooks").mkdir(parents=True)
    shutil.copy(REAL_ROOT / ".claude" / "hooks" / "check_environment.py", root / ".claude" / "hooks" / "check_environment.py")
    write(root, "driver.py", DRIVER)
    write(root, "src/backend/fake_test_run.py", FAKE_TEST_RUN)
    write_yaml(root, "project_scope.yaml", {
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"default_component": "backend", "components": {"backend": {"cwd": "src/backend", "commands": {
            "unit_test": [sys.executable, "fake_test_run.py", "{junit}"]}}}}})
    write(root, ".gitignore", "runs/\n__pycache__/\ndriver.py\nprompts.log\nreview.log\nreview_result.txt\nresult.txt\n")
    git(root, "init", "-q", "-b", "main")
    assert subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "init"], cwd=root, capture_output=True).returncode == 0
    write_yaml(root, "ledger/features/FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "t", "status": "executing", "plan_version": 1, "process_version": 3,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"]})
    write_yaml(root, "ledger/functional_units/FU-100-01.yaml", {
        "id": "FU-100-01", "feature_id": "FUNC-100", "name": "貸出", "source_decisions": ["DEC-001"], "conditions": ["当日を基準にする"]})
    write_yaml(root, "ledger/test_cases/UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "時間", "applicability": "applicable", "risk_level": "high",
        "condition": "システム日時を日付の境目に固定する", "expected_result": "当日の日付が出る", "test_level": "unit", "decision_refs": ["DEC-001"],
        "execution_result": "failed"})
    write_yaml(root, "ledger/tasks/TST-100-01.yaml", {
        "id": "TST-100-01", "feature_id": "FUNC-100", "title": "テスト", "objective": "テスト", "status": "completed", "execution_mode": "headless",
        "test_mode": "test_first", "functional_units": ["FU-100-01"], "allowed_scope": ["src/backend/tests/test_a.py"],
        "checklist": [{"id": "TST-100-01-C01", "description": "UT-100を実装前に失敗させる", "required": True, "verified_by": ["UT-100"]}]})
    write_yaml(root, "ledger/tasks/DEV-100-01.yaml", {
        "id": "DEV-100-01", "feature_id": "FUNC-100", "title": "実装", "objective": "当日の判定", "status": "failed", "execution_mode": "headless",
        "component": "backend", "functional_units": ["FU-100-01"], "depends_on": ["TST-100-01"], "allowed_scope": ["src/backend/app/a.py"],
        "protected_paths": ["src/backend/tests/test_a.py"], "completion_checks": ["unit_test"],
        "checklist": [{"id": "DEV-100-01-C01", "description": "当日を日本時間で返す", "required": True, "verified_by": ["UT-100"]}]})
    write_yaml(root, "ledger/executions/EXEC-DEV-100-01-01.yaml", {
        "execution_id": "EXEC-DEV-100-01-01", "task_id": "DEV-100-01", "attempt": 1, "plan_version": 1, "status": "failed",
        "started_at": "2026-10-01T00:00:00+09:00"})
    write(root, "src/backend/app/a.py", "def today_in_japan():\n    return None\n")
    write(root, "src/backend/tests/test_a.py", "def test_today_UT_100():\n    assert today_in_japan() == date(2026, 1, 1)\n")
    write(root, "docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md",
          "# 未決事項・意思決定管理表\n\n## 意思決定\n\n| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |\n|---|---|---|---|---|---|---|---|\n"
          "| DEC-001 | 当日は日本時間で判定する | 設計 | 2026-10-01 | STK-004 | 個別承認 | 承認済み（2026-10-01・STK-004） | API-100 |\n\n## 未決事項\n\n| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |\n|---|---|---|---|---|---|\n")
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "-m", "base").returncode == 0
    return root


def cli(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    import os
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *with_pattern_choice(args)], cwd=root, capture_output=True, encoding="utf-8",
                          errors="replace", env={**os.environ, "PYTHONUTF8": "1", **(env or {})})


def record(root: Path, cls: str, *extra: str) -> subprocess.CompletedProcess:
    return cli(root, "record-failure", "UT-100", "--class", cls, "--note", "理由", "--by", "main-session", *extra)


def execution(root: Path) -> dict:
    return read_yaml(root, "ledger/executions/EXEC-DEV-100-01-01.yaml")


# ---------- 記録：6つの分類 ----------

@pytest.mark.parametrize("cls", ["product_defect", "test_defect", "contract_gap", "design_gap", "environment", "test_static"])
def test_a_unit_failure_can_be_recorded_in_each_of_the_six_classes(repo, cls):
    r = record(repo, cls)
    assert r.returncode == 0, r.stderr
    assert read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]["class"] == cls


def test_an_unknown_class_is_refused_and_lists_the_six(repo):
    r = record(repo, "whatever")
    assert r.returncode == 1
    for cls in ("product_defect", "test_defect", "contract_gap", "design_gap", "environment", "test_static"):
        assert cls in r.stderr


def test_the_integration_tests_keep_their_three_classes(repo):
    # 結合テストのIT-*は、今までの3分類のまま（新しい3つは、単体だけ）
    from conftest import load_ledger

    mod = load_ledger(repo / "tools" / "ledger.py", "ledger_cls")
    assert set(mod._INTEGRATION_FAILURE_CLASSES) == {"product_defect", "test_defect", "environment"}
    assert set(mod._FAILURE_CLASSES) == {"product_defect", "test_defect", "contract_gap", "design_gap", "environment", "test_static"}


def test_an_unknown_test_case_is_refused(repo):
    r = cli(repo, "record-failure", "UT-999", "--class", "product_defect", "--note", "x", "--by", "m")
    assert r.returncode == 1


# ---------- 試行の数え方：実装のずれだけ数える ----------

def test_only_an_implementation_deviation_counts_as_an_attempt(repo):
    assert record(repo, "product_defect").returncode == 0
    assert not execution(repo).get("excluded_from_attempts")


@pytest.mark.parametrize("cls", ["test_defect", "contract_gap", "design_gap", "environment", "test_static"])
def test_the_other_classes_do_not_count_as_an_attempt(repo, cls):
    r = record(repo, cls)
    assert r.returncode == 0, r.stderr
    ex = execution(repo)
    assert ex["excluded_from_attempts"] is True
    assert cls in ex.get("excluded_reason", "")
    assert "試行" in r.stdout


def test_recording_again_does_not_exclude_an_older_execution(repo):
    # 実行が2回あるとき、数えないにするのは、直前（最新）の実行だけ
    write_yaml(repo, "ledger/executions/EXEC-DEV-100-01-02.yaml", {
        "execution_id": "EXEC-DEV-100-01-02", "task_id": "DEV-100-01", "attempt": 2, "plan_version": 1, "status": "failed",
        "started_at": "2026-10-02T00:00:00+09:00"})
    assert record(repo, "environment").returncode == 0
    assert not execution(repo).get("excluded_from_attempts")
    assert read_yaml(repo, "ledger/executions/EXEC-DEV-100-01-02.yaml")["excluded_from_attempts"] is True


# ---------- 確認が要る分類 ----------

@pytest.mark.parametrize("cls", ["test_defect", "contract_gap", "design_gap"])
def test_these_classes_wait_for_the_failure_review(repo, cls):
    assert record(repo, cls).returncode == 0
    assert read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]["review"] == {"status": "pending"}


@pytest.mark.parametrize("cls", ["product_defect", "environment", "test_static"])
def test_these_classes_need_no_failure_review(repo, cls):
    assert record(repo, cls).returncode == 0
    assert "review" not in read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]


def test_an_implementation_deviation_keeps_the_design_statement_and_the_observed_behavior(repo):
    r = record(repo, "product_defect", "--design", "当日は日本時間で判定する（DEC-001）", "--observed", "Noneが返る")
    assert r.returncode == 0, r.stderr
    failure = read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]
    assert failure["design"] == "当日は日本時間で判定する（DEC-001）" and failure["observed"] == "Noneが返る"


# ---------- 次の実行の依頼文：設計の記述と観察された振る舞い（テストの中身は渡さない） ----------

def retry_prompt(repo: Path) -> str:
    """失敗を記録した後、Dev Taskを実行し直したときに、Workerへ渡す依頼文。"""
    task = read_yaml(repo, "ledger/tasks/DEV-100-01.yaml")
    task["status"] = "ready"
    write_yaml(repo, "ledger/tasks/DEV-100-01.yaml", task)
    git(repo, "add", "-A")
    assert git(repo, "commit", "-qm", "ready").returncode == 0
    write(repo, "result.txt", "done")
    r = run_driver(repo, "run", "DEV-100-01", env={"FAKE_LOG": str(repo / "prompts.log"), "FAKE_RESULT": str(repo / "result.txt")})
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    return json.loads((repo / "prompts.log").read_text(encoding="utf-8"))["prompt"]


def test_the_retry_prompt_carries_the_design_and_the_observed_behavior_but_not_the_test(repo):
    assert record(repo, "product_defect", "--design", "当日は日本時間で判定する（DEC-001）", "--observed", "Noneが返る").returncode == 0
    text = retry_prompt(repo)
    assert "## 前回の失敗" in text
    section = text.split("## 前回の失敗")[1].split("\n## ")[0]
    assert "当日は日本時間で判定する（DEC-001）" in section and "Noneが返る" in section
    assert "UT-100" not in section and "assert" not in section and "test_a.py" not in section


def test_no_retry_section_without_a_recorded_deviation(repo):
    assert record(repo, "environment").returncode == 0
    assert "## 前回の失敗" not in retry_prompt(repo)


# ---------- run-failure-review：結論を伏せて、仕分けさせる ----------

REVIEW_YAML = textwrap.dedent('''
    確認しました。
    ```yaml
    test_case_id: UT-100
    class: {cls}
    summary: テストは、設計（当日は日本時間で判定する）と違う日付を期待している
    observed: 実装は、日本時間の当日を返さずNoneを返す
    spec_refs:
      - ref: DEC-001
        quote: 当日は日本時間で判定する
    ```
''')


def run_driver(repo: Path, *args: str, env: dict) -> subprocess.CompletedProcess:
    import os
    return subprocess.run([sys.executable, str(repo / "driver.py"), str(repo), *args], cwd=repo, capture_output=True, encoding="utf-8",
                          errors="replace", env={**os.environ, "PYTHONUTF8": "1", **env})


def review_via_driver(repo: Path, cls: str, *args: str) -> subprocess.CompletedProcess:
    write(repo, "review_result.txt", REVIEW_YAML.format(cls=cls))
    return run_driver(repo, "run-failure-review", "UT-100", *args,
                      env={"FAKE_LOG": str(repo / "review.log"), "FAKE_RESULT": str(repo / "review_result.txt")})


def test_the_review_is_refused_for_a_class_that_needs_no_review(repo):
    assert record(repo, "product_defect").returncode == 0
    r = review_via_driver(repo, "test_defect")
    assert r.returncode == 1 and "対象" in r.stderr


def test_the_review_is_refused_without_a_recorded_failure(repo):
    r = review_via_driver(repo, "test_defect")
    assert r.returncode == 1


def test_the_review_prompt_hides_the_conclusion_and_gives_the_facts(repo):
    assert record(repo, "test_defect", "--fix", "TST-100-01で直す").returncode == 0
    # 記録の理由を、目印になる文にして、依頼文に出ないことを確かめる
    tc = read_yaml(repo, "ledger/test_cases/UT-100.yaml")
    tc["failure"]["note"] = "目印の理由：テストが古い"
    write_yaml(repo, "ledger/test_cases/UT-100.yaml", tc)
    r = review_via_driver(repo, "test_defect")
    assert r.returncode == 0, r.stderr
    prompt = json.loads((repo / "review.log").read_text(encoding="utf-8"))["prompt"]
    assert "目印の理由" not in prompt and "TST-100-01で直す" not in prompt and "test_defect" not in prompt.split("## 出力")[0]
    assert "システム日時を日付の境目に固定する" in prompt              # Test Case
    assert "src/backend/tests/test_a.py" in prompt and "src/backend/app/a.py" in prompt   # 読むファイル
    assert "AssertionError: assert None == date(2026, 1, 1)" in prompt   # 再実行の出力（ledger.pyが実行したもの）
    assert "当日は日本時間で判定する" in prompt                            # 決定の本文
    assert "テストは実行しない" in prompt
    for cls in ("product_defect", "test_defect", "contract_gap", "design_gap", "environment", "test_static"):
        assert cls in prompt.split("## 出力")[1]                           # 出力の語彙は、固定で書く


def test_the_review_prompt_gives_the_interface_contract(repo):
    # 実験：契約を渡さなかったため、「テストが契約の名前を使い、実装が設計の名前を使った」食い違い（契約の不足）を、
    # テストのずれと仕分けた。契約と設計を照らせるよう、対のDev Taskの接点の契約を渡す
    dev = read_yaml(repo, "ledger/tasks/DEV-100-01.yaml")
    dev["interface_contract"] = [{"kind": "function", "path": "src/backend/app/a.py", "name": "today_in_japan", "signature": "() -> date",
                                  "basis": "処理詳細設計 API-100"}]
    write_yaml(repo, "ledger/tasks/DEV-100-01.yaml", dev)
    git(repo, "commit", "-qam", "contract")
    assert record(repo, "test_defect").returncode == 0
    assert review_via_driver(repo, "test_defect").returncode == 0
    prompt = json.loads((repo / "review.log").read_text(encoding="utf-8"))["prompt"]
    section = prompt.split("## 接点の契約")[1].split("\n## ")[0]
    assert "today_in_japan" in section and "() -> date" in section
    assert "契約" in prompt.split("## 出力")[1] and "contract_gap" in prompt.split("## 出力")[1]


def test_the_review_prompt_asks_for_text_values_that_survive_colons_and_quotes(repo):
    # 実験：investigatorが、observedに「…: ''」（コロンと空白）を含む文を、引用符なしで書き、YAMLとして読み込めなかった（答えは正しかった）。
    # 文章の値は、ブロック（|）で書く形を、依頼文の見本にする
    assert record(repo, "test_defect").returncode == 0
    assert review_via_driver(repo, "test_defect").returncode == 0
    output = json.loads((repo / "review.log").read_text(encoding="utf-8"))["prompt"].split("## 出力")[1]
    for key in ("summary: |", "observed: |", "quote: |"):
        assert key in output, key
    assert "コロン" in output and "ブロック" in output


def test_the_review_report_is_saved_and_checked_against_the_schema(repo):
    assert record(repo, "test_defect").returncode == 0
    r = review_via_driver(repo, "test_defect")
    assert r.returncode == 0, r.stderr
    saved = read_yaml(repo, "runs/reports/failure-review-UT-100.yaml")
    assert saved["class"] == "test_defect" and saved["test_case_id"] == "UT-100"
    bad = review_via_driver(repo, "not_a_class")
    assert bad.returncode == 1
    assert (repo / "runs/reports/failure-review-UT-100.invalid.yaml").exists()


def test_importing_a_matching_review_marks_the_failure_as_confirmed(repo):
    assert record(repo, "test_defect").returncode == 0
    assert review_via_driver(repo, "test_defect").returncode == 0
    r = cli(repo, "import-failure-review", "runs/reports/failure-review-UT-100.yaml")
    assert r.returncode == 0, r.stderr
    review_record = read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]["review"]
    assert review_record["status"] == "agreed" and review_record["class"] == "test_defect"


def test_importing_a_different_review_leaves_the_decision_to_the_user(repo):
    assert record(repo, "test_defect").returncode == 0
    assert review_via_driver(repo, "product_defect").returncode == 0
    r = cli(repo, "import-failure-review", "runs/reports/failure-review-UT-100.yaml")
    assert r.returncode == 0, r.stderr
    failure = read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]
    assert failure["class"] == "test_defect"                         # 仕分けは変えない
    assert failure["review"]["status"] == "disagreed" and failure["review"]["class"] == "product_defect"
    assert "ユーザー" in r.stdout


def test_the_user_decides_after_a_disagreement_with_final(repo):
    assert record(repo, "test_defect").returncode == 0
    assert review_via_driver(repo, "product_defect").returncode == 0
    assert cli(repo, "import-failure-review", "runs/reports/failure-review-UT-100.yaml").returncode == 0
    r = cli(repo, "record-failure", "UT-100", "--class", "product_defect", "--note", "確認の指摘どおり、実装が違う", "--by", "STK-004", "--final")
    assert r.returncode == 0, r.stderr
    tc = read_yaml(repo, "ledger/test_cases/UT-100.yaml")
    failure = tc["failure"]
    assert failure["class"] == "product_defect"
    assert failure["review"]["status"] == "decided_by_user" and failure["review"]["decided_by"] == "STK-004"
    assert not tc.get("failure_history")                           # 同じ失敗の仕分けの決定は、新しい失敗として履歴に積まない


def test_a_second_failure_before_a_pass_keeps_the_first_in_the_history(repo):
    # 合格をはさまない次の失敗で、前の記録を消さない（同じテストが同じ分類で続いた回数を stop-stats が数える。6d の 3b）
    assert record(repo, "test_defect").returncode == 0
    first = read_yaml(repo, "ledger/test_cases/UT-100.yaml")["failure"]
    assert record(repo, "product_defect").returncode == 0
    tc = read_yaml(repo, "ledger/test_cases/UT-100.yaml")
    assert tc["failure"]["class"] == "product_defect"
    [kept] = tc["failure_history"]
    assert {k: v for k, v in kept.items() if k != "replaced_at"} == first and kept["replaced_at"]


def test_final_is_refused_when_there_was_no_disagreement(repo):
    assert record(repo, "test_defect").returncode == 0
    r = cli(repo, "record-failure", "UT-100", "--class", "test_defect", "--note", "x", "--by", "STK-004", "--final")
    assert r.returncode == 1


def unconfirmed(repo: Path) -> list[str]:
    from conftest import load_ledger

    mod = load_ledger(repo / "tools" / "ledger.py", f"ledger_u_{abs(hash(str(repo)))}")
    return mod._unconfirmed_failures("FUNC-100")


def test_an_unconfirmed_test_deviation_blocks_the_feature_until_confirmed(repo):
    # Featureの承認（human-gate）は、確認の済んでいない「テストのずれ・契約の不足・設計の不足」が残っている間、通らない
    assert unconfirmed(repo) == []
    assert record(repo, "test_defect").returncode == 0
    assert unconfirmed(repo) == ["UT-100"]
    assert review_via_driver(repo, "test_defect").returncode == 0
    assert cli(repo, "import-failure-review", "runs/reports/failure-review-UT-100.yaml").returncode == 0
    assert unconfirmed(repo) == []


def test_an_implementation_deviation_or_an_environment_failure_never_blocks_the_feature(repo):
    assert record(repo, "product_defect").returncode == 0
    assert unconfirmed(repo) == []
    assert record(repo, "environment").returncode == 0
    assert unconfirmed(repo) == []


def test_a_review_after_the_round_limit_needs_an_override(repo):
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    limit = rules["headless_execution"]["max_review_rounds"]      # 周回の上限は設定から読む（値そのものは test_review_rounds_and_since.py が確かめる）
    assert record(repo, "test_defect").returncode == 0
    for _ in range(limit):
        assert review_via_driver(repo, "test_defect").returncode == 0
    r = review_via_driver(repo, "test_defect")
    assert r.returncode == 1 and "上限" in r.stderr
