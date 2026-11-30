"""結合テストの結果の記録（失敗の分類・手で確かめた結果・感度確認）、再実行が必要の判定、結合テスト計画の締めの条件。"""
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import patch_ledger
from test_integration_readiness import REGISTER, REGISTER_PATH, PLAN, approve, import_plan, ledger, put_feature, repo  # noqa: F401


def git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture()
def ready_repo(repo):
    """INT-001を承認し、必要な機能・環境・決定をすべて揃えた、gitのリポジトリ。"""
    (repo / "project_scope.yaml").write_text(yaml.safe_dump({"product_code_paths": ["src/**"]}), encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / REGISTER_PATH).write_text(REGISTER.replace("| TBD-001 | 認証の接続先 | STK-001 | 結合テスト | Open |",
                                                       "| TBD-001 | 認証の接続先 | STK-001 | 結合テスト | 決着（DEC-001） |"),
                                      encoding="utf-8")
    assert import_plan(repo, PLAN).returncode == 0
    approve(repo)
    put_feature(repo, "FUNC-101", status="closed", design_elements=["API-001", "SCR-001"])
    put_feature(repo, "FUNC-102", status="closed", design_elements=["SCR-001"])
    for env in ("ENV-DB", "ENV-OIDC"):
        assert ledger(repo, "env-ready", env, "--by", "STK-001").returncode == 0
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def tc(root: Path, tid: str) -> dict:
    return yaml.safe_load((root / "ledger" / "test_cases" / f"{tid}.yaml").read_text(encoding="utf-8"))


def set_passed(root: Path, tid: str) -> None:
    """validateが合格を記録した状態を作る（実行基盤を動かさずに）。"""
    d = tc(root, tid)
    d.update({"execution_result": "passed", "preparation_status": "implemented", "executed_revision": git(root, "rev-parse", "HEAD")})
    (root / "ledger" / "test_cases" / f"{tid}.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")


def board(root: Path) -> str:
    r = ledger(root, "it-board")
    assert r.returncode == 0, r.stderr
    return r.stdout


def section(text: str, title: str) -> str:
    return text.split("## " + title)[1].split("\n## ")[0]


# ---- 失敗の分類と戻し先 ----


def test_record_failure_classifies_and_rejects_unknown_class(repo):
    assert import_plan(repo, PLAN).returncode == 0
    r = ledger(repo, "record-failure", "IT-901", "--class", "不具合", "--note", "x", "--by", "STK-001")
    assert r.returncode == 1
    r = ledger(repo, "record-failure", "IT-999", "--class", "product_defect", "--note", "x", "--by", "STK-001")
    assert r.returncode == 1 and "IT-999" in r.stderr
    r = ledger(repo, "record-failure", "IT-901", "--class", "product_defect", "--note", "取消後も選択肢に出ない",
               "--fix", "DEV-INT-001-02", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    d = tc(repo, "IT-901")
    assert d["execution_result"] == "failed" and d["failure"]["class"] == "product_defect"
    assert d["failure"]["fix"] == "DEV-INT-001-02"


def test_failure_is_shown_with_class(ready_repo):
    assert ledger(ready_repo, "record-failure", "IT-901", "--class", "environment", "--note", "DBの権限不足",
                  "--by", "STK-001").returncode == 0
    out = board(ready_repo)
    line = next(ln for ln in section(out, "失敗").splitlines() if "IT-901" in ln)
    assert "環境問題" in line and "DBの権限不足" in line


# ---- 手で確かめた結果（業務シナリオ・ユーザー確認・ブラウザ操作） ----


def test_record_check_for_manual_items_only(ready_repo):
    r = ledger(ready_repo, "record-check", "IT-901", "--result", "passed", "--note", "x", "--by", "STK-001")
    assert r.returncode == 1 and "automated" in r.stderr          # 自動テストはvalidateで記録する
    r = ledger(ready_repo, "record-check", "ST-901", "--result", "passed", "--note", "画面で通した", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    d = tc(ready_repo, "ST-901")
    assert d["execution_result"] == "passed" and d["manual_check"]["checked_by"] == "STK-001"
    assert "ST-901" in section(board(ready_repo), "合格")


def set_method(root: Path, tid: str, method: str) -> None:
    d = tc(root, tid)
    d["verification_method"] = method
    (root / "ledger" / "test_cases" / f"{tid}.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")


def test_record_check_rejects_browser_automation(ready_repo):
    # browser_automation はテストコードで確かめる。結果は validate・rerun-integration で記録し、手の記録は受け付けない
    set_method(ready_repo, "IT-901", "browser_automation")
    r = ledger(ready_repo, "record-check", "IT-901", "--result", "passed", "--note", "x", "--by", "STK-001")
    assert r.returncode == 1 and "browser_automation" in r.stderr
    assert tc(ready_repo, "IT-901").get("manual_check") is None


# ---- 感度確認 ----


def test_record_sensitivity_requires_pass(ready_repo):
    r = ledger(ready_repo, "record-sensitivity", "IT-901", "--how", "導出の条件を消す", "--by", "STK-001")
    assert r.returncode == 1 and "合格" in r.stderr
    set_passed(ready_repo, "IT-901")
    r = ledger(ready_repo, "record-sensitivity", "IT-901", "--how", "導出の条件を消すと落ち、戻すと通った", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert tc(ready_repo, "IT-901")["sensitivity"]["how"].startswith("導出の条件")
    set_passed(ready_repo, "IT-902")
    r = ledger(ready_repo, "record-sensitivity", "IT-902", "--exempt", "外部の実物でしか壊せない", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert tc(ready_repo, "IT-902")["sensitivity"]["exempt_reason"] == "外部の実物でしか壊せない"


def test_test_defect_invalidates_sensitivity(ready_repo):
    # テスト不良と分類したら、以前の感度確認は今のテストコードの保証にならない（直した後にやり直させる）
    set_passed(ready_repo, "IT-901")
    assert ledger(ready_repo, "record-sensitivity", "IT-901", "--how", "条件を消すと落ち、戻すと通った", "--by", "STK-001").returncode == 0
    r = ledger(ready_repo, "record-failure", "IT-901", "--class", "test_defect", "--note", "断言の対象を取り違えた",
               "--fix", "TST-INT-001-03", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    d = tc(ready_repo, "IT-901")
    assert "sensitivity" not in d
    assert d["sensitivity_history"][0]["how"].startswith("条件を消す")
    assert d["sensitivity_history"][0]["invalidated_reason"] == "テスト不良と分類した"


def test_retrofit_pass_invalidates_sensitivity(monkeypatch):
    # テストコードを書き直したTask（後付け）の合格をvalidateが記録したら、以前の感度確認は無効にする。
    # 単なる合格（passed）・赤の確認（red）では消さない
    from conftest import load_ledger

    mod = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py", "ledger_under_test")
    sens = {"how": "条件を消すと落ち、戻すと通った", "checked_by": "STK-001"}
    store = {tid: {"id": tid, "sensitivity": dict(sens)} for tid in ("IT-901", "IT-902", "IT-903")}
    patch_ledger(monkeypatch, mod, "load_entity", lambda kind, tid: store.get(tid))
    patch_ledger(monkeypatch, mod, "save_yaml", lambda path, data: None)
    patch_ledger(monkeypatch, mod, "_current_head", lambda: "abc123")
    mod._update_test_case_execution_results({"IT-901": "retrofit", "IT-902": "passed", "IT-903": "red"})
    assert "sensitivity" not in store["IT-901"]
    assert store["IT-901"]["sensitivity_history"][0]["invalidated_reason"] == "テストコードを書き直したTaskの合格を記録した"
    assert store["IT-902"]["sensitivity"] == sens
    assert store["IT-903"]["sensitivity"] == sens


@pytest.mark.parametrize("cls", ["product_defect", "environment"])
def test_other_failures_keep_sensitivity(ready_repo, cls):
    # テストコードが変わらない失敗では、感度確認を消さない
    set_passed(ready_repo, "IT-901")
    assert ledger(ready_repo, "record-sensitivity", "IT-901", "--how", "条件を消すと落ち、戻すと通った", "--by", "STK-001").returncode == 0
    assert ledger(ready_repo, "record-failure", "IT-901", "--class", cls, "--note", "落ちた", "--by", "STK-001").returncode == 0
    assert tc(ready_repo, "IT-901")["sensitivity"]["how"].startswith("条件を消す")


# ---- 再実行が必要（合格の後に製品コードが変わった） ----


def test_rerun_needed_only_after_product_code_change(ready_repo):
    set_passed(ready_repo, "IT-901")
    assert "IT-901" in section(board(ready_repo), "合格")
    (ready_repo / "notes.md").write_text("製品コードではない\n", encoding="utf-8")
    git(ready_repo, "add", "-A")
    git(ready_repo, "commit", "-q", "-m", "docs")
    assert "IT-901" in section(board(ready_repo), "合格")             # 製品コード以外の変更では再実行にしない
    (ready_repo / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    out = board(ready_repo)                                            # まだコミットしていない変更も含める
    assert "IT-901" in section(out, "再実行が必要")
    assert "IT-901" not in section(out, "合格")


# ---- 結合テスト結果（DOC-F6-002）：提出物の結合テスト用の節 ----


def test_integration_result_has_its_own_sections(ready_repo):
    set_passed(ready_repo, "IT-901")
    assert ledger(ready_repo, "record-sensitivity", "IT-901", "--how", "条件を消すと落ち、戻すと通った", "--by", "STK-001").returncode == 0
    assert ledger(ready_repo, "record-failure", "IT-902", "--class", "product_defect", "--note", "画面に出ない",
                  "--fix", "DEV-INT-001-02", "--by", "STK-001").returncode == 0
    r = ledger(ready_repo, "report", "INT-001")
    assert r.returncode == 0, r.stderr
    text = (ready_repo / "runs" / "reports" / "feature-report-INT-001.md").read_text(encoding="utf-8")
    assert "document_id: DOC-F6-002" in text
    for heading in ("### 2-1. 実施結果", "### 2-2. 検出不具合", "### 2-3. 残課題", "### 2-4. 合否判定"):
        assert heading in text, heading
    assert "失敗確認（実装前）" not in text and "## 5. 結合テストへの引継ぎ" not in text   # 単体テスト向けの節は出さない
    row = next(ln for ln in text.splitlines() if ln.startswith("| IT-901 "))
    assert "合格" in row and "条件を消すと落ち" in row
    defects = text.split("### 2-2. 検出不具合")[1].split("### 2-3.")[0]
    assert "IT-902" in defects and "製品不具合" in defects and "DEV-INT-001-02" in defects
    remaining = text.split("### 2-3. 残課題")[1].split("### 2-4.")[0]
    assert "IT-903" in remaining
    verdict = text.split("### 2-4. 合否判定")[1].split("\n## ")[0]
    assert "不合格" in verdict
    # 合格の前に次の失敗を記録すると、前の記録は「解消」でなく「置き換え」として残る（6d の 3b）
    assert ledger(ready_repo, "record-failure", "IT-902", "--class", "environment", "--note", "接続が切れた",
                  "--by", "STK-001").returncode == 0
    assert ledger(ready_repo, "report", "INT-001").returncode == 0
    text = (ready_repo / "runs" / "reports" / "feature-report-INT-001.md").read_text(encoding="utf-8")
    rows = [line for line in text.split("### 2-2. 検出不具合")[1].split("### 2-3.")[0].splitlines() if line.startswith("| IT-902 ")]
    assert [("画面に出ない" in r, "次の失敗に置き換え" in r, "未解消" in r) for r in rows] == [(True, True, False), (False, False, True)]


# ---- 全件の再実行（Taskの状態を変えずに、結合テストを実行して結果を記録し直す） ----

FAKE_RUNNER = '''import sys
cases = [("test_seam_IT_901", None), ("test_seam_IT_902", "<failure message='x'/>")]
xml = "".join(f'<testcase classname="t" name="{n}">{f or ""}</testcase>' for n, f in cases)
open(sys.argv[1], "w", encoding="utf-8").write(f'<testsuite>{xml}</testsuite>')
'''


def with_runner(root: Path) -> None:
    (root / "fake_it.py").write_text(FAKE_RUNNER, encoding="utf-8")
    scope = yaml.safe_load((root / "project_scope.yaml").read_text(encoding="utf-8"))
    scope["test_runner"] = {"default_component": "app", "components": {"app": {
        "cwd": ".", "commands": {"integration_test": ["python", "fake_it.py", "{junit}"]}}}}
    (root / "project_scope.yaml").write_text(yaml.safe_dump(scope), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "runner")


def test_rerun_integration_records_results_without_changing_tasks(ready_repo):
    with_runner(ready_repo)
    task_before = yaml.safe_load((ready_repo / "ledger" / "tasks" / "TST-INT-001-01.yaml").read_text(encoding="utf-8"))["status"]
    r = ledger(ready_repo, "rerun-integration")
    assert r.returncode == 1                                   # 失敗・見つからないものがある
    head = git(ready_repo, "rev-parse", "HEAD")
    assert tc(ready_repo, "IT-901")["execution_result"] == "passed" and head.startswith(tc(ready_repo, "IT-901")["executed_revision"])
    assert tc(ready_repo, "IT-902")["execution_result"] == "failed"
    assert "IT-903" in r.stdout and "見つからない" in r.stdout   # テスト結果に無い
    assert "ST-901" not in r.stdout                             # 手で確かめるもの（業務シナリオ）は対象外
    assert yaml.safe_load((ready_repo / "ledger" / "tasks" / "TST-INT-001-01.yaml").read_text(encoding="utf-8"))["status"] == task_before
    # 合格の後に製品コードを変えると再実行が必要になり、再実行（コミット後）で合格に戻る
    (ready_repo / "src" / "app.py").write_text("x = 9\n", encoding="utf-8")
    assert "IT-901" in section(board(ready_repo), "再実行が必要")
    git(ready_repo, "add", "-A")
    git(ready_repo, "commit", "-q", "-m", "change")
    ledger(ready_repo, "rerun-integration")
    assert "IT-901" in section(board(ready_repo), "合格")


def test_rerun_integration_includes_browser_automation_items(ready_repo):
    # browser_automation のIT（Playwright等）も、integration_test を持つコンポーネントの結果から記録し直す
    set_method(ready_repo, "IT-901", "browser_automation")
    git(ready_repo, "add", "-A")
    git(ready_repo, "commit", "-q", "-m", "browser_automation")
    with_runner(ready_repo)
    ledger(ready_repo, "rerun-integration")
    d = tc(ready_repo, "IT-901")
    assert d["execution_result"] == "passed" and d["executed_revision"]
    # 画面の再確認が「再実行が必要」に出たとき、案内は rerun-integration（record-check ではない）
    (ready_repo / "src" / "app.py").write_text("x = 8\n", encoding="utf-8")
    line = next(ln for ln in section(board(ready_repo), "再実行が必要").splitlines() if "IT-901" in ln)
    assert "rerun-integration" in line and "record-check" not in line


# ---- 締め：結合テスト計画のHuman Gate ----


def test_integration_human_gate_requires_all_passed_sensitivity_and_fresh(ready_repo):
    # Human Gateは、レビューで承認された後（human_review）にだけ記録できる
    path = ready_repo / "ledger" / "features" / "INT-001.yaml"
    f = yaml.safe_load(path.read_text(encoding="utf-8"))
    f["status"] = "human_review"
    path.write_text(yaml.safe_dump(f, allow_unicode=True), encoding="utf-8")
    set_passed(ready_repo, "IT-901")
    r = ledger(ready_repo, "human-gate", "INT-001", "--approve", "--by", "STK-001")
    assert r.returncode == 1
    assert "IT-902" in r.stderr and "合格していない" in r.stderr          # 未実行
    assert "IT-901" in r.stderr and "感度確認" in r.stderr                # 合格だが感度確認が無い
    (ready_repo / "src" / "app.py").write_text("x = 3\n", encoding="utf-8")
    r = ledger(ready_repo, "human-gate", "INT-001", "--approve", "--by", "STK-001")
    assert "IT-901" in r.stderr and "再実行" in r.stderr                  # 合格の後に製品コードが変わった
