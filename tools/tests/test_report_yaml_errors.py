"""エージェントが書いた報告・計画のYAMLが読めないとき、トレースバックではなく位置と直し方を示すことの回帰テスト。

引用符なしの値に「: 」を含む完了報告で、`validate`がトレースバックで止まることが繰り返されたため。
"""
import yaml
from test_integration_readiness import PLAN, import_plan, ledger, repo  # noqa: F401

BROKEN = "task_id: X\nsuggested_fix: 型を { updated_at: string } にする\n"


def assert_readable_error(r, label):
    assert r.returncode == 1
    assert "Traceback" not in r.stderr
    assert f"{label}をYAMLとして読めません" in r.stderr
    assert "2行目" in r.stderr
    assert "suggested_fix: 型を { updated_at: string } にする" in r.stderr   # 該当行を示す
    assert "ダブルクォートで囲む" in r.stderr


def test_validate_shows_position_and_fix_for_unreadable_report(repo):
    assert import_plan(repo, PLAN).returncode == 0
    task_file = sorted((repo / "ledger" / "tasks").glob("*.yaml"))[0]
    task = yaml.safe_load(task_file.read_text(encoding="utf-8"))
    task["status"] = "verification"       # validate が受け付ける状態（run の後）
    task_file.write_text(yaml.safe_dump(task, allow_unicode=True, sort_keys=False), encoding="utf-8")
    path = repo / "broken.yaml"
    path.write_text(BROKEN, encoding="utf-8")
    assert_readable_error(ledger(repo, "validate", task_file.stem, str(path)), "完了報告")


def test_import_review_shows_position_and_fix_for_unreadable_report(repo):
    path = repo / "broken.yaml"
    path.write_text(BROKEN, encoding="utf-8")
    assert_readable_error(ledger(repo, "import-review", str(path)), "レビュー報告")


def test_import_plan_shows_position_and_fix_for_unreadable_plan(repo):
    path = repo / "broken.yaml"
    path.write_text(BROKEN, encoding="utf-8")
    assert_readable_error(ledger(repo, "import-plan", str(path)), "計画ファイル")
