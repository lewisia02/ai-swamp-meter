# ledger.py cost（コスト実績）の集計の回帰テスト。
#
# 会話記録（JSONL）は同じ応答が複数行に書かれる（実データで448行が一意206件だった）ため、
# 応答IDで重複を除かないとトークン数が過大になる。あわせて次を確かめる：
#   - 集計期間の外の応答、<synthetic>（APIエラー時の空の応答）を数えない
#   - headless実行（Worker・テスター）のセッションを、メインセッションに二重に数えない
#   - サブエージェントを agentType ごとに集計する
#   - 実行記録の model_usage をモデル別に出す
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REAL_ROOT = Path(__file__).resolve().parents[2]
MODEL = "claude-test-model"


@pytest.fixture()
def fake_repo(tmp_path):
    repo = tmp_path / "repo"
    tools_dst = repo / "tools"
    tools_dst.mkdir(parents=True)
    from conftest import copy_tools

    copy_tools(tools_dst)
    subprocess.run(
        [sys.executable, str(tools_dst / "ledger.py"), "init"],
        cwd=repo, check=True, capture_output=True, encoding="utf-8",
    )
    return repo, tools_dst / "ledger.py"


def _dump(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def _message(message_id: str, ts: str, out: int, model: str = MODEL) -> str:
    return json.dumps({
        "timestamp": ts,
        "message": {"id": message_id, "model": model,
                    "usage": {"input_tokens": 1, "output_tokens": out,
                              "cache_read_input_tokens": 10, "cache_creation_input_tokens": 2}},
    })


def _run_cost(repo: Path, ledger_py: Path, claude_dir: Path) -> str:
    result = subprocess.run(
        [sys.executable, str(ledger_py), "cost", "FUNC-901"],
        cwd=repo, capture_output=True, encoding="utf-8", errors="replace",
        env={**__import__("os").environ, "CLAUDE_CONFIG_DIR": str(claude_dir)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _project_dir(repo: Path, ledger_py: Path, claude_dir: Path) -> Path:
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ledger_py.parent)!r})
        sys.path.append({str(Path(__file__).resolve().parent)!r})
        import ledger
        from conftest import add_package_names
        add_package_names(ledger)
        print(ledger.REPO_ROOT)
    """)
    root = subprocess.run([sys.executable, "-c", script], cwd=repo, capture_output=True,
                          encoding="utf-8", check=True).stdout.strip()
    return claude_dir / "projects" / re.sub(r"[^A-Za-z0-9]", "-", root)


def test_cost_counts_each_response_once_and_separates_sources(fake_repo, tmp_path):
    repo, ledger_py = fake_repo
    _dump(repo / "ledger" / "features" / "FUNC-901.yaml", {
        "feature_id": "FUNC-901",
        "selection": {"selected_at": "2026-09-01T00:00:00+00:00"},
        "human_gate": {"decision": "approved", "decided_at": "2026-09-02T00:00:00+00:00"},
        "replan_history": [{"reason_ref": "DEC-1"}, {"reason_ref": "DEC-2"}],
    })
    _dump(repo / "ledger" / "tasks" / "DEV-901-01.yaml", {"id": "DEV-901-01", "feature_id": "FUNC-901"})
    _dump(repo / "ledger" / "executions" / "EXEC-DEV-901-01-01.yaml", {
        "execution_id": "EXEC-DEV-901-01-01", "task_id": "DEV-901-01", "status": "succeeded",
        "transcript_ref": "(session_id=aaaaaaaa-0000-0000-0000-000000000001)",
        "usage": {"input_tokens": 10, "output_tokens": 20,
                  "cache_read_input_tokens": 30, "cache_creation_input_tokens": 40},
        "model_usage": {MODEL: {"inputTokens": 10, "outputTokens": 20, "cacheReadInputTokens": 30,
                                "cacheCreationInputTokens": 40, "costUSD": 0.5}},
        "total_cost_usd": 0.5,
    })

    claude_dir = tmp_path / "claude"
    project = _project_dir(repo, ledger_py, claude_dir)
    project.mkdir(parents=True)
    # メインセッション：m1は3行に重複、m2は期間内、m3は期間外、<synthetic>は数えない
    (project / "main-session.jsonl").write_text("\n".join([
        _message("m1", "2026-09-01T01:00:00Z", 100),
        _message("m1", "2026-09-01T01:00:01Z", 100),
        _message("m1", "2026-09-01T01:00:02Z", 100),
        _message("m2", "2026-09-01T02:00:00Z", 50),
        _message("m3", "2026-09-05T00:00:00Z", 999),
        _message("m4", "2026-09-01T03:00:00Z", 0, model="<synthetic>"),
    ]), encoding="utf-8")
    # headless実行のセッションは、メインに数えない
    (project / "aaaaaaaa-0000-0000-0000-000000000001.jsonl").write_text(_message("h1", "2026-09-01T01:30:00Z", 5000), encoding="utf-8")
    # サブエージェント
    sub_dir = project / "main-session" / "subagents"
    sub_dir.mkdir(parents=True)
    (sub_dir / "agent-a1.jsonl").write_text(_message("s1", "2026-09-01T04:00:00Z", 7), encoding="utf-8")
    (sub_dir / "agent-a1.meta.json").write_text(json.dumps({"agentType": "fork"}), encoding="utf-8")

    out = _run_cost(repo, ledger_py, claude_dir)

    main_row = next(ln for ln in out.splitlines() if ln.startswith("| メインセッション |"))
    assert "| 2応答 | 2 | 150 | 20 | 4 |" in main_row, main_row
    assert "5,000" not in out and "999" not in out
    assert "<synthetic>" not in out
    sub_row = next(ln for ln in out.splitlines() if ln.startswith("| サブエージェント：fork |"))
    assert "| 1応答 | 1 | 7 |" in sub_row, sub_row
    dev_row = next(ln for ln in out.splitlines() if ln.startswith("| DEV実行 |"))
    assert f"| {MODEL} | 1回 | 10 | 20 | 30 | 40 | 0.50 |" in dev_row, dev_row
    assert "再計画（replan）：2回" in out


def test_cost_reports_missing_transcripts_instead_of_failing(fake_repo, tmp_path):
    repo, ledger_py = fake_repo
    _dump(repo / "ledger" / "features" / "FUNC-901.yaml", {
        "feature_id": "FUNC-901",
        "selection": {"selected_at": "2026-09-01T00:00:00+00:00"},
    })
    out = _run_cost(repo, ledger_py, tmp_path / "no-such-claude-dir")
    assert "会話記録のフォルダが見つからないため、計測できません" in out
    assert "Task実行の記録がありません" in out
