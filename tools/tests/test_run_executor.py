# OB-01 順1：実行した人（executor）を、実行の記録に残す。
#
# - `run` は、実行の記録を作るときに executor を書く（環境変数 TELEMETRY_USER_NAME、無ければ git config user.name）。
# - 名前が取れないときは、executor の項目を足さない（空の値を事実として残さない）。
# - Schema は、executor の無い古い記録（本物の台帳の全件）も、ある新しい記録も通す。
# - 独立分析・レビューなどの軽量な記録（*-exec.yaml）にも executor が付く。
import json
import sys
from pathlib import Path

import pytest
import yaml
from test_run_brief import executions, repo, run  # noqa: F401  （repo は fixture。run は ledger.py run を流す）

TOOLS = Path(__file__).resolve().parents[1]
REAL_LEDGER = TOOLS.parent / "ledger"
sys.path.insert(0, str(TOOLS))


def _schema() -> dict:
    return json.loads((TOOLS / "schemas" / "execution.schema.json").read_text(encoding="utf-8"))


def _errors(instance: dict) -> list[str]:
    """executor の追加で増えうる指摘（executor の型の誤り・未知の項目）だけ。

    既存の食い違い（この変更の前から）は見ない：Schema の plan_version は整数だが、台帳の実行の記録は null を持つ（441件）。
    usage 等も、偽の claude の応答では null になる。実行の記録は、書き込み・読み込みで Schema の検査を受けない。"""
    from jsonschema import Draft202012Validator
    return [e.message for e in Draft202012Validator(_schema()).iter_errors(instance)
            if list(e.absolute_path) == ["executor"] or e.validator == "additionalProperties"]


@pytest.fixture()
def no_git_name(monkeypatch, tmp_path_factory):
    """git の設定から user.name だけが取れない環境にする。

    利用者の設定を空にすると、改行の変換（core.autocrlf）など他の設定まで変わり、準備の後で作業ツリーが「変更あり」に見える。
    そこで、利用者の設定を写し、user.* だけを除いた設定ファイルを使う。"""
    import subprocess
    listed = subprocess.run(["git", "config", "--global", "--list"], capture_output=True, encoding="utf-8", errors="replace").stdout
    cfg = tmp_path_factory.mktemp("gitcfg") / "gitconfig"
    cfg.write_text("", encoding="utf-8")
    for line in listed.splitlines():
        key, _, value = line.partition("=")
        if key and not key.startswith("user."):
            subprocess.run(["git", "config", "--file", str(cfg), "--add", key, value], check=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))     # システムの設定（Windows の core.autocrlf など）は残す。user.name は通常ここに無い
    monkeypatch.delenv("TELEMETRY_USER_NAME", raising=False)


def test_executor_name_prefers_the_environment_variable(monkeypatch, tmp_path):
    from ledgerlib.gitops import executor_name
    monkeypatch.setenv("TELEMETRY_USER_NAME", "早川")
    assert executor_name(tmp_path) == "早川"


def test_executor_name_falls_back_to_git_user_name_in_the_given_work_copy(monkeypatch, tmp_path, no_git_name):
    import subprocess
    from ledgerlib.gitops import executor_name
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "山田"], cwd=tmp_path, check=True)
    assert executor_name(tmp_path) == "山田"


def test_no_name_means_no_executor_field(tmp_path, no_git_name):
    import subprocess
    from ledgerlib import gitops
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert gitops.executor_name(tmp_path) == ""
    from unittest import mock
    with mock.patch.object(gitops, "executor_name", return_value=""):
        assert gitops.executor_fields() == {}


def test_run_writes_the_executor_into_the_execution_record(repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TELEMETRY_USER_NAME", "早川")
    r = run(repo, "TST-100-01")
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    [execution] = executions(repo)
    assert execution["executor"] == "早川"
    assert _errors(execution) == []


def test_run_leaves_executor_out_when_no_name_is_available(repo, no_git_name, monkeypatch):  # noqa: F811
    # user.name の設定は無いが、コミットの署名は環境変数で与える（git が署名を要求するため。executor の名前としては数えない）
    for k, v in {"GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com",
                 "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@example.com"}.items():
        monkeypatch.setenv(k, v)
    r = run(repo, "TST-100-01")
    assert (repo / "prompts.log").exists(), r.stdout + r.stderr
    [execution] = executions(repo)
    assert "executor" not in execution
    assert _errors(execution) == []


def test_the_schema_accepts_every_real_execution_record_old_and_new():
    files = sorted((REAL_LEDGER / "executions").glob("*.yaml"))
    if not files:
        pytest.skip("本物の台帳に実行の記録が無い")
    bad = {p.name: _errors(yaml.safe_load(p.read_text(encoding="utf-8"))) for p in files}
    assert {k: v for k, v in bad.items() if v} == {}


def test_the_schema_rejects_a_non_string_executor():
    base = {"execution_id": "EXEC-DEV-001-01-01", "task_id": "DEV-001-01", "attempt": 1, "plan_version": 1,
            "status": "running", "started_at": "2026-11-06T10:00:00+09:00"}
    assert _errors({**base, "executor": "早川"}) == []
    assert _errors({**base, "executor": 7}) != []


def test_readonly_analysis_record_carries_the_executor(tmp_path, monkeypatch):
    """独立分析・レビューなどの軽量な記録（*-exec.yaml）。"""
    from ledgerlib.agents import common
    monkeypatch.setenv("TELEMETRY_USER_NAME", "早川")
    fake = common.HeadlessResult(stdout="", stderr="", result_json={"is_error": True}, is_error=True, result_text="",
                                 started_at="2026-11-06T10:00:00+09:00", finished_at="2026-11-06T10:01:00+09:00")
    monkeypatch.setattr(common, "_run_claude_headless", lambda *a, **k: fake)
    exec_path = tmp_path / "x-exec.yaml"
    rc = common._run_readonly_analysis("feature-reviewer", "FUNC-100", "p", tmp_path / "r.yaml", exec_path, "findings", "next")
    assert rc == 1
    assert yaml.safe_load(exec_path.read_text(encoding="utf-8"))["executor"] == "早川"
