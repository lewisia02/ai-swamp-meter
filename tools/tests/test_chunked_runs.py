# 範囲の分割（run-adversary・run-quality-check）と、Test Caseとテストコードの対の一覧（case-code-pairs.md）の回帰テスト。
#
# 答え合わせ（段階1・7）で、1回に渡す範囲が広いと、すべてを同じ深さで見られなかった（FUNC-015で画面側が手薄、
# FUNC-004でTest Caseとテストコードの照合を見切れなかった）。そこで、
# - 1回に渡すTest Caseの上限（headless_execution.max_test_cases_per_run）を超えるFeatureは、Functional Unitの単位で
#   まとまりに分け（FUと、そのTask・Test Caseを同じまとまりに入れる）、まとまりごとに動かす。報告はまとめてから取り込む。
#   1つでも失敗したら、全体を失敗にする。
# - 品質チェックのパックに、Test Caseごとの「条件・期待結果」と「そのIDが出てくるテストのファイル・行」の対を入れる。
# claudeコマンドは起動しない（test_review_rounds_and_since.pyと同じ、子プロセスの中でsubprocess.runを差し替えるdriver）。
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from conftest import FAKE_POPEN

REAL_ROOT = Path(__file__).resolve().parents[2]

DRIVER = FAKE_POPEN + textwrap.dedent('''
    import importlib.util, json, os, subprocess, sys
    from pathlib import Path
    root = Path(sys.argv[1])
    spec = importlib.util.spec_from_file_location("ledger_driver", root / "tools" / "ledger.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    real_run = subprocess.run
    calls = {"n": 0}

    def fake_run(cmd, **kw):
        if cmd and cmd[0] == "claude":
            calls["n"] += 1
            with open(os.environ["FAKE_PROMPT_LOG"], "a", encoding="utf-8") as f:
                f.write(kw.get("input", "") + "\\n=====\\n")
            if str(calls["n"]) == os.environ.get("FAKE_FAIL_ON"):
                result = {"is_error": True, "result": "", "total_cost_usd": 0.1, "num_turns": 3}
            else:
                text = os.environ["FAKE_REPORT"].replace("{n}", str(calls["n"]))
                result = {"is_error": False, "result": "```yaml\\n" + text + "\\n```", "total_cost_usd": 0.1, "num_turns": 3}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result), stderr="")
        return real_run(cmd, **kw)

    subprocess.run = fake_run
    install_fake_popen(fake_run)
    sys.argv = ["ledger.py"] + sys.argv[2:]
    mod.main()
''')

ADVERSARY_REPORT = ("feature_id: FUNC-100\nplan_version: 2\nfindings:\n"
                    "  - kind: unverified\n    severity: minor\n    summary: まとまり{n}で確かめられなかった範囲\n")
QUALITY_REPORT = ("feature_id: FUNC-100\nfindings:\n"
                  "  - kind: unverified\n    severity: minor\n    summary: 呼び出し{n}で確かめられなかった範囲\n")
# FU-1にTest Case 2件、FU-2に2件、FU-3に1件
SHAPE = {"FU-100-01": ["UT-101", "UT-102"], "FU-100-02": ["UT-201", "UT-202"], "FU-100-03": ["UT-301"]}


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args],
                          cwd=root, capture_output=True, encoding="utf-8", errors="replace")


def run_fake(root: Path, *args: str, report: str = ADVERSARY_REPORT, fail_on: int | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, FAKE_REPORT=report, FAKE_PROMPT_LOG=str(root / "prompts.log"))
    if fail_on:
        env["FAKE_FAIL_ON"] = str(fail_on)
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


def set_limit(root: Path, limit: int) -> None:
    rules = root / "tools" / "ledger_rules.yaml"
    text = rules.read_text(encoding="utf-8")
    assert "max_test_cases_per_run:" in text
    lines = [f"  max_test_cases_per_run: {limit}" if ln.strip().startswith("max_test_cases_per_run:") else ln
             for ln in text.splitlines()]
    rules.write_text("\n".join(lines) + "\n", encoding="utf-8")


def seed(root: Path, status: str = "planning", shape: dict | None = None) -> None:
    shape = shape or SHAPE
    write_yaml(root / "ledger" / "features" / "FUNC-100.yaml", {
        "feature_id": "FUNC-100", "title": "テスト機能", "status": status, "plan_version": 2,
        "source_requirements": ["REQ-001"], "functional_units": list(shape),
        "unit_spec": {"path": "docs/06_Testing/01_Unit/x.md", "plan_version": 2},
        "selection": {"selected_by": "STK-004", "selected_at": "2026-10-01T00:00:00+09:00"},
    })
    for i, (fu, cases) in enumerate(shape.items(), start=1):
        write_yaml(root / "ledger" / "functional_units" / f"{fu}.yaml", {
            "id": fu, "feature_id": "FUNC-100", "name": f"機能{i}", "conditions": [f"条件{i}"]})
        write_yaml(root / "ledger" / "tasks" / f"DEV-100-0{i}.yaml", {
            "id": f"DEV-100-0{i}", "feature_id": "FUNC-100", "title": "Task", "objective": "目的",
            "status": "completed" if status != "planning" else "blocked", "execution_mode": "headless",
            "functional_units": [fu], "checklist": [{"id": f"DEV-100-0{i}-C01", "required": True, "verified_by": cases[:1]}]})
        for tc in cases:
            write_yaml(root / "ledger" / "test_cases" / f"{tc}.yaml", {
                "id": tc, "functional_unit_id": fu, "viewpoint": "正常系", "applicability": "applicable",
                "risk_level": "high", "condition": f"{tc}の条件", "expected_result": f"{tc}の期待結果", "test_level": "unit"})


@pytest.fixture()
def repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)
    (tmp_path / "driver.py").write_text(DRIVER, encoding="utf-8")
    run(tmp_path, "init")
    seed(tmp_path)
    return tmp_path


def targets_in(prompt: str) -> set[str]:
    return {tc for cases in SHAPE.values() for tc in cases if f"test_cases/{tc}.yaml" in prompt}


# ---------- run-adversary の分割 ----------

def test_the_limit_is_set_in_the_rules():
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert rules["headless_execution"]["max_test_cases_per_run"] == 40


def test_within_the_limit_runs_once_with_everything(repo: Path):
    set_limit(repo, 40)
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    assert len(prompts(repo)) == 1
    assert targets_in(prompts(repo)[0]) == {tc for cases in SHAPE.values() for tc in cases}
    assert "まとまり" not in prompts(repo)[0]


def test_over_the_limit_splits_by_functional_unit(repo: Path):
    set_limit(repo, 3)                                   # FU-1(2件)・FU-2(2件)・FU-3(1件) → [FU-1]・[FU-2, FU-3]
    result = run_fake(repo, "run-adversary", "FUNC-100")
    assert result.returncode == 0, result.stderr
    first, second, cross = prompts(repo)                  # FUごとのまとまり2つ＋FU間の整合を見る横断の1回
    assert targets_in(first) == {"UT-101", "UT-102"}
    assert targets_in(second) == {"UT-201", "UT-202", "UT-301"}
    assert "ledger/tasks/DEV-100-01.yaml" in first and "ledger/tasks/DEV-100-01.yaml" not in second
    assert "ledger/tasks/DEV-100-02.yaml" in second and "ledger/tasks/DEV-100-03.yaml" in second
    assert "ledger/functional_units/FU-100-01.yaml" in first and "ledger/functional_units/FU-100-01.yaml" not in second
    assert "まとまり1/2" in first and "まとまり2/2" in second


def test_cross_run_sees_every_functional_unit_and_task_but_no_test_case(repo: Path):
    # FUで分けると、FUをまたぐ食い違い（同じ共通処理を呼ぶ処理の片方にだけ対処がある）が見えにくい（比較実験）。
    # 横断の1回は、全FUの計画（FU・Task）だけを渡す。Test Caseは渡さず、費用を小さくする
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    cross = prompts(repo)[-1]
    for fu in SHAPE:
        assert f"ledger/functional_units/{fu}.yaml" in cross
    for n in (1, 2, 3):
        assert f"ledger/tasks/DEV-100-0{n}.yaml" in cross
    assert targets_in(cross) == set() and "ledger/test_cases/" not in cross
    assert "FU間" in cross and "横断" in cross
    assert "まとまり1/2" not in cross


def test_cross_run_is_not_added_when_the_feature_is_not_split(repo: Path):
    set_limit(repo, 40)
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    assert len(prompts(repo)) == 1 and "横断" not in prompts(repo)[0]


def test_failed_cross_run_keeps_the_chunks_and_redoes_only_the_cross_run(repo: Path):
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100", fail_on=3).returncode == 1
    assert len(prompts(repo)) == 3 and not (repo / "runs" / "reports" / "adversary-FUNC-100.yaml").exists()
    again = run_fake(repo, "run-adversary", "FUNC-100")
    assert again.returncode == 0, again.stderr
    assert len(prompts(repo)) == 4 and "横断" in prompts(repo)[3]
    assert again.stdout.count("再利用") == 2


def test_reports_of_the_chunks_are_merged_into_one_report(repo: Path):
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    report = read_yaml(repo / "runs" / "reports" / "adversary-FUNC-100.yaml")
    assert report["feature_id"] == "FUNC-100" and report["plan_version"] == 2
    assert [f["summary"] for f in report["findings"]] == [
        "まとまり1で確かめられなかった範囲", "まとまり2で確かめられなかった範囲", "まとまり3で確かめられなかった範囲"]
    assert not list((repo / "runs" / "reports").glob("*part*.yaml")) or all(
        "exec" in p.name for p in (repo / "runs" / "reports").glob("*part*.yaml"))
    # 統合した報告は、そのまま取り込める
    imported = run(repo, "import-adversary", str(repo / "runs" / "reports" / "adversary-FUNC-100.yaml"))
    assert imported.returncode == 0, imported.stderr
    assert len(list((repo / "ledger" / "review_findings").glob("RVF-*.yaml"))) == 3


def test_one_failed_chunk_fails_the_whole_run(repo: Path):
    set_limit(repo, 3)
    result = run_fake(repo, "run-adversary", "FUNC-100", fail_on=2)
    assert result.returncode == 1
    assert not (repo / "runs" / "reports" / "adversary-FUNC-100.yaml").exists()


def test_after_a_failure_rerun_redoes_only_the_failed_chunk(repo: Path):
    # 実データ（FUNC-004）では、7個のうち1個の報告がSchemaに合わず、完了済みの6個分（約1.9ドル）が無駄になった
    set_limit(repo, 3)
    first = run_fake(repo, "run-adversary", "FUNC-100", fail_on=2)
    assert first.returncode == 1
    assert "もう一度" in first.stderr                      # 完了したまとまりを残したこと・やり直し方を伝える
    assert not (repo / "runs" / "reports" / "adversary-FUNC-100.yaml").exists()
    assert len(prompts(repo)) == 2

    again = run_fake(repo, "run-adversary", "FUNC-100")
    assert again.returncode == 0, again.stderr
    assert "再利用" in again.stdout
    assert len(prompts(repo)) == 4                       # やり直したのは、失敗したまとまり（と、まだ動かしていなかった横断の1回）だけ
    assert "UT-201" in prompts(repo)[2] and "UT-101" not in prompts(repo)[2]
    assert "横断" in prompts(repo)[3]
    report = read_yaml(repo / "runs" / "reports" / "adversary-FUNC-100.yaml")
    assert len(report["findings"]) == 3
    assert not list((repo / "runs" / "reports").glob("*.part*"))      # まとめた後は、まとまりの報告を残さない
    assert run(repo, "import-adversary", str(repo / "runs" / "reports" / "adversary-FUNC-100.yaml")).returncode == 0


def test_a_kept_chunk_report_is_not_reused_after_the_plan_changed(repo: Path):
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100", fail_on=2).returncode == 1
    tc = read_yaml(repo / "ledger" / "test_cases" / "UT-101.yaml")        # 完了済みのまとまり（FU-1）の要素を変える
    tc["condition"] = "変えた条件"
    write_yaml(repo / "ledger" / "test_cases" / "UT-101.yaml", tc)
    again = run_fake(repo, "run-adversary", "FUNC-100")
    assert again.returncode == 0, again.stderr
    assert "再利用" not in again.stdout
    assert len(prompts(repo)) == 5                       # 古い報告は使わず、まとまり2個と横断の1回を動かし直した


def test_a_kept_chunk_report_is_not_reused_when_the_chunk_layout_changed(repo: Path):
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100", fail_on=2).returncode == 1
    set_limit(repo, 40)                                  # 分け方が変わる（全体で1個）
    again = run_fake(repo, "run-adversary", "FUNC-100")
    assert again.returncode == 0, again.stderr
    assert "再利用" not in again.stdout
    assert len(prompts(repo)) == 3


def test_a_corrupted_kept_report_is_not_reused(repo: Path):
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100", fail_on=2).returncode == 1
    (repo / "runs" / "reports" / "adversary-FUNC-100.part1.yaml").write_text("feature_id: FUNC-100\nplan_version: 2\nfindings: 3\n", encoding="utf-8")
    again = run_fake(repo, "run-adversary", "FUNC-100")
    assert again.returncode == 0, again.stderr
    assert "再利用" not in again.stdout and len(prompts(repo)) == 5


def test_a_functional_unit_over_the_limit_is_not_split_further(repo: Path):
    set_limit(repo, 1)
    result = run_fake(repo, "run-adversary", "FUNC-100")
    assert result.returncode == 0, result.stderr
    assert [targets_in(p) for p in prompts(repo)] == [{"UT-101", "UT-102"}, {"UT-201", "UT-202"}, {"UT-301"}, set()]   # 最後は横断


def test_since_runs_only_the_chunks_that_have_a_target(repo: Path):
    set_limit(repo, 3)
    assert run_fake(repo, "run-adversary", "FUNC-100").returncode == 0
    assert run(repo, "import-adversary", str(repo / "runs" / "reports" / "adversary-FUNC-100.yaml")).returncode == 0
    (repo / "prompts.log").unlink()
    tc = read_yaml(repo / "ledger" / "test_cases" / "UT-301.yaml")
    tc["condition"] = "変えた条件"
    write_yaml(repo / "ledger" / "test_cases" / "UT-301.yaml", tc)
    assert run_fake(repo, "run-adversary", "FUNC-100", "--since").returncode == 0
    assert len(prompts(repo)) == 2                       # 変更のあるまとまり1つ＋横断の1回（FUをまたぐ整合は、変更が入れば見直す）
    assert "UT-301" in prompts(repo)[0] and "UT-101" not in prompts(repo)[0].split("参考に読んでよい")[0]
    assert "横断" in prompts(repo)[1] and "UT-301" in prompts(repo)[1]       # 変わった要素を、横断の依頼文でも「攻撃の対象」に挙げる


# ---------- run-quality-check の分割と、Test Caseとテストコードの対 ----------

def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, encoding="utf-8", errors="replace").stdout.strip()


def quality_repo(root: Path) -> str:
    """git管理の作業ツリー（コミット済み）。差分の起点は最初のコミットにする。"""
    seed(root, status="executing")
    write_yaml(root / "project_scope.yaml", {
        "test_code_paths": ["src/backend/tests/**"],
        "test_runner": {"components": {"backend": {"cwd": "src/backend", "lint": [], "typecheck": [], "test": []}}},
    })
    (root / "src" / "backend" / "tests").mkdir(parents=True)
    (root / "src" / "backend" / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    base = git(root, "rev-parse", "HEAD")
    (root / "src" / "backend" / "tests" / "test_a.py").write_text(
        "# UT-101 の確認\ndef test_a():\n    assert True  # UT-102\n\n# UT-20 は別のID\n# UT-201\n", encoding="utf-8")
    (root / ".gitignore").write_text("runs/\nprompts.log\ndriver.py\n__pycache__/\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "impl")
    return base


def test_quality_pack_pairs_each_test_case_with_where_its_id_appears(repo: Path):
    base = quality_repo(repo)
    result = run(repo, "run-quality-check", "FUNC-100", "--pack-only", "--base", base)
    assert result.returncode == 0, result.stderr
    pairs = (repo / "runs" / "quality-pack" / "FUNC-100" / "case-code-pairs.md").read_text(encoding="utf-8")
    row = {line.split("|")[1].strip(): line for line in pairs.splitlines() if line.startswith("| UT-")}
    assert set(row) == {"UT-101", "UT-102", "UT-201", "UT-202", "UT-301"}
    assert "UT-101の条件" in row["UT-101"] or "条件" in row["UT-101"]
    assert "src/backend/tests/test_a.py:1" in row["UT-101"]
    assert "src/backend/tests/test_a.py:3" in row["UT-102"]
    assert "src/backend/tests/test_a.py:6" in row["UT-201"]
    assert "テストが見つからない" in row["UT-202"] and "テストが見つからない" in row["UT-301"]
    manifest = (repo / "runs" / "quality-pack" / "FUNC-100" / "00_manifest.md").read_text(encoding="utf-8")
    assert "case-code-pairs.md" in manifest


def test_pairs_also_find_ids_written_with_underscores_in_function_names(repo: Path):
    # 実データ（FUNC-004）では、適用するTest Case 208件のうち89件が、関数名の`UT_484`の形（ハイフンではなくアンダースコア）
    # でしか書かれておらず、「テストが見つからない」と誤って出ていた。大文字・小文字も区別しない（関数名は小文字が多い）
    base = quality_repo(repo)
    (repo / "src" / "backend" / "tests" / "test_b.py").write_text(
        "def test_a_UT_202():\n    pass\n\n\ndef test_b_ut_301():\n    pass\n\n\ndef test_c_UT_2011():\n    pass\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more tests")
    assert run(repo, "run-quality-check", "FUNC-100", "--pack-only", "--base", base).returncode == 0
    pairs = (repo / "runs" / "quality-pack" / "FUNC-100" / "case-code-pairs.md").read_text(encoding="utf-8")
    row = {line.split("|")[1].strip(): line for line in pairs.splitlines() if line.startswith("| UT-")}
    assert "src/backend/tests/test_b.py:1" in row["UT-202"]
    assert "src/backend/tests/test_b.py:5" in row["UT-301"]
    assert "テストが見つからない" not in row["UT-202"] and "テストが見つからない" not in row["UT-301"]
    assert "test_b.py:9" not in row["UT-201"]                        # UT_2011は別のID（数字が続く）


def test_quality_check_reruns_only_the_failed_chunk_and_not_after_head_moved(repo: Path):
    base = quality_repo(repo)
    set_limit(repo, 3)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "limit")
    assert run_fake(repo, "run-quality-check", "FUNC-100", "--base", base, report=QUALITY_REPORT, fail_on=2).returncode == 1
    again = run_fake(repo, "run-quality-check", "FUNC-100", "--base", base, report=QUALITY_REPORT)
    assert again.returncode == 0, again.stderr
    assert "再利用" in again.stdout and len(prompts(repo)) == 3
    # コミットが進んだら（HEADが変わったら）、残した報告は使わない
    (repo / "runs" / "reports" / "quality-FUNC-100.yaml").unlink()
    (repo / "src" / "backend" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    assert run_fake(repo, "run-quality-check", "FUNC-100", "--base", base, report=QUALITY_REPORT, fail_on=2).returncode == 1
    git(repo, "commit", "-q", "--allow-empty", "-m", "head moves")
    again = run_fake(repo, "run-quality-check", "FUNC-100", "--base", base, report=QUALITY_REPORT)
    assert again.returncode == 0, again.stderr
    assert "再利用" not in again.stdout


def test_quality_check_splits_and_gives_the_duplication_list_to_the_first_chunk_only(repo: Path):
    base = quality_repo(repo)
    set_limit(repo, 3)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "limit", "--allow-empty")
    result = run_fake(repo, "run-quality-check", "FUNC-100", "--base", base, report=QUALITY_REPORT)
    assert result.returncode == 0, result.stderr
    first, second = prompts(repo)
    assert "まとまり1/2" in first and "まとまり2/2" in second
    assert "UT-101" in first and "UT-201" not in first
    assert "UT-201" in second and "UT-101" not in second
    assert "duplication.yaml" in first and "duplication.yaml" not in second
    report = read_yaml(repo / "runs" / "reports" / "quality-FUNC-100.yaml")
    assert len(report["findings"]) == 2
