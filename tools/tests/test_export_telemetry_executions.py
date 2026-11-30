# OB-01 順2：`export` の既定の対象から「実行」を外す。実行は、起動の終了時に、実行した端末の人が送る（他人の実行を自分の名前で送らない）。
#
# - 既定の `export`・`status` は、実行（claude_execution_*）を数えず、送らない。人の判断（Human Gate）と台帳のイベントだけ。
# - `--include-executions` を付けたときだけ、実行も対象にする（補充・過去分）。
# - `--only executions`・`--include-local-runs` は、`--include-executions` が無いと拒否する（終了コード 2）。
# - 実行のイベントの `user_name` は、実行の記録の executor。無ければ「(不明)」（送信した人の名前で埋めない）。人の判断・台帳のイベントは、これまでどおり送信した人。
import json

import pytest
from test_export_telemetry import _by_key, _exec, _w, ws  # noqa: F401  （ws は fixture）

import export_telemetry as et  # noqa: E402  （test_export_telemetry が tools/ を sys.path に入れる）


def _dry_run_lines(root, *extra):
    assert et.main(["--root", str(root), "export", "--dry-run", *extra]) == 0
    path = root / "runs" / "telemetry" / "dry-run.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _names(lines):
    return sorted({line["name"] for line in lines})


def test_the_default_export_leaves_executions_out(ws):  # noqa: F811
    lines = _dry_run_lines(ws)
    assert not [n for n in _names(lines) if n.startswith("claude_execution_")]
    assert _names(lines) == [et.EVENT_GATE]
    assert len(lines) == 3          # 人の判断だけ（フィクスチャの実行 4件は含めない）


def test_include_executions_brings_them_back(ws):  # noqa: F811
    lines = _dry_run_lines(ws, "--include-executions")
    assert len(lines) == 7
    assert {et.EVENT_COMPLETED, et.EVENT_FAILED, et.EVENT_CANCELLED} <= set(_names(lines))


@pytest.mark.parametrize("extra", [["--only", "executions"], ["--include-local-runs"]])
def test_executions_options_without_include_executions_are_refused(ws, capsys, extra):  # noqa: F811
    assert et.main(["--root", str(ws), "export", "--dry-run", *extra]) == 2
    assert "--include-executions" in capsys.readouterr().err
    assert not (ws / "runs" / "telemetry" / "dry-run.jsonl").exists()      # 何も書かない


def test_executions_options_with_include_executions_are_accepted(ws):  # noqa: F811
    assert et.main(["--root", str(ws), "export", "--dry-run", "--only", "executions", "--include-executions"]) == 0
    assert et.main(["--root", str(ws), "export", "--dry-run", "--include-executions", "--include-local-runs"]) == 0


def test_status_leaves_executions_out_by_default(ws, capsys):  # noqa: F811
    assert et.main(["--root", str(ws), "status"]) == 0
    assert "イベント：3件" in capsys.readouterr().out
    assert et.main(["--root", str(ws), "status", "--include-executions"]) == 0
    assert "イベント：7件" in capsys.readouterr().out
    assert et.main(["--root", str(ws), "status", "--include-local-runs"]) == 2


def test_a_real_send_without_include_executions_does_not_send_executions(ws):  # noqa: F811
    class Sender:
        sent: list = []

        def send(self, events):
            Sender.sent += events
            return True

        def close(self):
            pass

    Sender.sent = []
    events = et.build_events(ws, "all", include_executions=False)
    et.export(ws, events, Sender)
    assert {e["key"].split(":")[0] for e in Sender.sent} == {"gate"}


def test_execution_user_name_is_the_recorded_executor_or_unknown(ws):  # noqa: F811
    _w(ws / "ledger" / "executions" / "EXEC-DEV-XXX-01-02.yaml",
       _exec("EXEC-DEV-XXX-01-02", "DEV-XXX-01", 2, "succeeded", executor="早川"))
    events = _by_key(et.build_events(ws, "executions"))
    assert events["execution:EXEC-DEV-XXX-01-02"]["attributes"]["user_name"] == "早川"
    assert events["execution:EXEC-DEV-XXX-01-03"]["attributes"]["user_name"] == et.UNKNOWN_EXECUTOR == "(不明)"


def test_the_sender_name_never_fills_in_for_a_missing_executor(ws, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TELEMETRY_USER_NAME", "送った人")
    events = et.build_events(ws, "all")
    by_kind = {e["key"].split(":")[0]: e["attributes"]["user_name"] for e in events}
    assert by_kind["execution"] == "(不明)"
    assert by_kind["gate"] == "送った人"          # 人の判断は、これまでどおり送信した人


# ---------- 送信済みの記録の置き場所（worktree をまたいで本体の1か所） ----------

def _git_repo_with_worktree(tmp_path):
    import subprocess

    def git(cwd, *args):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "base")
    wt = tmp_path / "wt"
    git(main, "worktree", "add", "-q", str(wt), "-b", "side")
    return main, wt


def test_sent_records_are_shared_between_a_worktree_and_the_main_work_tree(tmp_path):
    main, wt = _git_repo_with_worktree(tmp_path)
    assert et._telemetry_dir(wt) == et._telemetry_dir(main) == main.resolve() / "runs" / "telemetry"


def test_a_key_sent_from_a_worktree_counts_as_sent_in_the_main_work_tree(tmp_path):
    main, wt = _git_repo_with_worktree(tmp_path)
    ev = {"key": "gate:A", "name": et.EVENT_GATE, "time": "2026-01-01T00:00:00+09:00", "attributes": {}}

    class Sender:
        def send(self, events):
            return True

        def close(self):
            pass

    et.export(wt, [ev], Sender)
    assert "gate:A" in et.load_sent(main)
    assert et.export(main, [ev], Sender) == (0, 0)          # 本体から送り直しても、もう一度は送らない


def test_outside_a_git_work_tree_the_root_itself_is_used(tmp_path):
    assert et._telemetry_dir(tmp_path) == tmp_path / "runs" / "telemetry"


def test_local_run_user_name_is_its_executor_or_unknown(ws):  # noqa: F811
    _w(ws / "runs" / "reports" / "review-FUNC-AAA-exec.yaml",
       {"feature_id": "FUNC-AAA", "agent_type": "feature-reviewer", "is_error": False,
        "started_at": "2026-01-10T10:00:00+09:00", "finished_at": "2026-01-10T10:01:00+09:00", "executor": "早川"})
    _w(ws / "runs" / "reports" / "test-analysis-FUNC-AAA-exec.yaml",
       {"feature_id": "FUNC-AAA", "agent_type": "test-planner", "is_error": False,
        "started_at": "2026-01-10T10:00:00+09:00", "finished_at": "2026-01-10T10:01:00+09:00"})
    local = {e["key"]: e["attributes"]["user_name"] for e in et.build_events(ws, "executions", include_local_runs=True)
             if e["key"].startswith("local-run:")}
    assert sorted(local.values()) == ["(不明)", "早川"]
