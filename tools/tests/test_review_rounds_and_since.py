# 差分の再実行（run-adversary --since）と、レビューの周回の上限・--override の回帰テスト。
#
# - run-adversary --since：取り込みのときに記録した指紋と今の指紋を比べ、変わった・増えた・消えた要素を
#   「攻撃の対象」として依頼文に挙げる。取り込みで、実行の種類（全体／差分）を記録する。
# - 周回：import-adversary・import-quality・import-reviewのたびに、地点ごとの周回の数が1つ増える。
#   上限（max_review_rounds。ユーザーの決定）に達した地点のrun-*は止まる。--override --by --reason で、理由を記録して次の周回（4周目）に進める。
# - Hook：--override は人の判断なので、plan-gate --approve と同じくユーザーの確認（ask）を挟む。
# 何も起きないのが正常な検査（拒否）なので、拒否される側を先に確かめる。
#
# claudeコマンドは起動しない。子プロセスのledger.pyの中で subprocess.run を差し替え（driver）、依頼文を記録して、
# 決まった報告を返す。
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from conftest import FAKE_POPEN

REAL_ROOT = Path(__file__).resolve().parents[2]

# 周回の上限。ledger_rules.yaml の値と一致することを下のテストが確かめる（値を変えるときは両方を直す）。
# 決めた値を固定するのは、DECIDED_LIMIT の2つのテスト（設定の値・設定が無いときの既定値）だけ。動きを確かめるテストは、設定から読む LIMIT を使う
DECIDED_LIMIT = 3
LIMIT = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))["headless_execution"]["max_review_rounds"]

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
                f.write(kw.get("input", "") + "\\n=====\\n")
            result = {"is_error": False, "result": "```yaml\\n" + os.environ["FAKE_REPORT"] + "\\n```",
                      "total_cost_usd": 0.1, "num_turns": 3}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result), stderr="")
        return real_run(cmd, **kw)

    subprocess.run = fake_run
    install_fake_popen(fake_run)
    sys.argv = ["ledger.py"] + sys.argv[2:]
    mod.main()
''')

EMPTY_REPORT = "feature_id: FUNC-100\nplan_version: 2\nfindings: []\n"


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools, write_empty_decision_register

    copy_tools(tools_dst)
    write_empty_decision_register(tmp_path)
    (tmp_path / "driver.py").write_text(DRIVER, encoding="utf-8")
    run(tmp_path, "init")
    seed(tmp_path)
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def run_fake(root: Path, *args: str, report: str = EMPTY_REPORT) -> subprocess.CompletedProcess:
    """claudeを起動せず、決まった報告を返す状態で、ledger.pyのサブコマンドを動かす。依頼文はprompts.logに残る。"""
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


def feature_path(root: Path) -> Path:
    return root / "ledger" / "features" / "FUNC-100.yaml"


def seed(root: Path, status: str = "planning", feature_extra: dict | None = None) -> None:
    feature = {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 2,
        "source_requirements": ["REQ-001"], "functional_units": ["FU-100-01"],
        "unit_spec": {"path": "docs/06_Testing/01_Unit/x.md", "plan_version": 2},
    }
    feature.update(feature_extra or {})
    write_yaml(feature_path(root), feature)
    write_yaml(root / "ledger" / "functional_units" / "FU-100-01.yaml", {
        "id": "FU-100-01", "feature_id": "FUNC-100", "name": "当日の判定", "conditions": ["当日は日本時間で判定する"],
    })
    for task_id in ("DEV-100-01", "TST-100-01"):
        write_yaml(root / "ledger" / "tasks" / f"{task_id}.yaml", {
            "id": task_id, "feature_id": "FUNC-100", "title": "Task", "objective": "目的",
            "status": "blocked", "execution_mode": "headless", "functional_units": ["FU-100-01"],
            "checklist": [{"id": f"{task_id}-C01", "required": True, "verified_by": ["UT-100"]}],
        })
    write_yaml(root / "ledger" / "test_cases" / "UT-100.yaml", {
        "id": "UT-100", "functional_unit_id": "FU-100-01", "viewpoint": "時間", "applicability": "applicable",
        "risk_level": "high", "condition": "システム日時を正午に固定する", "expected_result": "当日の日付が出る",
        "test_level": "unit",
    })


def import_adversary(root: Path) -> subprocess.CompletedProcess:
    return run(root, "import-adversary", str(root / "runs" / "reports" / "adversary-FUNC-100.yaml"))


def attack_part(prompt: str) -> str:
    """依頼文の「攻撃の対象」から「参考に読んでよい」の手前まで。"""
    start = prompt.index("攻撃の対象")
    end = prompt.find("参考に読んでよい", start)
    return prompt[start:end if end != -1 else len(prompt)]


# ---------- run-adversary --since ----------

def test_since_without_a_previous_import_is_refused_and_does_not_launch(repo: Path):
    result = run_fake(repo, "run-adversary", "FUNC-100", "--since")
    assert result.returncode == 1
    assert "全体" in result.stderr
    assert prompts(repo) == []


def test_since_names_changed_added_and_removed_elements_as_targets(repo: Path):
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    assert import_adversary(repo).returncode == 0
    # 変更：UT-100の条件、増加：UT-101、消失：TST-100-01。DEV-100-01は変えない
    tc = read_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml")
    tc["condition"] = "システム日時を0時台に固定する"
    write_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml", tc)
    write_yaml(repo / "ledger" / "test_cases" / "UT-101.yaml", {**tc, "id": "UT-101", "condition": "別の条件"})
    (repo / "ledger" / "tasks" / "TST-100-01.yaml").unlink()

    result = run_fake(repo, "run-adversary", "FUNC-100", "--since")
    assert result.returncode == 0, result.stderr
    prompt = prompts(repo)[-1]
    attack = attack_part(prompt)
    assert "UT-100" in attack and "UT-101" in attack and "TST-100-01" in attack
    assert "DEV-100-01" not in attack and "FU-100-01" not in attack
    assert "DEV-100-01" in prompt                       # 変えていない要素は、参考として渡る
    meta = read_yaml(repo / "runs" / "reports" / "adversary-FUNC-100.meta.yaml")
    assert meta["mode"] == "since"
    assert meta["diff"] == {"changed": ["UT-100"], "added": ["UT-101"], "removed": ["TST-100-01"]}
    assert meta["plan_version"] == read_yaml(feature_path(repo))["plan_version"]


def test_since_with_no_change_is_refused_and_does_not_launch(repo: Path):
    run_fake(repo, "run-adversary", "FUNC-100")
    import_adversary(repo)
    before = len(prompts(repo))
    result = run_fake(repo, "run-adversary", "FUNC-100", "--since")
    assert result.returncode == 1
    assert len(prompts(repo)) == before


def test_importing_a_since_run_records_the_mode_and_renews_the_fingerprints(repo: Path):
    run_fake(repo, "run-adversary", "FUNC-100")
    import_adversary(repo)
    first = read_yaml(feature_path(repo))
    assert first["adversary"]["runs"][-1]["mode"] == "full"
    tc = read_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml")
    tc["expected_result"] = "当日の日付（日本時間）が出る"
    write_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml", tc)
    assert run_fake(repo, "run-adversary", "FUNC-100", "--since").returncode == 0
    assert import_adversary(repo).returncode == 0
    second = read_yaml(feature_path(repo))
    assert second["adversary"]["runs"][-1]["mode"] == "since"
    assert second["adversary"]["fingerprints"]["UT-100"] != first["adversary"]["fingerprints"]["UT-100"]
    # 変えていない要素の指紋は変わらず、差分が空に戻る
    assert run_fake(repo, "run-adversary", "FUNC-100", "--since").returncode == 1


def _change_ut_100(repo: Path, text: str) -> None:
    tc = read_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml")
    tc["expected_result"] = text
    write_yaml(repo / "ledger" / "test_cases" / "UT-100.yaml", tc)


def test_each_round_keeps_the_diff_it_attacked_and_a_full_round_has_none(repo: Path):
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    assert import_adversary(repo).returncode == 0
    _change_ut_100(repo, "当日の日付（日本時間）が出る")
    assert run_fake(repo, "run-adversary", "FUNC-100", "--since").returncode == 0
    meta = read_yaml(repo / "runs" / "reports" / "adversary-FUNC-100.meta.yaml")
    assert import_adversary(repo).returncode == 0
    _change_ut_100(repo, "当日の日付（日本時間）が2行で出る")
    assert run_fake(repo, "run-adversary", "FUNC-100", "--since").returncode == 0
    assert import_adversary(repo).returncode == 0

    runs = read_yaml(feature_path(repo))["adversary"]["runs"]
    assert "diff" not in runs[0]                                              # 全体の周には差分が無い
    assert runs[1]["diff"] == meta["diff"] == {"changed": ["UT-100"], "added": [], "removed": []}
    assert runs[2]["diff"] == {"changed": ["UT-100"], "added": [], "removed": []}   # 前の周の差分は、上書きされずに残る
    assert [r["mode"] for r in runs] == ["full", "since", "since"]


def test_a_diff_of_another_plan_version_is_not_written_to_the_run(repo: Path):
    """実行の記録（.meta.yaml）が、今回の報告のものでない（計画の版が違う）ときは、差分を写さない。"""
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    assert import_adversary(repo).returncode == 0
    _change_ut_100(repo, "当日の日付（日本時間）が出る")
    assert run_fake(repo, "run-adversary", "FUNC-100", "--since").returncode == 0
    meta_path = repo / "runs" / "reports" / "adversary-FUNC-100.meta.yaml"
    meta = read_yaml(meta_path)
    write_yaml(meta_path, {**meta, "plan_version": meta["plan_version"] + 1})

    result = import_adversary(repo)

    assert result.returncode == 0, result.stderr
    assert "差分は記録しません" in result.stderr
    run_record = read_yaml(feature_path(repo))["adversary"]["runs"][-1]
    assert "diff" not in run_record and run_record["mode"] == "since"


def test_a_broken_run_record_is_not_read_as_no_diff(repo: Path):
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    (repo / "runs" / "reports" / "adversary-FUNC-100.meta.yaml").write_text("mode: [since\n  diff: {", encoding="utf-8")
    before = read_yaml(feature_path(repo))
    findings_before = sorted(p.name for p in (repo / "ledger" / "review_findings").glob("*.yaml"))

    result = import_adversary(repo)

    assert result.returncode != 0
    assert "実行の記録" in result.stderr and "読めません" in result.stderr
    assert read_yaml(feature_path(repo)) == before          # Feature も、指摘も、何も書き換えない
    assert sorted(p.name for p in (repo / "ledger" / "review_findings").glob("*.yaml")) == findings_before


# ---------- 周回の上限と --override ----------

def test_the_round_limit_in_the_rules_is_the_decided_value():
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert rules["headless_execution"]["max_review_rounds"] == DECIDED_LIMIT


def test_the_fallback_limit_matches_the_rules_when_the_rules_have_no_value(monkeypatch):
    # ルールに値が無い案件（古いコピー）でも、既定値が決めた値と同じ（値が2か所にあるため、片方だけ変わるのを防ぐ）
    from conftest import load_ledger, patch_ledger
    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_for_fallback_limit")
    patch_ledger(monkeypatch, mod, "load_rules", lambda: {"headless_execution": {}})
    args = type("A", (), {"override": False, "by": None, "reason": None})()
    assert mod._check_review_round({"review_rounds": {"plan_adversary": DECIDED_LIMIT - 1}}, "FUNC-X", "plan_adversary", args) is True
    assert mod._check_review_round({"review_rounds": {"plan_adversary": DECIDED_LIMIT}}, "FUNC-X", "plan_adversary", args) is False


def test_run_adversary_stops_at_the_round_limit_and_does_not_launch(repo: Path):
    for _ in range(LIMIT):
        assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
        assert import_adversary(repo).returncode == 0
    assert read_yaml(feature_path(repo))["review_rounds"]["plan_adversary"] == LIMIT
    before = len(prompts(repo))
    result = run_fake(repo, "run-adversary", "FUNC-100")
    assert result.returncode == 1
    assert "周回" in result.stderr and "--override" in result.stderr
    assert len(prompts(repo)) == before


def test_override_needs_who_and_why(repo: Path):
    seed(repo, feature_extra={"review_rounds": {"plan_adversary": 2}})
    assert run_fake(repo, "run-adversary", "FUNC-100", "--override").returncode != 0
    assert run_fake(repo, "run-adversary", "FUNC-100", "--override", "--by", "STK-004").returncode != 0
    assert prompts(repo) == []
    assert "review_overrides" not in read_yaml(feature_path(repo))


def test_override_launches_the_next_round_and_records_who_and_why(repo: Path):
    seed(repo, feature_extra={"review_rounds": {"plan_adversary": LIMIT}})
    result = run_fake(repo, "run-adversary", "FUNC-100", "--override", "--by", "STK-004", "--reason", "指摘の直しの確認が残っている")
    assert result.returncode == 0, result.stderr
    assert len(prompts(repo)) == 1
    record = read_yaml(feature_path(repo))["review_overrides"][-1]
    assert record["point"] == "plan_adversary" and record["by"] == "STK-004"
    assert record["reason"] == "指摘の直しの確認が残っている" and record["round"] == LIMIT + 1


def test_override_given_before_the_limit_is_not_recorded(repo: Path):
    result = run_fake(repo, "run-adversary", "FUNC-100", "--override", "--by", "STK-004", "--reason", "念のため")
    assert result.returncode == 0, result.stderr
    assert "review_overrides" not in read_yaml(feature_path(repo))


@pytest.mark.parametrize("command, point", [("run-quality-check", "quality_check"), ("run-review", "feature_review")])
def test_other_review_points_stop_at_the_limit(repo: Path, command: str, point: str):
    seed(repo, status="executing", feature_extra={"review_rounds": {point: LIMIT}})
    result = run_fake(repo, command, "FUNC-100")
    assert result.returncode == 1
    assert "周回" in result.stderr and "--override" in result.stderr
    assert prompts(repo) == []


@pytest.mark.parametrize("command, point", [("run-quality-check", "quality_check"), ("run-review", "feature_review")])
def test_other_review_points_below_the_limit_are_not_stopped_by_rounds(repo: Path, command: str, point: str):
    seed(repo, status="executing", feature_extra={"review_rounds": {point: LIMIT - 1}})
    result = run_fake(repo, command, "FUNC-100")
    assert "周回" not in result.stderr


@pytest.mark.parametrize("command, point", [("run-quality-check", "quality_check"), ("run-review", "feature_review")])
def test_override_passes_the_round_check_for_the_other_points(repo: Path, command: str, point: str):
    seed(repo, status="executing", feature_extra={"review_rounds": {point: LIMIT}})
    result = run_fake(repo, command, "FUNC-100", "--override", "--by", "STK-004", "--reason", "直した確認")
    assert "周回の上限" not in result.stderr
    record = read_yaml(feature_path(repo))["review_overrides"][-1]
    assert record["point"] == point and record["round"] == LIMIT + 1


@pytest.mark.parametrize("judgment, ok", [("maybe", False), ("rework_required", True)])
def test_run_review_checks_the_report_schema_when_it_runs(repo: Path, judgment: str, ok: bool):
    # 合わない報告は、取り込み（import-review）の前に、実行の時点で分かる。報告は別名で残し、後段では使わない。
    # 合う報告で保存されることを先に確かめる（肯定側）
    seed(repo, status="executing")
    for task_id in ("DEV-100-01", "TST-100-01"):          # レビューは、全Taskの完了が前提
        path = repo / "ledger" / "tasks" / f"{task_id}.yaml"
        write_yaml(path, {**read_yaml(path), "status": "completed"})
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run([*git, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "seed"], cwd=repo, check=True)
    report = f"feature_id: FUNC-100\nreviewed_tasks: [DEV-100-01]\nfindings: []\noverall_judgment: {judgment}\n"
    result = run_fake(repo, "run-review", "FUNC-100", "--skip-checks", "--base", "HEAD", report=report)
    reports = repo / "runs" / "reports"
    assert prompts(repo), result.stderr          # feature-reviewer の起動まで進んだ
    assert (result.returncode == 0) is ok, result.stderr
    assert (reports / "review-FUNC-100.yaml").exists() is ok
    assert (reports / "review-FUNC-100.invalid.yaml").exists() is not ok
    record = read_yaml(reports / "review-FUNC-100-exec.yaml")
    assert record["agent_type"] == "feature-reviewer" and record["review_pack_base"] and record["num_turns"] == 3


def test_import_quality_counts_a_round(repo: Path):
    seed(repo, status="executing")
    report = repo / "runs" / "reports" / "quality-FUNC-100.yaml"
    write_yaml(report, {"feature_id": "FUNC-100", "findings": []})
    assert run(repo, "import-quality", str(report)).returncode == 0
    assert run(repo, "import-quality", str(report)).returncode == 0
    assert read_yaml(feature_path(repo))["review_rounds"]["quality_check"] == 2


def test_import_review_counts_a_round(repo: Path):
    seed(repo, status="executing")
    task = read_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml")
    task["status"] = "completed"
    write_yaml(repo / "ledger" / "tasks" / "DEV-100-01.yaml", task)
    report = repo / "runs" / "reports" / "review-FUNC-100.yaml"
    write_yaml(report, {"feature_id": "FUNC-100", "reviewed_tasks": ["DEV-100-01"], "findings": [],
                        "overall_judgment": "rework_required"})
    result = run(repo, "import-review", str(report))
    assert result.returncode == 0, result.stderr
    assert read_yaml(feature_path(repo))["review_rounds"]["feature_review"] == 1


def test_rerunning_the_same_override_does_not_record_it_twice(repo: Path):
    # 上限を超える周回が失敗して同じコマンドをやり直しても、同じ周回についての同じ判断は、1件として記録する
    seed(repo, feature_extra={"review_rounds": {"plan_adversary": LIMIT}})
    args = ("run-adversary", "FUNC-100", "--override", "--by", "STK-004", "--reason", "指摘の直しの確認が残っている")
    assert run_fake(repo, *args).returncode == 0
    assert run_fake(repo, *args).returncode == 0
    assert len(prompts(repo)) == 2                                     # 実行は2回行われる
    assert len(read_yaml(feature_path(repo))["review_overrides"]) == 1


def test_a_different_override_for_the_same_round_is_recorded_separately(repo: Path):
    seed(repo, feature_extra={"review_rounds": {"plan_adversary": LIMIT}})
    assert run_fake(repo, "run-adversary", "FUNC-100", "--override", "--by", "STK-004", "--reason", "理由1").returncode == 0
    assert run_fake(repo, "run-adversary", "FUNC-100", "--override", "--by", "STK-004", "--reason", "理由2").returncode == 0
    assert [o["reason"] for o in read_yaml(feature_path(repo))["review_overrides"]] == ["理由1", "理由2"]


def test_overrides_appear_in_the_submission(repo: Path):
    seed(repo, feature_extra={"review_rounds": {"plan_adversary": LIMIT}})
    run_fake(repo, "run-adversary", "FUNC-100", "--override", "--by", "STK-004", "--reason", "指摘の直しの確認が残っている")
    result = run(repo, "unit-spec", "FUNC-100")
    assert result.returncode == 0, result.stderr
    text = (repo / "docs" / "06_Testing" / "01_Unit" / "単体テスト仕様書_FUNC-100.md").read_text(encoding="utf-8")
    assert "周回の上限の上書き" in text and "STK-004" in text and "指摘の直しの確認が残っている" in text


# ---------- Hook：--override はユーザーの確認を挟む ----------

HOOK = REAL_ROOT / ".claude" / "hooks" / "enforce_scope.py"


def hook_decision(command: str) -> str | None:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(REAL_ROOT))
    env.pop("LEDGER_HEADLESS", None)
    env["ENFORCE_SCOPE_LOG_DIR"] = str(Path(os.environ.get("TEMP", ".")) / "override_hook_test_logs")
    payload = {"tool_name": "Bash", "agent_type": None, "tool_input": {"command": command}, "cwd": str(REAL_ROOT)}
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, env=env)
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


@pytest.mark.parametrize("command", [
    "python tools/ledger.py run-adversary FUNC-XXX --override --by STK-XX --reason x",
    "python tools/ledger.py run-quality-check FUNC-XXX --override --by STK-XX --reason x",
    "python tools/ledger.py run-review FUNC-XXX --override --by STK-XX --reason x",
    "python tools/ledger.py --override run-review FUNC-XXX --by STK-XX --reason x",
])
def test_override_requires_ask(command: str):
    assert hook_decision(command) == "ask", command


@pytest.mark.parametrize("command", [
    "python tools/ledger.py run-adversary FUNC-XXX",
    "python tools/ledger.py run-adversary FUNC-XXX --since",
    "python tools/ledger.py run-review FUNC-XXX --pack-only",
])
def test_runs_without_override_are_not_asked(command: str):
    assert hook_decision(command) in (None, "allow"), command
