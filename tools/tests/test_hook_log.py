# Hookの記録（.claude/hooks/hook_log.py）の回帰テスト。
#
# runs/hook_log.jsonl には、次の問題があった。
# - 読めない行が混ざる：Write・Editでは2つのHookが同時に追記し、行が混ざって壊れた。
# - 秘密の値が平文で残る：DBの接続文字列のパスワード等。
# - 大きくなり続ける：入れ替えが無かった。
# - どの規則に当たったかが、理由の文からしか分からない。
# ここでは、それぞれを記録の部品の振る舞いとして確かめる。実運用の runs/ は使わない（出力先は一時ディレクトリ）。
import json
import multiprocessing
import os
import pathlib
import subprocess
import sys

import pytest

HOOKS = pathlib.Path(__file__).resolve().parents[2] / ".claude" / "hooks"
sys.path.insert(0, str(HOOKS))
import hook_log  # noqa: E402

LONG = "x" * 1400


def _records(directory: pathlib.Path) -> list[dict]:
    lines = (directory / "runs" / "hook_log.jsonl").read_bytes().split(b"\n")
    return [json.loads(line.decode("utf-8")) for line in lines if line]


@pytest.fixture()
def log_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ENFORCE_SCOPE_LOG_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("text, secret", [
    ("export DATABASE_URL='postgresql://app:s3cr3t@localhost:5433/db'", "s3cr3t"),
    ("PGPASSWORD=hunter2 psql -h db", "hunter2"),
    ('echo "API_KEY: abc123def"', "abc123def"),
    ("curl -H 'Authorization: Bearer eyJhbGciOi.xyz' https://x", "eyJhbGciOi.xyz"),
    ("$env:MY_TOKEN = 'tok-999'", "tok-999"),
    ("installer.exe --mode unattended --superpassword pw-777 --serverport 5433", "pw-777"),
    ("psql -c \"CREATE ROLE app WITH LOGIN PASSWORD 'pw-888';\"", "pw-888"),
    ("tool --api-key=key-555 run", "key-555"),
])
def test_secrets_are_masked(text, secret):
    masked = hook_log.mask_secrets(text)
    assert secret not in masked and "***" in masked, masked


@pytest.mark.parametrize("text", [
    "B=$(cygpath -w \"$PWD\"); git status",       # $PWD は秘密ではない
    "python tools/ledger.py show FUNC-XXX",
    "postgresql://localhost:5433/db",             # パスワードの無い接続文字列
])
def test_text_without_secrets_is_kept(text):
    assert hook_log.mask_secrets(text) == text


def test_allow_keeps_only_a_summary_and_deny_keeps_more(log_dir):
    data = {"tool_name": "Bash", "agent_type": None}
    hook_log.write_record(data, "enforce_scope", LONG, "allow", "通す")
    hook_log.write_record(data, "enforce_scope", LONG, "deny", "止める", rule="DNG-XX")
    allow, deny = _records(log_dir)
    assert len(allow["judged_path"]) < 200 and allow["judged_path"].startswith("x" * hook_log.ALLOW_SUMMARY_CHARS)
    assert deny["judged_path"].startswith("x" * 1400) and deny["rule"] == "DNG-XX"


def test_record_keeps_the_input_cwd(log_dir):
    hook_log.write_record({"tool_name": "Bash", "cwd": "D:/w/src/backend"}, "enforce_scope", "ls", "allow")
    hook_log.write_record({"tool_name": "Bash"}, "enforce_scope", "ls", "allow")
    with_cwd, without_cwd = _records(log_dir)
    assert with_cwd["cwd"] == "D:/w/src/backend" and without_cwd["cwd"] is None


def test_a_record_never_exceeds_the_size_limit(log_dir):
    data = {"tool_name": "Bash", "agent_type": None}
    hook_log.write_record(data, "enforce_scope", "あ" * 5000, "deny", "い" * 5000)
    raw = (log_dir / "runs" / "hook_log.jsonl").read_bytes()
    assert len(raw) <= hook_log.MAX_RECORD_BYTES + 1
    assert json.loads(raw.decode("utf-8"))["decision"] == "deny"


def _writer(directory: str, worker: int, count: int) -> None:
    os.environ["ENFORCE_SCOPE_LOG_DIR"] = directory
    sys.path.insert(0, str(HOOKS))
    import hook_log as writer
    for i in range(count):
        writer.write_record({"tool_name": "Write", "agent_type": f"w{worker}"}, "enforce_scope",
                            f"{worker}-{i}-" + LONG, "deny", "理由" * 100)


def test_concurrent_writers_never_break_lines(log_dir):
    # Write・Editでは2つのHookが同時に追記する。1件を1回の書き込みで書くので、行は混ざらない
    workers = [multiprocessing.Process(target=_writer, args=(str(log_dir), w, 150)) for w in range(4)]
    for p in workers:
        p.start()
    for p in workers:
        p.join(60)
    records = _records(log_dir)   # 1行でも壊れていれば json.loads が失敗する
    assert len(records) == 4 * 150


def test_the_log_is_rotated_and_old_files_are_removed(log_dir, monkeypatch):
    monkeypatch.setattr(hook_log, "ROTATE_BYTES", 2000)
    monkeypatch.setattr(hook_log, "KEEP_ROTATED", 2)
    data = {"tool_name": "Bash", "agent_type": None}
    rotated: set[str] = set()
    for i in range(40):
        hook_log.write_record(data, "enforce_scope", f"{i}-" + LONG, "deny", "r")
        rotated |= {p.name for p in (log_dir / "runs").glob("hook_log.*.jsonl")}
    remaining = list((log_dir / "runs").glob("hook_log.*.jsonl"))
    assert len(rotated) > 2                      # 入れ替えが何度も起きた
    assert 1 <= len(remaining) <= 2              # 古いものは消え、指定の数まで残る
    assert (log_dir / "runs" / "hook_log.jsonl").stat().st_size <= 2000 + hook_log.MAX_RECORD_BYTES


def test_enforce_scope_records_the_rule_id(log_dir):
    payload = {"tool_name": "Bash", "agent_type": None, "tool_input": {"command": "git reset --hard"}, "cwd": str(log_dir)}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(HOOKS.parents[1]), ENFORCE_SCOPE_LOG_DIR=str(log_dir))
    subprocess.run([sys.executable, str(HOOKS / "enforce_scope.py")], input=json.dumps(payload).encode(), env=env, check=True)
    (record,) = _records(log_dir)
    assert record["decision"] == "deny" and record["rule"] == "DNG-02"
    assert record["task_id"] is None                       # ヘッドレスの Worker でなければ、Task は無い


def test_the_task_of_a_headless_worker_is_recorded(log_dir, monkeypatch):
    # stop-stats が Task・Feature ごとの拒否を数える（6d の 3b）。Task の ID は ledger.py run が環境変数で渡す
    monkeypatch.setenv("LEDGER_TASK_ID", "DEV-100-01")
    hook_log.write_record({"tool_name": "Bash", "agent_type": "dev-worker"}, "enforce_scope", "git push", "deny", "r", "DNG-01")
    monkeypatch.delenv("LEDGER_TASK_ID")
    hook_log.write_record({"tool_name": "Bash", "agent_type": None}, "enforce_scope", "ls", "allow")
    assert [r["task_id"] for r in _records(log_dir)] == ["DEV-100-01", None]


def test_protect_skeleton_plan_writes_to_the_redirected_log(log_dir):
    payload = {"tool_name": "Write", "agent_type": "skeleton-builder", "tool_input": {"file_path": "skeleton/plan/x.md"}}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(HOOKS.parents[1]), ENFORCE_SCOPE_LOG_DIR=str(log_dir))
    subprocess.run([sys.executable, str(HOOKS / "protect_skeleton_plan.py")], input=json.dumps(payload).encode(),
                   env=env, capture_output=True, check=True)
    # 判定そのもの（相対パス・NotebookEdit でも拒否する）は test_hook_rules_table.py で確かめる
    (record,) = _records(log_dir)
    assert record["hook"] == "protect_skeleton_plan" and record["decision"] == "deny"
    assert record["judged_path"] == "skeleton/plan/x.md"
