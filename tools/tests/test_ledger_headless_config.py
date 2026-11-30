# ledger.pyのヘッドレス実行（claude -p）に関する回帰テスト。
#
# claude -p を実際に起動するテストは費用・時間がかかるため置かない。ここでは、
# 「bypassPermissionsへ戻っていないか」「max_attempts/max_budget_usdの配線が
# 外れていないか」をソース・設定ファイルの静的な内容で守る。
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
# 実装は ledger.py と、そこから分けたモジュール（ledgerlib/）にある。全部をつないだ本文を見る
LEDGER_PY = "\n".join(
    p.read_text(encoding="utf-8")
    for p in [ROOT / "tools" / "ledger.py", *sorted((ROOT / "tools" / "ledgerlib").rglob("*.py"))]
)
RULES = yaml.safe_load((ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))


def test_headless_runs_do_not_use_bypass_permissions():
    # bypassPermissionsは「何もかも許可」でHookの穴に気づけない。dontAskに統一する。
    # コメントで経緯に触れている箇所はあるため、実際に--permission-modeへ渡す形だけを見る。
    assert '"--permission-mode", "bypassPermissions"' not in LEDGER_PY


def test_dev_worker_and_tester_run_use_dont_ask():
    # claude -p を起動する入口は1つ（_run_claude_headless。入口が1つだけであることは test_headless_marker.py が確かめる）。
    # run・独立分析・レビューのすべてが、そこを通る
    assert LEDGER_PY.count('"--permission-mode", "dontAsk"') == 1


def test_headless_runs_pass_max_budget_usd():
    assert "--max-budget-usd" in LEDGER_PY


def test_ledger_rules_defines_headless_execution_limits():
    limits = RULES.get("headless_execution", {})
    assert isinstance(limits.get("max_attempts"), int) and limits["max_attempts"] > 0
    assert isinstance(limits.get("max_budget_usd"), (int, float)) and limits["max_budget_usd"] > 0


def test_dev_worker_agent_frontmatter_matches_dont_ask():
    text = (ROOT / ".claude" / "agents" / "dev-worker.md").read_text(encoding="utf-8")
    assert "permissionMode: dontAsk" in text
    assert "permissionMode: bypassPermissions" not in text


def test_project_scope_template_exists_and_is_valid_yaml():
    # project_scope.yamlの雛形がコピー単位に無かった
    template = ROOT / "tools" / "project_scope.template.yaml"
    assert template.exists()
    data = yaml.safe_load(template.read_text(encoding="utf-8"))
    assert "product_code_paths" in data
    assert "test_runner" in data


def test_cmd_run_stops_without_project_scope_yaml():
    # project_scope.yamlが無いと2段目の防御（tester・auditorの禁止パス解決）が
    # 警告だけで機能しなくなる。ledger.py runはこれが無ければ実行前に止まる。
    assert '(REPO_ROOT / "project_scope.yaml").exists()' in LEDGER_PY


def test_cmd_run_warns_when_failure_leaves_new_commits():
    # Workerがコードをコミットした後に完了報告の生成中でAPIエラー（レート制限等）に遭うと、
    # runは「failed」を報告するが、実際にはbase_revision以降に実装のコミットが残っている
    # ことがある。「実装が無い」と決めつけて次を進める前に気づけるよう、失敗報告時に
    # base_revision以降の新規コミットの有無を確認し警告する。
    assert 'f"{base_revision}..HEAD"' in LEDGER_PY
    assert "Workerは実装をコミットした後、完了報告の生成中に止まった可能性があります" in LEDGER_PY


# --- ターン数の上限（--max-turns）：金額では止まらない、ターン数が多い安価な暴走の歯止め ---
# 上限到達は、終了コード1・subtype=error_max_turns・terminal_reason=max_turns・is_error=true で終わる
# （claude -p を --max-turns 2 で実行して実測した形）。

import pytest  # noqa: E402
from conftest import load_ledger, patch_ledger  # noqa: E402

ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test")

MEASURED_MAX_TURNS_RESULT = {
    "type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 3,
    "terminal_reason": "max_turns", "stop_reason": "tool_use", "errors": ["Reached maximum number of turns (2)"],
}


def test_ledger_rules_defines_max_turns():
    assert isinstance(RULES["headless_execution"].get("max_turns"), int) and RULES["headless_execution"]["max_turns"] > 0


def test_the_headless_launch_passes_max_turns():
    # 起動する入口（_run_claude_headless）で付ける。run・独立分析・レビューのすべてが、そこを通る
    assert LEDGER_PY.count("cmd += _max_turns_args()") == 1


def test_max_turns_args_follow_the_rules(monkeypatch):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {"max_turns": 77}})
    assert ledger._max_turns_args() == ["--max-turns", "77"]
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {}})
    assert ledger._max_turns_args() == []      # 未設定なら付けない（既存の案件の動作を変えない）


def test_turn_limit_note_is_shown_for_the_measured_result(monkeypatch):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {"max_turns": 2}})
    note = ledger._turn_limit_note(MEASURED_MAX_TURNS_RESULT)
    assert note and "上限（2）" in note and "num_turns=3" in note


@pytest.mark.parametrize("result_json", [
    {"is_error": True, "terminal_reason": "api_error"},
    {"is_error": False, "terminal_reason": "completed"},
    {}, None, "not a dict",
])
def test_turn_limit_note_is_none_for_other_results(result_json):
    assert ledger._turn_limit_note(result_json) is None


def test_execution_schema_accepts_num_turns_and_terminal_reason():
    execution = {"execution_id": "EXEC-DEV-XXX-01-01", "task_id": "DEV-XXX-01-01", "attempt": 1,
                 "status": "failed", "execution_mode": "headless", "started_at": "2026-01-01T00:00:00+09:00",
                 "num_turns": 3, "terminal_reason": "max_turns"}
    errors = ledger.validate_against_schema(execution, "execution", "execution")
    assert not [e for e in errors if "num_turns" in e or "terminal_reason" in e], errors


def test_the_fallback_timeout_matches_the_rules_when_the_rules_have_no_value(monkeypatch):
    # ルールに値が無い案件（古いコピー）でも、既定値が設定の値と同じ（値が2か所にあるため、片方だけ変わるのを防ぐ）
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {}})
    assert ledger._headless_timeout() == RULES["headless_execution"]["timeout_sec"]


def test_the_fallback_test_case_limit_matches_the_rules_when_the_rules_have_no_value(monkeypatch):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {}})
    assert ledger._max_test_cases_per_run() == RULES["headless_execution"]["max_test_cases_per_run"]


def test_the_timeout_and_the_test_case_limit_follow_the_rules(monkeypatch):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"headless_execution": {"timeout_sec": 123, "max_test_cases_per_run": 7}})
    assert (ledger._headless_timeout(), ledger._max_test_cases_per_run()) == (123, 7)
