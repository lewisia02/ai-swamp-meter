# ledger.py import-plan の --reason-ref ゲートの回帰テスト。
#
# 「コーディングフェーズで出た問題点は、未決事項・意思決定
# 管理表に転記してから設計（計画）に戻す」を、ledger.pyで機械的に強制する。
# planningより先へ進んだFeatureの計画をやり直す（import-plan再実行）には、
# 管理表に実在するTBD-*/DEC-*の指定を必須にする。
#
# REPO_ROOT はledger.py内で`__file__`から固定されるため、本物のリポジトリとは別に
# tools/一式を一時ディレクトリへ複写し、独立したLedgerで検証する（実データを汚さない）。
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def fake_repo(tmp_path):
    tools_dst = tmp_path / "tools"
    tools_dst.mkdir()
    from conftest import copy_tools

    copy_tools(tools_dst)

    subprocess.run(
        [sys.executable, str(tools_dst / "ledger.py"), "init"],
        cwd=tmp_path, check=True, capture_output=True, encoding="utf-8",
    )

    # planningより先へ進んだFeatureを直接置く（import-plan以外の経路で既に進んだ状態を模擬）。
    feature_path = tmp_path / "ledger" / "features" / "FUNC-100.yaml"
    feature_path.write_text(yaml.safe_dump({
        "feature_id": "FUNC-100", "title": "テスト用Feature", "status": "executing",
        "plan_version": 1, "source_requirements": [], "functional_units": [],
    }, allow_unicode=True), encoding="utf-8")

    # 管理表にDEC-001だけを登録しておく。
    mgmt_dir = tmp_path / "docs" / "01_Management" / "01_ScheduleProgress"
    mgmt_dir.mkdir(parents=True)
    (mgmt_dir / "未決事項・意思決定管理表.md").write_text(textwrap.dedent("""\
        # 管理表

        ## 意思決定

        | ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
        |---|---|---|---|---|---|---|---|
        | DEC-001 | テスト用の決定 | ダミー | 2026-09-25 | STK-003 | 個別承認 | 承認済み（2026-09-25・STK-003） |  |

        ## 未決事項

        | ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
        |---|---|---|---|---|---|
        """), encoding="utf-8")

    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump({"feature_id": "FUNC-100"}, allow_unicode=True), encoding="utf-8")

    return tmp_path, tools_dst / "ledger.py", plan_path, feature_path


def run_import_plan(fake_repo, extra_args):
    from conftest import with_pattern_choice

    tmp_path, ledger_py, plan_path, _ = fake_repo
    return subprocess.run(
        [sys.executable, str(ledger_py), *with_pattern_choice(("import-plan", str(plan_path), *extra_args))],
        cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace",
    )


def test_replan_without_reason_ref_is_rejected(fake_repo):
    result = run_import_plan(fake_repo, [])
    assert result.returncode == 1
    assert "--reason-ref" in result.stdout or "--reason-ref" in result.stderr


def test_replan_with_nonexistent_reason_ref_is_rejected(fake_repo):
    result = run_import_plan(fake_repo, ["--reason-ref", "TBD-999"])
    assert result.returncode == 1
    assert "見つかりません" in result.stdout or "見つかりません" in result.stderr


def test_replan_with_existing_reason_ref_succeeds_and_is_recorded(fake_repo):
    tmp_path, _, _, feature_path = fake_repo
    result = run_import_plan(fake_repo, ["--reason-ref", "dec-001"])  # 大文字小文字を問わない
    assert result.returncode == 0, result.stdout + result.stderr
    feature = yaml.safe_load(feature_path.read_text(encoding="utf-8"))
    assert feature["status"] == "planning"
    assert feature["replan_history"][0]["reason_ref"] == "DEC-001"
    assert feature["replan_history"][0]["from_status"] == "executing"


def test_fresh_feature_does_not_require_reason_ref(fake_repo):
    tmp_path, ledger_py, plan_path, feature_path = fake_repo
    feature_path.unlink()  # 新規Feature（既存レコード無し）
    result = subprocess.run(
        [sys.executable, str(ledger_py), "import-plan", str(plan_path)],
        cwd=tmp_path, capture_output=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stdout + result.stderr
